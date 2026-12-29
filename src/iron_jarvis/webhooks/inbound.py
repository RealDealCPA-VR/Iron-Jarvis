"""Inbound webhooks — an external POST triggers an internal handler.

Register a slug with a handler ``Callable[[dict], dict]`` (sync or async) and an
optional HMAC secret. ``dispatch`` looks the handler up, verifies the signature
when a secret was configured, then calls the handler and returns its result.

The handler callable lives in memory; ``register`` also persists a
``WebhookRecord`` so the registration survives as a durable row (e.g. for a
``GET /webhooks`` listing) and can be re-armed after a restart via
:meth:`rehydrate`.

The HMAC secret is resolved at use-time. When a ``secret_resolver`` is injected
(``Callable[[str], str | None]``, e.g. ``secrets.get``) the live secret is
looked up from the persisted ``WebhookRecord.secret_name`` (the real vault key),
so verification keeps working after a daemon restart. With no resolver the
legacy in-memory ``_secrets`` dict is used for back-compat.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import Awaitable, Callable, Optional, Union

from sqlalchemy import Engine
from sqlmodel import select

from ..core.db import session_scope
from .models import WebhookRecord
from .security import canonical_bytes, normalize_signature, verify, verify_signed

# A handler may return a dict directly or a coroutine resolving to one.
Handler = Callable[[dict], Union[dict, Awaitable[dict]]]
#: resolves a persisted ``secret_name`` (vault key) to its live secret value.
SecretResolver = Callable[[str], Optional[str]]


class InboundWebhooks:
    #: how long a (slug, signature) pair is remembered for replay rejection;
    #: matches the default freshness window of ``verify_signed``.
    _REPLAY_TTL = 300.0

    def __init__(
        self,
        engine: Engine,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        self.engine = engine
        #: optional vault lookup (e.g. ``secrets.get``); when set, secrets are
        #: resolved from the persisted ``secret_name`` instead of memory.
        self._secret_resolver = secret_resolver
        self._handlers: dict[str, Handler] = {}
        self._secrets: dict[str, str] = {}
        #: short-TTL cache of accepted v2 signatures, keyed "slug:signature".
        self._seen: dict[str, float] = {}

    def _seen_recently(self, key: str) -> bool:
        """True if ``key`` was already accepted; otherwise remember it.

        Expired entries are pruned on access so the cache stays small without a
        background sweeper.
        """
        now = time.monotonic()
        for stale in [k for k, exp in self._seen.items() if exp <= now]:
            del self._seen[stale]
        if key in self._seen:
            return True
        self._seen[key] = now + self._REPLAY_TTL
        return False

    def register(
        self,
        slug: str,
        handler: Handler,
        secret: str | None = None,
        secret_name: str | None = None,
    ) -> str:
        """Register (or replace) the handler for ``slug`` and persist the row.

        ``secret_name`` is the durable vault key persisted on the
        ``WebhookRecord`` so it can be resolved after a restart; pass it whenever
        a secret is configured. ``secret`` is the live secret *value* — kept in
        the in-memory cache for back-compat when no ``secret_resolver`` is
        injected. The persisted ``secret_name`` is the real vault key, never the
        slug.
        """
        # C17-B3 (P0): Scope vault secret_name to webhook-prefixed keys
        # (matching OutboundWebhooks.register / C16-B2), preserving an
        # already-persisted inbound secret_name on update of the same slug.
        if secret_name is not None and secret_name != "":
            from .validate import (
                WEBHOOK_SECRET_NAME_REFUSED,
                is_allowed_webhook_secret_name,
            )

            existing_secret = ""
            with session_scope(self.engine) as db:
                existing_row = db.exec(
                    select(WebhookRecord).where(WebhookRecord.slug == slug)
                ).first()
                if existing_row is not None and existing_row.direction == "inbound":
                    existing_secret = str(existing_row.secret_name or "").strip()
            if not is_allowed_webhook_secret_name(
                secret_name, existing=existing_secret
            ):
                raise ValueError(WEBHOOK_SECRET_NAME_REFUSED)

        # Persist ONLY the caller's validated vault key. Never fall back to
        # persisting an arbitrary slug as a vault secret_name (C17-B3): legacy
        # in-memory callers passing `secret="..."` without `secret_name` stay
        # in `self._secrets[slug]`.
        persisted_secret_name = secret_name or ""

        from sqlalchemy.exc import IntegrityError

        def _apply(row: "WebhookRecord | None", db) -> None:
            if row is None:
                db.add(
                    WebhookRecord(
                        slug=slug,
                        direction="inbound",
                        secret_name=persisted_secret_name,
                        enabled=True,
                    )
                )
            else:
                # C5-A12 (P1): Refuse direction collision matching
                # OutboundWebhooks.register so registering an inbound webhook
                # never overwrites an existing outbound row and leaves stale
                # outbound in-memory state behind.
                if row.direction != "inbound":
                    raise ValueError(
                        f"A send webhook named '{slug}' already exists. "
                        "Remove it first or choose a different name."
                    )
                row.direction = "inbound"
                row.secret_name = persisted_secret_name
                row.enabled = True
                db.add(row)

        with session_scope(self.engine) as db:
            _apply(db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first(), db)
            try:
                db.commit()
            except IntegrityError:  # concurrent first-register of the same slug
                db.rollback()
                _apply(db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first(), db)
                db.commit()
        self._handlers[slug] = handler
        if secret:
            self._secrets[slug] = secret
        else:
            self._secrets.pop(slug, None)
        return slug

    def slugs(self) -> list[str]:
        """The webhooks that answer calls now (a live handler each): a wait
        for a webhook call hears only these (09-c, ``workflows/waits``)."""
        return sorted(self._handlers)

    def unregister(self, slug: str) -> bool:
        """Remove the inbound trigger ``slug``: its live handler, the in-memory
        secret cache entry and the durable row, so a later POST to it answers
        ``unknown_slug`` and a restart does not re-arm it. The vault secret is
        left alone (``secret_name`` may be shared). Returns True when a row was
        removed (v1.292.0, platform-06: a webhook can be deleted)."""
        self._handlers.pop(slug, None)
        self._secrets.pop(slug, None)
        with session_scope(self.engine) as db:
            row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first()
            if row is None:
                return False
            db.delete(row)
            db.commit()
        return True

    def rehydrate(
        self, make_default_handler: Callable[[str], Handler]
    ) -> int:
        """Re-arm in-memory handlers from the durable registry after a restart.

        Loads every enabled inbound ``WebhookRecord`` and registers a handler
        for each slug that has no live handler yet, using
        ``make_default_handler(slug)`` to build it (the daemon supplies a factory
        that emits the ``webhook.received`` event, mirroring
        :class:`~iron_jarvis.webhooks.tools.WebhookAddTool`). Secrets are NOT
        cached here — they are resolved at dispatch time via the injected
        ``secret_resolver`` from each record's persisted ``secret_name``.

        Returns the number of slugs rehydrated.
        """
        with session_scope(self.engine) as db:
            rows = db.exec(
                select(WebhookRecord).where(
                    WebhookRecord.direction == "inbound"
                )
            ).all()
            slugs = [r.slug for r in rows if r.enabled]

        count = 0
        for slug in slugs:
            if slug in self._handlers:
                continue
            self._handlers[slug] = make_default_handler(slug)
            count += 1
        return count

    def _resolve_secret(self, slug: str) -> tuple[bool, str | None]:
        """Return ``(secret_expected, live_secret)`` for ``slug``.

        ``secret_expected`` is True when the webhook was registered with a secret
        (a signature is REQUIRED); ``live_secret`` is the resolved value or None.
        Callers must FAIL CLOSED when a secret is expected but unresolved.

        With a ``secret_resolver`` injected, the persisted ``secret_name`` (vault
        key) is read from the record and resolved through it — so a fresh instance
        after a restart can still verify. Otherwise the legacy in-memory cache
        keyed by slug is used.
        """
        with session_scope(self.engine) as db:
            rec = db.exec(
                select(WebhookRecord).where(WebhookRecord.slug == slug)
            ).first()
            secret_name = rec.secret_name if rec else ""
        if not secret_name:
            if slug in self._secrets:
                return (True, self._secrets[slug])
            return (False, None)
        if self._secret_resolver is None:
            # C21-B6: persisted secret_name with no resolver must fail closed
            # unless an in-memory secret was explicitly registered for this slug.
            if slug in self._secrets:
                return (True, self._secrets[slug])
            return (True, None)
        try:
            return (True, self._secret_resolver(secret_name))
        except Exception:
            # A misconfigured/unavailable vault must not crash dispatch; the
            # secret is expected but unresolved -> the caller rejects (fail closed).
            return (True, None)

    def _lookup_dispatch_state(self, slug: str) -> tuple[bool, bool, str | None]:
        """Return ``(enabled, secret_expected, live_secret)`` for ``slug`` in
        one indexed DB read (C8-B13). Enforces ``WebhookRecord.enabled`` so
        disabled inbound webhooks cannot execute while still in memory."""
        with session_scope(self.engine) as db:
            rec = db.exec(
                select(WebhookRecord).where(WebhookRecord.slug == slug)
            ).first()
            enabled = True if rec is None else bool(rec.enabled)
            secret_name = rec.secret_name if rec else ""
        if not enabled:
            return (False, False, None)
        if not secret_name:
            if slug in self._secrets:
                return (True, True, self._secrets[slug])
            return (True, False, None)
        if self._secret_resolver is None:
            # C21-B6: persisted secret_name with no resolver must fail closed
            # (never treat as unsigned when a secret was configured).
            if slug in self._secrets:
                return (True, True, self._secrets[slug])
            return (True, True, None)
        try:
            return (True, True, self._secret_resolver(secret_name))
        except Exception:
            return (True, True, None)

    async def dispatch(
        self,
        slug: str,
        body: dict,
        raw: bytes | None = None,
        signature: str | None = None,
        timestamp: str | int | None = None,
        *,
        require_secret: bool = False,
    ) -> dict:
        """Verify (if signed) and invoke the handler registered for ``slug``.

        Returns the handler's result on success, or an ``{"ok": False, ...}``
        error dict for an unknown slug or an invalid/missing signature. Those
        dispatch-level refusals also carry ``rejected`` (``unknown_slug`` |
        ``bad_signature`` | ``replayed`` | ``secret_unavailable`` |
        ``unsigned_rejected``) so a route can tell a REFUSED request from a
        handler that merely answered ``ok: False`` (v1.231.0, audit AE15) and
        answer 401/404 + an event.

        When ``timestamp`` is supplied the hardened v2 path is used: the
        signature must cover the timestamp, fall within the freshness window,
        and not have been seen before (replay protection). With no timestamp the
        legacy body-only :func:`verify` path is used so existing callers keep
        working unchanged.

        When ``require_secret=True`` (used by the daemon route whenever daemon
        token auth is enabled and the caller did not present the master bearer
        token), a webhook without a configured HMAC secret is refused fail-closed
        with ``rejected: "unsigned_rejected"``.
        """
        handler = self._handlers.get(slug)
        if handler is None:
            return {"ok": False, "error": f"unknown webhook: {slug}", "rejected": "unknown_slug"}

        enabled, secret_expected, secret = await asyncio.to_thread(
            self._lookup_dispatch_state, slug
        )
        if not enabled:
            return {
                "ok": False,
                "error": f"inbound webhook '{slug}' is disabled",
                "rejected": "disabled",
            }
        if secret:
            payload = raw if raw is not None else canonical_bytes(body)
            if timestamp is not None:
                norm_sig = normalize_signature(signature)
                if not verify_signed(timestamp, payload, secret, norm_sig):
                    return {
                        "ok": False,
                        "error": "invalid webhook signature",
                        "rejected": "bad_signature",
                    }
                if self._seen_recently(f"{slug}:{norm_sig}"):
                    return {
                        "ok": False,
                        "error": "replayed webhook signature",
                        "rejected": "replayed",
                    }
            elif not verify(payload, secret, signature):
                return {
                    "ok": False,
                    "error": "invalid webhook signature",
                    "rejected": "bad_signature",
                }
        elif secret_expected:
            # A secret was configured but can't be resolved (vault outage, or a
            # legacy row that stored the slug instead of the vault key). Reject
            # rather than run the handler on an UNVERIFIED request (fail closed).
            return {
                "ok": False,
                "error": "webhook secret unavailable",
                "rejected": "secret_unavailable",
            }
        elif require_secret:
            # Daemon auth is enabled and caller presented no master bearer token:
            # fail closed on webhooks with no configured HMAC signing secret.
            return {
                "ok": False,
                "error": "webhook requires a configured HMAC secret or bearer token",
                "rejected": "unsigned_rejected",
            }

        result = handler(body)
        if inspect.isawaitable(result):
            result = await result
        return result
