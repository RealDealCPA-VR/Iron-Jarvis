"""Outbound webhooks — POST a payload to URLs when matching events fire.

Register a slug with a target URL, the event types it cares about, and an
optional HMAC secret. ``on_event`` is meant to be subscribed to the EventBus:
for every enabled outbound webhook whose ``event_types`` include the event's
type, it POSTs the serialized event via the injected ``http_post`` callable,
adding an ``X-IronJarvis-Signature`` header when a secret is configured.

External HTTP is injected (``http_post(url, payload, headers) -> response``) so
the delivery path is fully offline-testable.

The HMAC secret is resolved at delivery-time. When a ``secret_resolver`` is
injected (``Callable[[str], str | None]``, e.g. ``secrets.get``) the live secret
is looked up from each ``WebhookRecord.secret_name`` (the real vault key), so
deliveries stay signed after a daemon restart. With no resolver the legacy
in-memory ``_secrets`` dict is used for back-compat.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from sqlalchemy import Engine
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session as _OrmSession
from sqlalchemy.orm import object_session
from sqlmodel import select

from ..core.db import session_scope
from ..core.events import Event, EventDeliveryWorker, known_event_types
from .models import WebhookRecord
from .security import canonical_bytes, sign
from .validate import assert_safe_webhook_url

HttpPost = Callable[[str, dict, dict], Any]
#: Bounded background queue size for outbound webhook deliveries (P0-6).
MAX_PENDING_DELIVERIES = 256
#: Max persisted last-delivery records and error string length (P1-14).
MAX_DELIVERY_STATUS_ROWS = 256
MAX_DELIVERY_ERROR_CHARS = 400
DELIVERY_STATUS_FILENAME = "webhook-delivery-status.json"
_INLINE_CRED_RX = re.compile(
    r"(?i)(bearer\s+\S+|(?:api[_-]?key|token|secret|password|sig)\s*[:=]\s*[^\s,&;]+|://[^\s/?#\"<>',;()\[\]{}]+@)"
)


def _safe_error_text(exc: BaseException | str) -> str:
    from ..detections.redact import mask as redact_mask

    text = f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc or "")
    text = redact_mask(text)
    text = _INLINE_CRED_RX.sub("[redacted]", text)
    text = " ".join(text.split())
    return text[:MAX_DELIVERY_ERROR_CHARS]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _response_status(response: Any) -> tuple[bool, int | None, str]:
    """Extract ``(ok, status_code, error)`` from an injected or httpx response."""
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and not isinstance(status, bool):
        if status >= 400:
            return False, status, f"HTTP {status}"
        return True, status, ""
    if isinstance(response, dict):
        st = response.get("status_code") or response.get("status")
        code = st if isinstance(st, int) and not isinstance(st, bool) else None
        if response.get("ok") is False or (code is not None and code >= 400):
            err = _safe_error_text(str(response.get("error") or (f"HTTP {code}" if code else "delivery failed")))
            return False, code, err
        return True, code, ""
    return True, None, ""
#: the plain-language refusal for an outbound webhook with no event types
#: (surfaced verbatim by ``POST /webhooks`` and the ``webhook_add`` tool).
EMPTY_EVENT_TYPES = (
    "Pick at least one event type for an outbound webhook, for example "
    "session.completed. With none listed, nothing would ever be sent."
)


def unknown_event_types(event_types: Iterable[Any], known: Iterable[str]) -> list[str]:
    """The listed names Iron Jarvis never publishes (v1.433.0, W1), in the
    order given, each once. Delivery matches a type EXACTLY, so one of these
    would be saved and then never sent anything."""
    have = set(known)
    out: list[str] = []
    for t in event_types:
        name = str(t).strip()
        if name and name not in have and name not in out:
            out.append(name)
    return out


#: the words people use for the end of an event name, mapped to Iron Jarvis's
#: own ("workflow.finished" → workflow.completed) for the refusal's suggestion.
_SAME_WORDS = {
    "finished": "completed",
    "done": "completed",
    "complete": "completed",
    "ended": "completed",
    "start": "started",
    "began": "started",
    "new": "created",
}


def unknown_event_types_sentence(bad: list[str], known: Iterable[str]) -> str:
    """ONE plain sentence for a refused list, naming the closest real names
    (v1.433.0, W1). Shown by ``POST /webhooks``, ``webhook_add`` and
    ``webhook_update``."""
    import difflib

    pool = sorted(set(known))
    shown = [b if len(b) <= 60 else b[:57] + "…" for b in bad[:5]]
    names = " or ".join(f"“{b}”" for b in shown)
    noun = "an event called" if len(bad) == 1 else "events called"
    them = "it" if len(bad) == 1 else "them"
    close: list[str] = []
    for b in bad[:5]:
        # A word people use for the one Iron Jarvis uses ("finished" for
        # "completed") first; then names that are spelt alike.
        family, _, tail = b.partition(".")
        same = f"{family}.{_SAME_WORDS.get(tail, tail)}"
        tries = ([same] if same != b and same in pool else []) + difflib.get_close_matches(
            b, pool, n=2, cutoff=0.6
        )
        for c in tries:
            if c not in close:
                close.append(c)
    tip = (
        f"Did you mean {' or '.join(close[:3])}?"
        if close
        else "Use names like session.completed or workflow.completed."
    )
    return f"Iron Jarvis never sends {noun} {names}, so this webhook would never receive {them}. {tip}"
#: resolves a persisted ``secret_name`` (vault key) to its live secret value.
SecretResolver = Callable[[str], Optional[str]]


# --------------------------------------------------------------------------- #
# The subscription index's invalidation (v1.311.0).
# --------------------------------------------------------------------------- #
# `on_event` runs for EVERY event the daemon publishes (3-5 per agent step) and
# used to open a session, SELECT every outbound row and serialise the event
# before checking whether any webhook wanted that type — on a default install,
# which has none. It now answers from an in-memory index, and the index must
# never outlive the rows it was read from. So it is keyed to a process-wide
# GENERATION that ANY ORM write to `WebhookRecord` bumps — not only this
# class's own methods: `InboundWebhooks.register` writes the same table, and a
# route or an import may too (verifier adjustment). Two bumps per write:
#
# * at FLUSH (mapper after_insert/update/delete), so a reader that starts after
#   the write is visible to its own session rebuilds; and
# * at COMMIT (the session was marked at flush), because a reader on ANOTHER
#   thread that rebuilt between the flush and the commit read the OLD committed
#   rows under the NEW generation — the commit-time bump makes its next event
#   rebuild again. A reader captures the generation BEFORE it queries.
#
# Bulk ORM statements (`session.execute(update(WebhookRecord)…)`) mark the
# session through `do_orm_execute`. A write that bypasses the ORM entirely (a
# restored database file, an sqlite3 shell) is caught by INDEX_MAX_AGE_S.
_GEN_LOCK = threading.Lock()
_GENERATION = 0
_DIRTY_KEY = "ij_webhook_index_dirty"
#: Safety net for writes no ORM listener can see: the index is re-read at
#: least this often (one cheap query per minute at most, never per event).
INDEX_MAX_AGE_S = 60.0


def _bump_generation() -> None:
    global _GENERATION
    with _GEN_LOCK:
        _GENERATION += 1


def _index_generation() -> int:
    with _GEN_LOCK:
        return _GENERATION


def _on_row_write(_mapper: Any, _connection: Any, target: Any) -> None:
    _bump_generation()
    try:
        sess = object_session(target)
        if sess is not None:
            sess.info[_DIRTY_KEY] = True
    except Exception:  # noqa: BLE001 — invalidation bookkeeping never fails a write
        pass


def _on_orm_execute(state: Any) -> None:
    try:
        if not (state.is_update or state.is_delete or state.is_insert):
            return
        mapper = state.bind_mapper
        if mapper is not None and mapper.class_ is WebhookRecord:
            _bump_generation()
            state.session.info[_DIRTY_KEY] = True
    except Exception:  # noqa: BLE001
        pass


def _on_commit(session: Any) -> None:
    if session.info.pop(_DIRTY_KEY, False):
        _bump_generation()


for _evt in ("after_insert", "after_update", "after_delete"):
    sa_event.listen(WebhookRecord, _evt, _on_row_write)
sa_event.listen(_OrmSession, "do_orm_execute", _on_orm_execute)
sa_event.listen(_OrmSession, "after_commit", _on_commit)


class OutboundWebhooks:
    def __init__(
        self,
        engine: Engine,
        http_post: HttpPost,
        *,
        allow_internal: bool = False,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        self.engine = engine
        self.http_post = http_post
        #: when False (default) outbound targets resolving to private/loopback/
        #: link-local/etc. addresses are refused (SSRF defense).
        self.allow_internal = allow_internal
        #: optional vault lookup (e.g. ``secrets.get``); when set, secrets are
        #: resolved from the persisted ``secret_name`` instead of memory.
        self._secret_resolver = secret_resolver
        self._secrets: dict[str, str] = {}
        #: (generation, read_at, {event_type: [enabled outbound rows]}) — see
        #: the invalidation note above. None until the first read.
        self._index: "tuple[int, float, dict[str, list[WebhookRecord]]] | None" = None
        self._index_lock = threading.Lock()
        #: v1.433.0 (W1): event names THIS install publishes beyond
        #: ``known_event_types()`` — a schedule of kind "event" publishes a
        #: name of the user's own. Set by ``build_platform`` (reads the
        #: scheduler); None = the built-in names only. Never trusted to work:
        #: a raise reads as no extra names.
        self.extra_event_types: "Callable[[], Iterable[str]] | None" = None
        #: Bounded background worker used when dispatched from EventBus (P0-6)
        #: so slow DNS / HTTP timeouts never stall ``EventBus.publish()``.
        self._worker = EventDeliveryWorker(
            name="ij-webhook-delivery",
            maxsize=MAX_PENDING_DELIVERIES,
        )
        #: Optional pooled HTTP client owned by this instance (closed on close()).
        self._owned_http: Any = None
        #: Bounded last-delivery status per slug (in-memory + atomic JSON sidecar).
        self._status_lock = threading.Lock()
        self._last_deliveries: dict[str, dict[str, Any]] = {}
        self._status_loaded = False

    def _status_file_path(self) -> Path | None:
        try:
            db_path = getattr(getattr(self.engine, "url", None), "database", None)
            if db_path and str(db_path) != ":memory:":
                p = Path(str(db_path))
                if p.parent.exists():
                    return p.parent / DELIVERY_STATUS_FILENAME
        except Exception:  # noqa: BLE001
            pass
        return None

    def _load_statuses_locked(self) -> None:
        if self._status_loaded:
            return
        self._status_loaded = True
        path = self._status_file_path()
        if path is None or not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        entries = raw.get("deliveries") if isinstance(raw, dict) else None
        if isinstance(entries, dict):
            for slug, info in list(entries.items())[:MAX_DELIVERY_STATUS_ROWS]:
                if isinstance(slug, str) and isinstance(info, dict):
                    self._last_deliveries.setdefault(slug, dict(info))

    def _persist_statuses_locked(self) -> None:
        path = self._status_file_path()
        if path is None:
            return
        while len(self._last_deliveries) > MAX_DELIVERY_STATUS_ROWS:
            oldest = next(iter(self._last_deliveries))
            self._last_deliveries.pop(oldest, None)
        tmp = path.parent / f".{DELIVERY_STATUS_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp"
        payload = {"version": 1, "deliveries": self._last_deliveries}
        try:
            tmp.write_bytes((json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
            os.replace(tmp, path)
        except OSError:
            pass
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _record_delivery(
        self,
        slug: str,
        *,
        ok: bool,
        event_type: str,
        signed: bool,
        status_code: int | None = None,
        error: str = "",
        blocked: bool = False,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "at": _utc_iso(),
            "event_type": str(event_type or ""),
            "ok": bool(ok),
            "signed": bool(signed),
            "status_code": status_code,
            "blocked": bool(blocked),
            "error": _safe_error_text(error) if error else "",
        }
        with self._status_lock:
            self._load_statuses_locked()
            self._last_deliveries.pop(slug, None)
            self._last_deliveries[slug] = entry
            self._persist_statuses_locked()
        return dict(entry)

    def last_delivery(self, slug: str) -> dict[str, Any] | None:
        """Return the bounded last delivery status/error for ``slug``, or None."""
        with self._status_lock:
            self._load_statuses_locked()
            found = self._last_deliveries.get(str(slug or ""))
            return dict(found) if isinstance(found, dict) else None

    def delivery_statuses(self) -> dict[str, dict[str, Any]]:
        """Return a shallow copy of all persisted bounded last-delivery statuses."""
        with self._status_lock:
            self._load_statuses_locked()
            return {k: dict(v) for k, v in self._last_deliveries.items()}

    def known_types(self) -> frozenset[str]:
        """Every name a webhook here may subscribe to (v1.433.0, W1)."""
        extra: list[str] = []
        fn = getattr(self, "extra_event_types", None)
        if fn is not None:
            try:
                extra = [str(x).strip() for x in fn() if str(x).strip()]
            except Exception:  # noqa: BLE001 — a scheduler read never blocks a save
                extra = []
        return known_event_types() | frozenset(extra)

    def warm(self) -> None:
        """Read the subscription index now (boot), so the first event does not
        pay for it. Never raises — an unreadable table is re-tried lazily."""
        try:
            self._subscribers()
        except Exception:  # noqa: BLE001
            self._index = None

    def _subscribers(self) -> "dict[str, list[WebhookRecord]]":
        """``{event_type: [enabled outbound rows]}``, re-read only when a
        ``WebhookRecord`` write bumped the generation (or the safety-net age
        passed). Disabled rows are left out here, exactly as ``on_event``
        always skipped them."""
        gen = _index_generation()
        now = time.monotonic()
        cached = self._index
        if cached is not None and cached[0] == gen and now - cached[1] < INDEX_MAX_AGE_S:
            return cached[2]
        with self._index_lock:
            cached = self._index
            gen = _index_generation()  # captured BEFORE the read (see the note above)
            if cached is not None and cached[0] == gen and now - cached[1] < INDEX_MAX_AGE_S:
                return cached[2]
            with session_scope(self.engine) as db:
                records = db.exec(
                    select(WebhookRecord).where(WebhookRecord.direction == "outbound")
                ).all()
            index: dict[str, list[WebhookRecord]] = {}
            for rec in records:
                if not rec.enabled:
                    continue
                try:
                    types = json.loads(rec.event_types_json)
                except (json.JSONDecodeError, TypeError):
                    types = []
                # ONE entry per (type, record) — a row that lists a type twice
                # is still one subscription, and must get one POST, as before
                # the index (v1.311.0 review).
                for t in dict.fromkeys(str(x) for x in (types if isinstance(types, list) else [])):
                    index.setdefault(t, []).append(rec)
            self._index = (gen, time.monotonic(), index)
            return index

    def subscribed_to(self, event_types: "Iterable[str]") -> list[str]:
        """The slugs of the enabled outbound webhooks that would hear of any
        of ``event_types`` (each once, in the order first met). BLOCKING on a
        cold index. Never raises (an unreadable table answers none)."""
        try:
            index = self._subscribers()
        except Exception:  # noqa: BLE001
            return []
        out: list[str] = []
        for t in event_types:
            for rec in index.get(str(t)) or ():
                if rec.slug not in out:
                    out.append(rec.slug)
        return out

    def register(
        self,
        slug: str,
        url: str,
        event_types: list[str],
        secret: str | None = None,
        secret_name: str | None = None,
    ) -> str:
        """Register (or update) an outbound delivery and persist its row.

        ``secret_name`` is the durable vault key persisted on the
        ``WebhookRecord`` (the real key, never the slug) so it can be resolved
        after a restart; pass it whenever a secret is configured. ``secret`` is
        the live secret *value* — kept in the in-memory cache for back-compat
        when no ``secret_resolver`` is injected.

        Raises ``ValueError`` (before persisting anything) if ``url`` is unsafe
        to deliver to -- e.g. a non-http(s) scheme or a host resolving to an
        internal/loopback/metadata address while ``allow_internal`` is False --
        or if ``event_types`` is empty: ``on_event`` delivers only when the
        event's type is IN the list, so an empty list would match nothing and
        the webhook would silently receive no events (v1.292.0, platform-06).
        v1.433.0 (W1): or if it names a type Iron Jarvis never publishes
        (:meth:`known_types`) — matching is exact, so a misspelt name saved
        fine and then never fired. Names are saved trimmed.
        """
        event_types = [str(t).strip() for t in event_types if str(t).strip()]
        if not event_types:
            raise ValueError(EMPTY_EVENT_TYPES)
        known = self.known_types()
        bad = unknown_event_types(event_types, known)
        if bad:
            raise ValueError(unknown_event_types_sentence(bad, known))
        assert_safe_webhook_url(url, allow_internal=self.allow_internal)

        # C16-B2 (P0) / C19-B1 (P0): Belt-and-suspenders scoping of vault
        # secret_name on outbound registration (preserves already-persisted
        # outbound secret_name on update of the same slug, and never persists
        # a bare slug as a vault key).
        from .validate import (
            WEBHOOK_SECRET_NAME_REFUSED,
            is_allowed_webhook_secret_name,
        )

        if secret_name is not None and secret_name != "":
            persisted_secret_name = secret_name
        elif secret:
            persisted_secret_name = f"webhook_{slug}"
        else:
            persisted_secret_name = ""

        if persisted_secret_name != "":
            existing_secret = ""
            with session_scope(self.engine) as db:
                existing_row = db.exec(
                    select(WebhookRecord).where(WebhookRecord.slug == slug)
                ).first()
                if existing_row is not None and existing_row.direction == "outbound":
                    existing_secret = str(existing_row.secret_name or "").strip()
            if not is_allowed_webhook_secret_name(
                persisted_secret_name, existing=existing_secret
            ):
                raise ValueError(WEBHOOK_SECRET_NAME_REFUSED)

        types_json = json.dumps(list(event_types))
        from sqlalchemy.exc import IntegrityError

        def _apply(row: "WebhookRecord | None", db) -> None:
            if row is None:
                db.add(
                    WebhookRecord(
                        slug=slug,
                        direction="outbound",
                        target_url=url,
                        event_types_json=types_json,
                        secret_name=persisted_secret_name,
                        enabled=True,
                    )
                )
            else:
                # C4-A12 (P2): Refuse direction collision so registering an
                # outbound webhook never overwrites an existing inbound row and
                # leaves an orphaned live inbound handler in memory.
                if row.direction != "outbound":
                    raise ValueError(
                        f"A receive webhook named '{slug}' already exists. "
                        "Remove it first or choose a different name."
                    )
                row.direction = "outbound"
                row.target_url = url
                row.event_types_json = types_json
                row.secret_name = persisted_secret_name
                db.add(row)

        with session_scope(self.engine) as db:
            _apply(db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first(), db)
            try:
                db.commit()
            except IntegrityError:  # concurrent first-register of the same slug
                db.rollback()
                _apply(db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first(), db)
                db.commit()
        if secret:
            self._secrets[slug] = secret
        else:
            self._secrets.pop(slug, None)
        return slug

    def unregister(self, slug: str) -> bool:
        """Remove the outbound delivery ``slug``: its durable row and the
        in-memory secret cache entry. The vault secret itself is left alone --
        ``secret_name`` may be shared with another webhook. Returns True when a
        row was removed (v1.292.0, platform-06: a webhook can be deleted)."""
        self._secrets.pop(slug, None)
        with self._status_lock:
            self._load_statuses_locked()
            if slug in self._last_deliveries:
                self._last_deliveries.pop(slug, None)
                self._persist_statuses_locked()
        with session_scope(self.engine) as db:
            row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first()
            if row is None:
                return False
            db.delete(row)
            db.commit()
        return True

    def _resolve_secret_checked(self, rec: WebhookRecord) -> tuple[bool, str | None]:
        """Return ``(secret_expected, live_secret)`` for ``rec``.

        Fails CLOSED: when ``rec.secret_name`` is configured (a signing secret
        is expected), a missing or raising vault lookup returns ``(True, None)``
        so delivery is REFUSED rather than silently degraded to unsigned.
        """
        if self._secret_resolver is None:
            secret = self._secrets.get(rec.slug)
            if secret:
                return (True, secret)
            if rec.secret_name:
                return (True, None)
            return (False, None)
        if not rec.secret_name:
            return (False, None)
        try:
            resolved = self._secret_resolver(rec.secret_name)
        except Exception:
            return (True, None)
        if not resolved:
            return (True, None)
        return (True, str(resolved))

    def _resolve_secret(self, rec: WebhookRecord) -> str | None:
        """Return the live HMAC secret for ``rec`` (or ``None`` if unsigned/unavailable)."""
        _expected, secret = self._resolve_secret_checked(rec)
        return secret

    def _deliver_one(
        self,
        rec: WebhookRecord,
        payload: dict[str, Any],
        body_bytes: bytes,
        event_type: str,
    ) -> dict[str, Any]:
        """Deliver one event to one subscriber with fail-closed signing, SSRF
        re-validation, exception isolation, and bounded status persistence."""
        headers: dict[str, str] = {}
        secret_expected, secret = self._resolve_secret_checked(rec)
        if secret_expected and not secret:
            err = "webhook signing secret unavailable (refused unsigned delivery)"
            self._record_delivery(
                rec.slug,
                ok=False,
                event_type=event_type,
                signed=False,
                error=err,
                blocked=True,
            )
            return {
                "slug": rec.slug,
                "url": _safe_error_text(rec.target_url),
                "signed": False,
                "ok": False,
                "failed": True,
                "blocked": True,
                "error": err,
            }
        if secret:
            headers["X-IronJarvis-Signature"] = sign(body_bytes, secret)

        # Re-validate at delivery time (the persisted row, or the DNS it
        # resolves to, may have changed since registration) to defeat DNS
        # rebinding. A blocked target is skipped, not POSTed.
        try:
            assert_safe_webhook_url(
                rec.target_url, allow_internal=self.allow_internal
            )
        except ValueError as exc:
            err = _safe_error_text(exc)
            self._record_delivery(
                rec.slug,
                ok=False,
                event_type=event_type,
                signed=bool(secret),
                error=err,
                blocked=True,
            )
            return {
                "slug": rec.slug,
                "url": _safe_error_text(rec.target_url),
                "signed": bool(secret),
                "ok": False,
                "blocked": True,
                "error": err,
            }

        try:
            response = self.http_post(rec.target_url, payload, headers)
        except Exception as exc:  # noqa: BLE001 — isolate per-subscriber transport faults
            err = _safe_error_text(exc)
            self._record_delivery(
                rec.slug,
                ok=False,
                event_type=event_type,
                signed=bool(secret),
                error=err,
            )
            return {
                "slug": rec.slug,
                "url": _safe_error_text(rec.target_url),
                "signed": bool(secret),
                "ok": False,
                "failed": True,
                "error": err,
            }

        ok, status_code, resp_err = _response_status(response)
        self._record_delivery(
            rec.slug,
            ok=ok,
            event_type=event_type,
            signed=bool(secret),
            status_code=status_code,
            error=resp_err,
        )
        descriptor: dict[str, Any] = {
            "slug": rec.slug,
            "url": _safe_error_text(rec.target_url),
            "signed": bool(secret),
            "ok": ok,
            "response": response,
        }
        if status_code is not None:
            descriptor["status_code"] = status_code
        if resp_err:
            descriptor["error"] = resp_err
        return descriptor

    def test_delivery(self, slug: str) -> dict[str, Any]:
        """Send one synthetic ``webhook.test`` event to outbound webhook ``slug``.

        Raises ``KeyError`` if ``slug`` is not a registered outbound webhook.
        Enforces fail-closed HMAC signing, delivery-time SSRF validation,
        per-subscriber exception isolation, and persists bounded status.
        """
        with session_scope(self.engine) as db:
            rec = db.exec(
                select(WebhookRecord).where(
                    WebhookRecord.slug == slug,
                    WebhookRecord.direction == "outbound",
                )
            ).first()
        if rec is None:
            raise KeyError(slug)
        evt = Event(
            type="webhook.test",
            payload={
                "slug": slug,
                "test": True,
                "message": "Iron Jarvis outbound webhook test delivery",
            },
        )
        payload = evt.to_dict()
        body_bytes = canonical_bytes(payload)
        return self._deliver_one(rec, payload, body_bytes, evt.type)

    def on_event(self, event: Event) -> list[dict[str, Any]]:
        """POST the event to every enabled outbound webhook that matches.

        Reads the durable registry (so a disabled row is skipped), resolves the
        live secret (via the injected resolver from the persisted ``secret_name``
        or the in-memory cache; failing closed if a configured secret cannot
        be resolved), signs the body when present, isolates exceptions per
        subscriber, persists bounded last delivery status, and returns one
        delivery descriptor per webhook fired.
        """
        # v1.311.0: the in-memory index answers "does any webhook want this
        # type?" BEFORE anything is serialised or queried — the common answer
        # (no outbound webhook at all, or none for this type) costs a dict
        # lookup instead of a session, a SELECT and canonical JSON per event.
        records = list(self._subscribers().get(event.type) or ())
        if not records:
            return []
        # LOCAL ONLY (v1.502.0, north-star 2.6): an event for Local only work
        # (the bus's stamp, the session row, the saved chat) never reaches an
        # address outside this PC. Skipped, and the descriptor says why.
        from ..core.events import event_is_local_only

        if event_is_local_only(event, self.engine):
            return [
                {"slug": rec.slug, "url": rec.target_url, "skipped": "local_only"}
                for rec in records
            ]
        # A REHEARSAL (leap 06-a) changed nothing, so no other app hears of
        # its run: its report lists the webhook instead
        # (``tools/rehearsal_runs.start``, the ``outbound_webhook`` row).
        from ..tools.rehearsal import event_is_rehearsal

        if event_is_rehearsal(event, self.engine):
            return [
                {"slug": rec.slug, "url": rec.target_url, "skipped": "rehearsal"}
                for rec in records
            ]
        payload = event.to_dict()
        body_bytes = canonical_bytes(payload)

        deliveries: list[dict[str, Any]] = []
        for rec in records:
            deliveries.append(self._deliver_one(rec, payload, body_bytes, event.type))
        return deliveries

    def enqueue_event(self, event: Event) -> bool:
        """Non-blocking EventBus entry point (P0-6 / DC-P0-1): evaluates
        subscription, local-only, and rehearsal checks synchronously BEFORE
        handing external HTTP delivery (with delivery-time SSRF DNS-rebinding
        validation inside ``on_event``) to the bounded background worker.

        Returns ``True`` when queued for delivery, ``False`` when skipped or
        after shutdown.
        """
        if not self._subscribers().get(event.type):
            return False
        from ..core.events import event_is_local_only
        from ..tools.rehearsal import event_is_rehearsal

        if event_is_local_only(event, self.engine):
            return False
        if event_is_rehearsal(event, self.engine):
            return False
        return self._worker.submit(lambda: self.on_event(event))

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait for all queued background webhook deliveries to complete."""
        return self._worker.flush(timeout=timeout)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush queued deliveries, stop the background worker, and close any
        owned pooled HTTP client."""
        drained = self._worker.close(timeout=timeout)
        client = self._owned_http
        self._owned_http = None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001 — close never raises
                pass
        return drained

    shutdown = close


# Tell EventBus to route ``event_bus.add_handler(outbound.on_event)`` through
# the non-blocking ``enqueue_event`` worker while keeping direct calls to
# ``outbound.on_event(event)`` synchronous.
OutboundWebhooks.on_event._eventbus_async_method = "enqueue_event"  # type: ignore[attr-defined]
