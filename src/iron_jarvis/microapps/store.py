"""SQLite persistence and HMAC-SHA256 ephemeral scope tokens for micro-apps.

All database operations take an explicit SQLAlchemy ``Engine`` (ZERO
module-level ``Platform`` or ``Engine`` references) and call ``db.commit()``
on every write after normalizing text through ``core.db.storable_text``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, delete as sa_delete
from sqlmodel import select

from ..core.db import session_scope, storable_text
from ..core.ids import utcnow
from .models import (
    MAX_HTML_BYTES,
    MAX_STATE_BYTES,
    MAX_TITLE_CHARS,
    MAX_VERSIONS,
    MICROAPP_ID_RE,
    MicroAppRecord,
    new_microapp_id,
    parse_state,
    parse_versions,
)

#: Per-process ephemeral signing key (never persisted, never logged).
_SCOPE_SECRET: bytes = secrets.token_bytes(32)

#: Default ephemeral scope token lifetime (1 hour).
DEFAULT_SCOPE_TTL_S = 3600


class MicroAppError(ValueError):
    """Structured error raised by micro-app store, token, bridge, or pin operations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ScopeTokenClaims:
    """Verified claims bound to an ephemeral micro-app scope token."""

    microapp_id: str
    thread_id: str
    project_id: str | None
    workspace: str
    local_only: bool
    exp: int


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def mint_scope_token(
    record: MicroAppRecord,
    *,
    ttl_s: int = DEFAULT_SCOPE_TTL_S,
    now: float | None = None,
    secret: bytes | None = None,
) -> str:
    """Mint an HMAC-SHA256 ephemeral scope token bound to *record*'s security scope."""
    key = _SCOPE_SECRET if secret is None else bytes(secret)
    if len(key) < 16:
        raise MicroAppError("invalid_secret", "Scope token signing key is too short.")
    now_ts = int(time.time() if now is None else now)
    life = max(1, int(ttl_s))
    payload = {
        "microapp_id": str(record.id),
        "thread_id": str(record.thread_id or ""),
        "project_id": record.project_id if record.project_id else None,
        "workspace": str(record.workspace or ""),
        "local_only": bool(record.local_only),
        "exp": now_ts + life,
    }
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64u_encode(raw_json)
    sig = hmac.new(key, payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64u_encode(sig)}"


def verify_scope_token(
    token: Any,
    *,
    expected_microapp_id: str | None = None,
    expected_thread_id: str | None = None,
    now: float | None = None,
    secret: bytes | None = None,
) -> ScopeTokenClaims:
    """Strictly verify an ephemeral scope token, failing closed on any anomaly."""
    if not isinstance(token, str) or not token.strip():
        raise MicroAppError("invalid_token", "Missing micro-app scope token.")
    parts = token.strip().split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise MicroAppError("invalid_token", "Malformed micro-app scope token.")
    payload_b64, sig_b64 = parts
    key = _SCOPE_SECRET if secret is None else bytes(secret)
    try:
        given_sig = _b64u_decode(sig_b64)
    except Exception as exc:  # noqa: BLE001
        raise MicroAppError("invalid_token", "Malformed micro-app scope token signature.") from exc

    expected_sig = hmac.new(key, payload_b64.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(given_sig, expected_sig):
        raise MicroAppError("invalid_token", "Invalid micro-app scope token signature.")

    try:
        payload = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise MicroAppError("invalid_token", "Corrupt micro-app scope token payload.") from exc
    if not isinstance(payload, dict):
        raise MicroAppError("invalid_token", "Invalid micro-app scope token payload.")

    mid = payload.get("microapp_id")
    tid = payload.get("thread_id")
    pid = payload.get("project_id")
    ws = payload.get("workspace")
    lo = payload.get("local_only")
    exp = payload.get("exp")

    if not isinstance(mid, str) or not MICROAPP_ID_RE.fullmatch(mid):
        raise MicroAppError("invalid_token", "Invalid micro-app id in scope token.")
    if not isinstance(tid, str):
        raise MicroAppError("invalid_token", "Invalid thread id in scope token.")
    if pid is not None and not isinstance(pid, str):
        raise MicroAppError("invalid_token", "Invalid project id in scope token.")
    if not isinstance(ws, str):
        raise MicroAppError("invalid_token", "Invalid workspace in scope token.")
    if not isinstance(lo, bool):
        raise MicroAppError("invalid_token", "Invalid local_only flag in scope token.")
    if not isinstance(exp, int) or isinstance(exp, bool):
        raise MicroAppError("invalid_token", "Invalid expiration in scope token.")

    now_ts = int(time.time() if now is None else now)
    if now_ts > exp:
        raise MicroAppError("expired_token", "Micro-app scope token has expired.")
    if expected_microapp_id is not None and mid != expected_microapp_id:
        raise MicroAppError("invalid_token", "Scope token does not match this view.")
    if expected_thread_id is not None and tid != expected_thread_id:
        raise MicroAppError("invalid_token", "Scope token does not match this conversation.")

    return ScopeTokenClaims(
        microapp_id=mid,
        thread_id=tid,
        project_id=pid,
        workspace=ws,
        local_only=lo,
        exp=exp,
    )


def _clean_title(title: Any) -> str:
    text = " ".join(str(title or "").split()).strip()
    if not text:
        text = "Interactive view"
    return str(storable_text(text[:MAX_TITLE_CHARS]))


def _clean_html(html: Any) -> str:
    if not isinstance(html, str):
        raise MicroAppError("invalid_html", "HTML content must be text.")
    cleaned = str(storable_text(html))
    size = len(cleaned.encode("utf-8"))
    if size > MAX_HTML_BYTES:
        raise MicroAppError(
            "too_large",
            f"HTML content exceeds the {MAX_HTML_BYTES // 1024} KB limit ({size} bytes).",
        )
    return cleaned


def _encode_state(state: Any) -> str:
    if not isinstance(state, dict):
        raise MicroAppError("invalid_state", "View state must be a JSON object.")
    try:
        raw = json.dumps(state, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise MicroAppError("invalid_state", f"View state must be valid JSON: {exc}") from exc
    cleaned = str(storable_text(raw))
    size = len(cleaned.encode("utf-8"))
    if size > MAX_STATE_BYTES:
        raise MicroAppError(
            "too_large",
            f"View state exceeds the {MAX_STATE_BYTES // 1024} KB limit ({size} bytes).",
        )
    return cleaned


def _encode_versions(versions: list[dict[str, Any]]) -> str:
    bounded = versions[-MAX_VERSIONS:]
    return str(storable_text(json.dumps(bounded, ensure_ascii=False)))


def ensure_microapp_table(engine: Engine) -> None:
    """Create the ``microapprecord`` table if it does not yet exist."""
    MicroAppRecord.__table__.create(bind=engine, checkfirst=True)  # type: ignore[attr-defined]


def create_microapp(
    engine: Engine,
    *,
    thread_id: str,
    title: str,
    html: str,
    project_id: str | None = None,
    workspace: str = "",
    local_only: bool = False,
    initial_state: dict[str, Any] | None = None,
) -> MicroAppRecord:
    """Create and persist a new :class:`MicroAppRecord` at version 1."""
    clean_html = _clean_html(html)
    clean_title = _clean_title(title)
    clean_state = _encode_state({} if initial_state is None else initial_state)
    now = utcnow()
    snapshot = {
        "version": 1,
        "title": clean_title,
        "html": clean_html,
        "updated_at": now.isoformat(),
    }
    rec = MicroAppRecord(
        id=new_microapp_id(),
        thread_id=str(storable_text(str(thread_id or "").strip()[:120])),
        title=clean_title,
        version=1,
        html=clean_html,
        versions_json=_encode_versions([snapshot]),
        state_json=clean_state,
        project_id=str(storable_text(project_id.strip())) if isinstance(project_id, str) and project_id.strip() else None,
        workspace=str(storable_text(str(workspace or "").strip())),
        local_only=bool(local_only),
        pinned_kit_id=None,
        created_at=now,
        updated_at=now,
    )
    with session_scope(engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec


def get_microapp(engine: Engine, microapp_id: str) -> MicroAppRecord | None:
    """Fetch one :class:`MicroAppRecord` by id, or ``None`` if invalid/missing."""
    if not isinstance(microapp_id, str) or not MICROAPP_ID_RE.fullmatch(microapp_id):
        return None
    with session_scope(engine) as db:
        return db.get(MicroAppRecord, microapp_id)


def list_microapps_for_thread(
    engine: Engine,
    thread_id: str,
    *,
    limit: int = 50,
) -> list[MicroAppRecord]:
    """List micro-apps belonging to *thread_id*, newest updated first."""
    tid = str(thread_id or "").strip()
    if not tid:
        return []
    cap = max(1, min(int(limit), 200))
    with session_scope(engine) as db:
        stmt = (
            select(MicroAppRecord)
            .where(MicroAppRecord.thread_id == tid)
            .order_by(MicroAppRecord.updated_at.desc())  # type: ignore[attr-defined]
            .limit(cap)
        )
        return list(db.exec(stmt).all())


def update_microapp(
    engine: Engine,
    microapp_id: str,
    *,
    html: str | None = None,
    title: str | None = None,
    state_patch: dict[str, Any] | None = None,
) -> MicroAppRecord:
    """Update a micro-app's HTML/title (bumping version & keeping bounded history)
    and/or merge a state patch."""
    if not isinstance(microapp_id, str) or not MICROAPP_ID_RE.fullmatch(microapp_id):
        raise MicroAppError("invalid_id", "Invalid micro-app identifier.")
    if html is None and title is None and state_patch is None:
        raise MicroAppError("empty_update", "Nothing to update.")

    with session_scope(engine) as db:
        rec = db.get(MicroAppRecord, microapp_id)
        if rec is None:
            raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")
        now = utcnow()
        bump_version = False
        if html is not None:
            rec.html = _clean_html(html)
            bump_version = True
        if title is not None:
            rec.title = _clean_title(title)
            bump_version = True
        if bump_version:
            rec.version = int(rec.version) + 1
            snaps = parse_versions(rec)
            snaps.append({
                "version": rec.version,
                "title": rec.title,
                "html": rec.html,
                "updated_at": now.isoformat(),
            })
            rec.versions_json = _encode_versions(snaps)
        if state_patch is not None:
            if not isinstance(state_patch, dict):
                raise MicroAppError("invalid_state", "State patch must be a JSON object.")
            merged = parse_state(rec)
            merged.update(state_patch)
            rec.state_json = _encode_state(merged)
        rec.updated_at = now
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec


def update_microapp_state(
    engine: Engine,
    microapp_id: str,
    patch: dict[str, Any],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Merge (or replace) bounded JSON state on *microapp_id* and return the new state."""
    if not isinstance(microapp_id, str) or not MICROAPP_ID_RE.fullmatch(microapp_id):
        raise MicroAppError("invalid_id", "Invalid micro-app identifier.")
    if not isinstance(patch, dict):
        raise MicroAppError("invalid_state", "State patch must be a JSON object.")
    with session_scope(engine) as db:
        rec = db.get(MicroAppRecord, microapp_id)
        if rec is None:
            raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")
        next_state = dict(patch) if replace else {**parse_state(rec), **patch}
        rec.state_json = _encode_state(next_state)
        rec.updated_at = utcnow()
        db.add(rec)
        db.commit()
        return next_state


def rollback_microapp_version(
    engine: Engine,
    microapp_id: str,
    target_version: int,
) -> MicroAppRecord:
    """Restore *microapp_id* to a previously recorded snapshot version.

    Preserves non-destructive history by appending the restored content as a new
    monotonic version stamped with ``restored_from: target_version``.
    """
    if not isinstance(microapp_id, str) or not MICROAPP_ID_RE.fullmatch(microapp_id):
        raise MicroAppError("invalid_id", "Invalid micro-app identifier.")
    if not isinstance(target_version, int) or isinstance(target_version, bool) or target_version < 1:
        raise MicroAppError("invalid_version", "Version must be a positive integer.")
    with session_scope(engine) as db:
        rec = db.get(MicroAppRecord, microapp_id)
        if rec is None:
            raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")
        snaps = parse_versions(rec)
        match = next((s for s in snaps if s.get("version") == target_version), None)
        if match is None:
            raise MicroAppError(
                "invalid_version",
                f"Version {target_version} is not available in this view's history.",
            )
        now = utcnow()
        rec.title = _clean_title(match.get("title") or rec.title)
        rec.html = _clean_html(match.get("html") or "")
        rec.version = int(rec.version) + 1
        snaps.append({
            "version": rec.version,
            "title": rec.title,
            "html": rec.html,
            "updated_at": now.isoformat(),
            "restored_from": target_version,
        })
        rec.versions_json = _encode_versions(snaps)
        rec.updated_at = now
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec


def set_pinned_kit_id(
    engine: Engine,
    microapp_id: str,
    kit_id: str | None,
) -> MicroAppRecord:
    """Record or clear ``pinned_kit_id`` on *microapp_id*."""
    if not isinstance(microapp_id, str) or not MICROAPP_ID_RE.fullmatch(microapp_id):
        raise MicroAppError("invalid_id", "Invalid micro-app identifier.")
    with session_scope(engine) as db:
        rec = db.get(MicroAppRecord, microapp_id)
        if rec is None:
            raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")
        rec.pinned_kit_id = str(storable_text(kit_id.strip())) if isinstance(kit_id, str) and kit_id.strip() else None
        rec.updated_at = utcnow()
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec


def delete_microapps_for_thread(engine: Engine, thread_id: str) -> int:
    """Delete all micro-app records for *thread_id* and return the removed count."""
    tid = str(thread_id or "").strip()
    if not tid:
        return 0
    with session_scope(engine) as db:
        res = db.execute(sa_delete(MicroAppRecord).where(MicroAppRecord.thread_id == tid))
        db.commit()
        return int(res.rowcount or 0)


__all__ = [
    "DEFAULT_SCOPE_TTL_S",
    "MicroAppError",
    "ScopeTokenClaims",
    "create_microapp",
    "delete_microapps_for_thread",
    "ensure_microapp_table",
    "get_microapp",
    "list_microapps_for_thread",
    "mint_scope_token",
    "rollback_microapp_version",
    "set_pinned_kit_id",
    "update_microapp",
    "update_microapp_state",
    "verify_scope_token",
]
