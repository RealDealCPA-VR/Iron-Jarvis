"""Connection Registry — the one clean entry point for connecting LLMs.

Connecting a provider must be FLAWLESS and CLEAR: pick a provider, give it an API
key *or* run the OAuth 2.0 + PKCE flow, and it becomes "connected". Credentials
are written **only** to the encrypted secrets vault; this registry persists just
the connection *state* (:class:`ConnectionRecord`) and never stores or returns a
secret value through its status/listing surfaces.

The registry is transport- and config-injected so it runs fully offline in tests:

* ``secrets`` — the :class:`~iron_jarvis.secrets.manager.SecretsManager` (or any
  object exposing ``get/set/set_oauth/get_oauth/delete``).
* ``http_factory`` — returns an HTTP client (``.post(url, data=, headers=)``) used
  for token exchange/refresh. Defaults to a thin ``httpx.Client``.
* ``oauth_app`` — ``oauth_app(provider) -> {client_id, client_secret, redirect_uri}``
  resolving the registered OAuth *app* credentials (from secrets/config).
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlalchemy import Engine, bindparam, text
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from .models import ConnectionRecord
from .oauth import OAuthClient
from .specs import BUILTIN_SPECS, ConnectionSpec

#: ``oauth_app(provider) -> {"client_id", "client_secret", "redirect_uri"}``
OAuthAppResolver = Callable[[str], dict]

#: v1.354.0 (G47): the model-server SLOTS whose card is connected by the server
#: ANSWERING, not by a key stored here. A keyless local server (LM Studio,
#: llama.cpp, vLLM, Ollama) is the common case and has nothing to store, so a
#: status row that reads only the ConnectionRecord said "Not connected" beside
#: the very endpoint that answered every chat (the readiness audit's live
#: finding: /connections custom ``connected: false`` vs /health ``available:
#: true``). Only a slot with NO stored key takes this path; a keyed one keeps
#: the record's answer.
ENDPOINT_SLOTS = ("custom", "ollama")

#: The ``source`` such a row reports (the dashboard keys its words on the
#: leading "your model server"; v1.455.0: it is the status pill's tooltip, so
#: it says "model server", never "endpoint" — VOCABULARY.md row 43).
ENDPOINT_SOURCE = "your model server — no key needed"


def _account_label(token: dict) -> str:
    """Human label for the connected account, ALWAYS a string.

    Anthropic returns ``account`` as a DICT ({uuid, email_address}); binding
    that into the TEXT column crashed the final "mark connected" write AFTER
    the token was already vaulted (live-hit 2026-07-01). Normalize every shape.
    """
    acct = token.get("account")
    if isinstance(acct, dict):
        acct = (
            acct.get("email_address")
            or acct.get("email")
            or acct.get("name")
            or acct.get("uuid")
            or ""
        )
    return str(acct or token.get("email") or "")


def _jwt_claim_email(id_token: str) -> str:
    """Best-effort ``email`` claim from a JWT, for DISPLAY only.

    No signature verification — the token arrived from the provider over TLS
    and this value gates nothing (it labels the connection in the UI).
    """
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        return str(claims.get("email") or "")
    except Exception:  # noqa: BLE001 — display-only, never fail the flow
        return ""


def _default_http_factory():
    import httpx  # lazy: only needed for real network token exchange

    return httpx.Client(timeout=30)


def _no_oauth_app(provider: str) -> dict:
    return {}


class ConnectionRegistry:
    """Connect / disconnect / test LLM providers; secrets stay in the vault."""

    def __init__(
        self,
        engine: Engine,
        secrets,
        *,
        http_factory: Callable[[], object] | None = None,
        oauth_app: OAuthAppResolver | None = None,
        prober: "Callable[[str, str], tuple[bool, str]] | None" = None,
        inherited_from: "Callable[[str], str | None] | None" = None,
        available: "Callable[[str], bool] | None" = None,
    ) -> None:
        self.engine = engine
        self.secrets = secrets
        # v1.230.0 (audit U5): ``inherited_from(provider) -> "claude-cli" | None``
        # — the ProviderManager's answer to "is this keyless API provider served
        # through a logged-in CLI?". The platform builds the manager AFTER this
        # registry (the manager closes over ``credential``), so it assigns the
        # attribute once the manager exists. None (tests, bare construction)
        # keeps status() record-only, exactly as before.
        self.inherited_from = inherited_from
        # v1.354.0 (G47): ``available(slot) -> bool`` — does this model-server
        # slot (ENDPOINT_SLOTS) answer right now, by the ROUTER's own reading?
        # Assigned by the platform beside ``inherited_from`` for the same
        # reason; None keeps status() record-only, exactly as before.
        self.available = available
        self._http_factory = http_factory or _default_http_factory
        self._oauth_app = oauth_app or _no_oauth_app
        # Optional live reachability probe (provider, credential) -> (ok, detail).
        # When None (the default, and in the offline test suite), test() stays
        # presence-only; the platform wires a real network probe in production.
        self._prober = prober
        self._specs: dict[str, ConnectionSpec] = dict(BUILTIN_SPECS)
        # state -> {"verifier", "provider", "created_at"} for in-flight OAuth flows
        self._pending: dict[str, dict] = {}
        # The connect/disconnect/oauth endpoints are sync `def` → FastAPI runs them
        # on concurrent threadpool threads. Serialize the cross-store mutations
        # (vault write + ConnectionRecord upsert must commit together) and the
        # _pending dict so a connect racing a disconnect on one provider can't leave
        # status='connected' with no credential, and two starts can't race _pending.
        import threading

        self._lock = threading.RLock()
        # Per-provider locks serialize concurrent OAuth token refreshes so
        # rotating-refresh-token providers (OneDrive/Entra, Dropbox, Google)
        # never race two HTTP refreshes on the same refresh_token and falsely
        # brick the connection into status='needs_auth'.
        self._refresh_locks: dict[str, threading.Lock] = {}

    def _provider_refresh_lock(self, provider: str):
        import threading

        with self._lock:
            lock = self._refresh_locks.get(provider)
            if lock is None:
                lock = threading.Lock()
                self._refresh_locks[provider] = lock
            return lock

    # --- specs ------------------------------------------------------------

    def register(self, spec: ConnectionSpec) -> None:
        """Register (or override) a provider spec — e.g. a generic OAuth one."""
        self._specs[spec.provider] = spec

    def specs(self) -> list[ConnectionSpec]:
        """All known provider specs, ordered by provider id."""
        return [self._specs[k] for k in sorted(self._specs)]

    def get_spec(self, provider: str) -> ConnectionSpec | None:
        return self._specs.get(provider)

    # --- status (NEVER leaks secret values) -------------------------------

    def status(self) -> list[dict]:
        """Per-provider connection status. Carries names/scopes, never secrets."""
        out: list[dict] = []
        # Batch-load all ConnectionRecord rows in ONE SQLite query instead of
        # opening a session per spec (N+1). Preserve subclasses/tests that
        # override ``_get_record``.
        batched = (
            self._all_records()
            if type(self)._get_record is ConnectionRegistry._get_record
            else None
        )
        for spec in self.specs():
            record = (
                batched.get(spec.provider)
                if batched is not None
                else self._get_record(spec.provider)
            )
            status = record.status if record else "disconnected"
            connected = status == "connected"
            account = record.account if record else ""
            # Pixio honors a PIXIO_API_KEY env fallback everywhere it's used
            # (tools, publish, the studio's env injection) — the card must not
            # call a working setup "disconnected" (live-hit 2026-07-07).
            source = "vault" if connected else ""
            if (
                spec.provider == "pixio"
                and not connected
                and os.environ.get("PIXIO_API_KEY", "").strip()
            ):
                status, connected = "connected", True
                account = "PIXIO_API_KEY (environment)"
                source = "environment"
            # v1.230.0 (U5): a keyless provider served through the logged-in
            # CLI IS connected — /health already said `available: true` for
            # it, and the switcher offered its models undimmed, while this
            # row (reading only the ConnectionRecord) said "Not connected".
            # One truth: the manager's inherited_from() decides for both.
            alias = self._inherited(spec.provider) if not connected else None
            if alias:
                status, connected = "connected", True
                source = f"inherited from {alias}"
            # v1.354.0 (G47): a keyless model server is connected when it
            # answers — the same router reading /health gives, never a second
            # truth kept in this store.
            if not connected and self._endpoint_answers(spec.provider):
                status, connected = "connected", True
                source = ENDPOINT_SOURCE
            if record and record.scopes_json and record.scopes_json not in ("[]", ""):
                scopes = _loads_list(record.scopes_json)
            else:
                scopes = list(spec.scopes)
            out.append(
                {
                    "provider": spec.provider,
                    "display_name": spec.display_name,
                    "method": spec.method,
                    "supports_oauth": spec.supports_oauth,
                    "supports_api_key": spec.supports_api_key,
                    "oauth_help": spec.oauth_help,
                    # Manual-code providers (Anthropic) show the user a code to
                    # paste back instead of redirecting to a local callback.
                    "oauth_manual_code": spec.oauth_manual_code,
                    "key_help": spec.key_help,
                    "connected": connected,
                    "status": status,
                    "account": account,
                    # Where "connected" comes from: "vault" (a stored key /
                    # token), "environment" (Pixio's env fallback),
                    # "inherited from claude-cli" / "codex-cli",
                    # ENDPOINT_SOURCE (a keyless model server that answers,
                    # v1.354.0), or "" when not connected. Additive (v1.230.0).
                    "source": source,
                    "scopes": scopes,
                    # v1.316.0 (UX wave 4): could an account login START right
                    # now? The Dropbox / Drive / OneDrive cards promised "Log
                    # in with your account" and only after a 400 said the user
                    # had to register their own app. A BOOL, never the id —
                    # the same answer start_oauth would give. Additive.
                    "oauth_client_configured": self._oauth_client_configured(spec),
                    # v1.355.0: HOW a stored credential was made (the record's
                    # own method: "oauth" | "api_key"), "" otherwise. `method`
                    # is the spec's primary way -- "api_key" for Google since it
                    # takes an AI Studio key -- so a login-connected card read
                    # "API key". Additive; the card's chip reads it.
                    "connected_via": (
                        record.method
                        if record is not None and connected and source == "vault"
                        and record.method in ("oauth", "api_key")
                        else ""
                    ),
                    # True when a previous OAuth sign-in failed refresh hard
                    # (invalid_grant / 400 / 401) or needs re-authentication.
                    "needs_reconnect": status == "needs_auth",
                    # Pre-connect honesty metadata (e.g. practice connectors
                    # whose vault slot exists before tools/live probes are wired).
                    "tools_wired": bool(getattr(spec, "tools_wired", True)),
                    "pre_connect_note": str(getattr(spec, "pre_connect_note", "") or ""),
                }
            )
        return out

    def _oauth_client_configured(self, spec: ConnectionSpec) -> bool:
        """True only when :meth:`start_oauth` would find a client id.

        Mirrors start_oauth's own lookup (the platform's resolver, then the
        spec's embedded public id) so the card and the press cannot disagree.
        A key-only provider is False even when it carries ``oauth_help`` (xAI).
        A resolver fault reads as not configured — it must never blank the
        whole Connections page.
        """
        if not spec.supports_oauth:
            return False
        try:
            app = self._oauth_app(spec.provider) or {}
        except Exception:  # noqa: BLE001 — a vault/resolver fault is "not configured"
            app = {}
        client_id = (app.get("client_id") if isinstance(app, dict) else None) or spec.oauth_client_id
        return bool(client_id)

    def _inherited(self, provider: str) -> str | None:
        """The CLI *provider* is served through, or None — never raises."""
        if self.inherited_from is None:
            return None
        try:
            alias = self.inherited_from(provider)
        except Exception:  # noqa: BLE001 — a detection fault is "not inherited"
            return None
        return str(alias) if alias else None

    def _endpoint_answers(self, provider: str) -> bool:
        """True when *provider* is a KEYLESS model-server slot that answers.

        Only ENDPOINT_SLOTS take this path, only with no key stored here (a
        keyed slot keeps its record's answer, which already reads the vault),
        and only on the platform's ``available`` oracle — never a network call
        (status() runs on every Connections read). Never raises: a vault or
        oracle fault is "does not answer", so the row keeps today's words.
        """
        if provider not in ENDPOINT_SLOTS or self.available is None:
            return False
        try:
            if self.has_credential(provider):
                return False
            return bool(self.available(provider))
        except Exception:  # noqa: BLE001 — a fault reads as not answering
            return False

    # --- API key ----------------------------------------------------------

    def set_api_key(self, provider: str, key: str) -> ConnectionRecord:
        """Store an API key in the vault and mark the provider connected."""
        spec = self._require_spec(provider)
        if not spec.supports_api_key:
            raise ValueError(
                f"provider '{provider}' does not accept an API key (use OAuth login)"
            )
        secret_name = spec.key_secret_name or f"{provider}_api_key"
        with self._lock:  # vault write + status row commit together (atomic connect)
            self.secrets.set(secret_name, key, kind="api_key")
            return self._upsert(
                provider,
                method="api_key",
                status="connected",
                secret_name=secret_name,
                connected_at=utcnow(),
            )

    # --- OAuth 2.0 + PKCE -------------------------------------------------

    def start_oauth(self, provider: str) -> dict:
        """Begin an OAuth flow: returns ``{authorization_url, state}``.

        Generates a PKCE verifier/challenge + CSRF ``state`` and stashes the
        verifier keyed by ``state`` (server-side, in memory) without writing
        ``status="needs_auth"`` (so cancelling a first-time sign-in never leaves
        a disconnected provider stuck in ``needs_reconnect=True``). Raises if
        the provider is not OAuth or has no client id.
        """
        spec = self._require_spec(provider)
        if not spec.supports_oauth:
            raise ValueError(f"provider '{provider}' does not support OAuth login")
        app = self._oauth_app(provider) or {}
        # Fall back to the spec's embedded PUBLIC client id (the provider's own
        # CLI app id) so account login works with no app registration.
        client_id = app.get("client_id") or spec.oauth_client_id
        if not client_id:
            raise ValueError(
                f"no OAuth client configured for '{provider}' — set its client id"
            )
        verifier, challenge = OAuthClient.pkce_pair()
        state = OAuthClient.new_state()
        with self._lock:  # serialize _pending prune+insert (no dict-changed-size race)
            self._prune_pending()  # bound _pending so a drive-by GET can't grow memory
            self._pending[state] = {
                "verifier": verifier,
                "provider": provider,
                "created_at": utcnow(),
            }
            url = OAuthClient.authorization_url(
                spec,
                client_id=client_id,
                # A custom-registered app carries its own redirect; the embedded
                # public client falls back to ITS registered redirect (the OAuth
                # server hard-rejects any redirect_uri not on the client's list).
                redirect_uri=app.get("redirect_uri") or spec.oauth_redirect_uri,
                state=state,
                code_challenge=challenge,
            )
            return {
                "authorization_url": url,
                "state": state,
                "manual_code": spec.oauth_manual_code,
            }

    def cancel_oauth(self, provider: str, state: str) -> bool:
        """Remove an in-flight OAuth ``state`` when the user cancels or the
        provider redirects back with an error. Only removes ``state`` when it
        belongs to ``provider``; returns True if an entry was removed."""
        st = (state or "").strip()
        if not st:
            return False
        with self._lock:
            pending = self._pending.get(st)
            if pending is not None and pending.get("provider") == provider:
                self._pending.pop(st, None)
                return True
        return False

    def complete_oauth(
        self, provider: str, *, code: str, state: str
    ) -> ConnectionRecord:
        """Finish an OAuth flow: exchange ``code`` for a token, store it, connect.

        Looks up the PKCE verifier by ``state`` (raising on an unknown/expired
        state), exchanges the code at the provider's token endpoint, stores the
        token dict in the vault, and marks the provider connected.

        MANUAL-CODE flow (``spec.oauth_manual_code``): the user pastes the code
        the provider displayed, which embeds the state as ``code#state`` — split
        it here so the paste-code UI only has to send one field.
        """
        spec = self._require_spec(provider)
        code = (code or "").strip()
        if "#" in code and not state:
            code, _, state = code.partition("#")
            code, state = code.strip(), state.strip()
        from .loopback import UnknownOAuthState

        with self._lock:
            pending = self._pending.pop(state, None) if state else None
        if pending is None or pending.get("provider") != provider:
            # A stray or drive-by callback: the loopback listener keeps
            # listening for the real one (``UnknownOAuthState`` is a
            # ValueError, so every route still answers 400).
            raise UnknownOAuthState("unknown or expired OAuth state")
        # v1.499.3 review: the 10-minute limit was enforced only by pruning
        # on the NEXT start, so an old state still completed. Checked here,
        # on the popped entry (it is gone either way).
        created = pending.get("created_at")
        if not created or created < utcnow() - self._OAUTH_PENDING_TTL:
            minutes = int(self._OAUTH_PENDING_TTL.total_seconds() // 60)
            raise ValueError(
                f"This sign-in expired: it was started more than {minutes} minutes "
                "ago. Start the sign-in again."
            )
        app = self._oauth_app(provider) or {}
        client_id = app.get("client_id") or spec.oauth_client_id
        http = self._http_factory()
        minted_key = ""
        try:
            token = OAuthClient.exchange_code(
                spec,
                code=code,
                code_verifier=pending["verifier"],
                client_id=client_id,
                client_secret=app.get("client_secret") or "",
                redirect_uri=app.get("redirect_uri") or spec.oauth_redirect_uri,
                http=http,
                # Anthropic's manual-code token exchange requires the state field.
                state=state if spec.oauth_manual_code else "",
            )
            # Defense-in-depth: never persist a failed/empty exchange as a
            # credential (that would flip the provider to "connected" but
            # always fall to mock).
            token = dict(token or {})
            if "error" in token or not token.get("access_token"):
                raise ValueError(
                    "OAuth token exchange failed: "
                    + (
                        token.get("error_description")
                        or token.get("error")
                        or "no access_token in token response"
                    )
                )
            # KEY MINT (OpenAI Codex flow): the account token can't call
            # api.openai.com — exchange the id_token for a REAL API key while
            # the HTTP client is still open. The mint only works for accounts
            # WITH an API organization; a subscription-only ChatGPT account
            # gets "Invalid ID token: missing organization_id" — that is NOT a
            # failure of the login, so fall back to storing the OAuth token,
            # which the OpenAI adapter routes to the ChatGPT (Codex) backend
            # for subscription-billed inference.
            if spec.oauth_key_exchange:
                id_token = token.get("id_token") or ""
                try:
                    if not id_token:
                        raise ValueError("no id_token in the token response")
                    minted_key = OAuthClient.mint_api_key(
                        spec, id_token=id_token, client_id=client_id, http=http
                    )
                except ValueError:
                    minted_key = ""  # no API org — ChatGPT-backend fallback
        finally:
            _close(http)

        if spec.oauth_key_exchange and minted_key:
            # Store the MINTED KEY as the credential (kind api_key) — the OAuth
            # token itself is deliberately NOT persisted (it can't run
            # inference, and credential() would prefer it over the key).
            account = _jwt_claim_email(token.get("id_token") or "")
            secret_name = spec.key_secret_name or f"{provider}_api_key"
            with self._lock:
                self.secrets.set(secret_name, minted_key, kind="api_key")
                return self._upsert(
                    provider,
                    method="oauth",
                    status="connected",
                    secret_name=secret_name,
                    account=account,
                    scopes_json=json.dumps(list(spec.scopes)),
                    connected_at=utcnow(),
                )

        token = self._stamp_expiry(token)
        secret_name = f"{provider}_oauth"
        scope = token.get("scope")
        scopes = scope.split() if isinstance(scope, str) and scope else list(spec.scopes)
        # ChatGPT-backend fallback tokens carry the email in the id_token JWT.
        account = _account_label(token) or _jwt_claim_email(token.get("id_token") or "")
        with self._lock:  # token write + status row commit together (atomic connect)
            self.secrets.set_oauth(secret_name, token)
            return self._upsert(
                provider,
                method="oauth",
                status="connected",
                secret_name=secret_name,
                account=account,
                scopes_json=json.dumps(scopes),
                connected_at=utcnow(),
            )

    def loopback_redirect(self, provider: str) -> tuple[int, str] | None:
        """``(port, path)`` for a one-shot RFC 8252 loopback listener, or None.

        Only embedded public clients registered against a FIXED localhost port
        (OpenAI's :1455) need one. Custom user-registered apps redirect to the
        daemon's own ``/oauth/{provider}/callback``; manual-code providers
        (Anthropic) never redirect anywhere.
        """
        spec = self.get_spec(provider)
        if spec is None or not spec.supports_oauth or spec.oauth_manual_code:
            return None
        app = self._oauth_app(provider) or {}
        if app.get("client_id") or app.get("redirect_uri"):
            return None  # custom app — the daemon callback / user redirect handles it
        redirect = spec.oauth_redirect_uri
        if not redirect.startswith(("http://localhost", "http://127.0.0.1")):
            return None
        parsed = urlparse(redirect)
        return (parsed.port or 80, parsed.path or "/")

    # --- credential resolution -------------------------------------------

    def credential(self, provider: str) -> str | None:
        """Return the usable credential: API key, or a fresh OAuth access token.

        For OAuth, transparently refreshes an expired token when a
        ``refresh_token`` is available. Returns ``None`` if nothing is stored.
        """
        spec = self.get_spec(provider)
        if spec is None:
            return None
        # Prefer a connected OAuth account token; otherwise fall back to an API key.
        if spec.supports_oauth:
            token = self._oauth_access_token(provider, spec)
            if token:
                return token
        if spec.supports_api_key:
            return self.secrets.get(spec.key_secret_name or f"{provider}_api_key")
        elif not spec.supports_oauth and spec.method == "oauth":  # oauth-only spec with no embedded client
            return self._oauth_access_token(provider, spec)
        return None

    def has_credential(self, provider: str) -> bool:
        """Presence-only credential check — NEVER refreshes (safe on the loop).

        For ``api_key`` providers, reports whether the vault holds the key. For
        ``oauth`` providers, reports whether a usable stored token exists
        WITHOUT calling :meth:`_oauth_access_token` (i.e. no blocking network
        refresh), treating an OAuth token whose record status is ``needs_auth``
        as unusable while still falling through to an API key if present. Wire
        this into :class:`ProviderManager` as the ``presence_resolver`` so
        availability / health checks stay off the network.
        """
        spec = self.get_spec(provider)
        if spec is None:
            return False
        rec = self._get_record(provider)
        oauth_usable = rec is None or rec.status != "needs_auth"
        if spec.supports_oauth and oauth_usable:
            token = self.secrets.get_oauth(f"{provider}_oauth")
            if token and token.get("access_token"):
                return True
        if spec.supports_api_key:
            return bool(self.secrets.get(spec.key_secret_name or f"{provider}_api_key"))
        if spec.method == "oauth" and oauth_usable:
            token = self.secrets.get_oauth(f"{provider}_oauth")
            return bool(token and token.get("access_token"))
        return False

    def present_providers(self, names: Iterable[str]) -> set[str]:
        """Batched presence-only credential check for *names* in 2 SQL queries
        (1 ``ConnectionRecord`` + 1 ``SecretRecord``), preserving exact
        :meth:`has_credential` semantics including ``needs_auth`` fallback to
        API key, case-insensitive vault fallback, and undecryptable handling.
        Falls back to per-provider :meth:`has_credential` when overridden or
        backed by a non-SQL test double."""
        providers = [p for p in dict.fromkeys(names) if self.get_spec(p) is not None]
        if not providers:
            return set()
        sec = self.secrets
        sec_cls = type(sec)
        sec_dict = getattr(sec, "__dict__", {})
        can_batch = (
            type(self)._get_record is ConnectionRegistry._get_record
            and type(self).has_credential is ConnectionRegistry.has_credential
            and "_get_record" not in self.__dict__
            and "has_credential" not in self.__dict__
            and self.engine is not None
            and getattr(sec, "engine", None) is not None
            and sec_cls.__module__ == "iron_jarvis.secrets.manager"
            and sec_cls.__name__ == "SecretsManager"
            and "get" not in sec_dict
            and "get_oauth" not in sec_dict
            and "_resolve_row" not in sec_dict
            and getattr(sec_cls.get, "__qualname__", "") == "SecretsManager.get"
            and getattr(sec_cls.get_oauth, "__qualname__", "") == "SecretsManager.get_oauth"
        )
        if not can_batch:
            return {p for p in providers if self.has_credential(p)}

        with session_scope(self.engine) as db:
            rec_rows = db.exec(
                select(ConnectionRecord.provider, ConnectionRecord.status).where(
                    ConnectionRecord.provider.in_(providers)
                )
            ).all()
        status_by_provider = {str(p): str(st or "") for p, st in rec_rows}

        candidate_names: set[str] = set()
        for p in providers:
            spec = self._specs[p]
            oauth_usable = status_by_provider.get(p) != "needs_auth"
            if (spec.supports_oauth or spec.method == "oauth") and oauth_usable:
                candidate_names.add(f"{p}_oauth")
            if spec.supports_api_key:
                candidate_names.add(spec.key_secret_name or f"{p}_api_key")
        if not candidate_names:
            return set()

        lower_names = sorted({n.lower() for n in candidate_names})
        stmt = text(
            "SELECT name, enc_value FROM secretrecord "
            "WHERE lower(name) IN :names ORDER BY updated_at DESC"
        ).bindparams(bindparam("names", expanding=True))
        with sec._lock:
            with session_scope(sec.engine) as db:
                secret_rows = db.execute(stmt, {"names": lower_names}).all()
            exact_enc: dict[str, str] = {}
            ci_enc: dict[str, str] = {}
            for sname, enc_val in secret_rows:
                s = str(sname)
                if s not in exact_enc:
                    exact_enc[s] = enc_val
                low = s.lower()
                if low not in ci_enc:
                    ci_enc[low] = enc_val

            plain_cache: dict[str, str | None] = {}

            def _resolve_plain(secret_name: str) -> str | None:
                if secret_name in plain_cache:
                    return plain_cache[secret_name]
                enc = exact_enc.get(secret_name)
                if enc is None and secret_name and not secret_name.startswith("__"):
                    enc = ci_enc.get(secret_name.lower())
                if enc is None:
                    plain_cache[secret_name] = None
                    return None
                try:
                    val = sec._decrypt(enc)
                except Exception:  # noqa: BLE001 — matches SecretsManager.get() on InvalidToken
                    warn = getattr(sec, "_warn_undecryptable_once", None)
                    if callable(warn):
                        warn(secret_name)
                    val = None
                plain_cache[secret_name] = val
                return val

            present: set[str] = set()
            for p in providers:
                spec = self._specs[p]
                oauth_usable = status_by_provider.get(p) != "needs_auth"
                if spec.supports_oauth and oauth_usable:
                    raw = _resolve_plain(f"{p}_oauth")
                    if raw is not None:
                        try:
                            tok = json.loads(raw)
                        except Exception:  # noqa: BLE001
                            tok = None
                        if isinstance(tok, dict) and tok.get("access_token"):
                            present.add(p)
                            continue
                if spec.supports_api_key:
                    key_name = spec.key_secret_name or f"{p}_api_key"
                    if _resolve_plain(key_name):
                        present.add(p)
                        continue
                if not spec.supports_oauth and spec.method == "oauth" and oauth_usable:
                    raw = _resolve_plain(f"{p}_oauth")
                    if raw is not None:
                        try:
                            tok = json.loads(raw)
                        except Exception:  # noqa: BLE001
                            tok = None
                        if isinstance(tok, dict) and tok.get("access_token"):
                            present.add(p)
            return present

    def _oauth_access_token(
        self, provider: str, spec: ConnectionSpec
    ) -> str | None:
        rec = self._get_record(provider)
        if rec is not None and rec.status in ("needs_auth", "disconnected"):
            return None
        secret_name = f"{provider}_oauth"
        token = self.secrets.get_oauth(secret_name)
        if not token:
            return None
        if _is_expired(token):
            if not token.get("refresh_token"):
                return token.get("access_token")
            refresh_lock = self._provider_refresh_lock(provider)
            with refresh_lock:
                # Re-check record status and vault token after acquiring the
                # per-provider lock: a concurrent caller may have already
                # rotated the token (returning fresh without a second HTTP call)
                # or transitioned the connection to needs_auth / disconnected.
                rec = self._get_record(provider)
                if rec is not None and rec.status in ("needs_auth", "disconnected"):
                    return None
                token = self.secrets.get_oauth(secret_name)
                if not token:
                    return None
                if not _is_expired(token):
                    return token.get("access_token")
                if not token.get("refresh_token"):
                    return token.get("access_token")

                attempted_access = token.get("access_token")
                attempted_refresh = token.get("refresh_token")
                attempted_expires = token.get("expires_at")
                app = self._oauth_app(provider) or {}
                http = self._http_factory()
                fresh = None
                last_status: list[int] = []
                last_body: list[object] = []
                refresh_exc: BaseException | None = None

                class _InspectHttp:
                    def post(self, *args, **kwargs):
                        resp = http.post(*args, **kwargs)
                        try:
                            last_status.append(int(getattr(resp, "status_code", 0) or 0))
                        except (TypeError, ValueError):
                            pass
                        try:
                            last_body.append(resp.json())
                        except Exception:  # noqa: BLE001
                            pass
                        return resp

                try:
                    fresh = OAuthClient.refresh(
                        spec,
                        refresh_token=token["refresh_token"],
                        client_id=app.get("client_id") or spec.oauth_client_id,
                        client_secret=app.get("client_secret") or "",
                        http=_InspectHttp(),
                    )
                except Exception as exc:  # noqa: BLE001
                    refresh_exc = exc
                    fresh = None
                finally:
                    _close(http)
                if fresh and not fresh.get("error") and fresh.get("access_token"):
                    merged = {**token, **fresh}
                    # A refresh response often omits the refresh_token — keep the old one.
                    if not merged.get("refresh_token"):
                        merged["refresh_token"] = token.get("refresh_token")
                    merged = self._stamp_expiry(merged, force=True)
                    with self._lock:
                        rec = self._get_record(provider)
                        latest = self.secrets.get_oauth(secret_name)
                        if rec is None or rec.status == "disconnected" or latest is None:
                            return None
                        if (
                            latest.get("access_token") != attempted_access
                            or latest.get("refresh_token") != attempted_refresh
                            or latest.get("expires_at") != attempted_expires
                        ):
                            return latest.get("access_token")
                        self.secrets.set_oauth(secret_name, merged)
                        if rec.status == "needs_auth":
                            self._upsert(provider, status="connected")
                    token = merged
                else:
                    if _is_hard_oauth_refresh_failure(
                        last_status[-1] if last_status else 0,
                        last_body[-1] if last_body else fresh,
                        refresh_exc,
                    ):
                        # Hard auth failure (invalid_grant / HTTP 400 / 401):
                        # verify under self._lock that a concurrent disconnect,
                        # refresh, or reconnect did not delete or update the
                        # stored token before marking needs_auth.
                        with self._lock:
                            rec = self._get_record(provider)
                            latest = self.secrets.get_oauth(secret_name)
                            if rec is None or rec.status == "disconnected" or latest is None:
                                return None
                            if (
                                not _is_expired(latest)
                                or latest.get("access_token") != attempted_access
                                or latest.get("refresh_token") != attempted_refresh
                                or latest.get("expires_at") != attempted_expires
                            ):
                                return latest.get("access_token")
                            self._upsert(provider, status="needs_auth")
                        return None
                    # Transient network/5xx/429 error: keep existing token untouched
                    # without forcing a destructive reconnect, unless disconnected
                    # or replaced while the refresh was in flight.
                    with self._lock:
                        rec = self._get_record(provider)
                        latest = self.secrets.get_oauth(secret_name)
                        if rec is None or rec.status == "disconnected" or latest is None:
                            return None
                        return latest.get("access_token")
        return token.get("access_token")

    # --- test / disconnect ------------------------------------------------

    def test(self, provider: str) -> dict:
        """Probe a connection: ``{ok, detail, kind[, status, via]}``.

        ``detail`` is the probe's own text (unchanged for a headless caller,
        and the Directory's key note reads it); v1.420.0 (C6.6) adds the TYPED
        facts — ``kind`` (``connections.probe.PROBE_KINDS`` plus this
        method's own: unknown, demo, inherited (``via`` = the CLI), own_server,
        not_connected, no_credential), ``status`` for an HTTP answer — which
        the Test route words for a person
        (``daemon/routes/connections.probe_words``)."""
        spec = self.get_spec(provider)
        if spec is None:
            return {"ok": False, "detail": f"unknown provider '{provider}'", "kind": "unknown"}
        if provider == "mock":
            return {
                "ok": True,
                "detail": "The demo model is always ready (it runs on this PC).",
                "kind": "demo",
            }
        record = self._get_record(provider)
        # Pixio's env fallback counts as connected (see status()) — Test must
        # probe the key that's actually in use, not report "not connected".
        env_key = (
            os.environ.get("PIXIO_API_KEY", "").strip() if provider == "pixio" else ""
        )
        if (record is None or record.status != "connected") and not env_key:
            # Inherited (v1.230.0, U5): the status row calls this connected, so
            # Test must not answer "not connected" for the same provider.
            alias = self._inherited(provider)
            if alias:
                return {
                    "ok": True,
                    "detail": (
                        f"{spec.display_name} is served through the logged-in "
                        f"{alias.removesuffix('-cli')} CLI — no API key is stored"
                    ),
                    "kind": "inherited",
                    "via": alias,
                }
            # A keyless model server (v1.354.0, G47): the status row calls it
            # connected, so Test must not answer "not connected" either. No
            # live probe here (the slot has no fixed URL to ask); the row's
            # Verify tools asks the server itself.
            if self._endpoint_answers(provider):
                return {
                    "ok": True,
                    "detail": (
                        f"{spec.display_name} is your own server and needs no key. "
                        "Verify tools on its row asks it now."
                    ),
                    "kind": "own_server",
                }
            has_stale_oauth = bool(
                (spec.supports_oauth or spec.method == "oauth")
                and (self.secrets.get_oauth(f"{provider}_oauth") or {}).get("access_token")
            )
            if record is not None and record.status == "needs_auth" and (
                has_stale_oauth or self.has_credential(provider)
            ):
                return {
                    "ok": False,
                    "detail": (
                        f"{spec.display_name} sign-in expired — "
                        "reconnect it on the Connections page"
                    ),
                    "kind": "refused_key",
                    "status": 401,
                }
            return {
                "ok": False,
                "detail": (
                    f"{spec.display_name} is not connected — "
                    "connect it on the Connections page"
                ),
                "kind": "not_connected",
            }
        cred = self.credential(provider) or env_key
        if not cred:
            refreshed_rec = self._get_record(provider)
            if refreshed_rec is not None and refreshed_rec.status == "needs_auth":
                return {
                    "ok": False,
                    "detail": (
                        f"{spec.display_name} sign-in expired — "
                        "reconnect it on the Connections page"
                    ),
                    "kind": "refused_key",
                    "status": 401,
                }
            return {
                "ok": False,
                "detail": (
                    f"{spec.display_name} has no stored credential — "
                    "reconnect it on the Connections page"
                ),
                "kind": "no_credential",
            }
        # Unwired practice apps never claim a passing check (even offline with
        # no prober attached): credentials stay saved, tools/live check are not
        # wired yet.
        from .probe import UNWIRED_PROVIDERS

        if provider in UNWIRED_PROVIDERS:
            return {
                "ok": False,
                "detail": (
                    f"{provider} credentials are saved, but live check and tools are not wired yet"
                ),
                "kind": "not_wired",
            }
        # Real reachability probe (when wired): actually hit the provider so a
        # bad/expired/revoked credential is caught HERE, not at the first session
        # (where it would silently fall back to mock). Presence-only when no prober.
        if self._prober is not None:
            try:
                raw = self._prober(provider, cred)
                ok, detail = raw
                # v1.420.0 (C6.6): the probe's TYPED facts; a plain pair (an
                # injected prober) is read off the probe module's own words.
                from .probe import kind_of

                facts = raw if getattr(raw, "kind", "") else kind_of(provider, ok, detail)
                out: dict = {"ok": bool(ok), "detail": detail, "kind": facts.kind}
                if facts.status is not None:
                    out["status"] = facts.status
                return out
            except Exception as exc:  # a probe error must never crash Test
                return {
                    "ok": False,
                    "detail": f"{spec.display_name}: probe failed ({exc})",
                    "kind": "unreachable",
                }
        return {"ok": True, "detail": f"{spec.display_name} is connected", "kind": "unchecked"}

    def disconnect(self, provider: str) -> ConnectionRecord:
        """Drop the stored credential and mark the provider disconnected."""
        spec = self._require_spec(provider)
        record = self._get_record(provider)
        # Clear EVERY credential this provider may hold (OAuth token + API key),
        # so a provider connected by either method is fully disconnected.
        names = {
            (record.secret_name if record else "") or "",
            _default_secret_name(spec),
        }
        if spec.supports_oauth:
            names.add(f"{provider}_oauth")
        if spec.supports_api_key:
            names.add(spec.key_secret_name or f"{provider}_api_key")
        with self._lock:  # credential delete + status row commit together
            for name in filter(None, names):
                try:
                    try:
                        self.secrets.delete(name, case_insensitive=True)
                    except TypeError:
                        # Test doubles with a single-arg delete(name) signature.
                        self.secrets.delete(name)
                except Exception:  # deleting an absent secret must not break disconnect
                    pass
            return self._upsert(
                provider,
                method=spec.method,
                status="disconnected",
                account="",
                connected_at=None,
            )

    def purge_app_minted_oauth(
        self, providers: tuple[str, ...] = ("anthropic", "openai")
    ) -> list[str]:
        """Remove any app-minted account-OAuth credential for providers that are
        now API-KEY-ONLY (the app no longer performs their login; the
        subscription is inherited from the CLI). Deletes the ``<provider>_oauth``
        vault secret and, if the connection row was an OAuth login with no API
        key, marks it disconnected. Idempotent — safe to run every boot.
        Returns the providers actually cleaned up."""
        purged: list[str] = []
        with self._lock:
            for provider in providers:
                secret = f"{provider}_oauth"
                try:
                    had_token = bool(self.secrets.get_oauth(secret))
                except Exception:  # noqa: BLE001
                    had_token = False
                try:
                    self.secrets.delete(secret)
                except Exception:  # noqa: BLE001 — absent secret must not break boot
                    pass
                record = self._get_record(provider)
                spec = self._specs.get(provider)
                is_oauth_row = record is not None and (
                    record.method == "oauth" or had_token
                )
                if is_oauth_row:
                    key_present = False
                    if spec is not None and spec.supports_api_key:
                        try:
                            key_present = bool(
                                self.secrets.get(
                                    spec.key_secret_name or f"{provider}_api_key"
                                )
                            )
                        except Exception:  # noqa: BLE001
                            key_present = False
                    if not key_present:
                        self._upsert(
                            provider,
                            method=(spec.method if spec else "api_key"),
                            status="disconnected",
                            account="",
                            connected_at=None,
                        )
                    purged.append(provider)
                elif had_token:
                    purged.append(provider)
        return purged

    # --- internals --------------------------------------------------------

    #: In-flight OAuth states expire / are capped so an unauthenticated drive-by
    #: GET /oauth/{provider}/start cannot grow ``_pending`` without bound.
    _OAUTH_PENDING_TTL = timedelta(minutes=10)
    _OAUTH_PENDING_CAP = 256

    def _prune_pending(self) -> None:
        cutoff = utcnow() - self._OAUTH_PENDING_TTL
        for st in [
            s for s, v in self._pending.items()
            if not v.get("created_at") or v["created_at"] < cutoff
        ]:
            self._pending.pop(st, None)
        if len(self._pending) > self._OAUTH_PENDING_CAP:
            oldest = sorted(
                self._pending.items(), key=lambda kv: kv[1].get("created_at") or utcnow()
            )[: len(self._pending) - self._OAUTH_PENDING_CAP]
            for st, _ in oldest:
                self._pending.pop(st, None)

    def _require_spec(self, provider: str) -> ConnectionSpec:
        spec = self._specs.get(provider)
        if spec is None:
            raise KeyError(f"unknown provider '{provider}'")
        return spec

    def _stamp_expiry(self, token: dict, *, force: bool = False) -> dict:
        """Record an absolute ``expires_at`` from a relative ``expires_in``."""
        expires_in = token.get("expires_in")
        if expires_in and (force or "expires_at" not in token):
            token["expires_at"] = (
                utcnow() + timedelta(seconds=int(expires_in))
            ).isoformat()
        return token

    def _all_records(self) -> dict[str, ConnectionRecord]:
        with session_scope(self.engine) as db:
            rows = list(db.exec(select(ConnectionRecord)).all())
            out: dict[str, ConnectionRecord] = {}
            for row in rows:
                db.expunge(row)
                out[row.provider] = row
            return out

    def _get_record(self, provider: str) -> ConnectionRecord | None:
        with session_scope(self.engine) as db:
            row = db.exec(
                select(ConnectionRecord).where(ConnectionRecord.provider == provider)
            ).first()
            if row is not None:
                db.expunge(row)
            return row

    def _upsert(self, provider: str, **fields) -> ConnectionRecord:
        with session_scope(self.engine) as db:
            row = db.exec(
                select(ConnectionRecord).where(ConnectionRecord.provider == provider)
            ).first()
            if row is None:
                row = ConnectionRecord(provider=provider)
            for key, value in fields.items():
                setattr(row, key, value)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
            return row


# --- module helpers -------------------------------------------------------


def _default_secret_name(spec: ConnectionSpec) -> str:
    if spec.method == "oauth":
        return f"{spec.provider}_oauth"
    return spec.key_secret_name or f"{spec.provider}_api_key"


def _loads_list(raw: str) -> list:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


#: OAuth error codes indicating a permanent/revoked refresh failure that
#: requires user re-authentication rather than a retry.
_HARD_OAUTH_ERRORS = frozenset({
    "invalid_grant",
    "invalid_client",
    "unauthorized_client",
    "invalid_token",
    "access_denied",
    "expired_token",
})


def _is_hard_oauth_refresh_failure(
    status_code: int,
    body: object,
    exc: BaseException | None,
) -> bool:
    """True when an OAuth refresh failed due to a hard auth rejection
    (``invalid_grant``, HTTP 400/401, revoked token) rather than a transient
    network/timeout/5xx/429 blip."""
    if status_code in (429, 500, 502, 503, 504):
        return False
    if status_code in (400, 401):
        return True
    if isinstance(body, dict):
        err = str(body.get("error") or "").strip().lower()
        if err in _HARD_OAUTH_ERRORS:
            return True
    if isinstance(exc, ValueError):
        msg = str(exc).lower()
        if any(code in msg for code in _HARD_OAUTH_ERRORS):
            return True
        if "http 400" in msg or "http 401" in msg:
            return True
    return False


#: Refresh an OAuth token this many seconds BEFORE its hard expiry, to absorb
#: clock skew and avoid a 401 on a request that straddles the expiry boundary.
_EXPIRY_LEEWAY = timedelta(seconds=60)


def _is_expired(token: dict) -> bool:
    exp = token.get("expires_at")
    if not exp:
        return False
    try:
        dt = datetime.fromisoformat(exp)
    except (TypeError, ValueError):
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return utcnow() >= (dt - _EXPIRY_LEEWAY)


def _close(http) -> None:
    close = getattr(http, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # closing a transport must never break the flow
            pass
