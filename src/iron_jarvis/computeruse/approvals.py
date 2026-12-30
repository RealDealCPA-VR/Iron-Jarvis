"""Approval queue — the human-in-the-loop gate for sensitive actions.

Sensitive or destructive actions (credentials, payment, PII, delete/buy/pay/…)
never run on the model's say-so. The harness creates an :class:`ApprovalRequest`
row here; a human (via the daemon endpoints) approves or denies it, or an
injected ``approval_resolver`` decides synchronously in tests.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import timezone

from sqlalchemy import Engine, update
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from .base import Action
from .models import ApprovalRequest


class ApprovalStateError(ValueError):
    """Raised when an approval transition is invalid for its current status (C17-C4)."""


#: How long an APPROVED but unspent approval stays spendable (v1.237.0).
#:
#: THE BUG THIS CLOSES, driven end to end. Chat builds every ToolContext with
#: ``agent_run_id="chat"`` — one constant for every conversation the user will
#: ever have — and :meth:`ApprovalQueue.approved_unconsumed` matched only on
#: ``run_id`` + the action signature. So a card the user approved and the model
#: never came back for stayed spendable FOREVER: days later, in a completely
#: different conversation, an identical ``browser_click`` on "Delete account"
#: found that row, consumed it, and the click landed with the user shown
#: nothing. Consent to one action had authorised the same action in a
#: conversation that had not happened yet.
#:
#: A bound on an approval's AGE is a policy bound, not a performance threshold:
#: it says how long a human's "yes" means yes, and it is measured against the
#: row's own ``created_at``, never against how long anything took. Fifteen
#: minutes is long enough for the user to read a card, approve it and let the
#: model retry, and short enough that the grant is over when the conversation
#: is. Expiry fails in the SAFE direction — the stale grant is ignored and the
#: user is asked again, which is the one outcome nobody can be harmed by.
APPROVAL_MAX_AGE_S = 15 * 60

#: What stands in for typed text in a stored approval (v1.515.0, second review
#: B5). The same marker ``browser/tools._approval_action`` writes, followed by
#: a short digest of the text.
TYPED_MARKER = "***REDACTED***"


def typed_stand_in(text: str) -> str:
    """The marker plus a short one-way digest of ``text``.

    Specific to the text, so approving one string does not authorise another,
    and readable by nobody. Already-redacted text (the browser tools build
    their own) is returned as it is, so both doors write the same row."""
    raw = str(text or "")
    if raw.startswith(TYPED_MARKER):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"{TYPED_MARKER} (sha256:{digest})"


def stored_action(action: Action) -> Action:
    """The action as it is KEPT: a ``type`` action's text never is.

    v1.515.0 (second review B5). Only typing the policy calls sensitive (a
    password, a card number, personal data) creates an approval row, so a
    plain value here meant exactly the sensitive values were saved, in a table
    that is never pruned and is in every backup. Both :meth:`ApprovalQueue.
    create_request` and :meth:`ApprovalQueue.approved_unconsumed` go through
    this, so a stored approval still matches the same typed text. The live
    call types the value from its own arguments, never from a row."""
    if action.kind != "type" or not action.value:
        return action
    return replace(action, value=typed_stand_in(action.value))


def masked_action_json(action_json: str) -> str:
    """``action_json`` as a screen may show it: the ``value`` of a ``type``
    action masked. For rows kept by a version before :func:`stored_action`."""
    try:
        data = json.loads(action_json or "{}")
    except (TypeError, ValueError):
        return action_json
    if not isinstance(data, dict) or data.get("kind") != "type" or not data.get("value"):
        return action_json
    data["value"] = typed_stand_in(str(data["value"]))
    return json.dumps(data, default=str)


def _normalize_page_binding(page_url: str | None) -> str:
    """Normalize *page_url* to ``scheme://host[:port]/path`` (stripping query
    and fragment) so approvals stay bound to the exact origin+page without
    persisting sensitive query parameters (C22-C7)."""
    raw = str(page_url or "").strip()
    if not raw:
        return ""
    from urllib.parse import urlsplit
    from ..browser import url_host

    cleaned = url_host.clean(raw)
    parsed = url_host.parse(cleaned)
    if parsed.scheme in ("http", "https") and parsed.host and not parsed.bad_port:
        host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
        origin = (
            f"{parsed.scheme}://{host}:{parsed.port}"
            if parsed.port is not None
            else f"{parsed.scheme}://{host}"
        )
        path = urlsplit(cleaned).path or "/"
        return f"{origin}{path}"
    if parsed.scheme == "file":
        path = urlsplit(cleaned).path or "/"
        return f"file://{parsed.host}{path}"
    return cleaned.split("#", 1)[0].split("?", 1)[0]


def _action_signature(action: Action, *, page_url: str = "") -> str:
    """Canonical JSON signature for matching an approval to its action and
    optional page context (C22-C7)."""
    payload = stored_action(action).to_dict()
    bound = _normalize_page_binding(page_url)
    if bound:
        payload["_page_url"] = bound
    return json.dumps(payload, default=str)


class ApprovalQueue:
    """Persistence-backed queue of human-approval requests."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create_request(
        self,
        run_id: str,
        action: Action,
        reason: str,
        *,
        screenshot_b64: str = "",
        page_url: str = "",
    ) -> ApprovalRequest:
        """Create a *pending* approval request for ``action`` and persist it.

        ``screenshot_b64``: what the page looked like at request time, so the
        human approves with eyes on the actual screen. ``page_url`` binds the
        approval to the current page origin+path so it cannot be replayed on
        another site or endpoint (C22-C7)."""
        req = ApprovalRequest(
            run_id=run_id,
            action_json=_action_signature(action, page_url=page_url),
            reason=reason,
            status="pending",
            screenshot_b64=screenshot_b64,
        )
        with session_scope(self.engine) as db:
            db.add(req)
            db.commit()
            db.refresh(req)
        return req

    def _set_status(
        self, request_id: str, status: str, *, expected_from: str | tuple[str, ...]
    ) -> ApprovalRequest | None:
        allowed = (expected_from,) if isinstance(expected_from, str) else tuple(expected_from)
        with session_scope(self.engine) as db:
            res = db.exec(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == request_id)
                .where(ApprovalRequest.status.in_(allowed))  # type: ignore[attr-defined]
                .values(status=status)
            )
            if (res.rowcount or 0) == 0:
                existing = db.get(ApprovalRequest, request_id)
                if existing is None:
                    return None
                raise ApprovalStateError(
                    f"approval {request_id} is already {existing.status!r} "
                    f"and cannot transition to {status!r}"
                )
            db.commit()
            return db.get(ApprovalRequest, request_id)

    def approve(self, request_id: str) -> ApprovalRequest | None:
        return self._set_status(request_id, "approved", expected_from="pending")

    def deny(self, request_id: str) -> ApprovalRequest | None:
        """Deny a pending request or revoke an unconsumed approved request
        (never a consumed or already-denied one)."""
        return self._set_status(request_id, "denied", expected_from=("pending", "approved"))

    def consume(self, request_id: str) -> ApprovalRequest | None:
        """Mark an approval as *consumed* (spent on one action; not replayable)."""
        return self._set_status(request_id, "consumed", expected_from="approved")

    def approved_unconsumed(
        self,
        run_id: str,
        action: Action,
        *,
        max_age_s: float | None = APPROVAL_MAX_AGE_S,
        page_url: str = "",
        reason: str = "",
    ) -> ApprovalRequest | None:
        """Most recent *approved*, not-yet-consumed, UNEXPIRED request for
        ``run_id`` + ``action`` (and ``page_url`` + ``reason`` when supplied).

        The action signature is the same :func:`_action_signature` stored by
        :meth:`create_request`, so a dashboard approval of the FIRST (pending) call
        unblocks the NEXT identical call on the same page/reason (consume-on-use).
        Returns ``None`` when no such approval exists (so a consumed approval or
        an approval from another origin/page/reason can never be replayed, C22-C7).

        ``max_age_s`` (v1.237.0) bounds how old that approval may be — see
        :data:`APPROVAL_MAX_AGE_S` for the conversation-crossing replay it
        closes. ``None`` disables the bound and is for callers that have their
        own scope; nothing in the daemon passes it.

        The age is computed in Python rather than in the WHERE clause because
        SQLite hands these timestamps back without a timezone, and comparing a
        naive column against an aware ``utcnow()`` is exactly the silent
        always-true / always-false comparison an expiry must not have.
        """
        signature = _action_signature(action, page_url=page_url)
        want_reason = str(reason or "").strip().lower()
        with session_scope(self.engine) as db:
            rows = db.exec(
                select(ApprovalRequest)
                .where(ApprovalRequest.run_id == run_id)
                .where(ApprovalRequest.status == "approved")
                .where(ApprovalRequest.action_json == signature)
                .order_by(ApprovalRequest.created_at.desc())
            )
            for req in rows:
                if want_reason and str(req.reason or "").strip().lower() != want_reason:
                    continue
                if max_age_s is None or self._age_s(req) <= float(max_age_s):
                    return req
            return None

    @staticmethod
    def _age_s(req: ApprovalRequest) -> float:
        """Seconds since the request was created, tz-normalised.

        A row read back from SQLite is naive and means UTC; one still attached
        to the session it was created in is aware. Treating a naive stamp as
        local time would make an approval look FRESHER or older by the machine's
        UTC offset, which on a negative offset would extend the grant."""
        created = req.created_at
        if created is None:
            return 0.0
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return (utcnow() - created).total_seconds()

    def get(self, request_id: str) -> ApprovalRequest | None:
        with session_scope(self.engine) as db:
            return db.get(ApprovalRequest, request_id)

    def pending(self) -> list[ApprovalRequest]:
        with session_scope(self.engine) as db:
            rows = db.exec(
                select(ApprovalRequest).where(ApprovalRequest.status == "pending")
            )
            return list(rows)
