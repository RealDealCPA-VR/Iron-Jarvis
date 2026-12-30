"""Provider Manager (§5).

Registers provider adapters lazily and reports health. ``mock`` is always
available (offline). API providers (``anthropic``/``openai``/``google``) become
available the moment a real credential exists — resolved from the Connections
layer / secrets vault (or, for Anthropic, the ANTHROPIC_API_KEY env var). This is
what makes "connect a model and it just works" true. Browser-session providers
(§7, §10) surface via the vault.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Callable

from ..envelope import store as envelope_store
from ..envelope.profile import CapabilityProfile, trusted_profile
from .adapters.anthropic import AnthropicAdapter
from .adapters.base import LLMAdapter
from .adapters.google import GoogleAdapter
from .adapters.mock import MockLLMAdapter
from .adapters.ollama import OllamaAdapter
from .adapters.openai import OpenAIAdapter
from .local import is_local_provider
from . import subscription_clis as _SUBS

CredentialResolver = Callable[[str], "str | None"]
#: Presence-only check (NO network refresh) used for availability/health.
PresenceResolver = Callable[[str], bool]
AdapterFactory = Callable[..., LLMAdapter]

#: API providers whose availability is gated on a real credential.
API_PROVIDERS = ("anthropic", "openai", "google", "xai", "openrouter")

#: The Gemini model a request that names none is served by (v1.355.0, G46).
#: A Gemini 3 model a NEW key can use. Google's model + deprecation pages
#: (ai.google.dev/gemini-api/docs/models and /deprecations, read 2026-10-19)
#: list gemini-3.8-flash as Stable and say "we are limiting access to the 2.5
#: models to users who have actively used them in the past" -- "for any new
#: projects, use ... 3.5 Flash-Lite or 3.8 Flash". So gemini-2.5-flash (the
#: first cut of this wave) would refuse the very user G46 is for, and the old
#: gemini-1.5-flash default had been retired outright. Also in
#: providers/reasoning.py's table (read 2026-10-10: thinking "On (medium)").
GEMINI_DEFAULT_MODEL = "gemini-3.8-flash"


class _GeminiAdapter(GoogleAdapter):
    """Gemini with the header the STORED credential needs (v1.355.0, G46).

    The google slot used to be built with ``oauth=True`` unconditionally — it
    could only be connected by the account login, whose access token rides
    ``Authorization: Bearer``. It now also takes an AI Studio API key, which
    Google accepts only as ``x-goog-api-key`` (and refuses as a Bearer token).
    So the header is decided per request, from the credential just resolved,
    by the ONE rule the Connections Test shares
    (:func:`~iron_jarvis.providers.google_key.is_google_api_key`): a key rides
    ``x-goog-api-key``; a login token — and anything else — rides Bearer,
    exactly as every pre-v1.355.0 Google connection did.

    Decided at resolve time rather than at construction because the adapter
    is cached per (provider, model) while the user can switch between a login
    and a key with no restart; ``_resolve_key`` runs (off the loop) right
    before each request builds its headers, in ``complete`` and the stream.
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.pop("oauth", None)
        super().__init__(*args, oauth=True, **kwargs)

    def _resolve_key(self) -> str:
        from .google_key import is_google_api_key

        key = super()._resolve_key()
        self._oauth = not is_google_api_key(key)
        return key


#: xAI (Grok) is OpenAI-compatible, so it routes through the OpenAI adapter with
#: a base_url override (same pattern as a local Ollama server).
XAI_ENDPOINT = "https://api.x.ai/v1/chat/completions"

#: OpenRouter — one key routes every lab's models (OpenAI-compatible aggregator).
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


# --------------------------------------------------------------------------- #
# Subscription-CLI presence memo (v1.311.0).
# --------------------------------------------------------------------------- #
# `terminals.ai_clis._find` is `shutil.which` over every PATH dir x PATHEXT,
# then the per-user bin dirs — 2-3 ms a call, and it had NO memo: one
# `health()` made 9 of them (21-27 ms, on every /health and /diagnostics poll),
# and the router's on-loop `_snapshot()` made ~4 per LLM call, i.e. filesystem
# probes ON THE EVENT LOOP for every chat turn and agent step (finding
# cli-binary-probe-uncached-on-loop). The answer changes only when the user
# installs or removes a CLI, so it is remembered — with two bounds, both read
# at CALL time so a test (or a future setting) can move them:
#
# * a FOUND binary is trusted for CLI_PRESENCE_TTL_S (10 min since v1.333.0;
#   was 30 s): an uninstall reads as installed for about that long (see the
#   stale-while-revalidate note below — the call that notices the expiry
#   still gets the old answer, the calls after the refresh the new one);
# * a MISSING binary for CLI_ABSENT_TTL_S (60 s since v1.333.0; was 5 s).
#   v1.333.0: at 30 s / 5 s nearly every /health poll found an entry expired
#   and started a presence thread + PATH scan. A CLI is installed or removed
#   a few times a year; Re-detect on Connections (`POST /providers/rescan`)
#   calls `invalidate_cli_presence()` and sees a fresh install at once.
#
# `invalidate_cli_presence()` drops it at once (a rescan route can call it). The memo is process-wide because the answer is a fact
# about this PC, not about one manager instance.
#
# STALE-WHILE-REVALIDATE (v1.311.0 review round). A plain TTL memo still ran
# the scan ON THE LOOP once an entry expired: `ModelRouter._snapshot()` and
# `_resolve` call `available()` inline from `complete()`/`stream()`, so the
# first LLM call after an expiry scanned PATH on the event loop — every 30 s
# for an installed CLI, every 5 s for a missing one. So an EXPIRED entry is
# answered at once from the memo and refreshed on a daemon thread, at most ONE
# refresh per binary in flight (single-flight, the v1.251.0 lesson: a warm-up
# that races itself is duplicated work). Only a binary that has NEVER been
# probed, or one dropped by `invalidate_cli_presence()`, probes synchronously
# on the caller's thread — and `warm_cli_logins` fills those off the loop at
# boot. The two TTLs therefore bound how STALE an answer may be before a
# refresh is started, not how long a caller waits.
CLI_PRESENCE_TTL_S = 600.0
CLI_ABSENT_TTL_S = 60.0
_CLI_PRESENCE: dict[str, tuple[bool, float]] = {}
_CLI_PRESENCE_LOCK = threading.Lock()
#: Binaries with a background refresh in flight (single-flight guard).
_CLI_REFRESHING: set[str] = set()
#: Bumped by every invalidate: a probe that STARTED before an invalidate must
#: not write its (older) answer over the memo the invalidate just cleared.
_CLI_PRESENCE_GEN = 0


def _probe_cli_binary(binary: str) -> bool:
    """The uncached PATH scan. ``ai_clis._find`` is looked up at CALL time so
    a test double (and the detection heuristics' own updates) are honoured."""
    try:
        from ..terminals import ai_clis  # shared detection heuristics

        return ai_clis._find(binary) is not None
    except Exception:  # noqa: BLE001
        import shutil

        return shutil.which(binary) is not None


def _store_cli_presence(binary: str, present: bool, gen: int) -> None:
    import time as _time

    with _CLI_PRESENCE_LOCK:
        if gen != _CLI_PRESENCE_GEN:
            return  # invalidated while this probe ran — the next caller re-probes
        _CLI_PRESENCE[binary] = (present, _time.monotonic())


def refresh_cli_presence(binary: str) -> bool:
    """Scan PATH for ``binary`` NOW, on the calling thread, and remember the
    answer. BLOCKING — call it from a worker thread (the boot warm-up does).
    Never raises."""
    with _CLI_PRESENCE_LOCK:
        gen = _CLI_PRESENCE_GEN
    present = _probe_cli_binary(binary)
    _store_cli_presence(binary, present, gen)
    return present


def _refresh_cli_presence_in_background(binary: str) -> None:
    """Start ONE daemon-thread refresh for ``binary`` unless one is already
    in flight. Returns at once; never raises."""
    with _CLI_PRESENCE_LOCK:
        if binary in _CLI_REFRESHING:
            return
        _CLI_REFRESHING.add(binary)
        gen = _CLI_PRESENCE_GEN

    def _run() -> None:
        try:
            _store_cli_presence(binary, _probe_cli_binary(binary), gen)
        except Exception:  # noqa: BLE001 — a refresh never breaks anything
            pass
        finally:
            with _CLI_PRESENCE_LOCK:
                _CLI_REFRESHING.discard(binary)

    try:
        threading.Thread(target=_run, name=f"cli-presence-{binary}", daemon=True).start()
    except Exception:  # noqa: BLE001 — no thread: the next call tries again
        with _CLI_PRESENCE_LOCK:
            _CLI_REFRESHING.discard(binary)


def cli_binary_present(binary: str) -> bool:
    """Is ``binary`` installed (on PATH or a known per-user bin dir)? Memoised
    and stale-while-revalidate — see the note above. A remembered answer is a
    dict read (an expired one also starts a background refresh); only a binary
    never probed (or just invalidated) scans PATH on the calling thread.
    Never raises."""
    import time as _time

    with _CLI_PRESENCE_LOCK:
        hit = _CLI_PRESENCE.get(binary)
    if hit is None:
        return refresh_cli_presence(binary)
    present, checked_at = hit
    ttl = CLI_PRESENCE_TTL_S if present else CLI_ABSENT_TTL_S
    if _time.monotonic() - checked_at >= ttl:
        _refresh_cli_presence_in_background(binary)
    return present


def known_cli_presence(binary: str) -> "bool | None":
    """The REMEMBERED answer for ``binary`` — never a PATH scan, never a
    refresh (v1.455.0: a chat door asks it on the event loop). ``None`` when
    it was never looked for. Never raises."""
    try:
        with _CLI_PRESENCE_LOCK:
            hit = _CLI_PRESENCE.get(binary)
        return None if hit is None else bool(hit[0])
    except Exception:  # noqa: BLE001
        return None


def invalidate_cli_presence(binary: str | None = None) -> None:
    """Forget the memo for ``binary`` (or every binary when omitted), so the
    next check scans PATH again — what a rescan / a fresh install needs. A
    refresh already in flight is told to discard its (older) answer."""
    global _CLI_PRESENCE_GEN
    with _CLI_PRESENCE_LOCK:
        _CLI_PRESENCE_GEN += 1
        if binary is None:
            _CLI_PRESENCE.clear()
        else:
            _CLI_PRESENCE.pop(binary, None)


def _normalize_ollama_url(url: str | None) -> str | None:
    """Accept a host, a ``/v1`` base, or a full chat URL → the chat endpoint.

    Any OpenAI-compatible server (Ollama, Ollama Cloud, LM Studio, vLLM...)
    serves chat at ``<host>/v1/chat/completions``. Users naturally enter
    ``http://localhost:11434`` or ``.../v1``; without this the adapter POSTs to
    the URL verbatim and every call 404s. Mirrors the host-normalization the
    embeddings layer already does on the same value.
    """
    if not url:
        return url
    u = url.strip().rstrip("/")
    if u.endswith("/chat/completions"):
        return u
    if u.endswith("/v1"):
        return u + "/chat/completions"
    return u + "/v1/chat/completions"


class ProviderManager:
    def __init__(
        self,
        default_model: str = "claude-opus-4-8",
        credential_resolver: CredentialResolver | None = None,
        presence_resolver: PresenceResolver | None = None,
        ollama_base_url: str | None = None,
        ollama_model: str = "llama3.1",
        custom_base_url: str | None = None,
        custom_model: str = "",
        grok_cli_available: Callable[[], bool] | None = None,
        inherit_cli_logins: bool = False,
        dynamic_available: Callable[[str], bool | None] | None = None,
        opencode_allowed: Callable[[], list[str]] | None = None,
        envelope_home: "Path | str | None" = None,
        upstream_place: Callable[[str, str], str | None] | None = None,
    ) -> None:
        # Capability-envelope store home (profiles live at
        # ``<home>/envelopes/<provider>__<model>.json``). None on a bare
        # ProviderManager() — hermetic: no disk is ever consulted and every
        # untrusted provider reads as the default floor profile. The platform
        # passes ``config.home``.
        self._envelope_home: Path | None = Path(envelope_home) if envelope_home else None
        #: ``capability_profile`` cache: (provider, model) -> ((profile-file
        #: signature, ledger-file signature), profile, guided). A signature is
        #: ``(st_mtime_ns, st_size)``, or None when the file does not exist —
        #: see ``capability_profile`` for why a signature beats a TTL here.
        self._profile_cache: dict[tuple[str, str], tuple[Any, CapabilityProfile, bool]] = {}
        #: Release 9 review: each untrusted model's guided state, in MEMORY
        #: (``outcomes.GuidedState``), set off the loop by ``note_reply_form``
        #: and ``load_guided_states``; read on the loop by ``reply_guided``.
        self._guided: dict[tuple[str, str], Any] = {}
        #: v1.630.0: each of the user's own models' notes state, in MEMORY
        #: (``outcomes.NotesState``), set off the loop by ``note_reply_reuse``
        #: and ``load_guided_states``; read on the loop by ``keeps_notes``.
        self._notes: dict[tuple[str, str], Any] = {}
        #: Resolver for the LOCAL models OpenCode may serve. Injected (and
        #: defaulting to "none") so a bare ProviderManager() never shells out.
        self._opencode_resolver: Callable[[], list[str]] = opencode_allowed or (lambda: [])
        self._opencode_cache: list[str] | None = None
        self._opencode_refresh_gen: int = 0
        self._opencode_cache_gen: int = 0
        self._opencode_warming: bool = False
        self._opencode_warm_gen: int = 0
        #: Serialises that resolution so a caller arriving while the boot
        #: warm-up is still shelling out WAITS for it instead of duplicating the
        #: work (v1.250.0, S-01 — see :meth:`_opencode_allowed`).
        self._opencode_lock = threading.Lock()
        #: Availability oracle for providers registered at RUNTIME (the local
        #: fleet). Returns None for names it doesn't own, so every built-in
        #: provider keeps its existing logic. Injected rather than name-branched
        #: so a bare ProviderManager() stays hermetic — and it MUST be a cached
        #: read: available() runs per provider per request in the router.
        self._dynamic_available = dynamic_available
        #: v1.362.0: where a model PROXY sends one name — ``"local"``,
        #: ``"cloud"`` or ``None`` (no table; the address decides). The fleet
        #: registry's ``route_place``, read by ``egress.stays_on_this_network``
        #: on every model call, so it MUST be a cached read. Injected like the
        #: availability oracle: a bare ProviderManager() never consults one.
        self._upstream_place = upstream_place
        # Keyless subscription inheritance (anthropic->claude-cli, openai->
        # codex-cli). OPT-IN so a bare unit-test ProviderManager stays hermetic:
        # otherwise `available("anthropic")` would flip on merely because the
        # `claude` binary is on PATH, making availability env-dependent (present
        # on a dev box, absent in CI). The platform passes inherit_cli_logins=True.
        self._inherit_cli = inherit_cli_logins
        self._default_model = default_model
        self._credential_resolver = credential_resolver
        # Local OpenAI-compatible (Ollama) endpoint: when set, the "ollama"
        # provider is available and routes through OpenAIAdapter(base_url=...).
        # Normalized so a host-only URL ("http://localhost:11434") still resolves
        # to the real /v1/chat/completions endpoint instead of 404-ing.
        # `or None` — CONSTRUCTOR/RECONFIGURE PARITY (v1.204.0 live finding):
        # config.toml stores a cleared endpoint as "" (TOML has no null), and
        # _normalize_ollama_url passes "" through untouched. configure_local
        # already collapsed "" to None, but the constructor did not — so every
        # BOOT resurrected a "Local Ollama" the user never installed
        # (available() gates on `is None`, and "" slipped past it) until the
        # first Settings save re-ran the reconfigure path. Both slots.
        self._ollama_base_url = _normalize_ollama_url(ollama_base_url) or None
        self._ollama_model = ollama_model
        # CUSTOM OpenAI-compatible endpoint (Ollama Cloud / LM Studio / vLLM /
        # any aggregator) — same normalization; key is OPTIONAL (resolved from
        # the vault when connected, keyless local servers just work).
        self._custom_base_url = _normalize_ollama_url(custom_base_url) or None
        self._custom_model = custom_model
        # Live availability probe for the locally-installed Grok CLI, INJECTED by
        # the platform (reads ~/.grok). Kept out of the manager itself so unit
        # tests that build a bare ProviderManager() stay hermetic — a bare manager
        # reports grok-cli unavailable regardless of what's installed on the box.
        self._grok_cli_available_fn = grok_cli_available
        #: v1.387.0 — THE REPLY BUDGET's facts: ``fn(provider, model) ->
        #: {"window", "max_output", "ratio"}`` (the lanes' window ladder, the
        #: output limit the model's server states, the measured ratio).
        #: Assigned by the platform once it exists (the ladder needs it); a
        #: bare manager has none, so a local endpoint asks the default cap
        #: fitted to the default window. Read at CALL time through
        #: :meth:`reply_facts_of`, so a late assignment reaches every adapter.
        self.reply_facts: "Callable[[str, str], dict | None] | None" = None
        #: Iron-Proxy (v1.301.0): ``fn(provider) -> bool`` — does Iron-Proxy
        #: hold a usable CLI account for this provider? Assigned by the
        #: platform (``IronProxyService.has_usable_account``, a CACHED read);
        #: a bare manager has none, so availability is unchanged there.
        self.iron_proxy_usable: "Callable[[str], bool] | None" = None
        # Presence-only resolver for availability/health: when wired it avoids a
        # blocking OAuth refresh on the async loop. Falls back to the (possibly
        # refreshing) credential check when None, preserving legacy behavior.
        self._presence_resolver = presence_resolver
        # Per-thread presence snapshot scoped strictly to one _health_rows()
        # call so /health and /diagnostics issue 2 batched SQL queries instead
        # of N*3 per-provider queries.
        self._health_presence_tls = threading.local()
        #: Next leaps 42-a review round 5: the paired computer's name for a
        #: ``fleet-peer-…`` provider, kept after it went (set by
        #: ``fleet.registry.register_providers``; see :meth:`peer_name`).
        self.peer_name_of: "Callable[[str], str] | None" = None
        #: Optional live fleet sampler (wired by the daemon so Auto / local
        #: routing dynamically inspect actual active local models without
        #: hardcoding). Read-only cached snapshots; never a network call.
        self.fleet_sampler: Any = None
        #: Optional callable/bool returning whether local-first preference
        #: (``config.prefer_local_when_capable``) is enabled for one-shot
        #: ``get("auto")`` calls.
        self.prefer_local: "Callable[[], bool] | bool | None" = None
        self._factories: dict[str, AdapterFactory] = {}
        self._cache: dict[tuple[str, str | None], LLMAdapter] = {}
        self.register("mock", lambda model=None: MockLLMAdapter())
        self.register(
            "anthropic",
            lambda model=None: AnthropicAdapter(
                model=model or default_model, credential=lambda: self._cred("anthropic")
            ),
        )
        self.register(
            "openai",
            lambda model=None: OpenAIAdapter(
                model=model or "gpt-4o-mini", credential=lambda: self._cred("openai")
            ),
        )
        self.register(
            "google",
            lambda model=None: _GeminiAdapter(
                # v1.355.0 (G46): gemini-1.5-flash was retired by Google, so a
                # request with no model named (Auto, a bare "google") 404'd.
                model=model or GEMINI_DEFAULT_MODEL,
                credential=lambda: self._cred("google"),
            ),
        )
        # xAI (Grok) — OpenAI-compatible hosted API; routes through the OpenAI
        # adapter pointed at api.x.ai. Availability is gated on a real credential
        # (an xAI API key, or an OAuth token if xAI later ships a public client).
        self.register(
            "xai",
            lambda model=None: OpenAIAdapter(
                model=model or "grok-2-latest",
                base_url=XAI_ENDPOINT,
                credential=lambda: self._cred("xai"),
                provider_name="xai",
            ),
        )
        # OpenRouter — one key, every lab's models, OpenAI-compatible. Model ids
        # are namespaced ("x-ai/grok-code-fast-1", "openrouter/auto"...).
        self.register(
            "openrouter",
            lambda model=None: OpenAIAdapter(
                model=model or "openrouter/auto",
                base_url=OPENROUTER_ENDPOINT,
                credential=lambda: self._cred("openrouter"),
                provider_name="openrouter",
            ),
        )
        # Local "ollama" provider — speaks Ollama's native /api/chat (num_ctx,
        # keep_alive, think control, exact prefill/decode tok/s telemetry) with
        # clean 404/405 fallback to OpenAI /v1/chat/completions. Subclasses
        # OpenAIAdapter so existing isinstance checks and _endpoint stay intact.
        def _make_ollama(model: str | None = None) -> OllamaAdapter:
            from .reply_budget import LOCAL_OFFLOAD_COMPLETE_READ_S

            adapter = OllamaAdapter(
                model=model or self._ollama_model,
                base_url=self._ollama_base_url,
                api_key=None,
                provider_name="ollama",
                # v1.387.0: a LOCAL endpoint's reply budget (providers/
                # reply_budget.py) — never the hosted providers above.
                reply_budget=self._reply_budget("ollama", self._ollama_base_url),
            )
            adapter._complete_timeout_s = float(LOCAL_OFFLOAD_COMPLETE_READ_S)
            return adapter

        self.register("ollama", _make_ollama)

        # CUSTOM endpoint — user-pointed OpenAI-compatible server/aggregator
        # (Ollama Cloud, LM Studio, vLLM, llama.cpp...). Key optional: resolved
        # from the vault when the user connected one on the Connections page.
        def _make_custom(model: str | None = None) -> OpenAIAdapter:
            from .reply_budget import LOCAL_OFFLOAD_COMPLETE_READ_S

            return OpenAIAdapter(
                model=model or self._custom_model or "default",
                base_url=self._custom_base_url,
                credential=lambda: self._cred("custom"),
                provider_name="custom",
                # v1.387.0 — the user's local endpoint's reply budget.
                reply_budget=self._reply_budget("custom", self._custom_base_url),
                complete_timeout_s=LOCAL_OFFLOAD_COMPLETE_READ_S,
            )

        self.register("custom", _make_custom)
        # LOCALLY-INSTALLED CLI provider: Grok (xAI's `grok` CLI). Detected on
        # disk (~/.grok) rather than configured — routes through its own account
        # session against the CLI chat proxy. Always registered so get() works
        # the moment the CLI is installed+logged-in; availability is a LIVE check
        # of the on-disk session (see available()), so it lights up/greys out
        # without a daemon restart. The adapter import is lazy to avoid pulling
        # the CLI stack into every manager construction.
        self.register("grok-cli", lambda model=None: self._make_grok_cli(model))
        # Subscription CLIs (§arbitrage): a logged-in `claude` / `codex` binary
        # is a FLAT-RATE provider — no API key, the CLI owns auth + model
        # churn. Both call tools natively: claude over stream-json (v1.300.0),
        # codex over its own app-server (IJ harness phase 2).
        self.register("claude-cli", lambda model=None: self._make_subprocess_cli("claude-cli", model))
        self.register("codex-cli", lambda model=None: self._make_subprocess_cli("codex-cli", model))
        # OpenCode CLI — LOCAL MODELS ONLY. Unlike the two above (whose whole
        # point is a paid subscription), OpenCode can reach hosted/paid models
        # too, so the adapter refuses anything not proven to run on the user's
        # own hardware. `opencode_allowed` is injected so the manager stays
        # hermetic and tests can pin the list.
        self.register(
            "opencode-cli",
            lambda model=None: self._make_opencode_cli(model),
        )

    #: Keyless subscription INHERITANCE. When 'anthropic'/'openai' has no API key
    #: but the provider's own CLI is logged in, a request resolves to the
    #: inherited CLI adapter (the sanctioned path — the CLI owns auth) instead of
    #: the raw API. The API-KEY path is never affected: a stored key always takes
    #: the raw adapter, byte-for-byte as before.
    _INHERIT_ALIAS = {"anthropic": "claude-cli", "openai": "codex-cli"}

    def _make_subprocess_cli(self, which: str, model: str | None = None) -> LLMAdapter:
        from .adapters.subprocess_cli import make_claude_cli, make_codex_native

        if which == "claude-cli":
            return make_claude_cli(model=model or "subscription")
        # IJ harness phase 2: Codex speaks its own app-server protocol (real
        # tool calls); it falls back to the text-only `codex exec` adapter
        # (make_codex_cli) by itself when this Codex lacks the shapes.
        return make_codex_native(model=model or "subscription")

    def claude_catalog(self) -> dict:
        """The Claude subscription's model catalog for the pickers (v1.300.0):
        ``providers.claude_models.catalog()`` — the account's LIVE picker read
        from the CLI's ``initialize`` handshake, cached in-process and at
        ``<home>/claude_models.json``, or the pinned table with ``error`` set.

        NEVER BLOCKS (``/models`` calls it on every picker load): it serves the
        cache at once and refreshes behind it on a thread — and only when the
        auth probe KNOWS the CLI is signed in (a logged-out handshake answers a
        generic list that is not the account's; ``None`` = unknown waits for
        the probe, which also keeps the offline suite from spawning the
        developer's real ``claude`` — conftest stubs ``_cli_signed_in``)."""
        from . import claude_models

        if self._envelope_home is not None:
            claude_models.set_home(self._envelope_home)
        try:
            signed_in = self._cli_signed_in("claude") is True
        except Exception:  # noqa: BLE001 — unknown is "do not refresh", never a crash
            signed_in = False
        return claude_models.catalog(refresh=signed_in)

    def _opencode_allowed(self) -> list[str]:
        """The LOCAL models OpenCode may serve here (cached per manager).

        Cached because ``available()`` is on the routing hot path and the
        underlying detection shells out to ``opencode models`` and may probe a
        proxy. Call ``refresh_opencode()`` after the user changes the allowlist.

        SINGLE-FLIGHT (v1.250.0, S-01): the resolution runs at most once at a
        time, and a caller arriving mid-flight WAITS for it instead of starting
        its own. Without this, :meth:`warm_opencode` bought NOTHING — the cache
        is written only when the shell-out RETURNS, so the desktop's first
        ``GET /health`` (which lands about half a second after the warm starts)
        resolved a second time in parallel. Measured on the frozen build: that
        first request cost 1,415 ms while racing the warm and 46 ms once the
        warm had finished, and an interleaved A/B put the racing version 0.08 s
        BEHIND no warm-up at all — two concurrent ``opencode models``
        subprocesses. The fast path stays OUTSIDE the lock, so a warm cache
        still costs one attribute read on the routing hot path.
        """
        target_gen = self._opencode_refresh_gen
        cached = self._opencode_cache
        if cached is not None and self._opencode_cache_gen == target_gen:
            return cached
        with self._opencode_lock:
            resolved: list[str] = []
            gen = self._opencode_refresh_gen
            # Bounded retry in case refresh_opencode() bumped
            # _opencode_refresh_gen while an earlier resolver call was running.
            for _ in range(4):
                gen = self._opencode_refresh_gen
                if self._opencode_cache is not None and self._opencode_cache_gen == gen:
                    return self._opencode_cache
                try:
                    resolved = list(self._opencode_resolver())
                except Exception:  # noqa: BLE001 — detection never breaks routing
                    resolved = []
                if self._opencode_refresh_gen == gen:
                    self._opencode_cache = None
                    self._opencode_cache_gen = gen
                    self._opencode_cache = resolved
                    return self._opencode_cache
            if self._opencode_refresh_gen == gen:
                self._opencode_cache = None
                self._opencode_cache_gen = gen
                self._opencode_cache = resolved
            return resolved

    def refresh_opencode(self) -> None:
        """Drop the cached local-model list (settings changed / re-scan) and
        re-warm it in the background so ``available("opencode-cli")`` stays
        non-blocking and never keeps a stale in-flight warm result."""
        self._opencode_refresh_gen += 1
        self._opencode_cache = None
        for key in [k for k in self._cache if k[0] == "opencode-cli"]:
            self._cache.pop(key, None)
        try:
            self.warm_opencode()
        except Exception:  # noqa: BLE001 — warm-up failures must never break refresh
            pass

    def _make_opencode_cli(self, model: str | None = None) -> LLMAdapter:
        from .adapters.opencode_cli import OpencodeCliAdapter

        return OpencodeCliAdapter(model=model or "", allowed=self._opencode_allowed)

    @staticmethod
    def _cli_signed_in(binary: str) -> bool | None:
        """Is the subscription CLI SIGNED IN (v1.234.0)? ``None`` = unknown.

        Read off the shared :data:`providers.cli_auth.DEFAULT_PROBE` — never
        blocks (a stale cache starts one background refresh). Installed is
        not connected: a logged-out ``claude`` read "available" for two
        years and a user learnt otherwise on their first message. The test
        conftest stubs this to ``None`` beside ``_cli_binary_present``.
        """
        try:
            from .cli_auth import DEFAULT_PROBE

            return DEFAULT_PROBE.verdict(binary)
        except Exception:  # noqa: BLE001 — a probe fault is "unknown", never "down"
            return None

    def cli_login_status(self, name: str) -> dict:
        """``{installed, signed_in, detail}`` for a subscription CLI provider
        — the one answer /health rows, the doctor and the rescan route read."""
        from .cli_auth import CLI_BINARIES, DEFAULT_PROBE

        binary = CLI_BINARIES.get(name)
        if not binary:
            return {"installed": False, "signed_in": None, "detail": ""}
        if not self._cli_binary_present(binary):
            return {"installed": False, "signed_in": None, "detail": "not installed"}
        signed = self._cli_signed_in(binary)
        st = DEFAULT_PROBE.status(binary)
        return {"installed": True, "signed_in": signed, "detail": st.detail if st is not None else ""}

    def warm_cli_logins(self) -> None:
        """Boot warm-up: start one status probe per INSTALLED CLI on a
        thread, so the first availability check after boot already knows.

        v1.311.0: the PATH scans themselves run on that thread too. This is
        called from the daemon lifespan — ON THE LOOP — and deciding "is it
        installed?" here scanned PATH there before anything was handed off.
        The thread also fills the presence memo — for ``opencode`` too, which
        ``available("opencode-cli")`` asks about — which leaves the first
        /health and the router's on-loop snapshot with nothing to scan. It does
        NOT invalidate first (the review round): the memo is empty at boot
        anyway, and an invalidate here opened a window in which a loop caller
        found no entry and scanned PATH synchronously; an entry that IS there
        refreshes itself in the background once it is stale.
        Returns at once; never raises.
        """
        from .cli_auth import CLI_BINARIES, DEFAULT_PROBE

        binaries = tuple(CLI_BINARIES.values())

        def _warm() -> None:
            for binary in binaries:
                try:
                    if self._cli_binary_present(binary):
                        DEFAULT_PROBE.warm((binary,))
                except Exception:  # noqa: BLE001 — a warm-up never breaks boot
                    pass
            try:
                self._cli_binary_present("opencode")  # presence only — no login probe
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_warm, name="cli-login-warm", daemon=True).start()

    def warm_opencode(self) -> None:
        """Boot warm-up: resolve the OpenCode allowlist on a THREAD (v1.250.0,
        S-01).

        THE COST THIS MOVES OFF THE BOOT PATH: ``available("opencode-cli")``
        asks :meth:`_opencode_allowed`, which shells out to ``opencode models``
        and may probe a LiteLLM ``/model/info`` — and the first caller is the
        FIRST ``GET /health``, i.e. the desktop's own startup gate. Measured on
        the frozen build: that request cost 1,415 ms cold, and 46 ms once this
        warm-up had finished.

        THIS IS ONLY WORTH ANYTHING WITH THE SINGLE-FLIGHT IN
        :meth:`_opencode_allowed`, so do not "simplify" that lock away: the
        cache is written when the shell-out RETURNS, and without the lock the
        gate raced this thread, re-resolved in parallel, and an interleaved A/B
        measured the whole change 0.08 s SLOWER than no warm-up at all.

        Fire-and-forget and never raises: ``_opencode_allowed`` already caches
        ``[]`` on failure (the same value the lazy path would have cached), so
        a missing binary or a dead proxy degrades to exactly today's behaviour.
        ``refresh_opencode()`` still clears the cache when the user saves the
        setting, so this can only ever make the first answer EARLIER, never
        staler.
        """

        self._opencode_warm_gen += 1
        gen = self._opencode_warm_gen
        self._opencode_warming = True

        def _warm() -> None:
            try:
                self._opencode_allowed()
            except Exception:  # noqa: BLE001 — a warm-up must never break boot
                pass
            finally:
                if self._opencode_warm_gen == gen:
                    self._opencode_warming = False

        threading.Thread(
            target=_warm, name="opencode-warm", daemon=True
        ).start()

    @staticmethod
    def _cli_binary_present(binary: str) -> bool:
        """Availability for subscription CLIs — the binary on PATH (or the
        common per-user bin dirs the terminals launcher already scans).
        v1.311.0: through the module's presence memo (``cli_binary_present``)."""
        return cli_binary_present(binary)

    def _make_grok_cli(self, model: str | None) -> LLMAdapter:
        from .adapters.grok_cli import GrokCliAdapter

        # v1.703.0: no model chosen = Grok's own default (the adapter reads
        # it), never a fixed name xAI can retire.
        return GrokCliAdapter(model=model or None)

    def _iron_proxy_has(self, name: str) -> bool:
        """A usable Iron-Proxy account for this CLI provider (v1.301.0) — a
        CACHED snapshot, never a call (``available()`` runs on the loop and per
        ``/health``). Never raises."""
        fn = self.iron_proxy_usable
        if fn is None:
            return False
        try:
            return bool(fn(name))
        except Exception:  # noqa: BLE001 — a bad oracle never breaks routing
            return False

    def _grok_cli_available(self) -> bool:
        """Availability for the locally-installed Grok CLI via the injected
        probe. A bare manager (no probe wired — the unit-test path) reports
        unavailable, so availability never depends on the host's ~/.grok."""
        if self._grok_cli_available_fn is None:
            return False
        try:
            return bool(self._grok_cli_available_fn())
        except Exception:  # noqa: BLE001
            return False

    def _cred(self, name: str) -> str | None:
        """Resolve a live credential for an API provider (vault/connections → env)."""
        if self._credential_resolver is not None:
            try:
                cred = self._credential_resolver(name)
                if cred:
                    return cred
            except Exception:
                pass
        if name == "anthropic":
            return os.environ.get("ANTHROPIC_API_KEY")
        return None

    def _present(self, name: str) -> bool:
        """Presence-only availability for an API provider — NEVER refreshes.

        Prefers the injected ``presence_resolver`` (e.g. the Connections layer's
        ``has_credential``, which only checks the vault). With no presence
        resolver wired, falls back to the existing credential check so behavior
        is unchanged. The ANTHROPIC_API_KEY env var is always honored (no I/O).
        """
        snap = getattr(self._health_presence_tls, "snapshot", None)
        if snap is not None and name in snap:
            if snap[name]:
                return True
            if name == "anthropic":
                return bool(os.environ.get("ANTHROPIC_API_KEY"))
            return False
        if self._presence_resolver is not None:
            try:
                if self._presence_resolver(name):
                    return True
            except Exception:
                pass
        elif self._credential_resolver is not None:
            try:
                if self._credential_resolver(name):
                    return True
            except Exception:
                pass
        if name == "anthropic":
            return bool(os.environ.get("ANTHROPIC_API_KEY"))
        return False

    def _build_health_presence_snapshot(self, names: list[str]) -> dict[str, bool] | None:
        """Pre-resolve credential presence for all API/custom providers in one
        batched lookup when backed by ``ConnectionRegistry.has_credential``."""
        if not names or self._presence_resolver is None:
            return None
        owner = getattr(self._presence_resolver, "__self__", None)
        batch = getattr(owner, "present_providers", None) if owner is not None else None
        if (
            callable(batch)
            and getattr(self._presence_resolver, "__name__", "") == "has_credential"
            and "has_credential" not in getattr(owner, "__dict__", {})
        ):
            try:
                present = batch(names)
                return {n: (n in present) for n in names}
            except Exception:  # noqa: BLE001 — fall back to per-provider checks
                return None
        return None

    def register(self, name: str, factory: AdapterFactory) -> None:
        self._factories[name] = factory
        for key in [k for k in self._cache if k[0] == name]:
            self._cache.pop(key, None)

    def unregister(self, name: str) -> None:
        """Remove a RUNTIME-registered provider (a deleted fleet endpoint).
        Without this, a deleted endpoint's factory lingers and the provider
        reads as available — a ghost the router may still pick."""
        self._factories.pop(name, None)
        for key in [k for k in self._cache if k[0] == name]:
            self._cache.pop(key, None)

    def runtime_provider_names(self) -> list[str]:
        """The RUNTIME-registered local endpoint providers ("fleet-<id>"),
        sorted for stable ordering. The router folds these into its failover
        candidate pool — without this, a healthy verified fleet endpoint was
        invisible to every failover/replacement path unless it happened to be
        the configured default provider.

        Next leaps 42-a: never a server a PAIRED computer shares: work moves
        to another computer only when the user picked it by name
        (``fleet.registry.may_pick_by_itself``)."""
        from ..fleet.registry import may_pick_by_itself

        return sorted(n for n in self._factories if n.startswith("fleet-") and may_pick_by_itself(n))

    def is_registered(self, name: str) -> bool:
        """Is *name* a provider this manager can build right now (no probe)?"""
        return str(name or "") in self._factories

    def peer_name(self, provider: str) -> str:
        """The paired computer's name for a ``fleet-peer-…`` provider ("desk"),
        also after its computer stopped sharing it; "" when never known.
        Never raises (42-a review round 5)."""
        fn = self.peer_name_of
        if fn is None:
            return ""
        try:
            return str(fn(provider) or "")
        except Exception:  # noqa: BLE001 — a name only
            return ""

    # -- the reply budget (v1.387.0) ------------------------------------------
    #: The providers whose adapters carry a reply budget: the two local
    #: OpenAI-compatible slots and every fleet node (``fleet-*``). Hosted
    #: APIs and the CLIs are never budgeted (see providers/reply_budget.py).
    _BUDGETED = ("custom", "ollama")

    @classmethod
    def budgeted(cls, name: str) -> bool:
        n = str(name or "")
        return n in cls._BUDGETED or n.startswith("fleet-")

    def _reply_budget(self, provider: str, endpoint: str | None) -> Any:
        from .reply_budget import ReplyBudget

        return ReplyBudget(provider, endpoint or "", facts=self.reply_facts_of)

    def reply_facts_of(self, provider: str, model: str) -> dict | None:
        """What the platform knows about ``(provider, model)``'s reply budget
        (:attr:`reply_facts`, read at call time), or ``None``. Never raises."""
        fn = self.reply_facts
        if fn is None:
            return None
        try:
            return fn(provider, model)
        except Exception:  # noqa: BLE001 — nothing known, never a crash
            return None

    def reply_cap(self, name: str, model: str | None = None, *, stream: bool = True) -> int | None:
        """The reply budget's cap for a BUDGETED provider (the most one reply
        asks for), else ``None`` — the history planner then keeps its classic
        answer reserve. Built through :meth:`get` (cached; a local endpoint's
        adapter is a plain object, no network). Never raises."""
        if not self.budgeted(name):
            return None
        try:
            fn = getattr(self.get(name, model or None), "reply_cap", None)
            # review: a not-streamed request's cap (`stream=False`) is
            # `reply_budget.NON_STREAM_CAP` at most.
            return fn(stream=stream) if callable(fn) else None
        except Exception:  # noqa: BLE001 — unknown provider: no budget
            return None

    def configure_local(
        self,
        *,
        ollama_base_url: str | None = None,
        ollama_model: str | None = None,
        custom_base_url: str | None = None,
        custom_model: str | None = None,
    ) -> None:
        """Re-point the local/custom OpenAI-compatible endpoints LIVE.

        The constructor captured these from config at boot; without this, a
        user saving an endpoint in Settings/Connections got a provider that
        stayed unavailable (and adapters bound to stale URLs/models) until the
        next daemon restart. put_settings calls this on any change to the four
        keys. Cached adapter instances for the two providers are dropped so the
        next get() builds against the new values."""
        # `or None`: clearing a field in Settings sends "" — availability checks
        # `is not None`, so an empty string must mean "not configured".
        self._ollama_base_url = _normalize_ollama_url(ollama_base_url) or None
        if ollama_model:
            self._ollama_model = ollama_model
        self._custom_base_url = _normalize_ollama_url(custom_base_url) or None
        self._custom_model = custom_model or ""
        for provider in ("ollama", "custom"):
            for key in [k for k in self._cache if k[0] == provider]:
                self._cache.pop(key, None)

    #: Fleet-sampler reachability keys for the CONFIG-SEEDED local endpoints.
    #: ``ollama_base_url`` / ``custom_base_url`` are rendered by the fleet
    #: registry as nodes whose ids are exactly ``ollama``/``custom``
    #: (``fleet/registry.seeded``), and the sampler records their live
    #: reachability there — so the oracle that answers for every ``fleet-*``
    #: provider also holds an observation about these two.
    #:
    #: ONLY ``custom`` is listed, and that asymmetry is the whole point: the
    #: sampler's verdict is only admissible here when its probe asks the SAME
    #: question the router will ask. The registry seeds the ollama slot with
    #: ``kind="ollama"`` (``fleet/registry.py``), so ``fleet/probes._probe_ollama``
    #: demands ``GET /api/ps`` — Ollama's NATIVE api, which this manager never
    #: uses: the slot's adapter is an ``OpenAIAdapter`` on
    #: ``/v1/chat/completions``, and LM Studio / llama.cpp / vLLM answer that
    #: happily while 404ing ``/api/ps``. A False there would refuse a WORKING
    #: endpoint on every turn, forever. The custom slot has no ``kind``, so it is
    #: probed as OpenAI-compatible (``GET /v1/models``) — the same protocol
    #: surface the adapter uses — which makes its verdict admissible, but only
    #: for a KEYLESS endpoint (see ``available``). The plain provider name is
    #: still tried first, so an oracle that measures these slots DIRECTLY (a real
    #: chat round-trip rather than a fleet probe) wins over anything here.
    _ENDPOINT_ORACLE_ALIAS = {"custom": "fleet-custom"}

    def _endpoint_reachable(self, name: str) -> bool | None:
        """Last-known reachability of a configured local endpoint, or ``None``.

        ``None`` means UNKNOWN (no oracle wired, sampling off, never probed) and
        the caller then keeps the historic config-presence answer — so a bare
        ``ProviderManager()`` and the whole offline suite are byte-for-byte
        unchanged. NEVER a network call: like ``dynamic_available`` itself this
        is a cached dict read, because ``available()`` runs per provider per
        request on the event loop.

        A ``False`` IS NOT FRESH, and callers must weigh that before refusing on
        it. The fleet sampler arms a backoff ladder after 3 consecutive failures
        (``fleet/sampler._BACKOFF_STEPS``, topping out at 600s), so an endpoint
        the user has just restarted can keep reading unreachable for up to TEN
        MINUTES. That is tolerable only because the run-stage guard
        (``ModelRouter._refuses_failover``) is what actually enforces the
        no-silent-failover rule: it measures the real request, with the real
        credential, against the real endpoint, and so cannot be stale or wrong.
        This oracle only lets the UI/router refuse a little earlier — never let
        it become the sole basis for telling the user their server is down.
        """
        oracle = self._dynamic_available
        if oracle is None:
            return None
        for key in (name, self._ENDPOINT_ORACLE_ALIAS.get(name)):
            if not key:
                continue
            try:
                verdict = oracle(key)
            except Exception:  # noqa: BLE001 — a bad oracle never breaks routing
                continue
            if verdict is not None:
                return bool(verdict)
        return None

    def upstream_place(self, name: str, model: str) -> str | None:
        """Where a request for *model* on provider *name* really goes, by the
        model proxy's own routing table (v1.362.0): ``"local"``, ``"cloud"``,
        or ``None`` when nothing describes it (no oracle wired, not a proxy,
        not read yet). A fault in the oracle reads as ``"cloud"`` — this
        answers a privacy question, so it fails closed. Never raises."""
        oracle = self._upstream_place
        if oracle is None:
            return None
        try:
            place = oracle(name, model)
        except Exception:  # noqa: BLE001 — fail closed
            return "cloud"
        return place if place in ("local", "cloud") else None

    def upstream_place_for_url(
        self, url: str, model: str, config: Any = None
    ) -> str | None:
        """Proxy upstream locality for any registered provider whose endpoint
        matches *url* by normalized ``(loopback/host, effective_port)``
        (C6-B14). Returns ``"cloud"`` if any matching provider's proxy routing
        table routes *model* to cloud (failing closed on error), ``"local"``
        if a matching provider is known local, else ``None``. Never raises."""
        from . import egress as _egress

        if self._upstream_place is None:
            return None
        try:
            target_hp = _egress.endpoint_host_port(url)
        except Exception:  # noqa: BLE001 — fail closed
            return "cloud"
        if target_hp is None:
            return None
        seen: set[str] = set()
        saw_local = False
        for pname in ("custom", "ollama", *self._factories):
            if pname in seen:
                continue
            seen.add(pname)
            try:
                ep = _egress.endpoint_url(pname, self, config)
                if not ep:
                    continue
                ep_hp = _egress.endpoint_host_port(ep)
                if ep_hp is None or ep_hp != target_hp:
                    continue
                place = self.upstream_place(pname, model)
                if place == "cloud":
                    return "cloud"
                if place == "local":
                    saw_local = True
            except Exception:  # noqa: BLE001 — fail closed
                return "cloud"
        return "local" if saw_local else None

    def _inherit_alias_for(self, name: str) -> str | None:
        """The logged-in CLI a KEYLESS ``name`` would be served through (no
        presence check — callers decide whether a stored key comes first)."""
        alias = self._INHERIT_ALIAS.get(name) if self._inherit_cli else None
        return alias if alias and self.available(alias) else None

    def inherited_from(self, name: str) -> str | None:
        """The CLI an API provider is SERVED THROUGH right now, or ``None``.

        v1.230.0 (audit U5): ``anthropic``/``openai`` with no stored key resolve
        to the logged-in ``claude``/``codex`` CLI (``_INHERIT_ALIAS``), and
        ``available()`` said so — while the Connections page read only the
        ConnectionRecord and said "Not connected". This is the ONE answer every
        surface reads: ``available()``, ``health()``'s row, the Connections
        status (``ConnectionRegistry.inherited_from``) and the /models picker
        rows. A stored key always wins (raw adapter, never the CLI).
        """
        if name not in API_PROVIDERS or self._present(name):
            return None
        return self._inherit_alias_for(name)

    def available(self, name: str) -> bool:
        if name in API_PROVIDERS:
            if self._present(name):
                return True
            # Keyless inheritance: usable if the provider's own CLI is logged in.
            return self._inherit_alias_for(name) is not None
        if name == "ollama":
            # Local provider: available only once a base_url is configured —
            # plus, when the oracle has a DIRECT opinion about this slot, the
            # server must actually be up. CONFIGURED IS NOT CONNECTED: a dead
            # Ollama read "available", so v1.162.0's refusal never fired for it;
            # the connect then raised httpx.ConnectError, which classifies
            # transient by TYPE, and failover shipped the whole conversation to
            # a cloud API. The FLEET-PROBE verdict is deliberately NOT consulted
            # for this slot (see _ENDPOINT_ORACLE_ALIAS: it probes Ollama's
            # native /api/ps, which an LM Studio / llama.cpp / vLLM server this
            # slot works fine with does not serve). The run-stage guard
            # ModelRouter._refuses_failover is what closes the leak either way.
            if self._ollama_base_url is None:
                return False
            return self._endpoint_reachable(name) is not False
        if name == "custom":
            # Custom endpoint: gated on the base_url, NOT a key (keyless local
            # servers are the common case; a vault key is used when present).
            if self._custom_base_url is None:
                return False
            # A KEYED endpoint's unreachable verdict is NOT evidence: the fleet
            # sampler probes with no Authorization header (fleet/sampler passes
            # the default probe_node getter), and fleet/probes._fetch turns ANY
            # non-2xx — a 401 included — into "unreachable". Ollama Cloud and
            # every keyed aggregator would therefore read as down on every turn,
            # permanently, and a credentialed verify from the Connections page
            # is undone by the next sampler pass. A false "your endpoint isn't
            # connected" is exactly as dishonest as the leak this gate exists
            # for, so the probe never gets to speak about a keyed slot.
            if self._present("custom"):
                return True
            return self._endpoint_reachable(name) is not False
        if name == "grok-cli":
            # Locally-installed Grok CLI: live on-disk session check — or a
            # usable Iron-Proxy account (v1.301.0), which runs on its own home.
            return self._grok_cli_available() or self._iron_proxy_has(name)
        if name == "claude-cli":
            # Installed AND not known to be signed out (v1.234.0). An
            # inconclusive probe keeps it available — the run decides. The
            # probe reads the DEFAULT login only: a usable Iron-Proxy account
            # (v1.301.0) makes it available even when that login expired.
            return self._cli_binary_present("claude") and (
                self._cli_signed_in("claude") is not False or self._iron_proxy_has(name)
            )
        if name == "codex-cli":
            return self._cli_binary_present("codex") and (
                self._cli_signed_in("codex") is not False or self._iron_proxy_has(name)
            )
        if name == "opencode-cli":
            # Installed AND at least one model that actually runs locally —
            # an OpenCode with only hosted models is not available HERE, and
            # saying otherwise would offer the user a provider that refuses
            # every request. Non-blocking while warming or on an event loop so
            # /health and routing never stall on `opencode models` (C6-B10).
            if not self._cli_binary_present("opencode"):
                return False
            target_gen = self._opencode_refresh_gen
            cached = self._opencode_cache
            if cached is not None and self._opencode_cache_gen == target_gen:
                return bool(cached)
            if self._opencode_warming:
                return False
            import asyncio

            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return bool(self._opencode_allowed())
            try:
                self.warm_opencode()
            except Exception:  # noqa: BLE001
                pass
            return False
        if self._dynamic_available is not None:
            try:
                verdict = self._dynamic_available(name)
            except Exception:  # noqa: BLE001 — a bad oracle never breaks routing
                verdict = None
            if verdict is not None:
                return bool(verdict)
        return name in self._factories

    def has_available_real_endpoint(self) -> bool:
        """True when at least one RUNTIME fleet endpoint is available — folded
        into the mock-trap detector so a box whose ONLY real provider is a
        local endpoint still counts as 'a real provider is connected'.
        (A paired computer's shared server counts too, next leaps 42-a.)"""
        return any(self.available(n) for n in sorted(self._factories) if n.startswith("fleet-"))

    def has_available_api_provider(self) -> bool:
        """True if at least one REAL (non-mock) provider is connected/available.

        Used by the router to detect the "default is still mock while a real
        provider is connected" trap and emit a downgrade signal instead of
        silently returning fabricated mock output.
        """
        return (
            any(self.available(p) for p in API_PROVIDERS)
            or self.available("ollama")
            or self.available("custom")
            or self.available("grok-cli")
            or self.available("opencode-cli")
            or self.has_available_real_endpoint()
        )

    #: When Auto routing is the default, a ONE-SHOT utility caller (skill apply,
    #: terminal assist, intake, …) may ask for the "auto" pseudo-provider without
    #: a request to classify. Resolve it to the cheapest available REAL provider
    #: (flat-rate CLIs / active local hardware first), so those callers just work
    #: instead of KeyError-ing or falling back to mock. The router's per-request
    #: auto path is unaffected — it never calls get("auto").
    _AUTO_DEFAULT_ORDER = (
        "claude-cli", "codex-cli", "grok-cli",
        "ollama", "custom", "opencode-cli",
        "openrouter", "google", "openai", "anthropic", "xai",
    )

    def _prefer_local_on(self) -> bool:
        pref = self.prefer_local
        if callable(pref):
            try:
                return bool(pref())
            except Exception:  # noqa: BLE001
                return False
        return bool(pref)

    def _auto_concrete_default(self) -> tuple[str, "str | None"]:
        from ..fleet.registry import may_pick_by_itself

        fleet = self.runtime_provider_names()
        ordered: list[str] = []
        for p in self._AUTO_DEFAULT_ORDER:
            ordered.append(p)
            if p == "opencode-cli":
                ordered.extend(fleet)
        for p in sorted(self._factories):
            if p != "mock" and p not in ordered and may_pick_by_itself(p):
                ordered.append(p)
        if self._prefer_local_on():
            from .local import is_local_candidate

            # C7-B7: evaluate availability FIRST (populating cold caches such as
            # _opencode_cache before locality check), then prefer genuinely local
            # hardware, then hosted cloud providers, then cloud-routed local-kind
            # wrappers last so a :cloud-only OpenCode or public-URL custom slot
            # never jumps ahead of genuine local hardware or a connected cloud API.
            avail = [p for p in ordered if self.available(p)]
            if not avail:
                return ("mock", None)
            locals_first = [p for p in avail if is_local_candidate(p, "", self)]
            if locals_first:
                return (locals_first[0], None)
            non_local_kind = [p for p in avail if not is_local_provider(p)]
            if non_local_kind:
                return (non_local_kind[0], None)
            return (avail[0], None)
        for p in ordered:
            if self.available(p):
                return (p, None)  # the provider's own default model
        return ("mock", None)

    def get(self, name: str, model: str | None = None) -> LLMAdapter:
        if name == "auto":
            name, model = self._auto_concrete_default()
        # Keyless inheritance: route a Claude/OpenAI request with NO API key to
        # the logged-in CLI (sanctioned). A stored API key keeps the raw adapter.
        alias = self._INHERIT_ALIAS.get(name) if self._inherit_cli else None
        if alias and not self._present(name) and self.available(alias):
            name = alias
        if name not in self._factories:
            raise KeyError(f"unknown provider '{name}'")
        key = (name, model)
        if key not in self._cache:
            factory = self._factories[name]
            try:  # model-aware factories take the model; legacy ones take nothing
                self._cache[key] = factory(model)
            except TypeError:
                self._cache[key] = factory()
        return self._cache[key]

    # ------------------------------------------------------------------ #
    # Capability envelope (v1.201.0, Wave A3)
    #
    # ACCESSORS ONLY. Nothing in routing/failover/availability/tool-arming
    # consults these yet — tempting as it is to let `available()` or the
    # router peek at a profile, the loop deliberately does not bend in Wave A
    # (that is Wave B: B1 arm_for_task, B2 should_decompose). The single
    # behavior change this wave is the context window, and that consult lives
    # in `daemon/chat_turn._context_window` (pin > MEASURED envelope > fleet
    # probe > None), which both chat lanes and the agent runtime share.
    # ------------------------------------------------------------------ #

    def is_trusted_provider(self, name: str) -> bool:
        """THE single trusted-provider oracle. Every surface deciding whether
        a provider gets the trusted envelope — this class, the envelope
        routes, any later wave — must call THIS method, never derive its own
        set: two oracles drift (the envelope route's private copy disagreed
        on ``mock`` and would disagree on every future CLI).

        Cloud/CLI providers (and the offline mock) are trusted BY
        CONSTRUCTION — never probed, zero loop-bending. Derived from this
        file's own taxonomy rather than a second string list that can drift:
        ``API_PROVIDERS`` is the hosted-API set, subscription/hosted terminal
        CLIs are registered under a ``*-cli`` name (grok-cli, claude-cli,
        codex-cli), and ``mock`` must be trusted so the offline suite and the
        first-run demo see zero envelope behavior. ``opencode-cli`` is
        EXCLUDED because in Iron Jarvis it runs strictly on the user's own
        local hardware (``LOCAL_PROVIDERS``), so its models keep local
        capability envelopes and guided mode. Everything else
        (ollama/custom/opencode-cli/fleet-*/runtime registrations) is a local
        endpoint the quick battery may measure."""
        n = (name or "").strip()
        if n.lower() == "opencode-cli":
            return False
        return n in API_PROVIDERS or n == "mock" or n.endswith("-cli")

    def capability_profile(self, provider: str, model: str) -> CapabilityProfile:
        """The capability envelope for ``(provider, model)``. NEVER raises.

        Cloud/CLI/mock providers -> ``trusted_profile()`` by construction
        (see ``is_trusted_provider``); the store is not even consulted for
        them. Everything else -> the stored profile under
        ``<home>/envelopes``, or the default floor ``CapabilityProfile`` when
        nothing was ever measured (or when no ``envelope_home`` is wired —
        the bare-manager/unit-test path).

        CACHING: in-memory per (provider, model), invalidated by the store
        file's ``(st_mtime_ns, st_size)`` signature — chosen over a TTL
        because a probe that just completed must be visible on the very next
        turn (a 30s TTL would let one more turn plan against the stale
        window), and because tests can assert invalidation deterministically
        instead of sleeping. Cost per call is one ``stat``; the JSON parse
        only happens when the file actually changed. The returned profile is
        the CACHED instance — treat it as read-only (every consumer here only
        reads; call ``.copy()`` before mutating).
        """
        provider = (provider or "").strip()
        model = (model or "").strip()
        if self.is_trusted_provider(provider):
            return trusted_profile(provider, model)
        return self._envelope_entry(provider, model)[0]

    def _envelope_entry(self, provider: str, model: str) -> "tuple[CapabilityProfile, bool]":
        """``(profile, guided)`` for one untrusted model. The stored profile
        is cached by its file's signature (one ``stat`` a call, as before);
        since release 9 of the intelligence plan the GUIDED state comes from
        MEMORY (``_guided``: set by :meth:`note_reply_form`, which runs off
        the loop, and by :meth:`load_guided_states` at start-up) — no ledger
        file is read here, because this runs on the event loop after every
        tool reply. A guided model answers the TUNED profile
        (``outcomes.tuned_for``: the rung it stumbled on lowered, so the
        frozen ladder falls to the next rung by itself); the state counts
        only while its stamp matches the profile's generation (a new
        measurement voids it). Never raises."""
        try:
            home = self._envelope_home
            if home is None:
                return CapabilityProfile(model_id=model, provider=provider), False
            from ..envelope import outcomes as envelope_outcomes

            try:
                st = envelope_store.profile_path(home, provider, model).stat()
                sig: "tuple[int, int] | None" = (st.st_mtime_ns, st.st_size)
            except OSError:  # missing/unreadable = unprobed
                sig = None
            key = (provider, model)
            state = self._guided.get(key)
            mark = (state.guided, state.rung, state.stamp) if state is not None else None
            both = (sig, mark)
            cached = self._profile_cache.get(key)
            if cached is not None and cached[0] == both:
                return cached[1], bool(cached[2])
            profile: CapabilityProfile | None = None
            if sig is not None:
                # load_profile never raises; a corrupt file answers None (and
                # is quarantined), which reads as the floor below.
                profile = envelope_store.load_profile(home, provider, model)
            if profile is None:
                profile = CapabilityProfile(model_id=model, provider=provider)
            guided = bool(
                state is not None
                and state.guided
                and state.stamp == envelope_outcomes.generation_stamp(profile)
            )
            if guided:
                profile = envelope_outcomes.tuned_for(profile, state)
            self._profile_cache[key] = (both, profile, guided)
            return profile, guided
        except Exception:  # noqa: BLE001 — per contract: never raises
            return CapabilityProfile(model_id=model, provider=provider), False

    def reply_guided(self, provider: str, model: str) -> bool:
        """Release 9: is this user's own model being guided step by step
        right now (five unusable replies running moved it; ten usable ones
        running at the more guided form move it back)? Trusted providers
        never are. From memory and one ``stat``: safe on the event loop.
        Never raises."""
        provider = (provider or "").strip()
        model = (model or "").strip()
        if not self.is_own_model_provider(provider):
            return False
        return self._envelope_entry(provider, model)[1]

    def note_reply_form(self, provider: str, model: str, form: str, ok: bool) -> str:
        """Release 9's feed: record whether one tool-carrying reply of a
        user's own model came back in a usable form, asked in ``form``, and
        keep the model's guided state in memory. Returns what it moved
        (``"guided"`` / ``"recovered"`` / ``""``). Trusted providers and a
        manager with no envelope home record nothing. BLOCKING (one small
        file, under the ledger's own lock): the router calls it through
        ``asyncio.to_thread``. Never raises."""
        provider = (provider or "").strip()
        model = (model or "").strip()
        try:
            if not model or not self.is_own_model_provider(provider):
                return ""
            home = self._envelope_home
            if home is None:
                return ""
            from ..envelope.outcomes import record_reply_form_state

            moved, state = record_reply_form_state(home, provider, model, form, ok)
            if state is not None:
                self._guided[(provider, model)] = state
            return moved
        except Exception:  # noqa: BLE001
            return ""

    def note_reply_reuse(self, provider: str, model: str, *, sent: int, reused: "int | None",
                         later: bool, kept_form: bool = True) -> str:
        """v1.630.0: the first model call of one plain chat reply of a user's
        own model, in the server's own numbers (``envelope/outcomes.
        OutcomeLedger.record_reuse``): how many tokens it was sent and how
        many it says it reused (None = it said nothing: nothing is recorded
        and no file is touched). Keeps the model's notes state in memory.
        Returns what the reply moved (``"kept"`` / ``"once"`` / ``""``).
        Trusted providers and a manager with no envelope home record
        nothing. BLOCKING (one small file, under the ledger's own lock): the
        chat lanes call it through ``asyncio.to_thread``. Never raises."""
        provider = (provider or "").strip()
        model = (model or "").strip()
        try:
            if reused is None or not model or not self.is_own_model_provider(provider):
                return ""
            home = self._envelope_home
            if home is None:
                return ""
            from ..envelope.outcomes import record_reuse_state

            moved, state = record_reuse_state(
                home, provider, model, sent=sent, reused=reused, later=later, kept_form=kept_form,
            )
            if state is not None:
                self._notes[(provider, model)] = state
            return moved
        except Exception:  # noqa: BLE001
            return ""

    def notes_state(self, provider: str, model: str) -> "tuple[bool, str]":
        """v1.630.0: ``(kept, since)`` for one of the user's own models: are
        each chat's once-only notes kept in place for its server right now,
        and since when (ISO, UTC; "" = it never changed)? ``(False, "")`` for
        a trusted provider and whenever nothing is known. The state counts
        only while its stamp matches the profile's generation (a new
        measurement starts over). From memory and one ``stat``: safe on the
        event loop. Never raises."""
        provider = (provider or "").strip()
        model = (model or "").strip()
        try:
            if not model or not self.is_own_model_provider(provider):
                return False, ""
            state = self._notes.get((provider, model))
            if state is None:
                return False, ""
            from ..envelope.outcomes import generation_stamp

            if state.stamp != generation_stamp(self._envelope_entry(provider, model)[0]):
                return False, ""
            return bool(state.kept), str(state.since or "")
        except Exception:  # noqa: BLE001
            return False, ""

    def keeps_notes(self, provider: str, model: str) -> bool:
        """v1.630.0: are each chat's once-only notes kept in place for this
        model's server right now (:meth:`notes_state`)? Never raises."""
        return self.notes_state(provider, model)[0]

    def is_own_model_provider(self, provider: str) -> bool:
        """Release 9: is ``provider`` one of the user's OWN model servers
        (Ollama, the custom slot, a fleet node: ``providers.local``), the only
        providers whose replies are recorded, guided or tried? An untrusted
        name that is not a local server (a test double, a provider added at
        run time) is none of these. Never raises."""
        try:
            from .local import is_local_provider

            p = (provider or "").strip()
            return bool(p) and not self.is_trusted_provider(p) and is_local_provider(p)
        except Exception:  # noqa: BLE001
            return False

    def load_guided_states(self) -> int:
        """Start-up warm-up (release 9 review): read every model's guided
        state from its ledger into memory, so a model guided before a restart
        is still guided on its first reply after it. BLOCKING (the lifespan
        runs it off the loop). Returns how many guided models it found.
        Never raises."""
        home = self._envelope_home
        if home is None:
            return 0
        found = 0
        try:
            import json

            from ..envelope.outcomes import GuidedState, NotesState

            for path in envelope_store.envelope_dir(home).glob("*.outcomes.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                provider = str(data.get("provider") or "")
                model = str(data.get("model_id") or "")
                if not model or not self.is_own_model_provider(provider):
                    continue
                from ..envelope.outcomes import OutcomeLedger

                ledger = OutcomeLedger.from_dict(data)
                key = (provider, model)
                if key not in self._guided:
                    self._guided[key] = GuidedState(
                        ledger.guided, ledger.guided_rung, ledger.profile_stamp
                    )
                    found += int(ledger.guided)
                # v1.630.0: and whether its chats' notes are kept in place.
                if key not in self._notes:
                    self._notes[key] = NotesState(
                        ledger.notes_kept, ledger.notes_since, ledger.profile_stamp
                    )
        except Exception:  # noqa: BLE001
            pass
        return found

    def measured_context_window(self, provider: str, model: str) -> "int | None":
        """The MEASURED honest context window (tokens), or ``None`` when the
        envelope has no authority over the window. Only a measured profile —
        ``probed``/``partial``/``tuned`` WITH a ``probed_at`` stamp, i.e.
        ``profile.is_measured()`` — AND whose ``honest_context`` itself
        carries a battery's evidence (``field_measured("honest_context")``)
        may speak: a ``seeded`` honest_context is a capped optimistic guess,
        ``trusted_profile`` is documented as NOT a window authority (the
        pin -> probe -> default chain keeps that job for cloud/CLI), and the
        default floor would silently shrink every unprobed local model to
        4096. ``None`` keeps the caller's existing ladder byte-identical.
        Never raises.

        THE PER-FIELD GATE IS THE WAVE-A SHIP-BLOCKER'S TOMBSTONE (recorded
        in docs/IRONCORE-INTEGRATION.md): the profile-level ``probed`` stamp
        means THE BATTERY RAN, not that every field was measured — the quick
        battery delivers exactly chars_per_token, json_adherence and the two
        tool_protocols rungs and NEVER honest_context, so gating on
        ``is_measured()`` alone let one Measure click speak the 4096 floor as
        a measured window and shrink a 128k model's ``_context_window``.
        Until the deep CTX battery ships, NO quick-battery profile can alter
        a window: only a profile whose ``measured_fields`` names
        ``honest_context`` ever answers here."""
        try:
            profile = self.capability_profile(provider, model)
            if profile.is_measured() and profile.field_measured("honest_context"):
                n = int(profile.honest_context)
                if n > 0:
                    return n
        except Exception:  # noqa: BLE001 — the window ladder must never break
            pass
        return None

    def health(self) -> list[dict]:
        """Every provider's status row. A STATUS VIEW (v1.333.0): a signed-in
        CLI's verdict is read from the cache and no ``claude auth status`` /
        ``codex login status`` is started for it from here
        (``cli_auth.cached_verdicts``); a CLI that is signed out or not checked
        yet is re-checked every ``cli_auth.UNSIGNED_RECHECK_S``, so a sign-in
        door still turns green by itself. /health, /diagnostics, the doctor
        and the checklist all read this; the router's own ``available()``
        calls keep refreshing a stale verdict, because routing is where a
        wrong answer costs something."""
        from .cli_auth import cached_verdicts

        with cached_verdicts():
            return self._health_rows()

    def _health_rows(self) -> list[dict]:
        factory_names = sorted(self._factories)
        needed_presence = [
            n
            for n in factory_names
            if n in API_PROVIDERS or (n == "custom" and self._custom_base_url is not None)
        ]
        prev_snap = getattr(self._health_presence_tls, "snapshot", None)
        self._health_presence_tls.snapshot = self._build_health_presence_snapshot(needed_presence)
        try:
            rows = [
                {
                    "provider": name,
                    "available": self.available(name),
                    # v1.148.0: "local" comes from providers/local.is_local_provider
                    # — ONE definition, shared with the router's local-first ladder
                    # and the usage rollup. This list used to be inline here and
                    # included grok-cli, which is a client for xAI's HOSTED API:
                    # the picker showed it under "runs on your hardware" while every
                    # token left the building.
                    "class": (
                        "api"
                        if name in API_PROVIDERS
                        else "local"
                        if is_local_provider(name)
                        # Subscription CLIs are their own thing — labelling them
                        # "mock" read like they weren't real (v1.124.0).
                        else "cli"
                        if name in _SUBS.PROVIDER_SET  # v1.426.0 (E5): THE table
                        else "mock"
                    ),
                    # v1.230.0 (U5): the CLI a keyless API provider is served
                    # through (None otherwise) — same answer /connections and
                    # /models give, so `available: true` never stands beside
                    # "Not connected".
                    "inherited_from": self.inherited_from(name),
                }
                for name in factory_names
            ]
        finally:
            self._health_presence_tls.snapshot = prev_snap
        # v1.234.0: a subscription CLI row says whether the CLI is INSTALLED
        # and SIGNED IN, so Connections can show "installed, not signed in"
        # instead of "Not detected" — and the composer can warn before the
        # user types into a CLI that will refuse.
        for row in rows:
            if row.get("class") == "cli" and row["provider"] in ("claude-cli", "codex-cli"):
                try:
                    row.update(self.cli_login_status(row["provider"]))
                except Exception:  # noqa: BLE001 — never breaks /health
                    pass
        # Next leaps 42-a: a server a PAIRED computer shares is named as its
        # computer ("desk"), never by its id, wherever a surface names a
        # connected model from this list. Only those rows change.
        from ..fleet.registry import is_peer_provider
        from .egress import friendly_name

        for row in rows:
            if is_peer_provider(row["provider"]):
                label = friendly_name(row["provider"], self)  # never raises
                if label and label != row["provider"]:
                    row["label"] = label
        return rows
