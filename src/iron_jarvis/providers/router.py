"""Model Router (§6).

Selects a ``(provider, model)`` for a request from policy/availability and
executes the completion. Fails over to the offline ``mock`` provider when the
requested provider is unavailable or errors, emitting ``provider.failed`` (§31).

Reliability spine (best-in-class routing):

* **Typed classification** — :func:`is_transient_error` decides transient-vs-
  permanent by exception TYPE + HTTP status (via :class:`ProviderError`), not by
  substring-matching an error body (which false-positives on token counts/ids).
* **Capability-aware routing** — a tool-using request never RAW-lands on a
  text-only adapter that would silently return ``tool_calls=[]`` and stall the
  agent loop: since v1.131.0 the chosen adapter is wrapped in the prompted-tools
  scaffold (``adapters/prompted_tools.py``) so it serves the loop itself; images
  still prefer a vision-capable adapter (no prompt makes a text model see).
* **Circuit breaker** — a provider that fails N times in a row is skipped for a
  short cooldown (half-open probe after), so a dead provider stops absorbing
  latency on every request.
* **Failover** — a transient primary failure fans out across the OTHER connected
  providers (CLI-first arbitrage), deduped by resolved-adapter IDENTITY so the
  inherited alias (anthropic→claude-cli) isn't retried twice. ONE EXCEPTION, and
  it is a privacy rule rather than a reliability one: a LOCAL endpoint that
  never ANSWERED — never reached, or reached and silent past the timeout —
  refuses instead of failing over (:meth:`ModelRouter._refuses_failover`,
  :func:`local_failure_kind`) — see v1.162.0 and
  :meth:`ModelRouter._unavailable_error`. Since v1.228.0 that rule is a
  POLICY (``config.local_primary_policy``, default ``"refuse"``): under
  ``refuse`` a local primary that ANSWERED with an error (429/5xx/404) refuses
  too, so a conversation never leaves the machine unless the user chose
  ``failover`` in Settings; and a local primary with a base_url is pre-probed
  (:meth:`ModelRouter._local_liveness`, ``GET /v1/models``, ~2.5 s) so a dead
  box refuses at once instead of after the same-adapter retry ladder.
* **Honest failover reason** (v1.228.0) — ``provider.failover.reason``, and the
  ``from``/``why`` fields on :class:`RouteResult` / the stream's final frame,
  are DERIVED from the exception (:func:`failure_reason`), never guessed at
  the publish site.
"""

from __future__ import annotations

import asyncio
import dataclasses
import math
import random
import re
import subprocess
import time
from collections.abc import AsyncIterator
from typing import Any, Callable, Optional

from ..core.events import EventBus, EventType
from . import routing as _routing
from .adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    TRANSIENT_STATUS,
    refusal_of,
)
from .adapters.prompted_tools import PromptedToolsAdapter
from .reasoning import normalize_level, supports
from .guided import GuidedToolsAdapter, profile_supports_guided
from . import billing as _billing
from . import egress as _egress
from . import no_model as _no_model
from . import failure_words as _failure_words
from . import retry_round as _retry_round
from .local import is_local_provider
from .manager import ProviderManager

#: httpx is an adapter dependency, but guard the import so a stripped-down
#: environment (no HTTP providers installed) still imports the router — the
#: type-based transient checks below just skip the httpx branch when absent.
try:  # pragma: no cover — trivial import guard
    import httpx as _httpx
except Exception:  # noqa: BLE001
    _httpx = None  # type: ignore[assignment]

#: Self-tuning hook (§6 phase-1): given a task class (the agent type, or ``None``),
#: return the ``(provider, model)`` of a LOCAL model that has *proven itself* for
#: that class — or ``None`` to leave routing untouched. Wired by the platform from
#: config (``prefer_local_when_capable``) + eval/observability. When this is
#: ``None`` (the default) routing is byte-for-byte identical to before, so the
#: mock/default path and the offline test suite are unchanged.
LocalOracle = Callable[[Optional[str]], "Optional[tuple[str, str]]"]

#: Auto routing hook (§6 — the routing model). Given the request, returns a
#: routing DECISION dict ``{provider, model, tier, classifier}`` naming the real
#: model to serve it — or ``None`` to let the router fall back. Invoked ONLY when
#: the resolved provider is ``"auto"`` (the user selected Auto), so with Auto off
#: routing is byte-for-byte unchanged. Async: it may call a cheap classifier.
AutoRoute = Callable[..., "Any"]

#: Word-boundary phrases marking a TRANSIENT failure in an error MESSAGE — the
#: fallback path for a plain ``RuntimeError`` that never became a
#: :class:`ProviderError` (e.g. an SDK we don't type, or a legacy caller). We do
#: NOT match bare status-code digits here: numbers appear in token counts / ids
#: inside error bodies and would misclassify a permanent 400 as transient. Real
#: HTTP failures carry their status on :class:`ProviderError` instead.
#: Leading-boundary only (no trailing ``\b``): rate-limit wording is frequently
#: underscore-joined ("rate_limit_error", "overloaded_error"), and ``_`` is a
#: word char so a trailing ``\b`` would never fire there. The LEADING ``\b`` is
#: what prevents matching a token/id substring; that's sufficient.
_TRANSIENT_PHRASE_RE = re.compile(
    r"(?:"
    r"\brate[\s_-]?limit|\bratelimit|"
    r"\boverload|\btoo many requests|"
    r"\bservice unavailable|\btemporarily unavailable|\bunavailable right now|"
    r"\btimed?[\s_-]?out|\btimeout|"
    r"\bconnection (?:error|reset|refused|aborted|closed)|"
    r"\bbad gateway|\bgateway timeout"
    r")",
    re.IGNORECASE,
)

#: Failover candidate order when the wanted provider is down/rate-limited.
#: SUBSCRIPTION ARBITRAGE: the flat-rate CLI providers (claude-cli / codex-cli /
#: grok-cli — a logged-in local CLI, $0 marginal cost) are tried BEFORE the
#: metered APIs, so rate-limit spillover lands on plans you already pay for. This
#: mirrors ``ProviderManager._AUTO_DEFAULT_ORDER`` exactly so the auto-default
#: pick and the failover order can never disagree. (The capability filter still
#: excludes a text-only CLI (grok-cli; codex-cli when its native app-server
#: check failed) when a request carries tools. Since IJ harness phase 2
#: codex-cli calls tools natively, so a tool request's failover may land on
#: it — disclosed as reason=failover, never under local only.)
#: v1.424.0 (the owner's decision D1): the ORDER is unchanged, but a metered
#: API on it is reached ONLY when the call's own pick was itself pay per use
#: (``providers/billing.py``, the one definition): "Failover should remain
#: within the same models provided. No pay-per-use unless a pay-per-use model
#: was chosen at the onset." A subscription or local pick fails over among the
#: subscriptions and the user's own models, never to a key that bills per
#: token (``ModelRouter._spend_ok``).
_FAILOVER_ORDER = (
    "claude-cli", "codex-cli", "grok-cli",
    "anthropic", "openai", "google", "xai", "openrouter", "ollama", "custom",
)


def is_no_failover(exc: BaseException) -> bool:
    """True for an error that must NEVER move a call to another provider
    (v1.301.0): Iron-Proxy's account sentences — every account parked, one
    needing sign-in, a refused token, an Iron-Proxy too old or not answering —
    set ``no_failover``. The user picked THIS provider's accounts; another
    provider is their privacy and billing decision, not a routing fallback.
    The ONE exception is an AUTO turn (the user delegated the choice): there
    the router may substitute, and discloses it."""
    return bool(getattr(exc, "no_failover", False))


def is_refusal(exc: BaseException) -> bool:
    """True for a provider's SAFETY REFUSAL (v1.378.0,
    :class:`~.adapters.base.ProviderRefusal`). Stricter than
    :func:`is_no_failover`: not even an AUTO turn may move a refused
    conversation to another provider — the refusal is about the
    conversation, not the provider's health, and sending it elsewhere to get
    past a safety check is the user's decision, never a routing fallback. The
    breaker is never struck (the provider answered)."""
    return refusal_of(exc) is not None


def _settle_refusal(exc: BaseException, *, reached: bool) -> None:
    """A safety refusal's ``partial`` is WHAT REACHED THE CALLER (v1.378.0
    review), which only the router knows: an adapter sees text in the
    declined message, or text it streamed into a ``complete()`` that showed
    nobody anything (claude-cli's complete() runs over its own stream). The
    words then said "The reply above is incomplete" over nothing — on the
    POST lane, the phone, a one-shot. ``reached`` is False for complete(),
    and for stream() whether an ANSWER frame left. Never raises."""
    try:
        refused = refusal_of(exc)
        if refused is not None:
            refused.partial = bool(reached)
    except Exception:  # noqa: BLE001 — wording only
        pass


_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|secret|auth)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _failed_payload(provider: str, exc: BaseException, **extra: Any) -> dict[str, Any]:
    """The ``provider.failed`` payload: ``{provider, error}`` exactly as
    before, plus — for a safety refusal only (v1.378.0) — ``kind: "refusal"``
    and the vendor's ``category`` (when it gave one), so the ledger says what
    the failure WAS. Masks secret-shaped values and query tokens and bounds
    error length before publishing onto ``EventBus`` (C18-B11). Never raises."""
    raw_err = f"{type(exc).__name__}: {exc}"
    try:
        from .failure_words import mask_failure_text

        safe_err = mask_failure_text(raw_err, strict=True)
    except Exception:  # noqa: BLE001 — fail closed if masking faults
        safe_err = type(exc).__name__
    safe_err = _QUERY_SECRET_RE.sub(r"\1***", safe_err)[:500]
    payload: dict[str, Any] = {
        "provider": provider, "error": safe_err, **extra,
        # v1.422.0 review: a coding reply's round asked again by its patience
        # marks the tries after the first (`retry_round`) — the notifier says
        # only the round's first failure. Unmarked everywhere else.
        **_retry_round.payload_extra(),
    }
    try:
        refused = refusal_of(exc)
        if refused is not None:
            payload["kind"] = refused.kind
            if refused.category:
                payload["category"] = refused.category
    except Exception:  # noqa: BLE001 — the ledger's words never fail a call
        pass
    return payload


def _account_held(provider: str | None) -> bool:
    """True while a Build session's account pin is armed for this call
    (``iron_proxy.pin``, v1.368.0) and the call names its provider explicitly:
    the router then holds the call like a strict pick. Never raises."""
    if not provider or provider == "auto":
        return False
    try:
        from ..iron_proxy.pin import current

        return current() is not None
    except Exception:  # noqa: BLE001 — a reader never breaks routing
        return False


def _session_held(auto_selected: bool) -> bool:
    """True while a Build turn's :class:`~iron_jarvis.providers.hold.
    ProviderHold` is armed (v1.372.0) and the call is not an AUTO call: the
    router keeps it on the provider it resolved to — no capability reroute,
    no default fallback, no sideways failover — with or without an Iron-Proxy
    account pin. Never raises."""
    if auto_selected:
        return False
    try:
        from .hold import current_hold

        hold = current_hold()
        # A session on Auto delegated the choice: its hold holds nothing.
        return hold is not None and hold.provider != "auto"
    except Exception:  # noqa: BLE001 — a reader never breaks routing
        return False


def _is_connection_refused(exc: BaseException) -> bool:
    """True when *exc* (or its direct cause chain) is a TCP connection refusal
    against an immediately unreachable closed port.

    Used ONLY to short-circuit same-adapter retry sleeps inside
    :meth:`ModelRouter._attempt_with_retry` and :meth:`ModelRouter._stream_one`
    — NEVER in :func:`is_transient_error`, which MUST keep returning ``True``
    so Auto-mode sideways failover still replaces a refused local server.
    """
    import errno as _errno

    seen: set[int] = set()
    cur: BaseException | None = exc
    for _ in range(5):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        if isinstance(cur, ConnectionRefusedError):
            return True
        if isinstance(cur, OSError) and getattr(cur, "errno", None) in (
            _errno.ECONNREFUSED,
            10061,  # WinSock WSAECONNREFUSED
        ):
            return True
        if _httpx is not None and isinstance(cur, _httpx.ConnectError):
            msg = str(cur).lower()
            if "connection refused" in msg or "actively refused" in msg:
                return True
        cur = cur.__cause__ or cur.__context__
    return False


def is_transient_error(exc: Exception) -> bool:
    """Classify a provider failure as transient (retry / fail over) or permanent.

    Order of evidence, strongest first:
      1. a typed :class:`ProviderError` — its ``transient`` flag / HTTP status is
         authoritative (set at the adapter from the real status + Retry-After);
      2. the exception TYPE — timeouts and connection drops (asyncio/httpx/
         subprocess/builtin) are always transient regardless of message;
      3. a word-boundary phrase match on the message (rate-limit / overload /
         timeout wording) — the fallback for untyped errors.
    """
    # 0) An Iron-Proxy account sentence (v1.301.0) is never retried or failed
    #    over, whatever its words say ("rate-limited" would read transient).
    if is_no_failover(exc):
        return False
    # 1) Typed provider error — authoritative.
    if isinstance(exc, ProviderError):
        if exc.transient:
            return True
        if exc.status_code is not None:
            return exc.status_code in TRANSIENT_STATUS
        # A status-less ProviderError falls through to the phrase check below.
    # 2) By exception TYPE — network/timeout failures are inherently transient.
    if isinstance(
        exc,
        (asyncio.TimeoutError, TimeoutError, ConnectionError, subprocess.TimeoutExpired),
    ):
        return True
    if _httpx is not None and isinstance(
        exc, (_httpx.TimeoutException, _httpx.ConnectError, _httpx.TransportError)
    ):
        return True
    # 3) Word-boundary phrase fallback (NO bare 3-digit status matching).
    return bool(_TRANSIENT_PHRASE_RE.search(str(exc)))


#: Message shapes meaning the request NEVER REACHED the endpoint — nothing was
#: sent to a server, because no server answered the socket. Deliberately WIDER
#: than :data:`_TRANSIENT_PHRASE_RE` is precise, since the only consumer is
#: :func:`is_unreachable_error` under a LOCAL primary, where a false positive
#: means "refuse instead of substituting a cloud provider" — the fail-closed
#: direction. httpx words a refused local port as "All connection attempts
#: failed"; Windows words it "actively refused it".
_UNREACHABLE_PHRASE_RE = re.compile(
    r"(?:"
    r"connection refused|actively refused|"
    r"all connection attempts failed|"
    r"(?:failed|unable|could not|couldn't|cannot|can't) to? ?connect|"
    r"\bconnect(?:ion)? (?:error|timed? ?out)|"
    r"no route to host|network is unreachable|"
    r"name or service not known|nodename nor servname|getaddrinfo failed|"
    r"\bnot running\b|\bis down\b"
    r")",
    re.IGNORECASE,
)


def is_unreachable_error(exc: Exception) -> bool:
    """True when *exc* says we never reached the endpoint at all.

    The distinction that matters for a LOCAL model (v1.162.0): a server that
    ANSWERED — even with 429/500 — is up, and failing that request over is
    ordinary reliability work. A server that never answered is simply not
    running, and substituting a different provider for it moves the user's
    conversation off their own hardware. A typed :class:`ProviderError` carrying
    a status therefore always reads as REACHED (that status came from the
    server); everything else is judged by exception type, then by message.
    """
    if isinstance(exc, ProviderError) and exc.status_code is not None:
        return False
    # ConnectionRefusedError/ConnectionResetError/ConnectionAbortedError all
    # land here, as does anything an adapter raises as a bare ConnectionError.
    if isinstance(exc, ConnectionError):
        return True
    if _httpx is not None and isinstance(
        exc, (_httpx.ConnectError, _httpx.ConnectTimeout)
    ):
        return True
    return bool(_UNREACHABLE_PHRASE_RE.search(str(exc)))


def local_failure_kind(exc: Exception) -> str | None:
    """Why a LOCAL primary's failure REFUSES instead of failing over — or None.

    ``is_unreachable_error`` alone is not enough, and the gap is the more common
    local failure of the two. It is scoped to "never reached" (connect-shaped
    errors), while ``OpenAIAdapter._client()`` builds its ``httpx.AsyncClient``
    with a 60s timeout and that ONE adapter serves the ``ollama`` AND ``custom``
    slots. A local box that is UP but SLOW — cold-loading a 30B/70B into VRAM,
    a long prefill, a long generation — blows 60s and raises
    ``httpx.ReadTimeout``: transient BY TYPE, not unreachable, so the guard did
    not fire and fallback (A) handed the whole conversation to the cloud
    default. A dead server is a one-time ConnectError the user notices; a
    cold-loading one times out silently and repeatedly.

    Three kinds, because the refusal message must not claim more than we know:

    * ``"unreachable"`` — nothing ever answered the socket (not running);
    * ``"timeout"`` — the endpoint took the request and did not answer in time;
    * ``"interrupted"`` — the transport broke mid-request (``ReadError``,
      ``RemoteProtocolError``: the server died while we were talking to it).

    ``None`` means fail over exactly as before. THE "IT ANSWERED, SO IT IS UP"
    RULE IS UNCHANGED and is checked first: a ``ProviderError`` carrying a
    status (429/500/…) came FROM the server, so it is ordinary reliability
    arbitrage. :func:`is_unreachable_error` itself is deliberately NOT widened —
    it is also the cloud-side predicate, and this broadening is local-only.
    """
    if isinstance(exc, ProviderError) and exc.status_code is not None:
        return None
    if is_unreachable_error(exc):
        return "unreachable"
    # asyncio.TimeoutError IS TimeoutError on 3.11+; both listed for clarity.
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if _httpx is not None:
        if isinstance(exc, _httpx.TimeoutException):
            return "timeout"
        # TransportError is the base of NetworkError/ProtocolError/ProxyError —
        # every way httpx says "the connection itself failed", as opposed to a
        # response the server actually sent.
        if isinstance(exc, _httpx.TransportError):
            return "interrupted"
    return None


def failure_reason(exc: Exception) -> str:
    """The one-phrase WHY for a provider failure, derived from the exception.

    Before v1.228.0 the two failover publish sites hard-coded their reason
    ("provider down" for the default fallback, "rate limited" for the
    sideways hop), so a local box answering 500 was disclosed to the phone
    and the ledger as "rate limited". The reason is now read off the
    failure itself, in ONE place, and the same string rides the event, the
    :class:`RouteResult` ``why`` field and the chat receipt:

    * a transport shape → :func:`local_failure_kind`'s word
      (``unreachable`` / ``timeout`` / ``interrupted``);
    * a typed :class:`ProviderError` carrying a status → ``"http <status>"``;
    * anything else → ``"transient error"`` when it classifies transient,
      else ``"error"`` (the default fallback runs for permanent failures
      too, and calling a 400 "transient" would be one more guess).
    """
    kind = local_failure_kind(exc)
    if kind:
        return kind
    if isinstance(exc, ProviderError) and exc.status_code is not None:
        return f"http {exc.status_code}"
    return "transient error" if is_transient_error(exc) else "error"


def _stamp_failed_provider(exc: BaseException, provider: str) -> None:
    """Record on a primary's failure WHICH provider failed (v1.354.0, G28),
    unless something deeper already said. Read by
    ``failure_words.friendly_error`` so the headline names the provider that
    failed (an Auto pick, a default), not the one the page asked for. An
    attribute only: the failure, its text and its handling are unchanged.
    Never raises (an exception that refuses attributes keeps none)."""
    try:
        if not getattr(exc, "failed_provider", ""):
            exc.failed_provider = provider  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - wording only
        pass


# --------------------------------------------------------------------------- #
# Circuit breaker + capability helpers.
# --------------------------------------------------------------------------- #
class ProviderHealth:
    """Per-provider circuit breaker (CLOSED → OPEN → HALF-OPEN → CLOSED).

    After ``threshold`` consecutive failures a provider is OPENed for
    ``cooldown`` seconds. The failover candidates skip an open provider; the
    PRIMARY attempt (v1.232.0, audit R4 — before that only the candidates
    ever consulted this breaker, so a dead default cost every request the
    full timeout while this class counted along) REFUSES BY NAME with the
    seconds left (:meth:`ModelRouter._refuse_if_open`, both lanes), and
    ``/health`` carries the same :meth:`circuit` row so the composer can say
    "in cooldown, retry in N s" before the user types. Once the cooldown
    elapses it goes HALF-OPEN: the next attempt is allowed as a probe;
    success closes the circuit (counters reset), a failure re-opens it for a
    fresh cooldown. Any success resets the streak, so a provider that merely
    blipped never trips.
    """

    def __init__(
        self,
        *,
        threshold: int = 3,
        cooldown: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.cooldown = cooldown
        self._clock = clock
        self._fails: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}

    def allow(self, provider: str) -> bool:
        """True when a call to ``provider`` is permitted (CLOSED or HALF-OPEN)."""
        opened = self._opened_at.get(provider)
        if opened is None:
            return True
        # Cooldown elapsed → HALF-OPEN: allow a single probe through.
        return (self._clock() - opened) >= self.cooldown

    def is_open(self, provider: str) -> bool:
        return not self.allow(provider)

    def retry_in(self, provider: str) -> float:
        """Seconds until an OPEN circuit goes HALF-OPEN; ``0.0`` when a call
        is allowed right now (CLOSED or HALF-OPEN)."""
        opened = self._opened_at.get(provider)
        if opened is None:
            return 0.0
        return max(0.0, self.cooldown - (self._clock() - opened))

    def circuit(self, provider: str) -> dict[str, Any]:
        """The ``/health`` row shape: ``{open, retry_in_s}`` (whole seconds,
        rounded UP so an open circuit never reads "retry in 0 s")."""
        left = self.retry_in(provider)
        return {"open": left > 0.0, "retry_in_s": int(math.ceil(left))}

    def record_success(self, provider: str) -> None:
        self._fails.pop(provider, None)
        self._opened_at.pop(provider, None)

    def record_failure(self, provider: str) -> None:
        n = self._fails.get(provider, 0) + 1
        self._fails[provider] = n
        if n >= self.threshold:
            # OPEN, or re-open a failed half-open probe: fresh cooldown from now.
            self._opened_at[provider] = self._clock()


def _capabilities(adapter: Any) -> dict[str, Any]:
    """Read an adapter's ``capabilities()`` defensively — a fake/stub adapter
    (some tests) may not implement it, in which case we assume a full API-class
    model (tool_use + vision) so it is never wrongly excluded."""
    fn = getattr(adapter, "capabilities", None)
    if not callable(fn):
        return {}
    try:
        return fn() or {}
    except Exception:  # noqa: BLE001
        return {}


def _supports_tools(adapter: Any) -> bool:
    return bool(_capabilities(adapter).get("tool_use", True))


def _supports_vision(adapter: Any) -> bool:
    return bool(_capabilities(adapter).get("vision", True))


def _wants_images(messages: list[LLMMessage]) -> bool:
    """Does the conversation carry a picture the USER sent? A tool result's
    picture (``page_screenshot``, v1.371.0) is an extra whose text says how to
    do without it, so it never asks for vision: counting it moved the rest of
    a turn — the user's code and files with it — off a model without vision
    to one the user never picked (or, in a local-only turn, refused the turn).
    An adapter that cannot carry a tool's picture drops it."""
    return any(
        getattr(m, "images", None) for m in messages if getattr(m, "role", "") != "tool"
    )


def wrap_prompted_tools(adapter: LLMAdapter) -> LLMAdapter:
    """The v1.131.0 wrap decision for a TOOL-carrying request whose resolved
    adapter can't call tools natively: scaffold it with
    :class:`PromptedToolsAdapter` so the CHOSEN model serves the agent loop via
    the prompted contract, instead of rerouting to a different provider (the
    "I picked my local model and got someone else" complaint — the same honesty
    v1.125.0 established for chat) or silently stalling on ``tool_calls=[]``
    when no native-capable provider is connected. Idempotent, and a no-op for a
    natively tool-capable adapter, so double application can't stack prompts.

    Deliberately the ROUTER's seam, not ``ProviderManager.get()``: the manager
    can't know whether a request carries tools, and its direct consumers must
    keep seeing the honest inner adapter — fleet verify probes an endpoint's
    NATIVE tool_calls (a wrapped probe would record a fabricated capability),
    and chat's explicit text-only-pick check reads the same truth.
    """
    if isinstance(adapter, PromptedToolsAdapter) or _supports_tools(adapter):
        return adapter
    return PromptedToolsAdapter(adapter)


#: Liveness pre-probe budget (v1.228.0): long enough for a busy box to list
#: its models, short enough that a dead one refuses before the user wonders.
_LIVENESS_TIMEOUT_S = 2.5

#: How long a LOCAL box that just answered is trusted without a new
#: liveness probe (v1.332.0). One chat turn makes many router calls (every
#: tool round, the final-answer nudge, the language rewrite, every agent
#: step); each used to pay its own ``GET /v1/models``. Any failure for that
#: endpoint forgets the answer at once, so a box that died is still refused
#: by name on the very next call.
_LIVENESS_TRUST_S = 45.0


#: The refusal's "why nothing stood in" sentence (v1.329.0, calm chat J1):
#: two plain sentences where it used to be one with a dash aside. Shared by
#: every refusal kind so the wording cannot drift between them.
_NO_STAND_IN = (
    " No substitute was used on purpose. A stand-in answer would look like"
    " real work that never happened."
)


def may_pick_by_itself(provider: str) -> bool:
    """``fleet.registry.may_pick_by_itself`` (next leaps 42-a review round
    5): may the router put *provider* in as a stand-in nobody named? Never a
    model a paired computer shares. Imported here lazily (no import cycle)."""
    from ..fleet.registry import may_pick_by_itself as _rule

    return _rule(provider)


def _another_model() -> str:
    """The refusal's "pick another model" clause, worded for WHERE it is read
    (v1.359.0 integrate, lane 9A review): a chat keeps "pick another model for
    this chat" byte for byte; inside a run (``failure_words.run_surface``: a
    schedule's fire, a background job, a helper agent) it is "choose another
    model in Settings", because a run has no "this chat" to pick in. Only the
    folded technical text carries these words; the headline and fix the user
    reads come from ``failure_words.friendly_error``, which already did this."""
    if _failure_words.current_surface() == _failure_words.SURFACE_RUN:
        return f"choose another model in {_failure_words.RUN_MODEL_PLACE}"
    return "pick another model for this chat"


def _retry_words() -> str:
    """"retry" in a chat, "run it again" in a run (see :func:`_another_model`)."""
    if _failure_words.current_surface() == _failure_words.SURFACE_RUN:
        return "run it again"
    return "retry"


# --------------------------------------------------------------------------- #
# "Send coding work to a model server" (v1.514.0, second review F2, E7).
# --------------------------------------------------------------------------- #
# The three settings (``fleet_code_route_enabled``, ``fleet_code_target`` =
# "provider:model", ``fleet_code_task_classes``) had no reader: the Model
# servers page said "Coding work goes to <server>" while every run went to
# the default model. The decision is HERE, pure, and read by the three places
# that need it: ``Orchestrator.create_session`` (the one point every agent run
# passes, where "the run has no model of its own" can still be told: by the
# time a call reaches this router the session always names a provider), the
# router's not-available refusal (the words), and the Model servers page's
# view (``routes/fleet._code_route_view``).

#: The agent types that count as coding work when ``fleet_code_task_classes``
#: is empty. ONE definition: the page shows it, the orchestrator applies it.
CODE_TASK_CLASSES: tuple[str, ...] = ("builder", "maintainer", "reviewer")

#: Where the setting is changed, named in every sentence about it.
CODE_ROUTE_PLACE = "Settings › Models › Model servers"

CODE_ROUTE_USE = "use"
CODE_ROUTE_REFUSE = "refuse"
CODE_ROUTE_NONE = "none"


@dataclasses.dataclass(frozen=True)
class CodeRoute:
    """What the coding-work setting decides for one run (or, from
    :func:`code_route_target`, for the setting as a whole).

    ``kind``: :data:`CODE_ROUTE_USE` (run on ``provider``/``model``),
    :data:`CODE_ROUTE_REFUSE` (the target is set but not available: the run
    is refused by name, never moved) or :data:`CODE_ROUTE_NONE` (not
    applicable). ``reason`` says why in one word: ``off``, ``no_target``,
    ``unparsed``, ``not_a_server``, ``unavailable``, ``named``,
    ``not_coding`` or ``""``."""

    kind: str
    provider: str = ""
    model: str = ""
    reason: str = ""


def code_task_classes(config: Any) -> list[str]:
    """The agent types the setting takes, as the orchestrator applies them:
    the user's comma-separated list (lower case, known agent types only,
    never ``chat``), else :data:`CODE_TASK_CLASSES`. Never raises."""
    try:
        from ..core.models import AgentType

        known = {t.value for t in AgentType}
        raw = str(getattr(config, "fleet_code_task_classes", "") or "").strip()
    except Exception:  # noqa: BLE001 — the built-in set
        return list(CODE_TASK_CLASSES)
    if not raw:
        return list(CODE_TASK_CLASSES)
    out: list[str] = []
    for part in raw.split(","):
        c = part.strip().lower()
        if c and c in known and c not in out:
            out.append(c)
    return out


def _is_model_server(provider: str) -> bool:
    """A model server the user added: a ``fleet-<id>`` node or one of the two
    own-server slots (``ollama``, ``custom``). Never a cloud API, a
    subscription CLI, OpenCode or the demo model."""
    p = (provider or "").strip().lower()
    return p in ("ollama", "custom") or (p.startswith("fleet-") and len(p) > len("fleet-"))


def code_route_target(config: Any, manager: Any) -> CodeRoute:
    """What the setting itself says right now (no particular run): off, not
    in effect (no target, not "provider:model", not a model server), set to
    a server that is not available (``refuse``), or ``use``. Reads only the
    config and ``manager.available`` (cached answers, no request). Never
    raises."""
    try:
        if not bool(getattr(config, "fleet_code_route_enabled", False)):
            return CodeRoute(CODE_ROUTE_NONE, reason="off")
        target = str(getattr(config, "fleet_code_target", "") or "").strip()
        if not target:
            return CodeRoute(CODE_ROUTE_NONE, reason="no_target")
        pm = _routing.parse_pm(target)
        if not pm or not pm[0]:
            return CodeRoute(CODE_ROUTE_NONE, reason="unparsed")
        provider, model = pm[0].strip(), (pm[1] or "").strip()
        if not _is_model_server(provider):
            return CodeRoute(CODE_ROUTE_NONE, provider, model, reason="not_a_server")
        try:
            available = bool(manager.available(provider)) if manager is not None else False
        except Exception:  # noqa: BLE001 — not known to be available: refused, never moved
            available = False
        if not available:
            return CodeRoute(CODE_ROUTE_REFUSE, provider, model, reason="unavailable")
        return CodeRoute(CODE_ROUTE_USE, provider, model)
    except Exception:  # noqa: BLE001 — a fault never routes anything
        return CodeRoute(CODE_ROUTE_NONE, reason="off")


def code_route_decision(
    config: Any, task_class: "str | None", *, named: bool, manager: Any
) -> CodeRoute:
    """THE decision for one agent run (pure): ``use`` the target, ``refuse``
    (the target is set but not available), or ``none``.

    It applies only when the setting is on and in effect
    (:func:`code_route_target`), the run's agent type is one of
    :func:`code_task_classes`, and the run has NO model of its own
    (*named* False: neither the agent's definition, the session, the caller
    nor a held coding session or account named a provider or a model; an
    explicit choice always wins). Never a chat turn. Never raises."""
    if named:
        return CodeRoute(CODE_ROUTE_NONE, reason="named")
    tc = str(task_class or "").strip().lower()
    if not tc or tc == "chat" or tc not in code_task_classes(config):
        return CodeRoute(CODE_ROUTE_NONE, reason="not_coding")
    return code_route_target(config, manager)


def code_route_refusal_words(label: str, model: str = "", *, gone: bool = False) -> str:
    """The sentence a coding run is refused with when the model server its
    work is set to go to is not available: by name, where to change it, and
    that nothing stood in. ``gone`` (next leaps 42-a review round 6): the
    server is a paired computer's that no longer shares its models with this
    one, which nothing here can bring back up, so that is what is said."""
    name = (label or "").strip() or _failure_words.MODEL_SERVER_WORDS
    which = f" ({model})" if (model or "").strip() else ""
    if gone:
        return (
            f"Coding work is set to go to {name}{which}, and {name}"
            f" {_failure_words.PEER_GONE_REASON}, so this run was not"
            f" answered.{_NO_STAND_IN} Change where coding work goes in"
            f" {CODE_ROUTE_PLACE}, and run it again."
        )
    return (
        f"Coding work is set to go to {name}{which}, and it isn't available right"
        f" now, so this run was not answered.{_NO_STAND_IN} Bring that model"
        f" server back up, or change where coding work goes in {CODE_ROUTE_PLACE}"
        " or on the Model servers page, and run it again."
    )


class CodeRouteUnavailable(ProviderError):
    """A coding run whose work is set to go to a model server that is not
    available (v1.514.0, F2). Worded for a person (``plain_words``), never
    failed over, never retried."""

    no_failover = True
    plain_words = True

    def __init__(self, provider: str, model: str, words: str) -> None:
        super().__init__(words, transient=False)
        self.failed_provider = provider
        self.model = model


def _short_detail(text: str, wanted: str, status: "int | None", limit: int = 240) -> str:
    """The endpoint's own error detail for the answered-error refusal, minus
    the adapter's ``"<provider> API error <status>:"`` prefix (the refusal
    already says that) and capped so a proxy's stack dump stays readable."""
    t = (text or "").strip()
    t = re.sub(rf"^{re.escape(wanted)}\s+API error\s+\d+\s*:\s*", "", t, flags=re.I)
    if status is not None:
        t = re.sub(rf"^(?:HTTP\s+)?{status}\s*:\s*", "", t, flags=re.I)
    return t[:limit] + ("…" if len(t) > limit else "")


#: The OpenAI adapter's lead for an ``error`` object sent inside a stream
#: (``adapters/openai._stream_error``): engine words, never said for a paired
#: computer, whose relay words its own errors.
_MID_ANSWER_LEAD = re.compile(r"^the server failed mid-answer:\s*", re.I)


def _peer_said(detail: str, name: str) -> "tuple[str, str]":
    """``(sentence, server_words)`` for a paired computer's refusal (next
    leaps 42-a review rounds 3 and 4). The sentence is the headline: the
    computer's own words when they name it (the relay and its door always
    do), cut where the words its MODEL SERVER sent begin
    (``fleet.registry.PEER_SAID_LEAD``); else "<name> answered with an
    error.", as this computer's own server reads. The server's words are
    returned apart, for the detail and the hover only: a headline never
    carries them (``failure_words.classify``). Never a status code."""
    from ..fleet.registry import PEER_SAID_LEAD

    said = _MID_ANSWER_LEAD.sub("", (detail or "").strip()).strip()
    head, cut, server = said.partition(PEER_SAID_LEAD.strip())
    head, server = head.strip().rstrip(" ."), server.strip().rstrip(" .")
    computer = (name or "").split(" · ")[0].strip()
    plain = f"{name} answered with an error."
    if cut:
        sentence = (head + ".") if head else plain
    elif head and computer and computer.lower() in head.lower():
        # No lead: the computer's own sentence (its door, its relay).
        sentence, server = head + ".", ""
    else:
        # Words that are not the computer's own: never the headline.
        sentence, server = plain, head
    if len(server) > 240:
        server = server[:240].rstrip(" .") + "…"
    return sentence, server


def _applied_reasoning(adapter: Any, reasoning: str) -> str:
    """The level to put on the wire for THIS adapter (v1.263.0): the caller's
    pick when the serving (provider, model) offers it, else "". A wrapped
    adapter (prompted-tools / guided) answers for the model it wraps."""
    level = normalize_level(reasoning)
    if not level:
        return ""
    inner = getattr(adapter, "inner", None)
    target = inner if inner is not None else adapter
    provider = str(getattr(target, "provider", "") or "")
    model = str(getattr(target, "model", "") or "")
    return level if supports(provider, model, level) else ""


def _disclosed_reason(reason: str, serving_provider: str) -> str:
    """The route reason a caller may DISCLOSE to the user (v1.165.0).

    The resolver's reason, with ONE override: an answer served by the offline
    mock is always labelled ``"mock"``. On a fresh install the default provider
    IS the mock, so its resolver reason is ``"default"`` — the majority case —
    and a scripted answer that hides inside the majority case is exactly how
    "Done. Wrote RESULT.md" read as finished work. The mock never gets to be
    ordinary."""
    return "mock" if serving_provider == "mock" else reason


# ---------------------------------------------------------------------------
# THINKING (v1.323.0 / v1.790.0) — a local model's leading reasoning block is
# REASONING, not answer. Supports `<think>…</think>`, `<thought>…</thought>`,
# `<reasoning>…</reasoning>`, and OpenAI Harmony channels
# (`<|channel|>analysis<|message|>…<|end|>[<|start|>assistant]<|channel|>final<|message|>`).
# Split HERE, once, so both chat lanes, every agent run and every one-shot
# caller see the answer alone and the reasoning as display-only `thinking`
# frames / `LLMResponse.thinking`. Only a LEADING block counts (after optional
# whitespace): a tag later in a reply is the model talking ABOUT the tag and
# stays text. An unterminated block (the model ran out of tokens while still
# thinking) is ALL thinking — the answer is then honestly empty.
# ---------------------------------------------------------------------------
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_HARMONY_END = "<|end|>"
_HARMONY_FINAL = "<|channel|>final<|message|>"
_HARMONY_FINAL_PREFIXES: tuple[str, ...] = (
    "<|start|>assistant<|channel|>final<|message|>",
    _HARMONY_FINAL,
)
#: ``(open_tag, close_tag, is_harmony)`` — leading reasoning block formats.
#: Longer prefixes (e.g. ``<|channel>thought\n``) precede shorter prefixes
#: (``<|channel>thought``) so both ``split_think_text`` and ``ThinkSplitter``
#: consume the trailing newline cleanly without leaking it into thought text.
_THINK_PAIRS: tuple[tuple[str, str, bool], ...] = (
    ("<think>", "</think>", False),
    ("<thought>", "</thought>", False),
    ("<reasoning>", "</reasoning>", False),
    ("<|thought|>", "<|/thought|>", False),
    ("<|channel>thought\n", "<channel|>", False),
    ("<|channel>thought", "<channel|>", False),
    ("<|channel|>analysis<|message|>", _HARMONY_END, True),
    ("<|start|>assistant<|channel|>analysis<|message|>", _HARMONY_END, True),
)


def split_think_text(text: str) -> tuple[str, str] | None:
    """``(thinking, answer)`` when ``text`` opens with a reasoning block
    (``<think>``, ``<thought>``, ``<reasoning>``, or OpenAI Harmony analysis
    channel), else ``None`` (leave the text alone). The non-streamed twin of
    :class:`ThinkSplitter` — the two agree on every input."""
    if not isinstance(text, str):
        return None
    body = text.lstrip()
    matched: tuple[str, str, bool] | None = None
    for open_tag, close_tag, is_harmony in _THINK_PAIRS:
        if body.startswith(open_tag):
            matched = (open_tag, close_tag, is_harmony)
            break
    if matched is None:
        return None
    open_tag, close_tag, is_harmony = matched
    body = body[len(open_tag):]
    if not is_harmony:
        end = body.find(close_tag)
        if end < 0:
            return body, ""
        return body[:end], body[end + len(close_tag):].lstrip()
    # Harmony: closed by `<|end|>` or directly by `<|channel|>final<|message|>`.
    end_idx = body.find(_HARMONY_END)
    final_idx = body.find(_HARMONY_FINAL)
    if end_idx < 0 and final_idx < 0:
        return body, ""
    if final_idx >= 0 and (end_idx < 0 or final_idx < end_idx):
        return body[:final_idx], body[final_idx + len(_HARMONY_FINAL):].lstrip()
    thought = body[:end_idx]
    rest = body[end_idx + len(_HARMONY_END):].lstrip()
    for hdr in _HARMONY_FINAL_PREFIXES:
        if rest.startswith(hdr):
            rest = rest[len(hdr):].lstrip()
            break
    return thought, rest


class ThinkSplitter:
    """Streaming twin of :func:`split_think_text`: fed text deltas in order,
    returns ``[(kind, piece), ...]`` with ``kind`` ``"thinking"`` or ``"text"``.

    Supports ``<think>``, ``<thought>``, ``<reasoning>``, and OpenAI Harmony
    analysis/final channel tags split arbitrarily across deltas. Holds back
    only what could still be a tag prefix; whitespace between a closing tag
    and the answer is dropped, matching :func:`split_think_text` byte for byte.
    :meth:`flush` releases what is held at the end of the stream."""

    def __init__(self) -> None:
        self._state = "start"  # start | think | post_harmony | answer
        self._buf = ""
        self._close_tags: tuple[str, ...] = (_THINK_CLOSE,)
        self._is_harmony = False
        self._trim = False  # drop leading whitespace of the answer

    def feed(self, text: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if not text:
            return out
        if self._state == "answer":
            self._emit_answer(text, out)
            return out
        self._buf += text
        if self._state == "start":
            body = self._buf.lstrip()
            if not body:
                return out
            # Wait if ``body`` could still become a LONGER opening tag in
            # ``_THINK_PAIRS`` (e.g. ``<|channel>thought`` waiting to see if
            # the next char is ``\n`` for ``<|channel>thought\n``), so
            # character-by-character streaming matches ``split_think_text``
            # byte for byte.
            if any(
                len(o) > len(body) and o.startswith(body)
                for o, _c, _h in _THINK_PAIRS
            ):
                return out
            matched = next(
                ((o, c, h) for o, c, h in _THINK_PAIRS if body.startswith(o)),
                None,
            )
            if matched is None:
                self._state = "answer"
                held, self._buf = self._buf, ""
                self._emit_answer(held, out)
                return out
            open_tag, close_tag, is_harmony = matched
            self._state = "think"
            self._is_harmony = is_harmony
            self._close_tags = (close_tag, _HARMONY_FINAL) if is_harmony else (close_tag,)
            self._buf = body[len(open_tag):]
        if self._state == "think":
            earliest_idx = -1
            earliest_tag = ""
            for tag in self._close_tags:
                idx = self._buf.find(tag)
                if idx >= 0 and (earliest_idx < 0 or idx < earliest_idx):
                    earliest_idx = idx
                    earliest_tag = tag
            if earliest_idx >= 0:
                if earliest_idx:
                    out.append(("thinking", self._buf[:earliest_idx]))
                rest = self._buf[earliest_idx + len(earliest_tag):]
                self._buf = ""
                if self._is_harmony and earliest_tag == _HARMONY_END:
                    self._state = "post_harmony"
                    self._buf = rest
                else:
                    self._state = "answer"
                    self._trim = True
                    self._emit_answer(rest, out)
                    return out
            else:
                keep = 0
                for tag in self._close_tags:
                    for n in range(min(len(tag) - 1, len(self._buf)), 0, -1):
                        if tag.startswith(self._buf[-n:]):
                            if n > keep:
                                keep = n
                            break
                ready = self._buf[: len(self._buf) - keep]
                self._buf = self._buf[len(self._buf) - keep:]
                if ready:
                    out.append(("thinking", ready))
                return out
        if self._state == "post_harmony":
            body = self._buf.lstrip()
            if not body:
                return out
            hdr = next((h for h in _HARMONY_FINAL_PREFIXES if body.startswith(h)), None)
            if hdr is not None:
                rest = body[len(hdr):]
                self._buf = ""
                self._state = "answer"
                self._trim = True
                self._emit_answer(rest, out)
                return out
            if any(h.startswith(body) for h in _HARMONY_FINAL_PREFIXES):
                return out  # still a prefix of a Harmony final-channel header
            self._buf = ""
            self._state = "answer"
            self._trim = True
            self._emit_answer(body, out)
            return out
        return out

    def _emit_answer(self, text: str, out: list[tuple[str, str]]) -> None:
        if self._trim:
            text = text.lstrip()
            if not text:
                return
            self._trim = False
        if text:
            out.append(("text", text))

    def flush(self) -> list[tuple[str, str]]:
        held, self._buf = self._buf, ""
        if not held:
            return []
        if self._state == "think":
            return [("thinking", held)]
        if self._state == "post_harmony":
            self._state = "answer"
            body = held.lstrip()
            return [("text", body)] if body else []
        if self._state == "start":
            # A prefix held while waiting for a longer opening tag may itself
            # already be a complete opening tag at EOF (e.g. bare
            # ``<|channel>thought``); match ``split_think_text`` byte for byte.
            body = held.lstrip()
            matched = next(
                ((o, c, h) for o, c, h in _THINK_PAIRS if body.startswith(o)),
                None,
            )
            if matched is not None:
                self._state = "think"
                rest = body[len(matched[0]):]
                return [("thinking", rest)] if rest else []
            # Never became a block: what was held is the answer (whitespace,
            # or a lone "<thi" the model really wrote).
            self._state = "answer"
            return [("text", held)]
        return []


def think_kw_for(fn: Any, think: bool | str | None) -> dict[str, Any]:
    """Return ``{"think": think}`` only when ``think`` is explicitly set AND
    ``fn`` accepts a ``think`` keyword (or ``**kwargs``).

    Keeps fake test routers and adapters that predate ``think`` free of
    ``TypeError`` while letting background/utility callers disable thinking on
    local OpenAI-compatible and Ollama servers cleanly.
    """
    if think is None or fn is None:
        return {}
    try:
        import inspect

        sig = inspect.signature(fn)
        if "think" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return {"think": think}
    except Exception:  # noqa: BLE001
        pass
    return {}


def think_kw_for_router(router: Any, think: bool | str | None) -> dict[str, Any]:
    """Resolve the streaming-or-completion method on ``router`` and return
    :func:`think_kw_for` for it. Keeps callers free of raw ``getattr`` probes
    on the router object."""
    if think is None or router is None:
        return {}
    target = getattr(router, "stream", None) or getattr(router, "complete", None)
    return think_kw_for(target, think)


def sampling_kw_for(fn: Any, sampling: dict[str, Any] | None) -> dict[str, Any]:
    """Return ``{"sampling": sampling}`` only when ``sampling`` is a non-empty
    dict AND ``fn`` accepts a ``sampling`` keyword (or ``**kwargs``)."""
    if not isinstance(sampling, dict) or not sampling or fn is None:
        return {}
    try:
        import inspect

        sig = inspect.signature(fn)
        if "sampling" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return {"sampling": sampling}
    except Exception:  # noqa: BLE001
        pass
    return {}


def sampling_kw_for_router(router: Any, sampling: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve the streaming-or-completion method on ``router`` and return
    :func:`sampling_kw_for` for it."""
    if not isinstance(sampling, dict) or not sampling or router is None:
        return {}
    target = getattr(router, "stream", None) or getattr(router, "complete", None)
    return sampling_kw_for(target, sampling)


def slot_kw_for(fn: Any, slot_id: int | None) -> dict[str, Any]:
    """Return ``{"slot_id": slot_id}`` only when ``slot_id`` is a non-negative
    int (not bool) AND ``fn`` accepts ``slot_id`` (or ``**kwargs``)."""
    if not isinstance(slot_id, int) or isinstance(slot_id, bool) or slot_id < 0 or fn is None:
        return {}
    try:
        import inspect

        sig = inspect.signature(fn)
        if "slot_id" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return {"slot_id": slot_id}
    except Exception:  # noqa: BLE001
        pass
    return {}


def slot_kw_for_router(router: Any, slot_id: int | None) -> dict[str, Any]:
    """Resolve the streaming-or-completion method on ``router`` and return
    :func:`slot_kw_for` for it."""
    if not isinstance(slot_id, int) or isinstance(slot_id, bool) or slot_id < 0 or router is None:
        return {}
    target = getattr(router, "stream", None) or getattr(router, "complete", None)
    return slot_kw_for(target, slot_id)


def _with_split_thinking(response: Any) -> Any:
    """``response`` with a leading ``<think>`` block moved out of ``text`` and
    into ``thinking`` (appended to any the adapter already set). Anything that
    is not an LLMResponse-like object, or whose text has no such block, comes
    back as the SAME object. Never mutates: a new LLMResponse is built."""
    split = split_think_text(getattr(response, "text", None))
    if split is None or not isinstance(response, LLMResponse):
        return response
    thought, answer = split
    prior = response.thinking or ""
    joined = f"{prior}\n\n{thought}" if prior and thought else (prior or thought)
    return dataclasses.replace(response, text=answer, thinking=joined)


def _is_answer_frame(frame: Any) -> bool:
    """Every frame commits a stream EXCEPT ``thinking`` (v1.323.0): reasoning
    is display-only, so a provider that dies after thinking but before a word
    of answer has not answered — retry and failover stay open. (What the user
    saw of its reasoning was display-only, too.)"""
    return not (isinstance(frame, dict) and frame.get("type") == "thinking")


async def _split_think_frames(frames: Any) -> AsyncIterator[dict[str, Any]]:
    """An adapter's frames with a leading ``<think>`` block re-labelled as
    ``thinking`` frames (deltas) and removed from the ``final`` response's
    text. Every other frame passes through untouched; the adapter's stream is
    closed when this one is."""
    splitter = ThinkSplitter()
    try:
        async for frame in frames:
            kind = frame.get("type") if isinstance(frame, dict) else None
            if kind == "text":
                for piece_kind, piece in splitter.feed(frame.get("text") or ""):
                    yield {"type": piece_kind, "text": piece}
                continue
            if kind == "final":
                for piece_kind, piece in splitter.flush():
                    yield {"type": piece_kind, "text": piece}
                response = frame.get("response")
                fixed = _with_split_thinking(response)
                if fixed is not response:
                    frame = {**frame, "response": fixed}
            yield frame
        for piece_kind, piece in splitter.flush():
            yield {"type": piece_kind, "text": piece}
    finally:
        close = getattr(frames, "aclose", None)
        if close is not None:
            await close()


def _note_call(adapter: Any, response: Any) -> None:
    """v1.529.0 (owner decision 3): hand one answered call's usage to
    ``eval.call_ledger.note_model_call`` — the ONE seam that puts a model call
    made inside a tool on a usage row (a no-op anywhere else). Never raises."""
    try:
        from ..eval.call_ledger import note_model_call

        note_model_call(
            str(getattr(adapter, "provider", "") or ""),
            str(getattr(adapter, "model", "") or ""),
            getattr(response, "usage", None),
        )
    except Exception:  # noqa: BLE001 — accounting must never break a request
        pass
    # The intelligence plan, release 9: the first time a user's own model
    # answers, it waits for an idle moment to be tried (envelope/autotrial;
    # a dict look-up after the first time, never raises).
    try:
        from ..envelope.autotrial import note_used

        note_used(
            str(getattr(adapter, "provider", "") or ""),
            str(getattr(adapter, "model", "") or ""),
        )
    except Exception:  # noqa: BLE001
        pass


def only_kept_for(adapter: Any, system: Any, messages: Any, manager: Any = None) -> "tuple[Any, Any]":
    """v1.630.0 (``daemon/chat_notes``): the instructions and messages THIS
    adapter is sent, as ``(system, messages)``.

    For a model server that reuses a request only when the whole request
    before it is repeated, a plain chat's request is built in the kept form:
    an earlier user message goes with the block it was first sent with
    (``LLMMessage.kept_chars`` characters at the end of its content), and
    the instructions tell the model what such a block is
    (``prefix.KEPT_NOTE``). Every message of such a request that carries a
    block of the app's names the ONE server the form is for (``kept_for``:
    provider, model, address). An adapter that is not that server (a
    failover, a reroute for a picture, the same provider at another address)
    gets every earlier message as the person's own words and the sentence
    every other request has (``prefix.BLOCK_NOTE``): no earlier block and no
    word of the kept form leaves for a server that was not first sent them.
    The very same objects when nothing is marked, or when this adapter is the
    server they are for. Called at every place the router hands messages to
    an adapter (``_timed_complete``, both calls of ``_stream_one``, the two
    demo fallbacks). On any doubt about who the adapter is, the blocks are
    left out."""
    try:
        marked = [m for m in messages or () if getattr(m, "kept_for", None)]
    except Exception:  # noqa: BLE001 — not a list of messages: as given
        return system, messages
    if not marked:
        return system, messages
    from .egress import server_of

    where = server_of(adapter, manager)
    if where[0] and all(tuple(m.kept_for) == where for m in marked):
        return system, messages
    out = []
    for m in messages:
        if getattr(m, "kept_for", None):
            # A copy: the caller's own message (the lane keeps sending it to
            # the server it is for) is never changed.
            n = int(getattr(m, "kept_chars", 0) or 0)
            content = str(getattr(m, "content", "") or "")
            m = dataclasses.replace(m, content=content[: max(0, len(content) - n)] if n > 0 else content,
                                    kept_chars=0, kept_for=None)
        out.append(m)
    from ..context.prefix import BLOCK_NOTE, KEPT_NOTE

    return str(system or "").replace(KEPT_NOTE, BLOCK_NOTE), out


def _note_final(adapter: Any, frame: Any) -> None:
    """:func:`_note_call` for a stream's terminal ``final`` frame."""
    if isinstance(frame, dict) and frame.get("type") == "final":
        _note_call(adapter, frame.get("response"))


def _note_time(seconds: float) -> None:
    """The intelligence plan, release 6: one model call ANSWERED after
    *seconds* (this router's own clock). Handed to
    ``eval.reply_facts.note_model_time``, which adds it to the reply or agent
    run the call belongs to (a no-op outside one, and for a call a tool
    made). A number only. Beside :func:`_note_call` on both paths:
    ``_timed_complete`` and, at the ``final`` frame, ``_stream_one``. Never
    raises."""
    try:
        from ..eval.reply_facts import note_model_time

        note_model_time(seconds)
    except Exception:  # noqa: BLE001 — a record must never break a request
        pass


# --------------------------------------------------------------------------- #
# The intelligence plan, release 9: every tool-carrying reply of a user's own
# model says whether it came back in a usable form, and a model that keeps
# stumbling is asked in the more guided form (same model, more guidance).
# --------------------------------------------------------------------------- #


def _reply_form(adapter: Any) -> str:
    """The form a tool-carrying request was asked in: the guided JSON object
    (``GuidedToolsAdapter``), the fenced text contract
    (``PromptedToolsAdapter``) or the model's own tool calls."""
    if isinstance(adapter, GuidedToolsAdapter):
        return "strict_json"
    if isinstance(adapter, PromptedToolsAdapter):
        return "prompted"
    return "native"


def _tool_names(tools: Any) -> set[str]:
    from .adapters.prompted_tools import _spec_fields

    names: set[str] = set()
    for spec in tools or []:
        try:
            name = _spec_fields(spec)[0]
        except Exception:  # noqa: BLE001 — a malformed spec names nothing
            continue
        if name:
            names.add(str(name))
    return names


def _text_is_a_call(text: Any, names: set[str]) -> bool:
    """Did a model asked for native tool calls WRITE a call as text instead
    (``{"name": "read_file", "arguments": {...}}`` in its answer)? Only an
    object naming one of the offered tools counts."""
    if not names or not isinstance(text, str) or "{" not in text:
        return False
    try:
        from ..core.jsonish import loads_object

        obj = loads_object(text)
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(obj, dict):
        return False
    name = obj.get("name") or obj.get("tool")
    fn = obj.get("function")
    if not name and isinstance(fn, dict):
        name = fn.get("name")
    return isinstance(name, str) and name in names


def form_usable(adapter: Any, tools: Any, response: Any) -> bool:
    """Was this reply to a tool-carrying request in a usable form the FIRST
    time? Mechanical, never a judgement of the answer: a wrapper's repair
    round or an adapter's broken-JSON recovery (``LLMResponse.form_repaired``),
    a native call naming a tool nobody offered, or a native reply that wrote a
    call as text are not usable. A plain answer is usable (answering in words
    is a legal reply)."""
    if bool(getattr(response, "form_repaired", False)):
        return False
    if isinstance(adapter, PromptedToolsAdapter):
        return True  # the wrappers mark their own repairs
    names = _tool_names(tools)
    calls = list(getattr(response, "tool_calls", None) or [])
    if names and any(str(getattr(c, "name", "") or "") not in names for c in calls):
        return False
    if not calls and _text_is_a_call(getattr(response, "text", ""), names):
        return False
    return True


def _note_guided() -> None:
    """Tell the current reply it was guided (``eval.reply_facts``). Never raises."""
    try:
        from ..eval.reply_facts import note_guided

        note_guided()
    except Exception:  # noqa: BLE001
        pass


class RouteResult:
    """What answered — and, since v1.165.0, WHY.

    ``provider``/``model`` are the adapter that ACTUALLY served the request
    (post-failover, post-wrap). The two optional fields carry the route story
    so a chat reply can disclose it server-side (the dashboard's "answered by
    X" chip used to compute this client-side against the EXPLICIT pick only,
    which is silent on the default route — the exact gap that let a mock
    answer pass without a signal):

    * ``requested`` — the provider the caller EXPLICITLY asked for, ``""``
      when the caller took the default route (chat sends no provider, so ""
      is chat's normal value; the default's name is already in ``provider``).
    * ``reason``    — how the serving adapter was chosen. One of:
      ``"explicit"`` / ``"default"`` / ``"failover"`` / ``"prompted-tools"``
      / ``"auto-tier"`` / ``"local-oracle"`` / ``"mock"`` — the same strings
      ``provider.routed`` has always carried, threaded onto the result
      instead of recomputed. ``"mock"`` always wins when the mock served
      (see :func:`_disclosed_reason`).

    Both fields default (``""`` / ``"default"``) so every pre-existing
    3-positional constructor call — including test stubs — keeps working.

    Since v1.228.0 a ``"failover"`` answer also says WHAT failed and WHY
    (additive, both ``""`` otherwise): ``from_provider`` is the primary that
    failed (the wire key is ``from`` — a Python keyword, hence the attribute
    name) and ``why`` is :func:`failure_reason`'s word for its failure. On the
    default route ``requested`` is ``""`` by contract, so without these the
    receipt could only say "answered by claude-cli — failover" and never name
    the user's own endpoint that was skipped."""

    def __init__(
        self,
        response: LLMResponse,
        provider: str,
        model: str,
        requested: str = "",
        reason: str = "default",
        from_provider: str = "",
        why: str = "",
        reasoning: str = "",
    ) -> None:
        self.response = response
        self.provider = provider
        self.model = model
        self.requested = requested
        self.reason = reason
        self.from_provider = from_provider
        self.why = why
        #: v1.263.0: the reasoning level that was actually APPLIED on the wire
        #: ("low"/"medium"/"high"), "" when none was asked for or the serving
        #: model offers none (a failover to a model without the knob reports
        #: "" — the receipt must never name a level that never reached it).
        self.reasoning = reasoning


def _named_failure(provider: str, exc: BaseException) -> str:
    """``<provider>: <error>`` for the rate-limited sentence, without saying
    the provider twice (v1.358.0, integrate): an adapter's own error already
    starts "claude-cli: …", and the raw ``detail`` read "claude-cli:
    claude-cli: CLI timed out"."""
    text = str(exc)
    return text if text.startswith(f"{provider}:") else f"{provider}: {text}"


class ModelRouter:
    def __init__(
        self,
        manager: ProviderManager,
        default_provider: "str | Callable[[], str]",
        event_bus: EventBus,
        *,
        local_oracle: LocalOracle | None = None,
        auto_route: AutoRoute | None = None,
        health: ProviderHealth | None = None,
        deadline_s: float = 180.0,
        strict_pin: "Callable[[], bool] | None" = None,
        local_policy: "Callable[[], str] | None" = None,
        code_route: "Callable[[], Any] | None" = None,
    ) -> None:
        self.manager = manager
        #: Live config reader for "Send coding work to a model server"
        #: (v1.514.0, F2): only its refusal words are read here
        #: (:meth:`_code_route_refusal`). None (a bare test router) = inert.
        self._code_route: "Callable[[], Any] | None" = code_route
        # Auto routing (opt-in): consulted only when the resolved provider is
        # "auto". None (default) => the "auto" pseudo-provider is never selected,
        # so this is inert and routing is identical to before.
        self._auto_route = auto_route
        # Resolve the default provider LIVE on every request: accept either a
        # plain string or a zero-arg callable (the platform passes
        # ``lambda: config.default_provider``). Switching the model in the UI then
        # reaches provider-less callers — routing, the motivation/improvement
        # loops — WITHOUT a daemon restart (otherwise they stay on the boot
        # default, which is "mock" out of the box).
        self._default_provider = default_provider
        self.event_bus = event_bus
        # OFF by default: with no oracle, _resolve behaves exactly as before.
        self._local_oracle = local_oracle
        # Circuit breaker + timing shared across requests (process-lived).
        self.health = health or ProviderHealth()
        self._clock = time.monotonic
        #: models URL -> ``self._clock()`` of the last proof that the LOCAL box
        #: behind it answered (a probe, or a real answer). Read by
        #: :meth:`_local_liveness`; cleared on every failure (v1.332.0).
        self._answered_at: dict[str, float] = {}
        #: Per-(event loop, models URL) single-flight in-flight liveness probes
        #: so concurrent calls to the same local box share one GET /v1/models.
        self._liveness_inflight: dict[tuple[int, str], asyncio.Future[str | None]] = {}
        # Overall per-request budget: bounds the same-adapter retry backoff so a
        # sticky provider fails over promptly instead of burning the whole turn.
        self._deadline_s = deadline_s
        #: Set by :meth:`_resolve` so :meth:`complete` can report HOW the primary
        #: was chosen on ``provider.routed`` without changing _resolve's public
        #: 3-tuple return (the self-tuning tests unpack exactly three values).
        self._resolve_reason = "default"
        #: Live flag (config.strict_model_pin): when ON, an EXPLICITLY named
        #: provider must answer or the request fails honestly — no capability
        #: swap, no cross-provider failover, no mock. Same-provider retries
        #: still apply. Default-route requests are unaffected.
        self._strict_pin: Callable[[], bool] = strict_pin or (lambda: False)
        #: Live flag (config.local_primary_policy, v1.228.0): "refuse" (the
        #: default, and what ANY value other than "failover" reads as — the
        #: fail-closed direction) means a LOCAL primary that answered with an
        #: error refuses by name instead of handing the turn to another
        #: provider; "failover" keeps the pre-v1.228.0 arbitrage. Settings
        #: toggle, no restart.
        self._local_policy: Callable[[], str] = local_policy or (lambda: "refuse")

    @property
    def default_provider(self) -> str:
        dp = self._default_provider
        return dp() if callable(dp) else dp

    # -- availability snapshot ---------------------------------------------
    def _bind_to_hold(
        self, provider: "str | None", model: "str | None"
    ) -> "tuple[str | None, str | None]":
        """A Build turn's MODEL HOLD BINDS, not only freezes (v1.372.0
        review): inside a held turn (or a helper's run) a call that names no
        provider — OCR, a compaction, anything on "the default" — is served
        by the SESSION's provider and model, and a call naming ANOTHER
        provider is refused in a sentence (``HeldProviderRefused``, never
        failed over). A hold on Auto or on the default ("") binds nothing.
        Never raises except that refusal."""
        from .hold import HeldProviderRefused, current_hold

        hold = current_hold()
        if hold is None or not hold.provider or hold.provider == "auto":
            return provider, model
        if not provider or provider == "auto":
            # An "auto" call inside a session on a CONCRETE model is that
            # model's call (the session did not delegate the choice).
            return hold.provider, (hold.model or None)
        if provider == hold.provider or self._same_provider(provider, hold.provider):
            return provider, model
        # v1.395.0: worded for WHERE it happened (a member's own model, or
        # a Build session's) — ``hold.who``.
        raise HeldProviderRefused(hold.provider, provider, getattr(hold, "who", "") or "")

    def _same_provider(self, a: str, b: str) -> bool:
        """Do two provider names reach the same adapter (an alias such as a
        keyless ``anthropic`` served by ``claude-cli``)? Never raises."""
        try:
            pa = getattr(self.manager.get(a), "provider", None)
            pb = getattr(self.manager.get(b), "provider", None)
        except Exception:  # noqa: BLE001
            return False
        return bool(pa) and pa == pb

    def _safe_available(self, provider: str) -> bool:
        try:
            return bool(self.manager.available(provider))
        except Exception:  # noqa: BLE001 — a probe failure just means "not available"
            return False

    def _fleet_names(self) -> list[str]:
        """Runtime-registered local endpoints ("fleet-<id>") — folded into the
        candidate pool so the user's own hardware is a real failover target.
        getattr-guarded: a bare test manager without the helper just yields []."""
        fn = getattr(self.manager, "runtime_provider_names", None)
        if fn is None:
            return []
        try:
            return list(fn())
        except Exception:  # noqa: BLE001 — candidate discovery never breaks routing
            return []

    def _candidate_order(self) -> list[str]:
        """The failover candidate order: the static ladder, then every
        runtime-registered fleet endpoint. Fleet nodes come AFTER the built-ins
        (frontier/CLI quality first) but are no longer invisible — before this,
        a healthy verified endpoint could never absorb failover unless it was
        the configured default provider.

        Next leaps 42-a review round 5: THE router's list a stand-in is
        picked from (sideways, the Auto fallback, background jobs' local-first
        picks): never a model a paired computer shares."""
        return [p for p in list(_FAILOVER_ORDER) + self._fleet_names() if may_pick_by_itself(p)]

    def _snapshot(self) -> set[str]:
        """Snapshot the AVAILABLE real-provider set ONCE per ``complete()``.

        ``available()`` for the CLI providers hits PATH/disk; the old failover
        loop re-probed every candidate on the event loop. Taking the set once and
        reusing it keeps the loop off synchronous I/O."""
        provs = set(self._candidate_order())
        provs.add(self.default_provider)
        return {p for p in provs if p != "mock" and self._safe_available(p)}

    def _resolve(
        self, provider: str | None, model: str | None, task_class: str | None = None
    ) -> tuple[LLMAdapter, str, bool]:
        """Return (adapter, requested_provider, downgraded_to_mock).

        Self-tuning (opt-in): only when the caller is using the *default* route
        (no explicit provider, or the default provider) AND an oracle is wired
        AND it nominates a LOCAL model that is actually available, prefer that
        local model for this task class. An explicit non-default provider choice
        is always honored as-is; an unavailable/declined local pick falls through
        to the unchanged routing below.
        """
        self._resolve_reason = "explicit" if provider else "default"
        if self._local_oracle is not None and (
            provider is None or provider == self.default_provider
        ):
            try:
                pick = self._local_oracle(task_class)
            except Exception:  # never let the oracle break routing
                pick = None
            if pick is not None:
                lprov, lmodel = pick
                # LOCAL ONLY (v1.332.0): the oracle's pick is "local" by NAME;
                # under the toggle it must also stay on this network by
                # ADDRESS, else the request falls through to normal routing
                # (where the egress gate decides).
                if (
                    lprov != "mock"
                    and self.manager.available(lprov)
                    and (not _egress.current_scope().on or self._stays(lprov, str(lmodel or "")))
                ):
                    self._resolve_reason = "local-oracle"
                    return self.manager.get(lprov, lmodel), lprov, False

        wanted = provider or self.default_provider
        if wanted != "mock" and not self.manager.available(wanted):
            return self.manager.get("mock"), wanted, True
        return self.manager.get(wanted, model), wanted, False

    def _unavailable_error(
        self,
        wanted: str,
        pinned: bool,
        *,
        kind: str = "unreachable",
        exc: Exception | None = None,
        retry_in: float = 0.0,
        partial: bool = False,
    ) -> ProviderError:
        """The honest refusal for a REAL provider that isn't connected (v1.162.0).

        WHY THIS REPLACED A MOCK ANSWER. The old default route handed the turn to
        the offline mock, whose scripted reply is "Done. Wrote RESULT.md
        summarizing the task." A user whose local fleet endpoint was down got
        exactly that, and it reads as completed work. Worse, that mock does not
        merely SAY it wrote the file — it emits a real ``write_file`` tool call,
        so with a document tool armed the fabrication reaches the DISK.

        Only an EXPLICIT pick was refused before, and only under the strict pin;
        the default route (which is what chat uses — it sends no provider) fell
        through to the mock. A default is not a weaker preference than an
        explicit pick, it is the SAME choice made once in Settings.

        Substituting a different provider is deliberately NOT done here: this
        machine holds client tax documents, and quietly moving a chat from a
        local endpoint to a cloud API is a privacy decision the user makes, not
        a fallback the router picks. Explicitly choosing another model in the UI
        still works exactly as before.

        *kind* (:func:`local_failure_kind`) keeps the wording HONEST about what
        actually happened. "isn't connected right now" is true of a server that
        never answered the socket and a FABRICATION for one that accepted the
        connection and then ran past the adapter's 60s read timeout — the router
        knows it connected, and telling the user their endpoint is disconnected
        sends them to debug the wrong thing (they restart a server that was
        never down instead of waiting out a model load).

        ``"answered_error"`` (v1.228.0, ``local_primary_policy=refuse``) is the
        fourth kind: the endpoint is UP and said so — a 429/5xx/404 — and the
        policy still forbids a stand-in. That refusal quotes the status and
        the endpoint's own detail (*exc*) and says the switch can be allowed
        in Settings, because the user may legitimately want the old behaviour
        back and must be able to find it from the error alone (since
        v1.354.0, G28, in plain words: the setting's raw key is never shown).

        ``"cooldown"`` (v1.232.0, audit R4) is the breaker's own refusal: the
        provider tripped :class:`ProviderHealth` and this turn was NOT sent
        to it; *retry_in* is the seconds left, named so the user can wait
        the right amount or switch. *partial* (audit R3) rewords the
        ``"interrupted"`` case for a death AFTER the first token: the reply
        the user is looking at is incomplete, and "not answered" would be
        the wrong claim about it.
        """
        # v1.329.0 (calm chat J1): the words the user reads name the endpoint
        # by the LABEL they gave it (a fleet node's label), never the raw
        # ``fleet-<id>``; the id stays on every event payload for the logs.
        # Plain sentences, no dash asides. Wording only: nothing here changes
        # whether a turn refuses or what it refuses with.
        name = self._endpoint_label(wanted)
        # v1.455.0: "your model server" (an unnamed own server) starts a
        # sentence with a capital; a label keeps its own casing.
        Name = (
            _failure_words.heading(name)
            if name == _failure_words.MODEL_SERVER_WORDS
            else name
        )
        if self._peer_gone(wanted, kind):
            # Next leaps 42-a review round 5: a chat, a default or a run that
            # still names a model a paired computer no longer shares (its
            # switch turned off, the pairing removed, a restart since). What
            # really happened, naming the computer, never its id, and never
            # "bring it back up": nothing here can.
            gone = _failure_words.peer_gone_words(name)
            text = gone + " " + _failure_words.PEER_GONE_NOT_ANSWERED
            if pinned:
                text += " Strict model pin is on as well."
            text += f" {_failure_words.heading(_another_model())}, and {_retry_words()}."
            err = self._tag_refusal(ProviderError(text), kind, wanted)
            try:
                err.peer_said = gone  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - wording only
                pass
            return err
        if kind == "cooldown":
            secs = int(math.ceil(max(0.0, retry_in)))
            text = (
                f"{Name} is in cooldown, retry in {secs} s. It failed"
                f" {self.health.threshold} times in a row, so this turn was not"
                " sent to it."
            )
            if pinned:
                text += " No substitute was tried because strict model pin is on."
            else:
                text += _NO_STAND_IN
            text += f" Wait it out, or {_another_model()} and {_retry_words()}."
            return self._tag_refusal(ProviderError(text), kind, wanted, retry_in=retry_in)
        if kind == "signed_out":
            # v1.234.0: the CLI is on disk and said it is not signed in. The
            # remedy is the CLI's own login, not an endpoint check.
            # v1.354.0 (G28): in the words the user knows both sides by
            # ("Claude Code", "Anthropic"), never the raw ids, and the fix is
            # the Sign in button on Accounts (v1.353.0 G33), never a terminal
            # command. The CLI's own refusal words still live in
            # cli_auth.SIGN_IN_FIX for the CLI's raw output.
            cli = self._signed_out_cli(wanted) or wanted
            cli_name = _failure_words.plain_name(cli, self.manager) or cli
            text = (
                f"{_failure_words.heading(cli_name)} isn't signed in, so this"
                " turn was not answered."
            )
            if cli != wanted:
                # A keyless API provider served through the CLI (inherited
                # login): name both, because the CLI is what needs the login.
                wanted_name = _failure_words.plain_name(wanted, self.manager) or wanted
                text += (
                    f" {_failure_words.heading(wanted_name)} answers through"
                    f" your {cli_name} sign-in."
                )
            if pinned:
                text += " No substitute was tried because strict model pin is on."
            else:
                text += _NO_STAND_IN
            text += (
                f" Press Sign in beside {cli_name} in"
                f" {_failure_words.ACCOUNTS_PLACE}, then retry."
            )
            return self._tag_refusal(ProviderError(text), kind, wanted, cli=cli)
        if kind == "answered_error":
            status = getattr(exc, "status_code", None) if exc is not None else None
            what = f"answered HTTP {status}" if status else "answered with an error"
            detail = _short_detail(str(exc) if exc is not None else "", wanted, status)
            from ..fleet.registry import is_peer_provider

            if is_peer_provider(wanted):
                # Next leaps 42-a review round 3: a paired computer's refusal
                # is its own sentence, written for people (no status code, no
                # setting that would move it: none does). Round 4: words its
                # model server sent are in this text (the detail and the
                # hover), never in the sentence that is the headline.
                said, server = _peer_said(
                    _short_detail(str(exc) if exc is not None else "", wanted, status, limit=2000), Name
                )
                from ..fleet.registry import PEER_SAID_LEAD

                said_text = (
                    PEER_SAID_LEAD + server + ("" if server.endswith("…") else ".") if server else ""
                )
                text = said + said_text + (
                    " Iron Jarvis never moves this to another model."
                    f" Check {Name.split(' · ')[0]}, or {_another_model()} and {_retry_words()}."
                )
                err = self._tag_refusal(ProviderError(text), kind, wanted)
                try:
                    err.peer_said = said  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 - wording only
                    pass
                return err
            text = f"{Name} {what}"
            if detail:
                text += f": {detail.rstrip(' .')}"
            # v1.354.0 (G28): the policy in plain words, never its config key.
            text += (
                ". Iron Jarvis won't switch to a different AI without asking."
                " You can allow that in Settings."
            )
            if pinned:
                text += " Strict model pin is on as well."
            text += f" Check that model server or {_another_model()} and {_retry_words()}."
            return self._tag_refusal(ProviderError(text), kind, wanted)
        lead = {
            "timeout": f"{Name} didn't respond in time",
            "interrupted": f"the connection to {name} dropped mid-request",
        }.get(kind, f"{Name} isn't connected right now")
        if partial and kind == "interrupted":
            detail = (
                f"the connection to {name} dropped mid-answer, so the reply"
                " above is incomplete."
            )
        else:
            detail = f"{lead}, so this turn was not answered."
        if pinned:
            detail += " No substitute was tried because strict model pin is on."
        else:
            detail += _NO_STAND_IN
        other, again = _another_model(), _retry_words()
        fix = {
            # It IS up — the honest advice is time (a cold 30B/70B load), not a
            # restart of something that never went down.
            "timeout": f" Give it time to finish loading, or {other}, and {again}.",
            "interrupted": f" Check that model server, or {other}, and {again}.",
        }.get(
            kind,
            f" Bring that model server back up, or {other}, and {again}.",
        )
        if kind == "interrupted" and not is_local_provider(wanted):
            # v1.287.0 (chat-07 review): a cloud API has no endpoint the user
            # runs, so "check that endpoint" names nothing they can check.
            first = (
                "Run it again"
                if _failure_words.current_surface() == _failure_words.SURFACE_RUN
                else "Press Retry"
            )
            fix = (
                f" {first}. If it keeps happening, check your internet"
                f" connection or {other}."
            )
        return self._tag_refusal(ProviderError(detail + fix), kind, wanted, partial=partial)

    def _code_route_refusal(
        self, wanted: str, task_class: "str | None"
    ) -> "CodeRouteUnavailable | None":
        """The refusal for a coding run whose work is SET to go to a model
        server that is not available (v1.514.0, F2), or None. Read at the
        not-connected seam of both lanes, so the run is still refused by name
        and never moved; this only says WHY it went there and where to
        change it. Applies when the call's provider IS the setting's target
        and its agent type is one the setting takes. Never raises."""
        getter = self._code_route
        if getter is None:
            return None
        try:
            route = code_route_decision(getter(), task_class, named=False, manager=self.manager)
            if route.kind != CODE_ROUTE_REFUSE:
                return None
            if (wanted or "").strip().lower() != route.provider.lower():
                return None
            words = code_route_refusal_words(
                self._endpoint_label(route.provider), route.model,
                gone=self._peer_gone(route.provider, "unreachable"),
            )
            return CodeRouteUnavailable(route.provider, route.model, words)
        except Exception:  # noqa: BLE001 — wording only; the plain refusal stands
            return None

    @staticmethod
    def _tag_refusal(
        err: ProviderError,
        kind: str,
        wanted: str,
        *,
        cli: str = "",
        partial: bool = False,
        retry_in: float = 0.0,
    ) -> ProviderError:
        """Stamp a refusal with what it IS (v1.354.0, G28): ``kind`` (the
        refusal kind), ``failed_provider``, and, when they apply, ``cli``,
        ``partial`` and ``retry_in``. ``failure_words.friendly_error`` reads
        these typed fields to give the chat its headline; the message text
        is not changed by this. Never raises."""
        try:
            err.kind = kind  # type: ignore[attr-defined]
            err.failed_provider = wanted  # type: ignore[attr-defined]
            if cli:
                err.cli = cli  # type: ignore[attr-defined]
            if partial:
                err.partial = True  # type: ignore[attr-defined]
            if retry_in:
                err.retry_in = float(retry_in)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - wording only
            pass
        return err

    # -- local only (v1.332.0) ----------------------------------------------
    def _stays(self, provider: str, model: str = "") -> bool:
        """``egress.stays_on_this_network`` against this router's manager, for
        the model the call will send (``""`` = the provider's default; a name
        a model proxy sends to the cloud is cloud — v1.362.0)."""
        return _egress.stays_on_this_network(provider, self.manager, None, model)

    def _same_server(self, one: str, other: str) -> bool:
        """Do providers *one* and *other* talk to the SAME server (scheme,
        host and port of ``egress.endpoint_url``)? False when either has no
        address of its own (every cloud API and CLI). Never raises."""
        try:
            from urllib.parse import urlsplit

            a = urlsplit(str(_egress.endpoint_url(one, self.manager, None) or ""))
            b = urlsplit(str(_egress.endpoint_url(other, self.manager, None) or ""))
            if not (a.hostname and b.hostname):
                return False
            return (a.scheme, a.hostname.lower(), a.port) == (b.scheme, b.hostname.lower(), b.port)
        except Exception:  # noqa: BLE001 — unsure is "not the same server"
            return False

    def _egress_ok(self, provider: str, model: str = "") -> bool:
        """A failover/swap candidate is allowed under the current scope only
        when it stays on this network. The one-message OK never reaches a
        candidate: it covers the provider the user named, nothing else."""
        return (not _egress.current_scope().on) or self._stays(provider, model)

    # -- money (v1.424.0, the owner's decision D1) ----------------------------
    def _pick_pays(
        self, chosen: str, model: "str | None", adapter: LLMAdapter, reason: str,
        auto_selected: bool,
    ) -> bool:
        """Is the call's OWN pick pay per use (``providers/billing.py``)?
        *chosen* is the provider the user chose for this call (the explicit
        one, else the default) — never ``_resolve``'s ``wanted``, which names
        the oracle's local model after a swap.

        The pick is what the user chose for this call: the explicit provider,
        else the default it went to — read off the adapter that serves it, so
        a keyless ``anthropic`` (served by Claude Code) is the plan. Two cases
        read otherwise: an AUTO call's pick is the model Auto chose (the user
        delegated the choice; Auto's failover follows the rule from there),
        and a call the local oracle moved to a local model is still the
        user's DEFAULT pick (the router chose the local model, the user did
        not). A reading that FAILS answers "not pay per use": a guess never
        widens a failover to paid keys. Captured BEFORE the capability
        reroute, which is itself a failover. Never raises."""
        try:
            if not auto_selected and reason == "local-oracle":
                return _billing.is_pay_per_use(
                    chosen, self.manager, None, str(model or ""), unsure=False
                )
            return _billing.adapter_pays(adapter, self.manager, unsure=False)
        except Exception:  # noqa: BLE001 — never widen on a fault
            return False

    def _spend_ok(
        self, pick_pays: bool, alt: LLMAdapter, left_out: "list[str] | None" = None
    ) -> bool:
        """May the call be MOVED to *alt*? Always when the user's own pick was
        pay per use; else only when *alt* is not (a subscription, a local
        model, a keyless API a CLI serves). A candidate refused here is added
        to *left_out* (its provider id), so the failure can say in one
        sentence that it was not moved to a pay-per-use key
        (``billing.not_moved_sentence``). A reading that FAILS refuses (a
        candidate is never spent on a guess). Never raises.
        MIRROR NOTE (lock-step): complete() and stream() call it at the
        capability reroute, fallback (A) and sideways failover (B)."""
        if pick_pays:
            return True
        try:
            pays = _billing.adapter_pays(alt, self.manager, unsure=True)
        except Exception:  # noqa: BLE001
            pays = True
        if pays and left_out is not None:
            name = str(getattr(alt, "provider", "") or "")
            if name and name not in left_out:
                left_out.append(name)
        return not pays

    @staticmethod
    def _busy_words(left_out: "list[str]") -> str:
        """The lead of the transient tail's error: "every connected model is
        rate-limited or unavailable" — or, when pay-per-use models were LEFT
        OUT (decision D1), the honest version, since those were never tried."""
        if left_out:
            return (
                "every connected model you can use without paying per use is "
                "rate-limited or unavailable right now"
            )
        return "every connected model is rate-limited or unavailable right now"

    def _local_only_gate(
        self, adapter: LLMAdapter, wanted: str, downgraded: bool,
        *, auto_selected: bool = False,
    ) -> bool:
        """THE LOCAL-ONLY GATE (v1.332.0), run on the resolved primary BEFORE
        any probe, breaker or attempt. Returns True when the primary is the
        cloud provider the user allowed for this ONE message — the call is
        then PINNED (no capability swap, no default fallback, no sideways
        failover, no mock), because the OK was for that provider and nothing
        else. Raises :class:`~.egress.LocalOnlyRefused` when the primary
        does not stay on this network and was not allowed. False (no change)
        when the scope is off or the primary stays on this network.
        MIRROR NOTE (lock-step): called from BOTH complete() and stream()."""
        scope = _egress.current_scope()
        if not scope.on:
            return False
        if downgraded:
            # An unconnected REAL provider: the honest "not connected" refusal
            # below still applies when it is local or allowed — but a cloud
            # pick is refused by the toggle first, so the words say why.
            if wanted in ("", "mock", "auto") or self._stays(wanted):
                return False
            # Next leaps 42-a review round 6: a model a paired computer no
            # longer shares is not a Local only question. Nothing can be sent
            # to it (it is not registered here), and the refusal just below
            # says what really happened, by the computer's name: still a
            # refusal, never moved, never "allow it for this one message". A
            # paired computer still sharing is judged by its address above.
            if self._peer_gone(wanted, "unreachable"):
                return False
            if _egress.is_allowed_once(scope, wanted):
                return True
            raise _egress.LocalOnlyRefused(wanted, manager=self.manager)
        served = adapter.provider
        if self._stays(served, str(getattr(adapter, "model", "") or "")):
            return False
        # An AUTO turn the user allowed as "Auto" for this message: Auto
        # chose (``_resolve_auto`` and the classifier already widened to the
        # cloud for exactly that OK), so the model it chose is covered.
        if _egress.is_allowed_once(scope, served, wanted, "auto" if auto_selected else ""):
            return True
        name = wanted if (wanted and wanted not in ("auto", "mock")) else served
        raise _egress.LocalOnlyRefused(
            name, str(getattr(adapter, "model", "") or ""), manager=self.manager
        )

    async def _publish_provider_event(
        self, etype: Any, payload: dict[str, Any], *, session_id: Any = None
    ) -> None:
        """``provider.failed`` / ``provider.downgraded`` with the CHAT TURN it
        happened in (v1.455.0): inside a daemon-owned chat turn
        (``core/turn_ref``, set by ``daemon/durable_turns``) the payload also
        carries ``turn_id``, ``thread_id`` and ``looked_at`` (was a window
        showing that turn when it failed), so the phone alert can name the
        chat and stay quiet while the user is looking at it. Outside a turn
        the payload is exactly what it was. A payload ending in ``label``
        keeps it LAST (v1.329.0). MIRROR NOTE: every publish of these two
        types in complete() AND stream() comes through here."""
        from ..core.turn_ref import event_keys

        if (
            etype == EventType.PROVIDER_FAILED
            and isinstance(payload, dict)
            and "label" not in payload
        ):
            # The user's own server by the name they gave it (else "your
            # model server"), for a reader with no manager to ask (the phone
            # alert): "Fleet-custom couldn't answer" named nothing.
            prov = str(payload.get("provider") or "")
            if prov == "custom" or prov.startswith("fleet-"):
                payload = {**payload, "label": self._endpoint_label(prov)}
        keys = event_keys()
        if etype == EventType.PROVIDER_FAILED:
            # v1.492.0: a call nobody is waiting for (a recap of finished
            # work) says so, and the notifier rings nothing for it.
            from .background_call import payload_extra as _background_extra

            keys = {**_background_extra(), **keys}
        if keys and isinstance(payload, dict):
            if "label" in payload:
                label = payload["label"]
                payload = {k: v for k, v in payload.items() if k != "label"}
                payload.update(keys)
                payload["label"] = label
            else:
                payload = {**payload, **keys}
        await self.event_bus.publish(etype, payload, session_id=session_id)

    def _endpoint_label(self, wanted: str) -> str:
        """The name the user gave a ``fleet-<id>`` endpoint (its node's
        label), else *wanted* unchanged (v1.329.0, calm chat J1).

        Read off the adapter the manager already builds for that provider
        (``FleetAdapter`` / ``AnthropicFleetAdapter`` carry their ``node``),
        so no second registry is consulted. WORDING ONLY and never a new
        failure: an unknown provider, a fake manager, a node with no label or
        any fault answers the id, exactly as the refusal read before."""
        # v1.455.0 (a USER BUG): the user's own server with no name of its
        # own — the ``custom`` slot, a node with no label, or the label the
        # registry SEEDED ("Custom endpoint") — reads "your model server"
        # ("The connection to Custom endpoint dropped" named nothing the user
        # had ever called it). A node the user labelled keeps its label.
        w = str(wanted or "")
        if w != "custom" and not w.startswith("fleet-"):
            return wanted
        from ..fleet.registry import is_peer_provider

        if is_peer_provider(w):
            # 42-a review round 5: a paired computer's server by its
            # computer's name, also after it went; never its id.
            return _egress.friendly_name(w, self.manager)
        # v1.455.0 review: the ``custom`` slot is named on its fleet twin
        # (``fleet-custom``, the node the receipt and the model menu read):
        # a slot the user named keeps that name.
        lookup = "fleet-custom" if w == "custom" else wanted
        try:
            adapter = self.manager.get(lookup)
            node = getattr(self._innermost(adapter), "node", None)
            label = " ".join(str(getattr(node, "label", "") or "").split())
        except Exception:  # noqa: BLE001 — wording only, never a new failure
            return _failure_words.own_server_name(w, w)
        return _failure_words.own_server_name(label[:80], w)

    def _signed_out_cli(self, wanted: str) -> str | None:
        """The subscription CLI provider behind *wanted* that is installed
        but reported signed out (v1.234.0), or ``None``. *wanted* may be the
        CLI itself (``claude-cli``) or a keyless API provider it serves
        (``anthropic`` → ``claude-cli`` via the manager's inherit alias)."""
        fn = getattr(self.manager, "cli_login_status", None)
        if not callable(fn):
            return None
        alias = (getattr(self.manager, "_INHERIT_ALIAS", None) or {}).get(wanted)
        for cand in (wanted, alias):
            if not cand:
                continue
            try:
                st = fn(cand) or {}
            except Exception:  # noqa: BLE001 — wording only, never a new failure
                return None
            if st.get("installed") and st.get("signed_in") is False:
                return cand
        return None

    def _unavailable_kind(self, wanted: str) -> str:
        """``"signed_out"`` when *wanted* (or the CLI it inherits) is
        installed but reported signed out, else ``"unreachable"``."""
        return "signed_out" if self._signed_out_cli(wanted) else "unreachable"

    def _peer_gone(self, wanted: str, kind: str) -> bool:
        """Is *wanted* a model a paired computer SHARED and no longer shares
        with this one (not registered any more), refused as not connected?
        Next leaps 42-a review round 5. Never raises."""
        if kind != "unreachable":
            return False
        # Round 6: the one predicate every Local only check asks too.
        return _egress.peer_gone(wanted, self.manager)

    def _refuses_failover(self, provider: str, exc: Exception) -> str | None:
        """The refusal KIND when *provider* is LOCAL and *exc* is transport-shaped.

        THE RUN-STAGE HALF OF THE v1.162.0 REFUSAL. That guarantee was
        implemented only as the PRE-RUN availability check, which can refuse
        just what it already knows is down — and "a base_url is configured" was
        the whole of ``available("ollama")``, so a dead Ollama/LM-Studio read as
        connected. The connect then raised ``httpx.ConnectError``, which
        :func:`is_transient_error` classifies transient by TYPE, and the
        failover ladder handed the ENTIRE conversation to the next connected
        CLOUD provider — this box holds client tax documents, and moving a chat
        off the user's own hardware is their privacy decision, not a routing
        fallback (asked and confirmed 2026-08-11). Disclosure came only after
        the data had left the machine.

        Narrow on purpose, so cloud→cloud arbitrage is untouched: the primary
        must be LOCAL (``providers/local.is_local_provider`` — the one
        definition), and the failure must be TRANSPORT-shaped
        (:func:`local_failure_kind` — never reached, no answer in time, or the
        connection broke mid-request). A local endpoint that ANSWERED — 429,
        500, "model not found" — still fails over exactly as before, and
        :func:`is_unreachable_error` is left alone so the cloud side is
        untouched. Returns the kind (truthy) so the refusal can say which of
        the three actually happened.

        v1.228.0 (audit R1): "a local endpoint that ANSWERED still fails
        over" was the designed behaviour above, and it was wrong for the
        daily driver — the live 2026-08-28 event was a LiteLLM proxy
        answering 500 because ITS upstream GPU box was unreachable, and the
        conversation went to claude-cli. The premise "it answered, so it is
        up" is false for a proxy. So the answered case is now a POLICY:
        under ``local_primary_policy=refuse`` (the default) a local primary
        that failed for ANY reason refuses, kind ``"answered_error"`` for the
        answered shapes; under ``failover`` the pre-v1.228.0 table stands.
        Transport shapes refuse under both. Cloud primaries are untouched,
        and Auto stays the one exception (guarded by the callers).
        """
        if not is_local_provider(provider):
            return None
        kind = local_failure_kind(exc)
        if kind:
            return kind
        # Next leaps 42-a: a server a PAIRED computer shares refuses by name
        # whatever the policy says: its failure (the computer went to sleep,
        # its own work kept it busy) never moves the work to another model.
        from ..fleet.registry import is_peer_provider

        if is_peer_provider(provider):
            return "answered_error"
        return "answered_error" if self._local_refuses_answered() else None

    def _local_refuses_answered(self) -> bool:
        """The live policy, read fail-closed: only the exact word
        ``"failover"`` re-enables substitution for a local primary that
        answered with an error; anything else (unset, a typo, a future value
        this build does not know) refuses."""
        try:
            policy = str(self._local_policy() or "")
        except Exception:  # noqa: BLE001 — a broken flag reads as the default
            policy = ""
        return policy.strip().lower() != "failover"

    async def _publish_not_connected(
        self,
        wanted: str,
        session_id: str | None,
        *,
        kind: str = "unreachable",
        retry_in: float = 0.0,
    ) -> None:
        """Banner event for an unconnected provider. Published BEFORE the raise so
        the dashboard still shows "connect a model" alongside the error.

        The reason follows the same honesty rule as :meth:`_unavailable_error`:
        an endpoint that connected and then timed out is not "not connected",
        and the banner is read as a diagnosis. ``used`` stays ``"none"`` in every
        case — nothing answered, and nothing stood in.

        v1.329.0 (calm chat J1): the reasons are plain clauses (no dash
        asides) that read after the endpoint's name, and ``label`` (LAST, an
        additive key) is the name the user gave a fleet endpoint, so the
        banner never has to show the raw ``fleet-<id>``; ``requested`` keeps
        the id for the logs and the mission's route note."""
        reason = {
            "timeout": "no answer in time, though the endpoint accepted the"
            " connection",
            "interrupted": "the connection dropped mid-request",
            # v1.354.0 (G28): the policy in plain words, not its config key.
            "answered_error": "answered with an error, and Iron Jarvis won't switch"
            " to a different AI without asking",
            # v1.232.0 (audit R4): the breaker's own word, seconds included.
            "cooldown": (
                f"in cooldown, retry in {int(math.ceil(max(0.0, retry_in)))} s,"
                " after failing repeatedly, so this turn was not sent to it"
            ),
        }.get(kind, "not connected")
        if self._peer_gone(wanted, kind):
            # 42-a review round 5: what really happened, in the label's words.
            reason = _failure_words.PEER_GONE_REASON
        if kind == "answered_error":
            from ..fleet.registry import is_peer_provider

            if is_peer_provider(wanted):
                # 42-a review round 3: no setting moves a paired computer's
                # server to another model, so none is hinted at.
                reason = "answered with an error, and Iron Jarvis never moves this to another model"
        # v1.355.0 integrate (G32 joined to G28): the ONE sentence for this
        # cause -- failure_words' headline and fix for the very refusal this
        # turn raises, the words a failed run's summary ends with -- so the
        # banner and the run say the same thing. Wording only; never raises.
        try:
            words = _failure_words.friendly_error(
                self._unavailable_error(wanted, False, kind=kind, retry_in=retry_in),
                provider=wanted,
                manager=self.manager,
            )
        except Exception:  # noqa: BLE001 — a banner's words never fail a turn
            words = {}
        await self._publish_provider_event(
            EventType.PROVIDER_DOWNGRADED,
            {
                "requested": wanted,
                "used": "none",
                "reason": reason,
                "title": str(words.get("title") or ""),
                "fix": str(words.get("fix") or ""),
                "label": self._endpoint_label(wanted),
            },
            session_id=session_id,
        )

    # -- liveness pre-probe (v1.228.0, audit R5) ---------------------------
    @staticmethod
    def _innermost(adapter: LLMAdapter) -> LLMAdapter:
        """The real transport adapter under the prompted/guided tool wraps."""
        inner = adapter
        for _ in range(4):
            nxt = getattr(inner, "inner", None)
            if nxt is None:
                return inner
            inner = nxt
        return inner

    @staticmethod
    def _models_url(endpoint: str) -> str | None:
        """``{root}/v1/models`` for an OpenAI-compatible endpoint URL, given
        either a bare host, a ``/v1`` base or the full ``/chat/completions``
        URL the adapter holds (same stripping ladder as
        ``fleet/probes.normalize_root``; the listing lives above ``/v1``)."""
        u = (endpoint or "").strip().rstrip("/")
        if not u.startswith(("http://", "https://")):
            return None
        if u.endswith("/chat/completions"):
            u = u[: -len("/chat/completions")].rstrip("/")
        if u.endswith("/v1"):
            u = u[: -len("/v1")].rstrip("/")
        return f"{u}/v1/models"

    # -- "it just answered" memo (v1.332.0, speed S2) ----------------------
    def _liveness_url(self, adapter: LLMAdapter) -> str | None:
        """The models URL :meth:`_local_liveness` would probe for ``adapter``,
        or None when it would not probe at all (cloud, mock, no endpoint)."""
        try:
            if not is_local_provider(adapter.provider):
                return None
            return self._probe_url(self._innermost(adapter))
        except Exception:  # noqa: BLE001 — a memo must never break a turn
            return None

    def _probe_url(self, inner: Any) -> str | None:
        """The URL the liveness probe asks: the adapter's own
        ``liveness_url()`` when it names one (next leaps 42-a: a paired
        computer's server is probed at that computer's list, a peer-door
        route, never at a path its door turns away), else ``{root}/v1/models``."""
        # Read off the CLASS: a test double's every attribute is callable.
        if callable(getattr(type(inner), "liveness_url", None)):
            url = str(inner.liveness_url() or "").strip()
            return url if url.startswith(("http://", "https://")) else None
        return self._models_url(str(getattr(inner, "_endpoint", "") or ""))

    def _note_answered(self, adapter: LLMAdapter) -> None:
        """Remember that the LOCAL box behind ``adapter`` just answered, so
        the next call within :data:`_LIVENESS_TRUST_S` skips the probe."""
        url = self._liveness_url(adapter)
        if url is not None:
            self._answered_at[url] = self._clock()

    def _forget_answered(self, adapter: LLMAdapter) -> None:
        """Drop the memo for ``adapter``'s box. Called on EVERY failure path
        for it (probe, primary, committed, failover candidate), so the next
        call probes again and a dead box refuses by name."""
        url = self._liveness_url(adapter)
        if url is not None:
            self._answered_at.pop(url, None)

    async def _local_liveness(self, adapter: LLMAdapter) -> str | None:
        """A ~2.5 s ``GET /v1/models`` against a LOCAL primary BEFORE the
        real attempt. Returns the refusal kind (``"unreachable"`` /
        ``"timeout"``) when the endpoint is provably not serving, else None.

        WHY: a dead local box used to cost the whole same-adapter retry
        ladder — three 60 s read timeouts plus backoff, ~184 s — before the
        honest refusal appeared, because the adapter's client only learns
        the box is dead by waiting for it. The ladder itself STAYS: it is
        what rescues a box that is up but cold-loading a 30B/70B (see
        :func:`local_failure_kind`), and a live probe answer is exactly the
        signal that the ladder is worth running.

        Deliberately narrow so the offline suite and every cloud path are
        untouched: only a local provider (``is_local_provider``), only when
        the transport adapter carries an http(s) endpoint (fake adapters
        have none), through the adapter's OWN client (a test that injected a
        fake client probes the fake). Only a CONNECT-shaped failure or a
        timeout counts as dead; any answer — 401, 404, 500 — means a server
        is listening, and anything else (a fake client without ``get``, an
        odd transport) is INCONCLUSIVE and lets the real attempt decide. A
        false "isn't connected" would be as dishonest as the wait it saves.

        v1.332.0: a box that answered (this probe, or a real answer) within
        :data:`_LIVENESS_TRUST_S` is not probed again, so one turn's tool
        rounds, nudge and rewrite share one probe. Every failure forgets it.
        """
        if not is_local_provider(adapter.provider):
            return None
        inner = self._innermost(adapter)
        try:
            url = self._probe_url(inner)
        except Exception:  # noqa: BLE001 — no probe: the real attempt decides
            url = None
        if url is None:
            return None
        seen = self._answered_at.get(url)
        if seen is not None and (self._clock() - seen) < _LIVENESS_TRUST_S:
            return None
        make_client = getattr(inner, "_client", None)
        if not callable(make_client):
            return None

        loop = asyncio.get_running_loop()
        inflight = getattr(self, "_liveness_inflight", None)
        if inflight is None:
            inflight = {}
            self._liveness_inflight = inflight
        for k, fut in list(inflight.items()):
            try:
                fut_loop = fut.get_loop()
            except Exception:  # noqa: BLE001
                fut_loop = None
            if fut.done() or fut_loop is None or fut_loop.is_closed():
                inflight.pop(k, None)
        inflight_key = (id(loop), url)
        existing = inflight.get(inflight_key)
        if existing is not None and not existing.done():
            try:
                same_loop = existing.get_loop() is loop
            except Exception:  # noqa: BLE001
                same_loop = False
            if same_loop:
                return await asyncio.shield(existing)
            inflight.pop(inflight_key, None)

        async def _probe() -> str | None:
            try:
                client = make_client()
                get = getattr(client, "get", None)
                if not callable(get):
                    return None
                # THE GATEWAY-KEY FIX: the probe carries the adapter's OWN key
                # (``probe_headers`` — the credential its chat calls send). It
                # used to go out bare, so a keyed gateway logged a 401 for every
                # turn's first call. Headers are passed only when there are some,
                # so a keyless box (and a test's fake client) sees the same call.
                headers: dict[str, str] = {}
                probe_headers = getattr(inner, "probe_headers", None)
                if callable(probe_headers):
                    try:
                        headers = dict(await asyncio.to_thread(probe_headers) or {})
                    except Exception:  # noqa: BLE001 — no key: probe as before
                        headers = {}
                call = (
                    get(url, timeout=_LIVENESS_TIMEOUT_S, headers=headers)
                    if headers
                    else get(url, timeout=_LIVENESS_TIMEOUT_S)
                )
                await asyncio.wait_for(call, timeout=_LIVENESS_TIMEOUT_S + 0.5)
                self._answered_at[url] = self._clock()
                return None
            except (asyncio.TimeoutError, TimeoutError):
                dead: str | None = "timeout"
            except ConnectionError:
                dead = "unreachable"
            except Exception as exc:  # noqa: BLE001 — classified by type below
                dead = None
                if _httpx is not None:
                    if isinstance(exc, (_httpx.ConnectError, _httpx.ConnectTimeout)):
                        dead = "unreachable"
                    elif isinstance(exc, _httpx.TimeoutException):
                        dead = "timeout"
            if dead:
                self._answered_at.pop(url, None)
            return dead

        task: asyncio.Future[str | None] = asyncio.ensure_future(_probe())
        self._liveness_inflight[inflight_key] = task

        def _cleanup(done_task: Any) -> None:
            if self._liveness_inflight.get(inflight_key) is done_task:
                self._liveness_inflight.pop(inflight_key, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup)
        return await asyncio.shield(task)

    async def _refuse_if_dead(
        self, adapter: LLMAdapter, *, auto_selected: bool, pinned: bool, session_id
    ) -> None:
        """Run :meth:`_local_liveness` for a non-Auto, non-mock primary and
        raise the honest refusal (same event + wording as the run-stage
        refusal) when the box is dead. Auto is skipped: it is the one route
        where a dead local pick may be replaced, and the run-stage guard
        already honours that. MIRROR NOTE (lock-step): called from BOTH
        complete() and stream() right before ``provider.routed``."""
        if auto_selected or adapter.provider == "mock":
            return
        dead = await self._local_liveness(adapter)
        if dead:
            await self._publish_not_connected(adapter.provider, session_id, kind=dead)
            raise self._unavailable_error(adapter.provider, pinned, kind=dead)

    # -- the breaker gates the PRIMARY (v1.232.0, audit R4) ----------------
    async def _refuse_if_open(
        self, adapter: LLMAdapter, *, auto_selected: bool, pinned: bool, session_id
    ) -> None:
        """Refuse a primary whose circuit is OPEN, naming the seconds left.

        Before this the breaker was consulted ONLY by the failover candidates
        (``_first_capable``, fallback (A), sideways (B)): the primary was
        called regardless, so a dead default cost every request the full
        retry ladder while ``ProviderHealth`` counted the failures nobody
        read, and no surface could say "in cooldown". Same shape as the
        v1.162.0/v1.228.0 refusals — ``provider.downgraded`` (``used:
        "none"``) then the honest error — so the banner, the ledger and the
        error text all say the same thing. Auto is skipped (it is the one
        route that may substitute, and ``_first_available_real`` already
        filters by the breaker); a HALF-OPEN circuit is allowed through as
        the probe it is. MIRROR NOTE (lock-step): called from BOTH
        complete() and stream() right before ``_refuse_if_dead``."""
        if auto_selected or adapter.provider == "mock":
            return
        if self.health.allow(adapter.provider):
            return
        left = self.health.retry_in(adapter.provider)
        await self._publish_not_connected(
            adapter.provider, session_id, kind="cooldown", retry_in=left
        )
        raise self._unavailable_error(
            adapter.provider, pinned, kind="cooldown", retry_in=left
        )

    # -- mid-stream honesty (v1.232.0, audit R3) ---------------------------
    async def _committed_failure(
        self, adapter: LLMAdapter, exc: Exception, pinned: bool, session_id
    ) -> ProviderError | None:
        """Ledger a failure that landed AFTER the first frame reached the caller.

        ``stream()`` never swaps providers mid-answer (that rule stands), but
        ``if committed: raise`` used to sit BEFORE ``record_failure`` and
        ``provider.failed`` — a provider that died mid-answer was invisible
        to the breaker, the ledger, ``/diagnostics/reliability`` and the
        notifier, while the same death one token earlier counted. Now it
        counts, tagged ``partial: true`` so a reader can tell the two apart.
        Returns the honest ``interrupted`` refusal for a LOCAL primary whose
        transport broke (a dropped socket's ``httpx.ReadError`` often carries
        an EMPTY message, which the chat lane rendered as a blank error
        line), else ``None`` — the caller re-raises the original.

        v1.287.0 (chat-07): a CLOUD primary (OpenRouter/xAI/OpenAI key/
        Google — all on httpx) raised the same empty ``ReadTimeout``/
        ``ReadError`` mid-answer and the page showed "stream error" under
        half a reply. Any transport-shaped death now gets the incomplete-
        reply wording. WORDING ONLY: nothing is swapped (the no-swap rule
        stands), and the endpoint banner stays local-only.

        v1.378.0: a SAFETY REFUSAL after the first words is not a death —
        the provider answered and declined the rest. It is ledgered
        (``partial``, ``kind: "refusal"``) and raised as itself, with NO
        breaker strike."""
        if is_refusal(exc):
            _settle_refusal(exc, reached=True)
            await self._publish_provider_event(
                EventType.PROVIDER_FAILED,
                _failed_payload(adapter.provider, exc, partial=True),
                session_id=session_id,
            )
            return None
        self.health.record_failure(adapter.provider)
        self._forget_answered(adapter)  # v1.332.0: a death mid-answer is a failure
        await self._publish_provider_event(
            EventType.PROVIDER_FAILED,
            {
                "provider": adapter.provider,
                "error": f"{type(exc).__name__}: {exc}",
                "partial": True,
            },
            session_id=session_id,
        )
        if local_failure_kind(exc):
            if is_local_provider(adapter.provider):
                await self._publish_not_connected(
                    adapter.provider, session_id, kind="interrupted"
                )
            return self._unavailable_error(
                adapter.provider, pinned, kind="interrupted", exc=exc, partial=True
            )
        return None

    async def _candidate_refused(
        self, alt: LLMAdapter, exc: Exception, session_id, *, reached: bool = False
    ) -> bool:
        """True when a FALLBACK CANDIDATE's failure is a safety refusal
        (v1.378.0 review) — ledgered (``kind: "refusal"``, named for the
        candidate, no breaker strike: it answered) for the caller to RAISE.

        The primary's own refusal never moves (``is_refusal`` above), but a
        candidate's refusal used to be caught by the (A)/(B) loops like any
        failure: the default's breaker was struck and the conversation was
        handed to the NEXT connected provider until one accepted it — exactly
        the "send it elsewhere to get past the check" the refusal rule
        forbids. MIRROR NOTE (lock-step): complete() (A)/(B), stream() (A)/(B)."""
        if not is_refusal(exc):
            return False
        _stamp_failed_provider(exc, alt.provider)
        _settle_refusal(exc, reached=reached)
        await self._publish_provider_event(
            EventType.PROVIDER_FAILED,
            _failed_payload(alt.provider, exc, **({"partial": True} if reached else {})),
            session_id=session_id,
        )
        return True

    async def _publish_failover(
        self, failed: LLMAdapter, alt: LLMAdapter, why: str, session_id
    ) -> None:
        """``provider.failover`` for the stream lane — published on the
        alternate's FIRST frame (v1.232.0, audit R3), not after the whole
        stream is consumed: a client that disconnects mid-answer cancels the
        generator, and the turn that DID move to another provider used to
        leave no record. complete() publishes before returning, which is the
        same moment."""
        await self.event_bus.publish(
            EventType.PROVIDER_FAILOVER,
            {"from": failed.provider, "to": alt.provider, "reason": why},
            session_id=session_id,
        )

    def _wrap_for_tools(self, adapter: LLMAdapter) -> LLMAdapter:
        """The v1.131.0 wrap decision, envelope-gated onto its two rungs
        (v1.203.0, C2). Same seam, same disclosure: either rung routes as
        ``reason == "prompted-tools"`` (user-configured automation — the
        chosen model keeps the request and serves the loop itself).

        A text-only adapter whose CAPABILITY ENVELOPE is measured, CURRENT-
        generation, and mechanically selects ``strict_json``
        (:func:`~..guided.profile_supports_guided`) gets the
        :class:`~..guided.GuidedToolsAdapter` — real server-side constrained
        decoding, with an honest ladder-down to the fenced contract inside
        the wrapper itself. EVERYTHING ELSE — unmeasured, stale-generation,
        trusted, no ``capability_profile`` on the manager (bare test
        managers), a profile read that raises — falls through to
        :func:`wrap_prompted_tools` exactly as before, byte-identical. The
        profile comes from ``manager.capability_profile`` (cached, one stat
        per call, never raises) — NEVER loaded from disk here: this method
        sits on the hot path of every tool-carrying request.

        Native-capable adapters never reach this method (the seam is guarded
        by ``not _supports_tools``), and the belt below keeps even a direct
        caller from wrapping one — bending a frontier run is the catastrophic
        direction, and it stays pinned shut.
        """
        if isinstance(adapter, PromptedToolsAdapter) or _supports_tools(adapter):
            return adapter
        profiler = getattr(self.manager, "capability_profile", None)
        if callable(profiler):
            try:
                profile = profiler(adapter.provider, adapter.model)
            except Exception:  # noqa: BLE001 — the envelope must never break routing
                profile = None
            if profile is not None and profile_supports_guided(profile):
                return GuidedToolsAdapter(adapter)
        return wrap_prompted_tools(adapter)

    def _guide_if_stumbling(self, adapter: LLMAdapter) -> LLMAdapter:
        """THE GUIDED FORM (the intelligence plan, release 9). A user's own
        model whose last five tool-carrying replies running came back
        unusable (``ProviderManager.reply_guided``, from the outcome ledger)
        is asked in the next more guided form — the SAME model, more
        guidance, so this applies under a pin too:

        * its own tool calls -> the guided JSON object when its measured
          profile holds that rung (``profile_supports_guided`` on the TUNED
          profile), else the fenced text contract;
        * the guided JSON object -> the fenced text contract;
        * the fenced contract is already the most guided form.

        The reply is told (``reply_facts.note_guided``) so both chat lanes
        add the quiet line. Trusted providers and the mock never are; a fault
        anywhere keeps the adapter as it was. MIRROR NOTE (lock-step):
        complete() and stream() call it at the same place."""
        try:
            provider = str(getattr(adapter, "provider", "") or "")
            model = str(getattr(adapter, "model", "") or "")
            if not provider or provider == "mock" or self.manager.is_trusted_provider(provider):
                return adapter
            ask = getattr(self.manager, "reply_guided", None)
            if not callable(ask) or not ask(provider, model):
                return adapter
            if isinstance(adapter, GuidedToolsAdapter):
                guided: LLMAdapter = PromptedToolsAdapter(adapter.inner)
            elif isinstance(adapter, PromptedToolsAdapter):
                guided = adapter
            else:
                profile = self.manager.capability_profile(provider, model)
                guided = (
                    GuidedToolsAdapter(adapter)
                    if profile is not None and profile_supports_guided(profile)
                    else PromptedToolsAdapter(adapter)
                )
            # Release 9 review: the reply is told only when THIS wrapper
            # answers (``_note_form``), never at wrap time — a failover to
            # another model must not carry the guided line.
            try:
                guided._ij_guided = True  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            return guided
        except Exception:  # noqa: BLE001 — guidance must never break routing
            return adapter

    async def _note_form(self, adapter: Any, tools: Any, response: Any) -> None:
        """Record one tool-carrying reply's form verdict for its model
        (``ProviderManager.note_reply_form``), off the loop. Only a request
        that carried tools, from an untrusted provider, is recorded. Never
        raises. MIRROR NOTE: ``_timed_complete`` and ``_stream_one``'s final
        frames both call it, beside ``_note_call``."""
        try:
            if not tools or response is None:
                return
            if getattr(adapter, "_ij_guided", False):
                _note_guided()  # the guided wrapper itself answered this call
            provider = str(getattr(adapter, "provider", "") or "")
            model = str(getattr(adapter, "model", "") or "")
            if not provider or provider == "mock" or self.manager.is_trusted_provider(provider):
                return
            note = getattr(self.manager, "note_reply_form", None)
            if not callable(note):
                return
            await asyncio.to_thread(
                note, provider, model, _reply_form(adapter), form_usable(adapter, tools, response)
            )
        except Exception:  # noqa: BLE001 — a record never breaks a reply
            pass

    def _first_available_real(
        self, *, need_tools: bool = False, allow: "Callable[[str], bool] | None" = None
    ) -> str | None:
        """The strongest connected REAL provider (capability-ordered failover
        list), used as the Auto fallback so a request never drops to mock while a
        real model is connected. Skips OPEN circuits and, when the request has
        tools, providers whose adapter can't call tools. ``allow`` (v1.332.0,
        local only) skips every provider it says no to."""
        for p in self._candidate_order():
            if p == "mock" or not self._safe_available(p) or not self.health.allow(p):
                continue
            if allow is not None and not allow(p):
                continue
            if need_tools:
                try:
                    if not _supports_tools(self.manager.get(p)):
                        continue
                except Exception:  # noqa: BLE001
                    continue
            return p
        return None

    # -- capability enforcement --------------------------------------------
    def _first_capable(
        self, *, need_tools: bool, need_vision: bool, exclude: LLMAdapter, avail: set[str],
        allow: "Callable[[str], bool] | None" = None,
        pay_ok: bool = True,
    ) -> LLMAdapter | None:
        """First AVAILABLE, circuit-CLOSED, capability-satisfying REAL adapter to
        REPLACE a primary that can't serve the request. Prefers the default
        provider, then CLI-first failover order; when images are present a
        vision-capable adapter wins but a merely tool-capable one is kept as a
        fallback (better a text answer about the image than a stalled loop).
        ``pay_ok`` False (v1.424.0, decision D1): the call's own pick is not
        pay per use, so no pay-per-use candidate replaces it — not even as
        the vision fallback."""
        order: list[str] = []
        dp = self.default_provider
        if dp and dp != "mock":
            order.append(dp)
        order += [p for p in self._candidate_order() if p != dp]
        vision_fallback: LLMAdapter | None = None
        for p in order:
            if p == "mock" or p not in avail or not self.health.allow(p):
                continue
            # Next leaps 42-a review round 5: a stand-in is never a model a
            # paired computer shares, not even the default set to one.
            if not may_pick_by_itself(p):
                continue
            try:
                alt = self.manager.get(p)
            except Exception:  # noqa: BLE001
                continue
            if alt is exclude or alt.provider == exclude.provider:
                continue
            # LOCAL ONLY (v1.332.0): a candidate the scope refuses is never a
            # replacement, not even as the vision fallback.
            if allow is not None and not allow(alt.provider):
                continue
            if not pay_ok and not self._spend_ok(False, alt):
                continue
            if need_tools and not _supports_tools(alt):
                continue
            if need_vision and not _supports_vision(alt):
                if vision_fallback is None:
                    vision_fallback = alt
                continue
            return alt
        return vision_fallback

    def _enforce_capabilities(
        self, adapter: LLMAdapter, need_tools: bool, need_vision: bool,
        avail: set[str] | Callable[[], set[str]],
        pay_ok: bool = True, explicit: bool = False,
    ) -> LLMAdapter | None:
        """Return a replacement adapter when the primary can't satisfy the
        request's hard capability (tools), else ``None`` to keep it. A tool-using
        request MUST NOT run on a text-only adapter (it returns tool_calls=[] and
        silently breaks the agent loop). Vision is a softer preference.

        LOCAL ONLY (v1.332.0): under the scope only candidates that stay on
        this network may replace the primary. When none of them can do what
        the request needs and a cloud one could, the swap is REFUSED by name
        (:class:`~.egress.LocalOnlyRefused` naming the provider it WOULD have
        used) so the user can allow that one for this message, never a
        silent swap to the cloud. MIRROR NOTE (lock-step): both lanes.

        MONEY (v1.424.0, decision D1): ``pay_ok`` False — the call's own
        pick is not pay per use — keeps every pay-per-use candidate out of
        the swap; with no other capable model the primary keeps the request
        (it answers as it can, and a failure then says it was not moved to a
        pay-per-use key). Under the local-only scope every candidate already
        stays on this network, which is never pay per use.

        A PICTURE STAYS ON THIS NETWORK (v1.502.0, the owner's decision D1):
        ``explicit`` — the caller named the provider. When the primary that
        cannot see is a local provider (``is_local_provider``) or was picked
        by name, only a model on this network may take the picture
        (:meth:`_picture_stays`); a default-route cloud primary still moves
        to another connected cloud model, under the money rule."""
        lack_tools = need_tools and not _supports_tools(adapter)
        lack_vision = need_vision and not _supports_vision(adapter)
        if not lack_tools and not lack_vision:
            return None
        resolved_avail = avail() if callable(avail) else avail
        if _egress.current_scope().on:
            return self._enforce_capabilities_local(adapter, need_tools, need_vision, resolved_avail)
        if lack_tools:
            return self._first_capable(
                need_tools=True, need_vision=need_vision, exclude=adapter, avail=resolved_avail,
                pay_ok=pay_ok,
            )
        if lack_vision:
            if explicit or is_local_provider(adapter.provider):
                return self._picture_stays(adapter, need_tools, resolved_avail, pay_ok=pay_ok)
            return self._first_capable(
                need_tools=need_tools, need_vision=True, exclude=adapter, avail=resolved_avail,
                pay_ok=pay_ok,
            )
        return None

    def _picture_stays(
        self, adapter: LLMAdapter, need_tools: bool, avail: set[str], *, pay_ok: bool,
    ) -> LLMAdapter | None:
        """A picture on a primary that cannot see, which is on this network or
        was picked by name (v1.502.0, D1). A model on this network that can
        see takes it; else, when a model off the network could (one the money
        rule would let take it), NOTHING is sent and :class:`~.egress.
        PictureKeptHere` names that model, so the page offers "send it once"
        (which re-sends the message on that model). With no model anywhere
        that can see, the primary keeps the turn — never a blind stand-in off
        the network (the old vision fallback moved it to a cloud model that
        could not see it either). The chat reads the picture on this PC first
        (``chat_turn._prepare_attachments``), so a picture read there never
        reaches this seam. MIRROR NOTE (lock-step): both lanes call this
        through :meth:`_enforce_capabilities`."""
        # THE SAME SERVER IS NOT A MOVE (lead review, CI): another model on
        # the server the primary itself talks to (the user's own gateway
        # reached as ``custom`` and as ``fleet-custom``) sends the picture
        # nowhere new, whether or not that server counts as "this network"
        # (a gateway whose table routes a model on to a cloud service does
        # not). Pinned by tests/test_gateway_key_review_v1382.py.
        def _may_take(provider: str) -> bool:
            return self._stays(provider) or self._same_server(adapter.provider, provider)

        local = self._first_capable(
            need_tools=need_tools, need_vision=True, exclude=adapter, avail=avail,
            allow=_may_take, pay_ok=pay_ok,
        )
        if local is not None and _supports_vision(local):
            return local
        would = self._first_capable(
            need_tools=need_tools, need_vision=True, exclude=adapter, avail=avail,
            pay_ok=pay_ok,
        )
        if would is not None and _supports_vision(would) and not _may_take(would.provider):
            raise _egress.PictureKeptHere(
                would.provider, str(getattr(would, "model", "") or ""),
                primary=adapter.provider, manager=self.manager,
                primary_stays=bool(self._stays(adapter.provider)),
            )
        return None

    def _enforce_capabilities_local(
        self, adapter: LLMAdapter, need_tools: bool, need_vision: bool, avail: set[str]
    ) -> LLMAdapter | None:
        """:meth:`_enforce_capabilities` under the local-only scope."""
        if need_tools and not _supports_tools(adapter):
            lacking, kw = "tools", {"need_tools": True, "need_vision": need_vision}
        elif need_vision and not _supports_vision(adapter):
            lacking, kw = "vision", {"need_tools": need_tools, "need_vision": True}
        else:
            return None
        local = self._first_capable(exclude=adapter, avail=avail, allow=self._stays, **kw)
        if local is not None and (lacking != "vision" or _supports_vision(local)):
            return local
        would = self._first_capable(exclude=adapter, avail=avail, **kw)
        if (
            would is not None
            and (lacking != "vision" or _supports_vision(would))
            and not self._stays(would.provider)
        ):
            # The provider the refusal below would name, already allowed by
            # the user for THIS message (they answered that refusal with "send
            # once"): the swap may go there, and only there. A scan read for
            # the allowed message (OCR's own default-route call) lands here.
            if _egress.is_allowed_once(_egress.current_scope(), would.provider):
                return would
            raise _egress.LocalOnlyRefused(
                would.provider, str(getattr(would, "model", "") or ""), manager=self.manager
            )
        if lacking == "vision" and local is not None and not _supports_vision(local):
            return None
        return local

    async def _resolve_auto(
        self, system, messages, tools, task_class
    ) -> tuple[LLMAdapter, str, bool, "dict | None"]:
        """Auto route: ask the routing model for a target, else fall back to the
        strongest available real provider. Returns (adapter, wanted, downgraded,
        routed_event | None)."""
        need_tools = bool(tools)
        decision: dict | None = None
        if self._auto_route is not None:
            try:
                decision = await self._auto_route(system, messages, tools, task_class)
            except Exception:  # never let routing break a request
                decision = None
        # LOCAL ONLY (v1.332.0): Auto under the scope picks only among models
        # that stay on this network, unless the user allowed Auto itself for
        # this message. MIRROR NOTE (lock-step): complete() and stream() both
        # resolve Auto through here.
        scope = _egress.current_scope()
        allow = (
            self._stays
            if scope.on and not _egress.is_allowed_once(scope, "auto")
            else None
        )
        if decision:
            tp = str(decision.get("provider") or "")
            tm = decision.get("model") or None
            if (
                tp and tp != "mock" and self.manager.available(tp)
                and (allow is None or self._stays(tp, str(tm or "")))
            ):
                return self.manager.get(tp, tm), tp, False, {
                    "tier": decision.get("tier", ""),
                    "provider": tp,
                    "model": tm or "",
                    "classifier": decision.get("classifier", ""),
                }
        # Fallback: the strongest connected real provider (its own default model).
        fp = self._first_available_real(need_tools=need_tools, allow=allow)
        if fp is None and need_tools:
            # Only text-only providers are connected (a local-fleet-only box):
            # take the strongest anyway — the capability block downstream wraps
            # it in the prompted-tools scaffold. Before v1.131.0 this dropped a
            # tool request to MOCK while a real model was connected.
            fp = self._first_available_real(need_tools=False, allow=allow)
        if fp is None and allow is not None:
            # Nothing on this network can answer: name what Auto WOULD have
            # used, so the user can allow it for this one message.
            would = self._first_available_real(need_tools=False)
            if would is not None:
                raise _egress.LocalOnlyRefused(would, manager=self.manager)
        if fp is not None:
            return self.manager.get(fp), fp, False, {
                "tier": (decision or {}).get("tier", "") if decision else "",
                "provider": fp,
                "model": "",
                "classifier": (decision or {}).get("classifier", "") if decision else "",
                "fallback": True,
            }
        # Nothing real connected → offline mock (downgraded surfaces the banner).
        return self.manager.get("mock"), "auto", True, None

    # -- execution helpers -------------------------------------------------
    @staticmethod
    def _think_kw(adapter: Any, think: bool | str | None) -> dict[str, Any]:
        """Forward ``think`` only when explicitly set AND supported by the
        adapter (e.g. :class:`OllamaAdapter`, :class:`OpenAIAdapter`), keeping
        every other adapter and test double byte-identical."""
        return think_kw_for(getattr(adapter, "complete", None), think)

    async def prewarm_prefix(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        system: str,
        tools: list[dict[str, Any]] | None = None,
        prefix_hash: str = "",
        slot_id: int | None = None,
    ) -> bool:
        """Speculatively pre-warm the static prompt prefix on a LOCAL adapter.

        Strictly local & fail-closed: returns ``False`` for cloud/mock/unavail
        or paired-computer providers, under ``LOCAL_ONLY`` violations, or when
        the server is busy. Never triggers failover and never raises."""
        try:
            if not system and not tools:
                return False
            prov = (provider or self.default_provider or "").strip()
            if (
                not prov
                or prov in ("auto", "mock")
                or not is_local_provider(prov)
                or not may_pick_by_itself(prov)
            ):
                return False
            if not self._safe_available(prov):
                return False
            adapter = self.manager.get(prov, model)
            inner = _egress._innermost(adapter)
            resolved_model = str(getattr(inner, "model", "") or model or "")
            if _egress.proxy_routes_to_cloud(prov, resolved_model, self.manager):
                return False
            if not self._egress_ok(prov, resolved_model):
                return False
            fn = getattr(inner, "prewarm_prefix", None)
            if not callable(fn):
                return False
            return bool(
                await fn(
                    system=system,
                    tools=tools,
                    prefix_hash=prefix_hash,
                    slot_id=slot_id,
                )
            )
        except Exception:  # noqa: BLE001 — speculative warm-up never raises
            return False

    async def _timed_complete(
        self,
        adapter: LLMAdapter,
        *,
        system,
        messages,
        tools,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> LLMResponse:
        """Run a completion and, on SUCCESS, feed the observed latency into the
        per-(provider,model) EWMA so Auto can prefer the faster of two equally-
        cheap candidates. A failure records nothing (it raises before the note).
        ``reasoning`` (v1.263.0) rides only when set — the call stays
        byte-identical for every adapter and test double otherwise."""
        t0 = self._clock()
        # v1.630.0: a kept block goes only to the server it is for.
        _system, _messages = only_kept_for(adapter, system, messages, self.manager)
        complete_fn = getattr(adapter, "complete", None)
        resp = await adapter.complete(
            system=_system, messages=_messages, tools=tools,
            **({"reasoning": reasoning} if reasoning else {}),
            **self._think_kw(adapter, think),
            **sampling_kw_for(complete_fn, sampling),
            **slot_kw_for(complete_fn, slot_id),
        )
        try:
            _routing.LATENCY.record(adapter.provider, adapter.model, self._clock() - t0)
        except Exception:  # noqa: BLE001 — telemetry must never break a request
            pass
        # v1.529.0 (owner decision 3): THE ONE SEAM where a call made inside
        # a tool reaches a usage row (``eval.call_ledger``; a no-op outside a
        # tool). The stream twin is in `_stream_one`.
        _note_call(adapter, resp)
        _note_time(self._clock() - t0)  # release 6: how long the model took
        # v1.323.0: a leading `<think>` block is reasoning, not answer — the
        # stream twin is `_split_think_frames` in `_stream_one`.
        resp = _with_split_thinking(resp)
        # Release 9: usable form? Judged on the ANSWER, the reasoning split
        # off first (a call the model only thought about is not a call).
        await self._note_form(adapter, tools, resp)
        return resp

    async def _attempt_with_retry(
        self, adapter: LLMAdapter, *, system, messages, tools, deadline: float,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> LLMResponse:
        """First attempt + up to 2 SAME-ADAPTER retries on a transient blip.

        Backoff = ``max(exponential, Retry-After)`` with ±50% jitter (thundering-
        herd guard); a retry is skipped when it would blow the router deadline, so
        a sticky provider fails over promptly instead of eating the whole turn."""
        delay = 1.5
        attempt = 0
        while True:
            try:
                return await self._timed_complete(
                    adapter, system=system, messages=messages, tools=tools,
                    reasoning=reasoning, think=think,
                    sampling=sampling, slot_id=slot_id,
                )
            except Exception as exc:  # noqa: BLE001 — classified below
                # Short-circuit retries on ConnectionRefusedError (dead closed
                # port) without modifying is_transient_error so Auto-mode
                # sideways failover still catches it cleanly.
                if _is_connection_refused(exc) or not is_transient_error(exc) or attempt >= 2:
                    raise
                retry_after = getattr(exc, "retry_after", None) if isinstance(
                    exc, ProviderError
                ) else None
                # C7-B13: never jitter below a server-mandated Retry-After floor;
                # apply ±50% jitter to exponential backoff and positive [0%, +15%]
                # jitter above retry_after.
                ra = float(retry_after) if retry_after is not None and retry_after > 0 else 0.0
                base_wait = delay * random.uniform(0.5, 1.5)
                floor_wait = ra * max(1.0, random.uniform(1.0, 1.15)) if ra > 0.0 else 0.0
                wait = max(base_wait, floor_wait, ra)
                if self._clock() + wait >= deadline:
                    raise  # retrying would exceed the budget → fail over now
                attempt += 1
                await asyncio.sleep(wait)
                delay *= 2.5

    async def _emit_routed(
        self, requested_arg, adapter, reason, routed_payload, session_id
    ) -> None:
        """Publish a structured ``provider.routed`` for a REAL route. (A route to
        mock is an offline/downgrade signal carried by ``provider.downgraded``, so
        we don't also emit a routed event for it.) Auto merges its
        tier/provider/model/classifier fields so existing consumers keep working."""
        requested = requested_arg or ("auto" if routed_payload is not None else self.default_provider)
        payload = {
            "requested": requested,
            "resolved_provider": adapter.provider,
            "resolved_model": adapter.model,
            "reason": reason,
        }
        if routed_payload:
            payload.update(routed_payload)
        await self.event_bus.publish(
            EventType.PROVIDER_ROUTED, payload, session_id=session_id
        )

    async def complete(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        session_id: str | None = None,
        task_class: str | None = None,
        reasoning: str = "",
        pin: bool = False,
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> RouteResult:
        # AUTO ROUTING: only when the resolved provider is the "auto" pseudo-
        # provider (the user selected Auto). Any other path is byte-for-byte the
        # prior behaviour — an explicit provider/model is always honoured as-is.
        routed_payload: dict | None = None
        #: Captured HERE (not off ``reason``, which the capability block below
        #: rewrites): Auto is the ONE case where the user delegated the choice of
        #: model to the router, so an unreachable local pick may be replaced.
        # WORK THAT ASKS NO MODEL (09-c, a Wait until's check): refused
        # before anything resolves, spends or publishes. MIRROR NOTE (lock-step).
        _no_model.refuse_here()
        # A BUILD TURN'S HOLD BINDS (v1.372.0): MIRROR NOTE (lock-step).
        provider, model = self._bind_to_hold(provider, model)
        auto_selected = (provider or self.default_provider) == "auto"
        if auto_selected:
            adapter, wanted, downgraded, routed_payload = await self._resolve_auto(
                system, messages, tools, task_class
            )
            reason = "auto-tier"
        else:
            adapter, wanted, downgraded = self._resolve(provider, model, task_class)
            reason = self._resolve_reason

        need_tools = bool(tools)
        need_vision = _wants_images(messages)
        _avail_cache: set[str] | None = None

        def _get_avail() -> set[str]:
            nonlocal _avail_cache
            if _avail_cache is None:
                _avail_cache = self._snapshot()
            return _avail_cache
        # MONEY (v1.424.0, the owner's decision D1): was the call's OWN pick
        # pay per use? Read once, before the capability reroute (itself a
        # failover). When it was not, nothing below moves the call to a
        # pay-per-use model; ``left_out`` collects the ones skipped so the
        # failure can say so. MIRROR NOTE (lock-step): complete() and stream().
        pick_pays = self._pick_pays(
            provider or self.default_provider, model, adapter, reason, auto_selected
        )
        left_out: list[str] = []

        # AN UNAVAILABLE REAL PROVIDER IS AN ERROR, NEVER A MOCK ANSWER
        # (v1.162.0). This used to fire only for an EXPLICIT pick under the
        # strict pin; the default route fell through to the offline mock and
        # returned its scripted "Done. Wrote RESULT.md summarizing the task."
        # See _unavailable_error for why that is worse than it looks.
        # `downgraded` is set only when a REAL provider was wanted and is not
        # available, so an intentional mock default (offline demos, the test
        # suite) is untouched.
        # ``pin`` (v1.324.0) is the strict pin for ONE call: a pack's model
        # request (MCP sampling) is answered by the turn's own model or not
        # at all — never sent to a fallback. C8-B14: explicit pin=True honors
        # the resolved non-"auto" provider even when provider=None defaulted.
        # MIRROR NOTE (lock-step).
        pinned = (
            (bool(pin) and not auto_selected and wanted != "auto")
            or (bool(provider) and provider != "auto" and self._strict_pin())
        )
        # A BUILD SESSION'S ACCOUNT (v1.368.0): a turn running on the one
        # account the user picked is HELD like an explicit strict pick — no
        # capability reroute, no default fallback, no sideways failover (any
        # of them could land the turn on an account nobody picked). The
        # words stay the plain ones: this is not the strict-pin setting.
        # MIRROR NOTE (lock-step): complete() and stream().
        held = pinned or _account_held(provider)
        # A BUILD SESSION'S MODEL (v1.372.0): held even with no account pin —
        # the user's "never another provider" (IJ harness part 2, decision 4).
        # Unlike ``held`` it keeps the prompted-tools wrap (same model).
        # MIRROR NOTE (lock-step): complete() and stream().
        session_held = _session_held(auto_selected)
        # LOCAL ONLY (v1.332.0): a primary that leaves this network is refused
        # HERE, before any probe, breaker or attempt; the one the user allowed
        # for this message is pinned (``egress_pin``). MIRROR NOTE (lock-step).
        egress_pin = self._local_only_gate(
            adapter, wanted, downgraded, auto_selected=auto_selected
        )
        if downgraded:
            await self._publish_not_connected(wanted, session_id)
            # CODING WORK SET TO A MODEL SERVER (v1.514.0, F2): the same
            # refusal by name, worded for why the run went there. MIRROR
            # NOTE (lock-step): complete() and stream().
            raise self._code_route_refusal(wanted, task_class) or self._unavailable_error(
                wanted, pinned, kind=self._unavailable_kind(wanted)
            )

        # CAPABILITY-AWARE ROUTING. Tools (v1.131.0): a tool-carrying request
        # that resolved to a text-only adapter is WRAPPED in the prompted-tools
        # scaffold — the CHOSEN model keeps the request and drives the loop via
        # the fenced-JSON contract. (Before: rerouted to a different provider,
        # or a silent tool_calls=[] stall when no capable provider existed.)
        # Vision keeps the reroute: no prompt makes a text model see, so images
        # still prefer a vision-capable adapter. Only a REAL resolved adapter
        # (never the mock/downgrade). Under the pin the user's pick keeps the
        # request — tools are offered to the chosen adapter RAW, no wrap (an
        # unverified local endpoint often CAN call tools natively; the verify
        # chip in Connections is the way to prove it). Since v1.203.0 the wrap
        # is envelope-gated onto its two rungs (see _wrap_for_tools): a
        # measured current-generation strict_json profile upgrades the same
        # seam to guided decoding; everything else keeps the fenced contract
        # byte-identical. MIRROR NOTE (lock-step): stream() carries the
        # identical seam — edit both or neither.
        if not held and not egress_pin and not downgraded and adapter.provider != "mock":
            if need_tools and not _supports_tools(adapter):
                adapter = self._wrap_for_tools(adapter)
                reason = "prompted-tools"
            repl = (
                None if session_held
                else self._enforce_capabilities(
                    adapter, need_tools, need_vision, _get_avail, pay_ok=pick_pays,
                    # D1 (v1.502.0): a picture on a pick by name stays.
                    explicit=bool(provider) and not auto_selected,
                )
            )
            if repl is not None:
                adapter = repl
                reason = "failover"

        # A MODEL THAT KEEPS STUMBLING IS GUIDED (the intelligence plan,
        # release 9): the same model, asked in the more guided form, under a
        # pin too (it never changes WHICH model answers). MIRROR NOTE
        # (lock-step): complete() and stream() — edit both or neither.
        if need_tools and not downgraded:
            adapter = self._guide_if_stumbling(adapter)

        # (An unconnected provider already raised above; the only mock that
        # reaches here is one the user actually chose or defaulted to.)
        if (
            adapter.provider == "mock"
            and provider != "mock"  # only warn about a mock DEFAULT, not an explicit ask
            and (
                self.manager.has_available_api_provider()
                # A box whose only real provider is a local endpoint still
                # counts as connected (getattr: bare test managers lack it).
                or bool(getattr(self.manager, "has_available_real_endpoint", lambda: False)())
            )
        ):
            # The mock-trap: the default provider is still "mock" while a REAL
            # provider is connected, so output would be fabricated with no signal.
            # Surface it loudly (the dashboard banners on PROVIDER_DOWNGRADED).
            await self._publish_provider_event(
                EventType.PROVIDER_DOWNGRADED,
                {
                    "requested": "mock (default)",
                    "used": "mock",
                    "reason": (
                        "your default is the demo model, but a real provider is "
                        "connected. Make it your default on the Connections page."
                    ),
                },
                session_id=session_id,
            )

        # A structured provider.routed for EVERY real route (explicit/default/
        # auto-tier/local-oracle/failover). Mock offline/downgrade already emits
        # provider.downgraded, so we skip a redundant routed event there.
        # THE BREAKER GATES THE PRIMARY (v1.232.0): an OPEN circuit refuses
        # by name with the seconds left. MIRROR NOTE (lock-step): both lanes.
        await self._refuse_if_open(
            adapter, auto_selected=auto_selected, pinned=pinned, session_id=session_id
        )
        # LIVENESS PRE-PROBE (v1.228.0): a dead LOCAL primary refuses NOW, not
        # after the retry ladder. MIRROR NOTE (lock-step): both lanes.
        await self._refuse_if_dead(
            adapter, auto_selected=auto_selected, pinned=pinned, session_id=session_id
        )

        if adapter.provider != "mock":
            await self._emit_routed(provider, adapter, reason, routed_payload, session_id)

        # THE REASONING LEVEL (v1.263.0): applied only when the adapter that
        # will actually answer offers one; "" otherwise, and the result says
        # which. A failover candidate below gets none — a level the user chose
        # for one model is not a level for whatever answered instead.
        applied = _applied_reasoning(adapter, reasoning)

        deadline = self._clock() + self._deadline_s
        tried_ids: set[int] = set()
        tried_providers: set[str] = set()
        try:
            response = await self._attempt_with_retry(
                adapter, system=system, messages=messages, tools=tools, deadline=deadline,
                reasoning=applied, think=think, sampling=sampling, slot_id=slot_id,
            )
            self.health.record_success(adapter.provider)
            # It answered: the next call within the trust window skips the
            # liveness probe (v1.332.0). MIRROR NOTE (lock-step): stream()
            # notes it at the first answer frame.
            self._note_answered(adapter)
            # ROUTE DISCLOSURE (v1.165.0): thread the SAME requested/reason the
            # provider.routed event carries onto the result, so the chat lanes
            # can disclose them without re-deriving routing truth client-side.
            # MIRROR NOTE (lock-step): stream() carries the identical
            # disclosure on its terminal `final` frame via _enrich_final —
            # edit both or neither.
            return RouteResult(
                response, adapter.provider, adapter.model,
                requested=provider or "",
                reason=_disclosed_reason(reason, adapter.provider),
                reasoning=applied,
            )
        except asyncio.CancelledError:
            # Stopped before it answered (v1.332.0): not trusted on the next
            # call. MIRROR NOTE (lock-step): stream().
            self._forget_answered(adapter)
            raise
        except Exception as exc:
            # v1.354.0 (G28): the failure names WHO failed, so the chat's
            # headline can ("OpenRouter refused your key"). MIRROR NOTE
            # (lock-step): stream() stamps at the same seam.
            _stamp_failed_provider(exc, adapter.provider)
            # Any primary failure forgets "it just answered" (v1.332.0), so
            # the next call probes again. MIRROR NOTE (lock-step): stream().
            self._forget_answered(adapter)
            # IRON-PROXY ACCOUNTS (v1.301.0): an account sentence is raised as
            # it is — no default-provider fallback (A), no sideways failover
            # (B), and no breaker strike (the provider is not unhealthy; its
            # accounts are parked). AUTO is the user's one opted-in exception:
            # an Auto turn may substitute (the sideways candidates below), and
            # says so on the receipt. MIRROR NOTE (lock-step): stream().
            # A SAFETY REFUSAL (v1.378.0) is raised as it is EVEN UNDER AUTO:
            # the conversation was declined, not the provider; no fallback,
            # no failover, no retry, no breaker strike — and the ledger row
            # says `kind: "refusal"`. MIRROR NOTE (lock-step): stream().
            no_failover = is_no_failover(exc)
            if no_failover and (not auto_selected or is_refusal(exc)):
                # v1.378.0 review: complete() showed the caller nothing.
                _settle_refusal(exc, reached=False)
                await self._publish_provider_event(
                    EventType.PROVIDER_FAILED,
                    _failed_payload(adapter.provider, exc),
                    session_id=session_id,
                )
                raise
            # Under Auto a parked-accounts sentence is substitutable like a
            # transient failure (it is never RETRIED on the same adapter).
            transient = is_transient_error(exc) or no_failover
            # The ONE derived reason every disclosure below carries (v1.228.0).
            why = failure_reason(exc)
            if not no_failover:
                self.health.record_failure(adapter.provider)
            tried_ids.add(id(adapter))
            tried_providers.add(adapter.provider)
            await self._publish_provider_event(
                EventType.PROVIDER_FAILED,
                # v1.422.0 review: `retry` on a patience's later try (see
                # `_failed_payload`); byte-identical everywhere else.
                {"provider": adapter.provider, "error": f"{type(exc).__name__}: {exc}",
                 **_retry_round.payload_extra()},
                session_id=session_id,
            )
            # STRICT MODEL PIN: the explicit pick failed — surface ITS error
            # verbatim rather than answering from a different provider. The
            # local-only one-message OK pins the same way (v1.332.0): it was
            # for THIS provider, never for whatever would stand in.
            if held or egress_pin:
                raise
            # A LOCAL ENDPOINT THAT NEVER ANSWERED REFUSES — it never fails
            # over, whether it was never reached or merely never replied in
            # time. Same refusal, same event as the pre-run check (v1.162.0),
            # worded for what actually happened; see _refuses_failover for why
            # substituting here would be a privacy decision the router is not
            # allowed to make.
            # MIRROR NOTE (lock-step): stream() carries the identical guard
            # immediately after its own pin check — edit both or neither.
            refusal = None if auto_selected else self._refuses_failover(adapter.provider, exc)
            if refusal:
                await self._publish_not_connected(adapter.provider, session_id, kind=refusal)
                raise self._unavailable_error(
                    adapter.provider, pinned, kind=refusal, exc=exc
                ) from exc
            # A BUILD TURN'S HOLD (v1.372.0): its own error — but AFTER the
            # local refusal above, so a held local model that never answered
            # still gets the plain "isn't connected" words and the banner.
            # MIRROR NOTE (lock-step): complete() and stream().
            if session_held:
                raise
            # (A) DEFAULT-PROVIDER FALLBACK — runs even for a NON-transient primary
            # failure: an explicit provider that ANSWERED WITH AN ERROR must
            # still reach the healthy default. (A local pick that was never
            # reached refused above and never gets here.) IMPORTANT: use the
            # default provider's OWN default model (passing the failed provider's
            # model id across — anthropic asked to run "gpt-4o" — just fails
            # again). Deduped by resolved-adapter IDENTITY so the inherited alias
            # (default "anthropic" → claude-cli when it equals the failed primary)
            # is skipped, not retried.
            dp = self.default_provider
            if (
                dp != "mock"
                and dp not in tried_providers
                # 42-a review round 5: a default set to a model a paired
                # computer shares never stands in for another pick.
                # MIRROR NOTE (lock-step): stream() (A).
                and may_pick_by_itself(dp)
                and self._safe_available(dp)
                and self.health.allow(dp)
            ):
                alt = None
                try:
                    alt = self.manager.get(dp)
                except Exception:  # noqa: BLE001
                    alt = None
                if (
                    alt is not None
                    and id(alt) not in tried_ids
                    and alt.provider not in tried_providers
                    and (not need_tools or _supports_tools(alt))
                    # C8-B7: never fail over an image/OCR turn to a text-only model.
                    # MIRROR NOTE (lock-step): stream() (A).
                    and (not need_vision or _supports_vision(alt))
                    # LOCAL ONLY (v1.332.0): the default never stands in from
                    # off this network. MIRROR NOTE (lock-step): stream() (A).
                    and self._egress_ok(alt.provider, str(getattr(alt, "model", "") or ""))
                    # MONEY (v1.424.0, decision D1): the default never stands
                    # in as a pay-per-use model for a pick that was not one.
                    # MIRROR NOTE (lock-step): stream() (A).
                    and self._spend_ok(pick_pays, alt, left_out)
                ):
                    try:
                        response = await self._timed_complete(
                            alt, system=system, messages=messages, tools=tools,
                            think=think,
                        )
                        self.health.record_success(alt.provider)
                        await self.event_bus.publish(
                            EventType.PROVIDER_FAILOVER,
                            {"from": adapter.provider, "to": alt.provider, "reason": why},
                            session_id=session_id,
                        )
                        # A failover answered — disclose it as such (v1.165.0).
                        # Through _disclosed_reason like EVERY terminal site:
                        # stream()'s _enrich_final applies the mock-wins rule
                        # unconditionally, so this lane must too or the
                        # "reason=='mock' iff provider=='mock'" invariant holds
                        # in one lane only. MIRROR NOTE (lock-step): stream()
                        # fallback (A).
                        return RouteResult(
                            response, alt.provider, alt.model,
                            requested=provider or "",
                            reason=_disclosed_reason("failover", alt.provider),
                            from_provider=adapter.provider, why=why,
                        )
                    except Exception as dexc:  # noqa: BLE001 — the default failed too
                        # v1.378.0 review: the default DECLINED — the turn ends
                        # with its refusal, never handed on, never struck.
                        # MIRROR NOTE (lock-step): stream() (A).
                        if await self._candidate_refused(alt, dexc, session_id):
                            raise dexc from exc
                        self.health.record_failure(alt.provider)
                        self._forget_answered(alt)  # v1.332.0
                        tried_ids.add(id(alt))
                        tried_providers.add(alt.provider)
                        await self._publish_provider_event(
                            EventType.PROVIDER_FAILED,
                            {"provider": alt.provider, "error": f"{type(dexc).__name__}: {dexc}"},
                            session_id=session_id,
                        )
            # (B) SIDEWAYS FAILOVER — TRANSIENT only (rate-limit arbitrage): when
            # the primary is momentarily overloaded (e.g. the Claude Max window is
            # exhausted because Claude Code shares it), try the OTHER connected
            # real providers before giving up. Filtered by the availability
            # snapshot, the circuit breaker, capability (tools ⇒ skip text-only
            # CLIs), and resolved-adapter identity dedup.
            if transient:
                avail = _get_avail()
                for p in self._candidate_order():
                    if p in tried_providers or p == "mock" or p not in avail:
                        continue
                    if not self.health.allow(p):
                        continue
                    try:
                        alt = self.manager.get(p)
                    except Exception:  # noqa: BLE001
                        continue
                    if id(alt) in tried_ids or alt.provider in tried_providers:
                        continue
                    if need_tools and not _supports_tools(alt):
                        continue
                    # C8-B7: never sideways-failover an image/OCR turn to a text-only model.
                    # MIRROR NOTE (lock-step): stream() (B).
                    if need_vision and not _supports_vision(alt):
                        continue
                    # LOCAL ONLY (v1.332.0): never sideways off this network.
                    # MIRROR NOTE (lock-step): stream() (B).
                    if not self._egress_ok(alt.provider, str(getattr(alt, "model", "") or "")):
                        continue
                    # MONEY (v1.424.0, decision D1): never sideways to a
                    # pay-per-use model for a pick that was not one.
                    # MIRROR NOTE (lock-step): stream() (B).
                    if not self._spend_ok(pick_pays, alt, left_out):
                        continue
                    try:
                        response = await self._timed_complete(
                            alt, system=system, messages=messages, tools=tools,
                            think=think,
                        )
                        self.health.record_success(alt.provider)
                        await self.event_bus.publish(
                            EventType.PROVIDER_FAILOVER,
                            {"from": adapter.provider, "to": alt.provider, "reason": why},
                            session_id=session_id,
                        )
                        # Sideways failover answered — disclose it (v1.165.0).
                        # Through _disclosed_reason for the same lock-step
                        # reason as fallback (A) above. MIRROR NOTE
                        # (lock-step): stream() fallback (B).
                        return RouteResult(
                            response, alt.provider, alt.model,
                            requested=provider or "",
                            reason=_disclosed_reason("failover", alt.provider),
                            from_provider=adapter.provider, why=why,
                        )
                    except Exception as bexc:  # noqa: BLE001 — try the next candidate
                        # v1.378.0 review: a candidate that DECLINES ends the
                        # turn — the next one is never tried. MIRROR NOTE
                        # (lock-step): stream() (B).
                        if await self._candidate_refused(alt, bexc, session_id):
                            raise bexc from exc
                        self.health.record_failure(alt.provider)
                        self._forget_answered(alt)  # v1.332.0
                        tried_ids.add(id(alt))
                        tried_providers.add(alt.provider)
                        continue
            # NEVER fabricate: when the caller wanted a REAL provider, surface the
            # failure (the session fails with the provider's actual error) instead
            # of silently returning mock's scripted output as if it were an answer
            # — that fabrication reads as "the app is lying to me". The mock
            # fallback remains only for the offline/mock-default path.
            if wanted != "mock":
                # MONEY (v1.424.0, decision D1): the failure says, in one
                # sentence, the pay-per-use models it was NOT moved to
                # (``failure_words`` reads the stamp). MIRROR NOTE
                # (lock-step): stream()'s tail.
                _billing.mark_left_out(exc, left_out)
                if transient:
                    # v1.424.0: "every connected model is rate-limited or
                    # unavailable" was not true once a paid key was left out
                    # untried — the lead says which models it means.
                    raise RuntimeError(
                        f"{self._busy_words(left_out)}. Wait a minute and try again "
                        f"({_named_failure(adapter.provider, exc)})"
                    ) from exc
                raise
            fallback = self.manager.get("mock")
            if fallback is adapter:
                raise
            _system, _messages = only_kept_for(fallback, system, messages, self.manager)
            response = await fallback.complete(
                system=_system, messages=_messages, tools=tools
            )
            # The mock answered after the chosen mock failed — still "mock"
            # (v1.165.0). MIRROR NOTE (lock-step): stream()'s mock tail.
            return RouteResult(
                response, fallback.provider, fallback.model,
                requested=provider or "", reason="mock",
            )

    # -- streaming execution helpers (FX-01) -------------------------------
    async def _stream_one(
        self,
        adapter: LLMAdapter,
        *,
        system,
        messages,
        tools,
        deadline: float,
        retry: bool,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream a SINGLE candidate adapter, yielding its raw frames.

        With ``retry=True`` (the primary attempt, the streaming twin of
        :meth:`_attempt_with_retry`) a TRANSIENT failure that lands BEFORE any
        frame is yielded is retried on the same adapter up to twice, with
        ``max(exponential, Retry-After)`` ±50%-jittered backoff bounded by the
        router deadline. The moment a frame is yielded the attempt is committed:
        a subsequent error — or a permanent one, or retry exhaustion —
        propagates, so the caller never retries or fails over a live stream. With
        ``retry=False`` (the failover candidates, the twin of
        :meth:`_timed_complete`) it is a single straight pass-through."""
        # v1.263.0: the level rides only when set (byte-identical otherwise).
        stream_fn = getattr(adapter, "stream", None)
        _kw: dict[str, Any] = {"reasoning": reasoning} if reasoning else {}
        _kw.update(think_kw_for(stream_fn, think))
        _kw.update(sampling_kw_for(stream_fn, sampling))
        _kw.update(slot_kw_for(stream_fn, slot_id))
        # v1.323.0: every attempt's frames go through the `<think>` splitter
        # (a fresh one per attempt), and only an ANSWER frame commits the
        # attempt — a `thinking` frame is display-only (`_is_answer_frame`).
        # v1.630.0: a kept block goes only to the server it is for (the
        # `_timed_complete` twin), on the straight pass and on every try.
        system, messages = only_kept_for(adapter, system, messages, self.manager)
        if not retry:
            _t0 = self._clock()
            async for frame in _split_think_frames(adapter.stream(
                system=system, messages=messages, tools=tools, **_kw
            )):
                _note_final(adapter, frame)  # v1.529.0: the `_timed_complete` twin
                if isinstance(frame, dict) and frame.get("type") == "final":
                    _note_time(self._clock() - _t0)  # release 6 (the twin)
                    await self._note_form(adapter, tools, frame.get("response"))  # release 9
                yield frame
            return
        delay = 1.5
        attempt = 0
        while True:
            yielded = False
            _t0 = self._clock()  # this attempt's own start
            try:
                async for frame in _split_think_frames(adapter.stream(
                    system=system, messages=messages, tools=tools, **_kw
                )):
                    if _is_answer_frame(frame):
                        yielded = True
                    _note_final(adapter, frame)  # v1.529.0: the `_timed_complete` twin
                    if isinstance(frame, dict) and frame.get("type") == "final":
                        _note_time(self._clock() - _t0)  # release 6 (the twin)
                        await self._note_form(adapter, tools, frame.get("response"))  # release 9
                    yield frame
                return
            except Exception as exc:  # noqa: BLE001 — classified below
                # Committed (a frame already went out), permanent, refused port,
                # or budget spent → propagate; a live stream is never retried.
                if yielded or _is_connection_refused(exc) or not is_transient_error(exc) or attempt >= 2:
                    raise
                retry_after = getattr(exc, "retry_after", None) if isinstance(
                    exc, ProviderError
                ) else None
                # C7-B13: never jitter below a server-mandated Retry-After floor;
                # apply ±50% jitter to exponential backoff and positive [0%, +15%]
                # jitter above retry_after.
                ra = float(retry_after) if retry_after is not None and retry_after > 0 else 0.0
                base_wait = delay * random.uniform(0.5, 1.5)
                floor_wait = ra * max(1.0, random.uniform(1.0, 1.15)) if ra > 0.0 else 0.0
                wait = max(base_wait, floor_wait, ra)
                if self._clock() + wait >= deadline:
                    raise  # retrying would exceed the budget → fail over now
                attempt += 1
                await asyncio.sleep(wait)
                delay *= 2.5

    def _record_stream_latency(self, adapter: LLMAdapter, t0: float) -> None:
        """Feed the end-to-end stream duration into the per-(provider,model) EWMA
        (the same telemetry :meth:`_timed_complete` records on a completion),
        guarded so telemetry never breaks a request."""
        try:
            _routing.LATENCY.record(adapter.provider, adapter.model, self._clock() - t0)
        except Exception:  # noqa: BLE001 — telemetry must never break a request
            pass

    @staticmethod
    def _enrich_final(
        frame: dict[str, Any],
        adapter: LLMAdapter,
        requested: str = "",
        reason: str = "default",
        from_provider: str = "",
        why: str = "",
        reasoning: str = "",
    ) -> dict[str, Any]:
        """Tag the terminal ``final`` frame with the provider+model that ACTUALLY
        served it (which may differ from the primary after a failover) so a
        streaming consumer gets the same routing truth ``RouteResult`` carries —
        since v1.165.0 that INCLUDES the route story (``requested``/``reason``,
        same semantics and same "mock always wins" rule as ``RouteResult``), so
        the stream lane can disclose WHO answered and WHY exactly like the
        non-stream lane. MIRROR NOTE (lock-step): complete() carries the
        identical disclosure on its RouteResult returns — edit both or neither.
        Every other frame passes through untouched."""
        if isinstance(frame, dict) and frame.get("type") == "final":
            return {
                **frame,
                "provider": adapter.provider,
                "model": adapter.model,
                "requested": requested,
                "reason": _disclosed_reason(reason, adapter.provider),
                # v1.228.0: the failed primary + the derived reason (both ""
                # unless this is a failover) — the stream twin of RouteResult's
                # from_provider/why. Wire key is "from" to match the chat lanes.
                "from": from_provider,
                "why": why,
                # v1.263.0: the level actually applied — RouteResult.reasoning's twin.
                "reasoning": reasoning,
            }
        return frame

    async def stream(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        session_id: str | None = None,
        task_class: str | None = None,
        reasoning: str = "",
        pin: bool = False,
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Token-streaming twin of :meth:`complete` (FX-01).

        Resolves + capability-enforces + emits ``provider.routed`` /
        ``provider.downgraded`` EXACTLY as :meth:`complete`, then delegates to
        ``adapter.stream(...)`` and passes its frames straight through, ENRICHING
        the terminal ``final`` frame with the serving ``provider``+``model``.

        Failover invariant: a candidate may only be swapped BEFORE the first frame
        reaches the caller. If the chosen adapter raises before yielding anything,
        the SAME candidate chain :meth:`complete` uses — default-provider fallback
        (transient AND permanent), then TRANSIENT-only sideways failover across
        ``_FAILOVER_ORDER``, filtered by availability + circuit breaker +
        capability + resolved-adapter identity, honouring Retry-After — is tried on
        a fresh adapter. Once ANY frame has been yielded the route is committed: a
        later error PROPAGATES; the router never silently swaps providers
        mid-stream. Never fabricates: if every real candidate fails before the
        first frame it raises the same honest error :meth:`complete` does (only the
        offline/mock-default path may fall through to mock's scripted stream)."""
        # ---- resolve (identical to complete's preflight) --------------------
        routed_payload: dict | None = None
        # WORK THAT ASKS NO MODEL (09-c, a Wait until's check): refused
        # before anything resolves, spends or publishes. MIRROR NOTE (lock-step).
        _no_model.refuse_here()
        # A BUILD TURN'S HOLD BINDS (v1.372.0): MIRROR NOTE (lock-step).
        provider, model = self._bind_to_hold(provider, model)
        auto_selected = (provider or self.default_provider) == "auto"
        if auto_selected:
            adapter, wanted, downgraded, routed_payload = await self._resolve_auto(
                system, messages, tools, task_class
            )
            reason = "auto-tier"
        else:
            adapter, wanted, downgraded = self._resolve(provider, model, task_class)
            reason = self._resolve_reason

        need_tools = bool(tools)
        need_vision = _wants_images(messages)
        _avail_cache: set[str] | None = None

        def _get_avail() -> set[str]:
            nonlocal _avail_cache
            if _avail_cache is None:
                _avail_cache = self._snapshot()
            return _avail_cache
        # MONEY (v1.424.0, the owner's decision D1): was the call's OWN pick
        # pay per use? Read once, before the capability reroute (itself a
        # failover). When it was not, nothing below moves the call to a
        # pay-per-use model; ``left_out`` collects the ones skipped so the
        # failure can say so. MIRROR NOTE (lock-step): complete() and stream().
        pick_pays = self._pick_pays(
            provider or self.default_provider, model, adapter, reason, auto_selected
        )
        left_out: list[str] = []

        # STRICT MODEL PIN — the STREAM path must honor the same guarantees as
        # complete(): an explicitly named provider answers or fails honestly.
        # Before this guard, a pinned-but-unavailable provider STREAMED the
        # offline mock's scripted output (a fabrication hole complete() never
        # had), and a pinned pick with tools was silently swapped away.
        # Same refusal as complete() (v1.162.0): an unconnected REAL provider is
        # an error, never the mock's scripted answer. MIRROR NOTE (lock-step):
        # complete() carries the identical guard — edit both or neither. This
        # lane matters MORE, not less: it is the one the user watches token by
        # token, so a fabricated stream reads as a model genuinely working.
        # ``pin`` (v1.324.0) is the strict pin for ONE call: a pack's model
        # request (MCP sampling) is answered by the turn's own model or not
        # at all — never sent to a fallback. C8-B14: explicit pin=True honors
        # the resolved non-"auto" provider even when provider=None defaulted.
        # MIRROR NOTE (lock-step).
        pinned = (
            (bool(pin) and not auto_selected and wanted != "auto")
            or (bool(provider) and provider != "auto" and self._strict_pin())
        )
        # A BUILD SESSION'S ACCOUNT (v1.368.0): a turn running on the one
        # account the user picked is HELD like an explicit strict pick — no
        # capability reroute, no default fallback, no sideways failover (any
        # of them could land the turn on an account nobody picked). The
        # words stay the plain ones: this is not the strict-pin setting.
        # MIRROR NOTE (lock-step): complete() and stream().
        held = pinned or _account_held(provider)
        # A BUILD SESSION'S MODEL (v1.372.0): held even with no account pin —
        # the user's "never another provider" (IJ harness part 2, decision 4).
        # Unlike ``held`` it keeps the prompted-tools wrap (same model).
        # MIRROR NOTE (lock-step): complete() and stream().
        session_held = _session_held(auto_selected)
        # LOCAL ONLY (v1.332.0): a primary that leaves this network is refused
        # HERE, before any probe, breaker or attempt; the one the user allowed
        # for this message is pinned (``egress_pin``). MIRROR NOTE (lock-step).
        egress_pin = self._local_only_gate(
            adapter, wanted, downgraded, auto_selected=auto_selected
        )
        if downgraded:
            await self._publish_not_connected(wanted, session_id)
            # CODING WORK SET TO A MODEL SERVER (v1.514.0, F2). MIRROR NOTE
            # (lock-step): complete() and stream().
            raise self._code_route_refusal(wanted, task_class) or self._unavailable_error(
                wanted, pinned, kind=self._unavailable_kind(wanted)
            )

        # Capability-aware routing — same contract as complete(): a tool
        # request on a text-only adapter is wrapped in the prompted-tools
        # scaffold (v1.131.0; the wrapper streams via the base single-chunk
        # default), envelope-gated onto its two rungs since v1.203.0
        # (_wrap_for_tools — MIRROR NOTE, lock-step with complete(): edit
        # both or neither), vision keeps the reroute. Under the pin the
        # user's pick keeps the request, tools offered RAW (no wrap).
        if not held and not egress_pin and not downgraded and adapter.provider != "mock":
            if need_tools and not _supports_tools(adapter):
                adapter = self._wrap_for_tools(adapter)
                reason = "prompted-tools"
            repl = (
                None if session_held
                else self._enforce_capabilities(
                    adapter, need_tools, need_vision, _get_avail, pay_ok=pick_pays,
                    # D1 (v1.502.0): a picture on a pick by name stays.
                    explicit=bool(provider) and not auto_selected,
                )
            )
            if repl is not None:
                adapter = repl
                reason = "failover"

        # A MODEL THAT KEEPS STUMBLING IS GUIDED (the intelligence plan,
        # release 9): the same model, asked in the more guided form, under a
        # pin too (it never changes WHICH model answers). MIRROR NOTE
        # (lock-step): complete() and stream() — edit both or neither.
        if need_tools and not downgraded:
            adapter = self._guide_if_stumbling(adapter)

        # (An unconnected provider already raised above.)
        if (
            adapter.provider == "mock"
            and provider != "mock"
            and (
                self.manager.has_available_api_provider()
                # A box whose only real provider is a local endpoint still
                # counts as connected (getattr: bare test managers lack it).
                or bool(getattr(self.manager, "has_available_real_endpoint", lambda: False)())
            )
        ):
            await self._publish_provider_event(
                EventType.PROVIDER_DOWNGRADED,
                {
                    "requested": "mock (default)",
                    "used": "mock",
                    "reason": (
                        "your default is the demo model, but a real provider is "
                        "connected. Make it your default on the Connections page."
                    ),
                },
                session_id=session_id,
            )

        # THE BREAKER GATES THE PRIMARY (v1.232.0): an OPEN circuit refuses
        # by name with the seconds left. MIRROR NOTE (lock-step): both lanes.
        await self._refuse_if_open(
            adapter, auto_selected=auto_selected, pinned=pinned, session_id=session_id
        )
        # LIVENESS PRE-PROBE (v1.228.0): a dead LOCAL primary refuses NOW, not
        # after the retry ladder. MIRROR NOTE (lock-step): both lanes.
        await self._refuse_if_dead(
            adapter, auto_selected=auto_selected, pinned=pinned, session_id=session_id
        )

        if adapter.provider != "mock":
            await self._emit_routed(provider, adapter, reason, routed_payload, session_id)

        # ---- streaming execution: failover ONLY before the first frame ------
        deadline = self._clock() + self._deadline_s
        tried_ids: set[int] = set()
        tried_providers: set[str] = set()
        committed = False  # True once any frame reached the caller → no swap

        # (Primary) — same-adapter retry on a transient blip before first frame.
        # THE REASONING LEVEL (v1.263.0) — lock-step with complete(): applied
        # only when THIS adapter offers it, reported on the final frame.
        applied = _applied_reasoning(adapter, reasoning)
        t0 = self._clock()
        try:
            async for frame in self._stream_one(
                adapter, system=system, messages=messages, tools=tools,
                deadline=deadline, retry=True, reasoning=applied, think=think,
                sampling=sampling, slot_id=slot_id,
            ):
                # v1.323.0: a `thinking` frame is display-only and commits
                # nothing — only an answer frame closes the failover window.
                if _is_answer_frame(frame) and not committed:
                    committed = True
                    # It answered: noted at the FIRST answer frame (v1.332.0),
                    # so a reply the user then Stopped still counts. MIRROR
                    # NOTE (lock-step): complete() notes it after success.
                    self._note_answered(adapter)
                # Route disclosure rides the final frame (v1.165.0) — the
                # stream twin of complete()'s RouteResult fields.
                yield self._enrich_final(
                    frame, adapter, provider or "", reason, reasoning=applied
                )
            self._record_stream_latency(adapter, t0)
            self.health.record_success(adapter.provider)
            return
        except (asyncio.CancelledError, GeneratorExit):
            # Stopped or dropped BEFORE the first answer frame (v1.332.0): the
            # box never answered this call (it may be the reason the user
            # pressed Stop), so the next call probes again. A stream that had
            # answered stays trusted. MIRROR NOTE (lock-step): complete().
            if not committed:
                self._forget_answered(adapter)
            raise
        except Exception as exc:  # noqa: BLE001 — classified below
            # v1.354.0 (G28): who failed rides the failure. MIRROR NOTE
            # (lock-step): complete() stamps at the same seam.
            _stamp_failed_provider(exc, adapter.provider)
            if committed:
                # Already streaming this provider — never swap mid-stream. But
                # the death still COUNTS (v1.232.0, audit R3): breaker, ledger,
                # and an honest refusal in place of a blank error line.
                wrapped = await self._committed_failure(adapter, exc, pinned, session_id)
                if wrapped is None:
                    raise
                raise wrapped from exc
            # Any primary failure forgets "it just answered" (v1.332.0).
            # MIRROR NOTE (lock-step): complete().
            self._forget_answered(adapter)
            # IRON-PROXY ACCOUNTS (v1.301.0): never fallback (A) or failover (B)
            # on an account sentence, no breaker strike — except on an AUTO
            # turn (the user's one opted-in exception). MIRROR NOTE
            # (lock-step): complete(). A SAFETY REFUSAL (v1.378.0) is raised
            # as it is even under Auto — see complete().
            no_failover = is_no_failover(exc)
            if no_failover and (not auto_selected or is_refusal(exc)):
                # v1.378.0 review: no answer frame reached the caller.
                _settle_refusal(exc, reached=False)
                await self._publish_provider_event(
                    EventType.PROVIDER_FAILED,
                    _failed_payload(adapter.provider, exc),
                    session_id=session_id,
                )
                raise
            primary_exc = exc
            transient = is_transient_error(exc) or no_failover
            # The ONE derived reason every disclosure below carries (v1.228.0).
            why = failure_reason(exc)
            if not no_failover:
                self.health.record_failure(adapter.provider)
            tried_ids.add(id(adapter))
            tried_providers.add(adapter.provider)
            await self._publish_provider_event(
                EventType.PROVIDER_FAILED,
                # v1.422.0 review: `retry` on a patience's later try (see
                # `_failed_payload`); byte-identical everywhere else.
                {"provider": adapter.provider, "error": f"{type(exc).__name__}: {exc}",
                 **_retry_round.payload_extra()},
                session_id=session_id,
            )
            # STRICT MODEL PIN: the explicit pick failed — surface ITS error
            # verbatim rather than streaming from a different provider. The
            # local-only one-message OK pins the same way (v1.332.0).
            # MIRROR NOTE (lock-step): complete().
            if held or egress_pin:
                raise
            # A LOCAL ENDPOINT THAT NEVER ANSWERED REFUSES — it never fails over.
            # MIRROR NOTE (lock-step): complete() carries the identical guard.
            # This lane matters MORE, not less: it is the one chat streams, so
            # it is the lane that shipped the conversation to a cloud API — and
            # `committed` is still False when the FIRST TOKEN never arrives,
            # which is exactly what a slow local box does.
            refusal = None if auto_selected else self._refuses_failover(adapter.provider, exc)
            if refusal:
                await self._publish_not_connected(adapter.provider, session_id, kind=refusal)
                raise self._unavailable_error(
                    adapter.provider, pinned, kind=refusal, exc=exc
                ) from exc
            # A BUILD TURN'S HOLD (v1.372.0): its own error — but AFTER the
            # local refusal above, so a held local model that never answered
            # still gets the plain "isn't connected" words and the banner.
            # MIRROR NOTE (lock-step): complete() and stream().
            if session_held:
                raise

        # (A) DEFAULT-PROVIDER FALLBACK — runs for transient AND permanent primary
        # failures (an explicit pick that ANSWERED WITH AN ERROR must reach the
        # healthy default; an unreached local pick refused above and never gets
        # here), deduped by resolved-adapter identity so an alias isn't retried.
        dp = self.default_provider
        if (
            dp != "mock"
            and dp not in tried_providers
            # 42-a review round 5 — MIRROR NOTE (lock-step): complete() (A).
            and may_pick_by_itself(dp)
            and self._safe_available(dp)
            and self.health.allow(dp)
        ):
            alt = None
            try:
                alt = self.manager.get(dp)
            except Exception:  # noqa: BLE001
                alt = None
            if (
                alt is not None
                and id(alt) not in tried_ids
                and alt.provider not in tried_providers
                and (not need_tools or _supports_tools(alt))
                # C8-B7: never fail over an image/OCR turn to a text-only model.
                # MIRROR NOTE (lock-step): complete() (A).
                and (not need_vision or _supports_vision(alt))
                # LOCAL ONLY (v1.332.0) — MIRROR NOTE (lock-step): complete() (A).
                and self._egress_ok(alt.provider, str(getattr(alt, "model", "") or ""))
                # MONEY (v1.424.0, decision D1) — MIRROR NOTE (lock-step):
                # complete() (A).
                and self._spend_ok(pick_pays, alt, left_out)
            ):
                t0 = self._clock()
                moved = False  # v1.323.0: announced ≠ committed (thinking)
                try:
                    async for frame in self._stream_one(
                        alt, system=system, messages=messages, tools=tools,
                        deadline=deadline, retry=False, think=think,
                    ):
                        if not moved:
                            moved = True
                            # The turn has MOVED: say so before the first frame
                            # leaves (v1.232.0) — a disconnect cannot lose it.
                            await self._publish_failover(adapter, alt, why, session_id)
                        if _is_answer_frame(frame):
                            committed = True
                        # A failover answered — disclose it as such (v1.165.0).
                        # MIRROR NOTE (lock-step): complete() fallback (A).
                        yield self._enrich_final(
                            frame, alt, provider or "", "failover", adapter.provider, why
                        )
                    self._record_stream_latency(alt, t0)
                    self.health.record_success(alt.provider)
                    if not moved:  # an empty stream still served the turn
                        await self._publish_failover(adapter, alt, why, session_id)
                    return
                except Exception as dexc:  # noqa: BLE001 — the default failed too
                    if committed:
                        wrapped = await self._committed_failure(alt, dexc, pinned, session_id)
                        if wrapped is None:
                            raise
                        raise wrapped from dexc
                    # v1.378.0 review: the default DECLINED before its first
                    # words — raised, never handed on. MIRROR NOTE
                    # (lock-step): complete() (A).
                    if await self._candidate_refused(alt, dexc, session_id):
                        raise dexc from primary_exc
                    self.health.record_failure(alt.provider)
                    self._forget_answered(alt)  # v1.332.0
                    tried_ids.add(id(alt))
                    tried_providers.add(alt.provider)
                    await self._publish_provider_event(
                        EventType.PROVIDER_FAILED,
                        {"provider": alt.provider, "error": f"{type(dexc).__name__}: {dexc}"},
                        session_id=session_id,
                    )

        # (B) SIDEWAYS FAILOVER — TRANSIENT only (rate-limit arbitrage across the
        # OTHER connected providers), same filters complete() applies.
        if transient:
            avail = _get_avail()
            for p in self._candidate_order():
                if p in tried_providers or p == "mock" or p not in avail:
                    continue
                if not self.health.allow(p):
                    continue
                try:
                    alt = self.manager.get(p)
                except Exception:  # noqa: BLE001
                    continue
                if id(alt) in tried_ids or alt.provider in tried_providers:
                    continue
                if need_tools and not _supports_tools(alt):
                    continue
                # C8-B7: never sideways-failover an image/OCR turn to a text-only model.
                # MIRROR NOTE (lock-step): complete() (B).
                if need_vision and not _supports_vision(alt):
                    continue
                # LOCAL ONLY (v1.332.0) — MIRROR NOTE (lock-step): complete() (B).
                if not self._egress_ok(alt.provider, str(getattr(alt, "model", "") or "")):
                    continue
                # MONEY (v1.424.0, decision D1) — MIRROR NOTE (lock-step):
                # complete() (B).
                if not self._spend_ok(pick_pays, alt, left_out):
                    continue
                t0 = self._clock()
                moved = False  # v1.323.0: announced ≠ committed (thinking)
                try:
                    async for frame in self._stream_one(
                        alt, system=system, messages=messages, tools=tools,
                        deadline=deadline, retry=False, think=think,
                    ):
                        if not moved:
                            moved = True
                            await self._publish_failover(adapter, alt, why, session_id)
                        if _is_answer_frame(frame):
                            committed = True
                        # Sideways failover answered — disclose it (v1.165.0).
                        # MIRROR NOTE (lock-step): complete() fallback (B).
                        yield self._enrich_final(
                            frame, alt, provider or "", "failover", adapter.provider, why
                        )
                    self._record_stream_latency(alt, t0)
                    self.health.record_success(alt.provider)
                    if not moved:  # an empty stream still served the turn
                        await self._publish_failover(adapter, alt, why, session_id)
                    return
                except Exception as sexc:  # noqa: BLE001 — try the next candidate
                    if committed:
                        wrapped = await self._committed_failure(alt, sexc, pinned, session_id)
                        if wrapped is None:
                            raise
                        raise wrapped from sexc
                    # v1.378.0 review: a candidate that DECLINES ends the turn.
                    # MIRROR NOTE (lock-step): complete() (B).
                    if await self._candidate_refused(alt, sexc, session_id):
                        raise sexc from primary_exc
                    self.health.record_failure(alt.provider)
                    self._forget_answered(alt)  # v1.332.0
                    tried_ids.add(id(alt))
                    tried_providers.add(alt.provider)
                    continue

        # NEVER fabricate: a real wanted provider that failed before the first
        # frame surfaces its honest error (identical wording to complete()); only
        # the offline/mock-default path may fall through to mock's scripted stream.
        if wanted != "mock":
            # MONEY (v1.424.0, decision D1) — MIRROR NOTE (lock-step):
            # complete()'s tail.
            _billing.mark_left_out(primary_exc, left_out)
            if transient:
                raise RuntimeError(
                    f"{self._busy_words(left_out)}. Wait a minute and try again "
                    f"({_named_failure(adapter.provider, primary_exc)})"
                ) from primary_exc
            raise primary_exc
        fallback = self.manager.get("mock")
        if fallback is adapter:
            raise primary_exc
        _system, _messages = only_kept_for(fallback, system, messages, self.manager)
        async for frame in _split_think_frames(fallback.stream(
            system=_system, messages=_messages, tools=tools
        )):
            # The mock answered after the chosen mock failed — still "mock"
            # (v1.165.0). MIRROR NOTE (lock-step): complete()'s mock tail.
            yield self._enrich_final(frame, fallback, provider or "", "mock")

    # TODO(followup): a daily budget/cost ledger, response caching, and hard
    # context-window-fit filtering are deferred — none belongs solely in the
    # router and each needs its own surface.
