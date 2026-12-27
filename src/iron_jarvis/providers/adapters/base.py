"""Provider-agnostic LLM interface (§6).

The Model Router and Agent Runtime speak only this vocabulary; concrete vendors
(Anthropic, browser-session providers, the offline mock) implement ``LLMAdapter``.
"""

from __future__ import annotations

import asyncio
import threading
import weakref
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

_LOOP_HTTP_INIT_LOCK = threading.Lock()

#: HTTP statuses that mark a TRANSIENT provider failure (rate limit / momentary
#: overload / gateway blip) — safe to retry or fail over. Single source of truth
#: shared by the adapters (when they build a :class:`ProviderError`) and the
#: router's :func:`is_transient_error` classifier. Deliberately excludes 4xx auth
#: / bad-request codes (400/401/403/404/422): those are permanent and must raise.
TRANSIENT_STATUS: frozenset[int] = frozenset({408, 409, 429, 500, 502, 503, 504, 529})


def parse_retry_after(value: Any) -> float | None:
    """Best-effort parse of a ``Retry-After`` header into SECONDS.

    Accepts the two RFC-7231 forms — a delta-seconds integer (``"30"``) or an
    HTTP-date (``"Wed, 21 Oct 2026 07:28:00 GMT"``) — and returns ``None`` for
    anything unparseable, so a malformed header never crashes the backoff math.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        return max(0.0, float(s))
    except (TypeError, ValueError):
        pass
    try:  # HTTP-date form → seconds from now
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(s)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:  # noqa: BLE001 — unparseable date → no hint
        return None


class ProviderError(RuntimeError):
    """A typed provider-call failure carrying the HTTP status and retry hint.

    The router classifies failures by TYPE + status (not by string-matching an
    error body, which false-positives on token counts/ids). Adapters raise this
    on an HTTP error so the router can (a) decide transient-vs-permanent
    deterministically and (b) honour a server-sent ``Retry-After`` in its
    backoff. ``transient`` defaults from :data:`TRANSIENT_STATUS` when not given,
    so a caller can just pass ``status_code`` and get the right classification.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
        transient: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        if transient is None:
            transient = status_code in TRANSIENT_STATUS if status_code is not None else False
        self.transient = bool(transient)


#: The ``kind`` a provider's content refusal carries (v1.378.0) — read by
#: ``providers.failure_words`` (the words), ``router`` (no failover, no
#: breaker strike, the ledger's kind) and ``chat_turn.fix_action`` (the press).
REFUSAL_KIND = "refusal"


class ProviderRefusal(ProviderError):
    """The provider's safety check DECLINED to answer (v1.378.0).

    Anthropic answers ``stop_reason: "refusal"`` (with ``stop_details``) and no
    content; Gemini a ``blockReason`` / a SAFETY-class ``finishReason``; OpenAI
    ``finish_reason: "content_filter"`` or a ``refusal`` on the message; Codex
    a ``cyberPolicy`` turn error. Each used to arrive as an EMPTY reply the
    chat then offered to Retry — which can never help: Anthropic's classifier
    judges the WHOLE conversation, so every later message in it is declined
    too, until the user goes back to before what set it off.

    Never transient and never moved to another provider (``no_failover``,
    Auto included): a refusal is about the conversation, not the provider's
    health, and sending the same conversation to a provider the user did not
    pick to get past a safety check is the user's decision, never a routing
    fallback (the v1.162.0 / v1.301.0 rule). ``status_code`` is 200 — the
    provider ANSWERED (it is up; the breaker is never struck), so nothing reads
    it as "never reached".

    * ``category`` — the vendor's own category ("cyber"), "" when it gave none
      (never guessed);
    * ``explanation`` — the vendor's own words, bounded, for the technical
      fold only (masked there);
    * ``partial`` — some of the answer had already reached the user;
    * ``whole_conversation`` — the vendor judges the whole conversation, so
      every new message in it is declined too (Anthropic, a Gemini prompt
      block). False: it declined this answer, and may decline the next.
    """

    kind = REFUSAL_KIND
    no_failover = True

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        category: str = "",
        explanation: str = "",
        partial: bool = False,
        whole_conversation: bool = False,
    ) -> None:
        super().__init__(message, status_code=200, transient=False)
        self.kind = REFUSAL_KIND
        self.no_failover = True
        self.category = " ".join(str(category or "").split())[:60]
        self.explanation = " ".join(str(explanation or "").split())[:500]
        self.partial = bool(partial)
        self.whole_conversation = bool(whole_conversation)
        if provider:
            self.failed_provider = provider


def refusal_of(exc: BaseException | None) -> ProviderRefusal | None:
    """The :class:`ProviderRefusal` *exc* is or was raised from (bounded walk
    of ``__cause__`` / ``__context__``), else None. Never raises."""
    cur, seen = exc, 0
    while cur is not None and seen < 6:
        if isinstance(cur, ProviderRefusal):
            return cur
        try:
            cur = cur.__cause__ or cur.__context__
        except Exception:  # noqa: BLE001
            return None
        seen += 1
    return None


#: Request headers whose VALUE is a credential (lower-case).
_CREDENTIAL_HEADERS = (
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "api-key",
    "x-goog-api-key",
)


def scrub_sent_credentials(detail: str, resp: Any) -> str:
    """*detail* with every credential the REQUEST behind *resp* carried taken
    out (``[key hidden]`` — the Anthropic-compatible adapter's marker).

    Some servers echo the key they were sent in their error body ("Invalid
    key: Bearer sk-…"). That body becomes the error text, which is shown in
    chat, written to the ``provider.failed`` event and the log (the gateway-key
    review: measured with a stand-in that echoes). Reads the header values off
    ``resp.request`` (httpx); a fake or request-less response leaves *detail*
    as it is. Never raises."""
    text = detail or ""
    try:
        request = resp.request  # httpx raises when no request was attached
        headers = request.headers
    except Exception:  # noqa: BLE001 — nothing to scrub against
        return text
    secrets: set[str] = set()
    for name in _CREDENTIAL_HEADERS:
        try:
            value = str(headers.get(name) or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if not value:
            continue
        secrets.add(value)
        scheme, _, token = value.partition(" ")
        if token.strip() and scheme.isalpha():
            secrets.add(token.strip())  # "Bearer <key>" -> the key alone too
    for secret in sorted(secrets, key=len, reverse=True):
        if len(secret) < 4:
            continue
        text = text.replace(secret, "[key hidden]")
        # Callers cut the body (often at 300 chars) BEFORE it gets here, so a
        # key can straddle the cut: its leading part ends the text.
        for k in range(len(secret) - 1, 3, -1):
            if text.endswith(secret[:k]):
                text = text[:-k] + "[key hidden]"
                break
    return text


def provider_error_from_response(provider: str, resp: Any, detail: str) -> ProviderError:
    """Build a :class:`ProviderError` from an httpx-style error ``resp``.

    Reads the status code and (case-insensitively) the ``Retry-After`` header;
    both are guarded so a bare/fake response object (as tests inject) degrades to
    ``status_code=None`` rather than raising. A credential the request carried
    is taken out of *detail* (:func:`scrub_sent_credentials`).
    """
    detail = scrub_sent_credentials(detail, resp)
    status = getattr(resp, "status_code", None)
    retry_after = None
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            retry_after = parse_retry_after(headers.get("retry-after"))
        except Exception:  # noqa: BLE001 — odd header mapping → no hint
            retry_after = None
    return ProviderError(
        f"{provider} API error {status}: {detail}",
        status_code=status,
        retry_after=retry_after,
    )


@dataclass
class LLMMessage:
    role: str  # "user" | "assistant" | "tool"
    content: str = ""
    tool_call_id: str | None = None  # for role == "tool"
    name: str | None = None  # tool name, for role == "tool"
    #: present on assistant turns that requested tool use (so multi-step tool
    #: loops can be replayed faithfully to vendors that require it).
    tool_calls: list["ToolCall"] = field(default_factory=list)
    #: optional image parts on a user turn (multimodal). Each is
    #: ``{"data_b64": <base64>, "media_type": "image/png"|"image/jpeg"|...}``.
    images: list[dict[str, str]] = field(default_factory=list)
    #: v1.263.0: the provider-NATIVE content blocks of an assistant turn, when
    #: the adapter needs them replayed verbatim on the next call. Anthropic's
    #: extended thinking is the case: a tool loop must hand the ``thinking``
    #: blocks (with their signatures) back with the ``tool_use`` they preceded,
    #: or the API refuses the follow-up. Empty means "rebuild from text +
    #: tool_calls", exactly as before; only the adapter that wrote them reads
    #: them. Copied from ``LLMResponse.raw_blocks`` by the chat lanes.
    raw_blocks: list[dict[str, Any]] = field(default_factory=list)
    #: The intelligence plan, release 7 (``context/prefix``): on the NEWEST
    #: user message of a plain chat reply, how many leading characters of
    #: ``content`` the chat's NEXT reply sends again unchanged (the person's
    #: own words). What follows is the once-only block, sent with this reply
    #: only. A HINT for an adapter whose
    #: provider reuses a prompt by marked blocks (Anthropic): it marks the end
    #: of the part that comes back. 0 = no hint; every adapter that ignores it
    #: still sends ``content`` whole.
    stable_chars: int = 0
    #: v1.630.0 (``daemon/chat_notes``): a plain chat request built in the
    #: KEPT FORM for one model server names that server on every user message
    #: that carries a block of the app's: ``kept_for`` = (provider, model,
    #: address). On an EARLIER message the last ``kept_chars`` characters of
    #: ``content`` are the block that message was first sent with (0 on the
    #: newest message, whose block is this reply's own). The router hands
    #: them to that server only (``providers/router.only_kept_for``).
    kept_chars: int = 0
    kept_for: "tuple[str, str, str] | None" = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"  # "stop" | "tool_use" | "max_tokens"
    #: token accounting for this completion (0/0 for the offline mock).
    #: ALWAYS ``input_tokens`` + ``output_tokens``; ``input_tokens`` is the
    #: TOTAL prompt, cached parts included. OPTIONAL keys (v1.300.0), set only
    #: when the provider reported them:
    #:   ``cache_read_input_tokens`` / ``cache_creation_input_tokens`` (int) —
    #:     the PARTS of ``input_tokens`` served from / written to a prompt
    #:     cache (an adapter reading the raw Messages API, where
    #:     ``input_tokens`` excludes them, must ADD them in);
    #:   ``cost_usd`` (float) — the provider's own figure for this call (the
    #:     Claude CLI's ``total_cost_usd``: a list-price EQUIVALENT under a
    #:     subscription). ``eval.pricing.step_cost`` prefers it over the price
    #:     table. Readers use ``.get`` — never assume an optional key.
    usage: dict[str, Any] = field(
        default_factory=lambda: {"input_tokens": 0, "output_tokens": 0}
    )
    #: v1.263.0: see ``LLMMessage.raw_blocks`` — set only by an adapter whose
    #: next call needs these blocks back verbatim (Anthropic with thinking on).
    raw_blocks: list[dict[str, Any]] = field(default_factory=list)
    #: v1.323.0: the model's REASONING text for this call (Anthropic thinking
    #: blocks, a ``reasoning_content`` / ``reasoning`` field, Gemini thought
    #: parts, a local model's leading ``<think>`` block once the router has
    #: split it off). DISPLAY-ONLY: never part of ``text``, never replayed as
    #: an assistant turn, never saved into a conversation's history. ``""``
    #: when the provider sent none. ``finish_reason == "max_tokens"`` means the
    #: provider stopped the answer because it ran out of output tokens.
    thinking: str = ""
    #: IJ harness phase 2: what an adapter knows about the call beyond the
    #: answer, for later phases to read — never sent to a model, never saved
    #: into a conversation. ``codex-cli`` (native) puts the account's rate-limit
    #: snapshot under ``"rate_limits"`` (Codex's own field names: ``planType``,
    #: ``primary``/``secondary`` ``{usedPercent, windowDurationMins,
    #: resetsAt}``). Empty for every other adapter. Readers use ``.get``.
    extra: dict[str, Any] = field(default_factory=dict)
    #: v1.387.0: the NAMES of tool calls the provider stopped writing when it
    #: ran out of output tokens (``finish_reason == "max_tokens"``) — their
    #: arguments never closed, so they are NOT in ``tool_calls`` and are never
    #: run: a half-parsed ``write_file`` would write half a file. ``""`` for a
    #: call whose name never arrived. Empty on every other answer. The chat
    #: lanes and the agent runtime read it to continue the turn instead of
    #: ending it (``chat_turn.cut_off_round``).
    cut_calls: list[str] = field(default_factory=list)
    #: The intelligence plan, release 9: True when the model did NOT answer a
    #: tool-carrying request in a usable form the first time — its tool-call
    #: arguments had to be recovered from broken JSON, or a guided/fenced
    #: wrapper needed a repair round (or gave up). Read by the router's one
    #: reply-form seam (``router._note_form``), which records it per model;
    #: never sent to a model, never saved into a conversation.
    form_repaired: bool = False

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


def complete_arguments(raw: Any) -> "dict[str, Any] | None":
    """A tool call's arguments when they ARRIVED WHOLE, else ``None``
    (v1.387.0). Used only for a call the provider stopped mid-answer at its
    output limit: there, a lenient recovery (``core/jsonish`` — fences, the
    first balanced object) could pull an object out of the half-written
    content and run the call with it. Strict JSON or nothing; the
    ``{"arguments": "<json>"}`` envelope is peeled as the parse sites do."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    import json

    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    from ...core.jsonish import unwrap_arguments

    obj = unwrap_arguments(obj)
    return obj if isinstance(obj, dict) else None


def unterminated_arguments(raw: Any) -> bool:
    """True when a tool call's argument text STOPS before its JSON closes —
    it ends inside a string, or an object/array it opened is still open
    (v1.387.0 review). Structure only: ``{"a": 1,}`` (whole, if malformed)
    is NOT unterminated — the lenient ladder (``core/jsonish``) may recover
    it; ``{"path": "a.py", "content": "cla`` is. A dict, or empty text, is
    never unterminated. Never raises."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    depth = 0
    in_str = False
    escaped = False
    opened = False
    for ch in raw:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
            opened = True
        elif ch in "}]":
            depth = max(0, depth - 1)
    return in_str or (opened and depth > 0)


class StreamRepetitionDetector:
    """Incremental detector for pathological streaming repetition loops.

    Local models occasionally get trapped emitting an identical line or
    40–200 character chunk forever, pinning VRAM until timeout. Feeding each
    streamed text delta returns ``True`` once an identical non-trivial line
    or 40–200 char chunk repeats ``min_repeats`` (default 8) consecutive
    times, allowing the stream consumer to abort cleanly with the partial
    response collected so far.

    Bounded memory (keeps only the trailing window) and O(1) amortized work
    per delta — only runs the N-gram suffix check every ``_CHECK_STRIDE``
    new characters. Never raises.
    """

    MIN_CHUNK = 40
    MAX_CHUNK = 200
    MIN_REPEATS = 8
    MIN_LINE_CHARS = 12
    MAX_LINE_BUF = 4_096
    #: Minimum accumulated thinking chars before aborting a reasoning-channel
    #: repetition loop (~4k tokens: catches runaway VRAM hangs without false-
    #: tripping normal/synthetic thinking preambles before a tool call).
    THINKING_LOOP_MIN_CHARS = 16_384
    _CHECK_STRIDE = 40

    def __init__(
        self,
        *,
        min_repeats: int = MIN_REPEATS,
        min_chunk: int = MIN_CHUNK,
        max_chunk: int = MAX_CHUNK,
        min_total_chars: int = 0,
    ) -> None:
        self._min_repeats = max(2, int(min_repeats))
        self._min_chunk = max(8, int(min_chunk))
        self._max_chunk = max(self._min_chunk, int(max_chunk))
        self._min_total_chars = max(0, int(min_total_chars))
        self._total_chars = 0
        self._tail = ""
        self._max_tail = self._max_chunk * self._min_repeats + self._CHECK_STRIDE
        self._since_check = 0
        self._line_buf = ""
        self._last_line = ""
        self._line_streak = 0
        self.triggered = False

    def feed(self, text: str) -> bool:
        """Feed one streamed delta; returns ``True`` when a loop is detected."""
        if self.triggered:
            return True
        if not text:
            return False
        self._total_chars += len(text)
        # 1. Exact consecutive repeated-line check.
        self._line_buf += text
        if "\n" in self._line_buf:
            lines = self._line_buf.split("\n")
            self._line_buf = lines[-1]
            for raw in lines[:-1]:
                norm = raw.strip()
                if len(norm) < self.MIN_LINE_CHARS:
                    if norm:
                        self._last_line = ""
                        self._line_streak = 0
                    continue
                if norm == self._last_line:
                    self._line_streak += 1
                    if self._line_streak >= self._min_repeats and self._total_chars >= self._min_total_chars:
                        self.triggered = True
                        return True
                else:
                    self._last_line = norm
                    self._line_streak = 1
        elif len(self._line_buf) > self.MAX_LINE_BUF:
            self._line_buf = self._line_buf[-self.MAX_LINE_BUF :]
        # 2. Trailing repeated 40–200 char N-gram check.
        self._tail += text
        if len(self._tail) > self._max_tail:
            self._tail = self._tail[-self._max_tail :]
        self._since_check += len(text)
        min_need = self._min_chunk * self._min_repeats
        if (
            self._total_chars >= self._min_total_chars
            and len(self._tail) >= min_need
            and self._since_check >= self._CHECK_STRIDE
        ):
            self._since_check = 0
            if self._has_repeated_chunk():
                self.triggered = True
                return True
        return False

    def _has_repeated_chunk(self) -> bool:
        buf = self._tail
        n = len(buf)
        r = self._min_repeats
        max_p = min(self._max_chunk, n // r)
        for p in range(self._min_chunk, max_p + 1):
            unit = buf[n - p :]
            if len(unit.strip()) < self.MIN_LINE_CHARS:
                continue
            # Fast reject: compare the preceding block before scanning all r.
            if buf[n - 2 * p : n - p] != unit:
                continue
            matched = True
            for k in range(3, r + 1):
                if buf[n - k * p : n - (k - 1) * p] != unit:
                    matched = False
                    break
            if matched:
                return True
        return False


class LLMAdapter(ABC):
    provider: str = ""
    model: str = ""
    #: v1.425.0 (Wave 5, C4): this adapter hands a PICTURE inside a tool
    #: result to its model (``LLMMessage.images`` on a ``role="tool"``
    #: message, v1.371.0) — the Anthropic API and claude-cli as image blocks
    #: in the ``tool_result``, Codex's app-server as ``inputImage`` items.
    #: Every other adapter sends the tool's text alone and drops the picture,
    #: so the default is False; :func:`carries_tool_pictures` is the one
    #: reader (it also asks ``capabilities()`` for native tools and vision).
    takes_tool_pictures: bool = False

    def _should_trust_env(self) -> bool:
        """Whether this adapter's HTTP client may inherit proxy env vars
        (``HTTP_PROXY`` / ``HTTPS_PROXY`` / ``ALL_PROXY``).

        C7-B1: local/LAN/loopback/Tailscale endpoints, ``ollama`` / ``fleet-*``
        adapters, and any request inside ``local_only_scope(True)`` MUST disable
        ``trust_env`` so ambient corporate/VPN proxy settings never exfiltrate
        local prompts or local gateway credentials off-network.
        """
        prov = str(getattr(self, "provider", "") or "").strip().lower()
        if prov == "ollama" or prov.startswith("fleet-"):
            return False
        try:
            from ..egress import local_only_now, private_host

            if local_only_now():
                return False
            node = getattr(self, "node", None)
            ep = (
                str(getattr(node, "base_url", "") or "")
                if node is not None
                else ""
            ) or str(getattr(self, "_endpoint", "") or getattr(self, "_base", "") or "")
            if ep and private_host(ep):
                return False
        except Exception:  # noqa: BLE001 — fail closed to no proxy env
            return False
        return True

    def _loop_http_client(
        self,
        *,
        timeout: float = 60.0,
        follow_redirects: bool = False,
        trust_env: bool | None = None,
    ) -> Any:
        """Return an ``httpx.AsyncClient`` scoped to the running event loop and
        backed by ``core.http.async_client`` (shared TLS context,
        ``follow_redirects=False``).

        Guardrails:
        * preserves injected ``self._http`` test doubles verbatim;
        * never shares one client across distinct event loops (background
          ``asyncio.run`` threads);
        * separates ``trust_env=False`` (local/LAN/Local-only) from
          ``trust_env=True`` (cloud outside Local-only) so a cached client never
          leaks local traffic through ambient proxy env vars (C7-B1);
        * prunes dead/closed loops without calling ``aclose()`` on cross-loop
          or in-flight clients;
        * falls back cleanly when called outside a running event loop.
        """
        injected = getattr(self, "_http", None)
        if injected is not None:
            return injected
        from ...core.http import async_client

        eff_trust_env = (
            bool(trust_env) if trust_env is not None else self._should_trust_env()
        )
        client_kw: dict[str, Any] = {
            "timeout": timeout,
            "follow_redirects": follow_redirects,
        }
        if not eff_trust_env:
            client_kw["trust_env"] = False

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Never poison `self._http` from a sync / no-loop fallback — doing
            # so would make every future async call across all event loops
            # bypass loop-scoping via `if injected is not None`.
            with _LOOP_HTTP_INIT_LOCK:
                by_env = self.__dict__.get("_sync_http_by_env")
                if by_env is None:
                    by_env = {}
                    self._sync_http_by_env = by_env
                sync_http = by_env.get(eff_trust_env)
                if sync_http is None:
                    sync_http = async_client(**client_kw)
                    by_env[eff_trust_env] = sync_http
                return sync_http

        lock = self.__dict__.get("_loop_http_lock")
        clients = self.__dict__.get("_loop_http_clients")
        if lock is None or clients is None:
            with _LOOP_HTTP_INIT_LOCK:
                lock = self.__dict__.get("_loop_http_lock")
                if lock is None:
                    lock = threading.Lock()
                    self._loop_http_lock = lock
                clients = self.__dict__.get("_loop_http_clients")
                if clients is None:
                    clients = {}
                    self._loop_http_clients = clients

        cache_key = (id(loop), eff_trust_env)
        with lock:
            for ckey, (ref, _c) in list(clients.items()):
                held = ref()
                if held is None or held.is_closed():
                    del clients[ckey]
            hit = clients.get(cache_key)
            if hit is not None and hit[0]() is loop:
                return hit[1]
            client = async_client(**client_kw)
            clients[cache_key] = (weakref.ref(loop), client)
            return client

    @abstractmethod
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
    ) -> LLMResponse:
        """One completion.

        The three trailing keywords are the GUIDED-DECODING knobs (v1.203.0,
        additive — every default None means a byte-identical wire payload, so
        existing callers and adapters are untouched):

        - ``response_format``: the portable OpenAI form (``json_schema`` /
          ``json_object``) for server-side constrained decoding.
        - ``tool_choice``: force/steer tool selection (``"required"`` or the
          ``{"type": "function", ...}`` dict form).
        - ``extra_body``: carries server-specific keys (vLLM guided_json/
          guided_grammar, llama.cpp grammar) and is applied last, so it wins
          any key clash — the escape hatch for servers whose guided-decoding
          dialect is not the portable ``response_format``.

        Only the openai-compat family (openai/ollama/custom base_urls) puts
        them on the wire; every other adapter ACCEPTS and IGNORES them, so a
        caller (the guided rung) can pass them uniformly without knowing the
        adapter class.

        ``reasoning`` (v1.263.0, additive, ``""`` = provider default): the
        user's chosen reasoning level, ``low`` / ``medium`` / ``high``. Each
        adapter that has a wire form translates it (OpenAI ``reasoning_effort``
        / Responses ``reasoning.effort``, Anthropic ``thinking`` budgets, Gemini
        ``thinkingBudget``, the Claude CLI ``--effort``, the Codex CLI ``-c
        model_reasoning_effort=``); every other adapter accepts and ignores it.
        The router passes it only when ``providers.reasoning`` says the serving
        model supports it, and reports what it applied on the route.
        """
        ...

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
        """Token-stream a completion (FX-01). Yields frames:

            {"type": "thinking", "text": <delta>}      — reasoning text (v1.323.0;
                                                         display-only, never answer)
            {"type": "text", "text": <delta>}          — an incremental text chunk
            {"type": "final", "response": LLMResponse}  — the complete aggregate

        The DEFAULT runs the non-streaming :meth:`complete` and emits its
        ``thinking`` (when any) as ONE ``thinking`` chunk, then the whole
        answer as ONE ``text`` chunk followed by ``final`` — so EVERY adapter
        streams (degrading gracefully to a single chunk) and only real streamers
        override this. The ``final`` ``response`` MUST be identical to what
        :meth:`complete` returns, so callers that consume the aggregate (token
        accounting, tool loop, persisted result) stay byte-compatible.
        """
        # Forward the guided-decoding knobs ONLY when set: a None-knob call is
        # byte-identical to the pre-v1.203.0 call, so subclasses that still
        # declare the narrow complete(system=, messages=, tools=) signature
        # (older test doubles, third-party adapters) keep working untouched —
        # they only fail (honestly, with a TypeError) if a caller actually
        # asks them for guided decoding.
        kw: dict[str, Any] = {}
        if response_format is not None:
            kw["response_format"] = response_format
        if tool_choice is not None:
            kw["tool_choice"] = tool_choice
        if extra_body is not None:
            kw["extra_body"] = extra_body
        # v1.263.0: the reasoning level rides the same way — only when set.
        if reasoning:
            kw["reasoning"] = reasoning
        resp = await self.complete(system=system, messages=messages, tools=tools, **kw)
        # getattr: a test double may hand back a response object of its own.
        thinking = getattr(resp, "thinking", "") or ""
        if isinstance(thinking, str) and thinking:
            yield {"type": "thinking", "text": thinking}
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp}

    def capabilities(self) -> dict[str, Any]:
        # Default = a full API-class model: it can call tools AND accept inline
        # images. Text-only or vision-less adapters (the subscription CLIs)
        # override this so the router's capability-aware routing never lands a
        # tool-using request on an adapter that silently returns tool_calls=[].
        return {
            "provider": self.provider,
            "model": self.model,
            "tool_use": True,
            "vision": True,
        }


def carries_tool_pictures(adapter: Any) -> bool:
    """Does ``adapter`` show its model a picture a TOOL handed back (v1.425.0,
    Wave 5 C4)? True only when its class says it carries one inside a tool
    result (:attr:`LLMAdapter.takes_tool_pictures`) AND it reports, right
    now, native tool calls and vision — a codex-cli that fell back to the
    text-only ``codex exec`` reports neither, and the router's prompted-tools
    wrap (for a model without native tools) flattens every result to text.
    Never raises (False on any doubt): a wrong True would tell a model a
    picture is attached that it never receives."""
    try:
        if not bool(getattr(adapter, "takes_tool_pictures", False)):
            return False
        fn = getattr(adapter, "capabilities", None)
        caps = fn() if callable(fn) else {}
        caps = caps if isinstance(caps, dict) else {}
        return (
            bool(caps.get("vision", False))
            and bool(caps.get("tool_use", False))
            and caps.get("tool_use_mode") != "prompted"
        )
    except Exception:  # noqa: BLE001
        return False
