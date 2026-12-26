"""Revocable localhost-only scoped external API tokens for ``/mcp`` (v1.806.0).

Stores ONLY token metadata + SHA-256 hex digest in
``<home>/mcp-external-tokens.json`` (atomic writes, restricted file permissions
on POSIX) — NEVER plaintext tokens on disk.

Tokens carry the prefix ``ij_ext_``, resolve in constant time via
:func:`hmac.compare_digest` to a :class:`~iron_jarvis.browser.panetokens.PaneGrant`
whose ``pane_id`` is ``ext:<token_id>``, and strictly whitelist ONLY read/safe
capabilities (``memory``, ``office``, ``workmap``, ``skills``, ``browser``) —
NEVER ``record``, ``work``, ``delegate``, or ``handoff``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..browser.panetokens import PaneGrant

TOKENS_FILENAME = "mcp-external-tokens.json"
TOKEN_PREFIX = "ij_ext_"
PANE_PREFIX = "ext:"
TOKEN_BYTES = 32
MAX_EXTERNAL_TOKENS = 64

#: The ONLY capabilities an external API token may hold.
ALLOWED_CAPABILITIES: frozenset[str] = frozenset(
    {"memory", "office", "workmap", "skills", "browser"}
)
#: Explicitly refused capabilities (app-only or cross-tool delegation).
DISALLOWED_CAPABILITIES: frozenset[str] = frozenset(
    {"record", "work", "delegate", "handoff"}
)

_LOCK = threading.RLock()
#: Pure in-memory metadata cache keyed by ``(str(Path(home)), token_id)``
#: populated strictly by off-loop disk reads/writes so event-loop checks
#: (:func:`is_local_only_cached`, :func:`get_cached_label`) do ZERO disk I/O.
_META_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _utc_iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime:
    try:
        dt = datetime.fromisoformat(str(raw or "").replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return _utc_now()


def _tokens_path(home: Path | str) -> Path:
    return Path(home) / TOKENS_FILENAME


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def external_token_id_of(pane_id: str) -> str:
    """Return the external token id from ``ext:<id>``, or ``""``."""
    text = str(pane_id or "")
    return text[len(PANE_PREFIX) :] if text.startswith(PANE_PREFIX) else ""


def _sync_cache_locked(home: Path | str, rows: list[dict[str, Any]]) -> None:
    home_key = str(Path(home))
    keep_ids: set[str] = set()
    for row in rows:
        tid = str(row.get("id") or "").strip()
        if not tid:
            continue
        keep_ids.add(tid)
        _META_CACHE[(home_key, tid)] = {
            "id": tid,
            "label": str(row.get("label") or ""),
            "local_only": bool(row.get("local_only", True)),
        }
    for k in [k for k in list(_META_CACHE) if k[0] == home_key and k[1] not in keep_ids]:
        _META_CACHE.pop(k, None)


def _read_store(home: Path | str) -> list[dict[str, Any]]:
    path = _tokens_path(home)
    if not path.is_file():
        with _LOCK:
            _sync_cache_locked(home, [])
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(loaded, dict) or not isinstance(loaded.get("tokens"), list):
        return []
    rows = [dict(item) for item in loaded["tokens"] if isinstance(item, dict)]
    with _LOCK:
        _sync_cache_locked(home, rows)
    return rows


def is_local_only_cached(home: Path | str, token_id: str) -> bool:
    """Pure in-memory check (ZERO disk I/O; safe on the asyncio event loop).

    Populated off-loop by :func:`resolve_external_token`, :func:`grant_now`,
    :func:`create_external_token`, and :func:`revoke_external_token`. Fails
    closed (returns ``True``) if metadata is not cached.
    """
    tid = str(token_id or "").strip()
    if not tid or not home:
        return True
    entry = _META_CACHE.get((str(Path(home)), tid))
    if entry is None:
        return True
    return bool(entry.get("local_only", True))


def get_cached_label(home: Path | str, token_id: str) -> str:
    """Pure in-memory label lookup (ZERO disk I/O; safe on the event loop)."""
    tid = str(token_id or "").strip()
    if not tid or not home:
        return ""
    entry = _META_CACHE.get((str(Path(home)), tid))
    return str(entry.get("label") or "") if entry is not None else ""


def _write_store(home: Path | str, rows: list[dict[str, Any]]) -> None:
    path = _tokens_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{TOKENS_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp"
    payload = {"version": 1, "tokens": rows}
    encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(tmp), flags, 0o600)
        try:
            os.write(fd, encoded)
        finally:
            os.close(fd)
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(tmp, path)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _validate_capabilities(capabilities: list[str] | tuple[str, ...]) -> list[str]:
    if not isinstance(capabilities, (list, tuple)) or not capabilities:
        raise ValueError("Choose at least one capability for this API token.")
    clean: list[str] = []
    seen: set[str] = set()
    for raw in capabilities:
        cap = str(raw or "").strip().lower()
        if not cap:
            continue
        if cap in DISALLOWED_CAPABILITIES:
            raise ValueError(
                f"Capability '{cap}' is not allowed for external API tokens. "
                f"Choose from: {', '.join(sorted(ALLOWED_CAPABILITIES))}."
            )
        if cap not in ALLOWED_CAPABILITIES:
            raise ValueError(
                f"Unknown capability '{cap}'. "
                f"Choose from: {', '.join(sorted(ALLOWED_CAPABILITIES))}."
            )
        if cap not in seen:
            seen.add(cap)
            clean.append(cap)
    if not clean:
        raise ValueError("Choose at least one valid capability for this API token.")
    return clean


def create_external_token(
    home: Path | str,
    *,
    label: str,
    capabilities: list[str] | tuple[str, ...],
    local_only: bool = True,
) -> dict[str, Any]:
    """Create a revocable localhost-only external API token.

    Returns the raw ``ij_ext_<random>`` token ONCE beside its metadata; ONLY
    the SHA-256 digest is persisted on disk.
    """
    clean_label = " ".join(str(label or "").split())[:80]
    if not clean_label:
        raise ValueError("A label is required for an external API token.")
    clean_caps = _validate_capabilities(capabilities)

    raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(TOKEN_BYTES)}"
    digest = _sha256_hex(raw_token)
    token_id = f"ext_{secrets.token_hex(6)}"
    created_at = _utc_iso(_utc_now())

    row = {
        "id": token_id,
        "label": clean_label,
        "token_sha256": digest,
        "capabilities": clean_caps,
        "local_only": bool(local_only),
        "created_at": created_at,
    }
    with _LOCK:
        rows = _read_store(home)
        if len(rows) >= MAX_EXTERNAL_TOKENS:
            raise ValueError(f"External API token limit reached ({MAX_EXTERNAL_TOKENS}). Revoke an old token first.")
        rows.append(row)
        _write_store(home, rows)
        _sync_cache_locked(home, rows)

    return {
        "id": token_id,
        "token": raw_token,
        "label": clean_label,
        "capabilities": clean_caps,
        "created_at": created_at,
        "local_only": bool(local_only),
    }


def _grant_from_row(row: dict[str, Any]) -> PaneGrant | None:
    tid = str(row.get("id") or "").strip()
    if not tid:
        return None
    safe_caps = {
        str(c).strip().lower(): True
        for c in (row.get("capabilities") or [])
        if str(c).strip().lower() in ALLOWED_CAPABILITIES
    }
    return PaneGrant(
        pane_id=f"{PANE_PREFIX}{tid}",
        capabilities=MappingProxyType(safe_caps),
        minted_at=_parse_iso(str(row.get("created_at") or "")),
        live=True,
    )


def resolve_external_token(home: Path | str, bearer: str) -> PaneGrant | None:
    """Resolve an ``ij_ext_*`` bearer token in constant time via SHA-256."""
    token = str(bearer or "").strip()
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    candidate = _sha256_hex(token).encode("ascii")
    with _LOCK:
        rows = _read_store(home)
    match: dict[str, Any] | None = None
    for row in rows:
        stored = str(row.get("token_sha256") or "").strip().lower()
        if len(stored) != 64:
            continue
        try:
            stored_b = stored.encode("ascii")
        except UnicodeEncodeError:
            continue
        if hmac.compare_digest(stored_b, candidate):
            match = row
    if match is None:
        return None
    return _grant_from_row(match)


def grant_now(home: Path | str, pane_id: str) -> PaneGrant | None:
    """Re-read a live grant for ``ext:<id>`` (returns None once revoked)."""
    tid = external_token_id_of(pane_id)
    if not tid:
        return None
    with _LOCK:
        rows = _read_store(home)
    for row in rows:
        if str(row.get("id") or "") == tid:
            return _grant_from_row(row)
    return None


def get_token_metadata(home: Path | str, token_id: str) -> dict[str, Any] | None:
    """Return safe public metadata (never digest/secret) for one token id."""
    tid = str(token_id or "").strip()
    if not tid:
        return None
    with _LOCK:
        rows = _read_store(home)
    for row in rows:
        if str(row.get("id") or "") == tid:
            return {
                "id": tid,
                "label": str(row.get("label") or ""),
                "capabilities": [
                    str(c).strip().lower()
                    for c in (row.get("capabilities") or [])
                    if str(c).strip().lower() in ALLOWED_CAPABILITIES
                ],
                "created_at": str(row.get("created_at") or ""),
                "local_only": bool(row.get("local_only", True)),
            }
    return None


def list_external_tokens(home: Path | str) -> list[dict[str, Any]]:
    """List all active external API tokens without exposing secrets or digests."""
    with _LOCK:
        rows = _read_store(home)
    out: list[dict[str, Any]] = []
    for row in rows:
        tid = str(row.get("id") or "").strip()
        if not tid:
            continue
        out.append(
            {
                "id": tid,
                "label": str(row.get("label") or ""),
                "capabilities": [
                    str(c).strip().lower()
                    for c in (row.get("capabilities") or [])
                    if str(c).strip().lower() in ALLOWED_CAPABILITIES
                ],
                "created_at": str(row.get("created_at") or ""),
                "local_only": bool(row.get("local_only", True)),
            }
        )
    return out


def revoke_external_token(home: Path | str, token_id: str) -> bool:
    """Revoke an external API token immediately by id. Returns True if removed."""
    tid = str(token_id or "").strip()
    if not tid:
        return False
    with _LOCK:
        rows = _read_store(home)
        kept = [r for r in rows if str(r.get("id") or "") != tid]
        if len(kept) == len(rows):
            return False
        _write_store(home, kept)
        _sync_cache_locked(home, kept)
        return True


class ExternalTokenStore:
    """Store adapter compatible with ``routes/mcpserver._EitherStore``."""

    def __init__(self, home: Path | str) -> None:
        self.home = Path(home)

    def resolve(self, token: str) -> PaneGrant | None:
        return resolve_external_token(self.home, token)


__all__ = [
    "ALLOWED_CAPABILITIES",
    "DISALLOWED_CAPABILITIES",
    "ExternalTokenStore",
    "MAX_EXTERNAL_TOKENS",
    "PANE_PREFIX",
    "TOKENS_FILENAME",
    "TOKEN_PREFIX",
    "create_external_token",
    "external_token_id_of",
    "get_cached_label",
    "get_token_metadata",
    "grant_now",
    "is_local_only_cached",
    "list_external_tokens",
    "resolve_external_token",
    "revoke_external_token",
]
