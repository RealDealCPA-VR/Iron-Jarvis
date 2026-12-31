"""Unified scrubbed fault ledger & diagnostics bundle builder (Track 0).

Design invariants:
* **Zero module-level Platform/Engine globals:** Every function accepts an
  explicit ``Engine`` (or ``platform``) argument.
* **Zero eager cross-area imports from ``core``:** ``detections.redact`` and
  ``workmap.clients.store`` are lazy-imported so ``core`` keeps zero load-time
  dependencies on outer areas (pinned by ``tests/test_dep_graph.py``).
* **Scrubbed at write AND export:** Secrets (including JSON OAuth payloads),
  auth tokens, query credentials, confirmed & waiting client names/aliases, and
  local PC paths (forward/backslash, quoted or with spaces) are redacted before
  writing to SQLite and re-scrubbed when building any copy-ready problem bundle.
* **Bounded storage:** Deduplicated by fingerprint and capped at
  :data:`MAX_FAULT_ROWS` (evicting oldest resolved rows first, never evicting
  the just-written row).
* **Never crashes callers:** Recording faults is defensive and swallows DB/IO
  failures cleanly so observability never masks real work.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from .db import session_scope, storable_text
from .ids import utcnow
from .models import EventRecord, FaultRecord
from .trace import get_trace_id, sanitize_trace_id

MAX_FAULT_ROWS = 200
MAX_SUMMARY_CHARS = 300
MAX_LOCATION_CHARS = 180
MAX_DETAILS_BYTES = 4096

_SUBSYSTEM_PREFIXES: tuple[tuple[str, str], ...] = (
    ("/chat", "chat"),
    ("/plugins", "plugins"),
    ("/mcp", "extensions"),
    ("/connectors", "connections"),
    ("/integrations", "connections"),
    ("/documents", "documents"),
    ("/build", "build"),
    ("/terminals", "build"),
    ("/sessions", "agents"),
    ("/agents", "agents"),
    ("/assignments", "agents"),
    ("/workflows", "automations"),
    ("/schedules", "automations"),
    ("/reflex", "automations"),
    ("/sentinels", "automations"),
    ("/goals", "automations"),
    ("/memory", "memory"),
    ("/ltm", "memory"),
    ("/clients", "clients"),
    ("/projects", "projects"),
    ("/browser", "browser"),
    ("/computeruse", "browser"),
    ("/comm", "messaging"),
    ("/peers", "peers"),
    ("/phone", "phone"),
    ("/settings", "settings"),
    ("/diagnostics", "diagnostics"),
    ("/maintenance", "maintenance"),
)

# Quoted paths (may contain arbitrary spaces): Windows drive/UNC or POSIX home.
_QUOTED_PATH_RX = re.compile(
    r"""(?P<q>["'`])(?:[A-Za-z]:[/\\]|\\\\[A-Za-z0-9_.-]+\\|/Users/|/home/|/root/|/var/folders/)[^"'`\r\n]+(?P=q)"""
)
# Unquoted paths: linear-time match supporting forward/backslash Windows paths,
# UNC paths, POSIX home paths, and multi-word folders containing spaces when
# continued by a slash/backslash segment or trailing file extension.
_PATH_TOKEN = r"[^\s'\"`,;)}\]<>|]"
_PATH_WORD = r"[^\s'\"`,;)}\]<>|/\\]"
_UNQUOTED_WIN_PATH_RX = re.compile(
    rf"(?<![A-Za-z0-9_])(?:[A-Za-z]:[/\\]|\\\\[A-Za-z0-9_.-]+\\){_PATH_TOKEN}*"
    rf"(?:(?:[ ]{_PATH_WORD}+){{0,4}}[ ]{_PATH_WORD}*[/\\]{_PATH_TOKEN}*)*"
    rf"(?:(?:[ ]{_PATH_WORD}+){{0,4}}[ ]{_PATH_WORD}+\.[A-Za-z0-9]{{1,8}}(?=$|[\s'\"`,;)}}\]<>|]))?"
)
_UNQUOTED_POSIX_PATH_RX = re.compile(
    rf"(?:/Users/|/home/|/root/|/var/folders/){_PATH_TOKEN}*"
    rf"(?:(?:[ ]{_PATH_WORD}+){{0,4}}[ ]{_PATH_WORD}*/{_PATH_TOKEN}*)*"
    rf"(?:(?:[ ]{_PATH_WORD}+){{0,4}}[ ]{_PATH_WORD}+\.[A-Za-z0-9]{{1,8}}(?=$|[\s'\"`,;)}}\]<>|]))?"
)
_QUERY_CRED_RX = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|refresh_token|secret|auth|password|code|state|sig|signature)=)[^&\s'\"<>]+",
    re.IGNORECASE,
)
_SECRET_TOKEN_RX = re.compile(
    r"(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{12,}|gh[po]_[A-Za-z0-9]{16,}|"
    r"github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16}|"
    r"Bearer\s+[A-Za-z0-9._-]{12,}|"
    r"[0-9]{8,10}:AA[A-Za-z0-9_-]{25,})",
    re.IGNORECASE,
)
_VALID_SUBSYSTEM_RX = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_VALID_KIND_RX = re.compile(r"^[a-z][a-z0-9_.-]{0,47}$")


def _clean_tag(raw: str, rx: re.Pattern[str], fallback: str) -> str:
    val = str(raw or "").strip().lower()
    return val if rx.fullmatch(val) else fallback


def infer_subsystem(path_or_module: str) -> str:
    """Map an HTTP path or Python module name to a plain subsystem label."""
    raw = str(path_or_module or "").strip()
    if raw.startswith("/"):
        low = raw.lower()
        for prefix, sub in _SUBSYSTEM_PREFIXES:
            if low == prefix or low.startswith(prefix + "/"):
                return sub
        return "daemon"
    low = raw.lower()
    for token, sub in (
        ("kits", "plugins"),
        ("mcp", "extensions"),
        ("documents", "documents"),
        ("chat_turn", "chat"),
        ("routes.chat", "chat"),
        ("harness", "build"),
        ("hosted", "build"),
        ("terminals", "build"),
        ("sandbox", "sandbox"),
        ("providers", "providers"),
        ("agents", "agents"),
        ("workflows", "automations"),
        ("memory", "memory"),
        ("workmap", "clients"),
        ("browser", "browser"),
        ("comm", "messaging"),
        ("peers", "peers"),
        ("phone", "phone"),
        ("settings", "settings"),
    ):
        if token in low:
            return sub
    return "daemon"


def _client_names_from_engine(engine: Engine | None, platform: Any = None) -> list[str]:
    """Collect confirmed & waiting client names and aliases from SQLite via
    ``workmap.clients.store.load_wall_map`` (H-37 compliant, works offline)."""
    names: list[str] = []
    if engine is not None:
        try:
            from ..workmap.clients import store as client_store

            cmap = client_store.load_wall_map(engine)
            for table in (getattr(cmap, "names", None), getattr(cmap, "waiting_names", None)):
                if not table:
                    continue
                for entry in table.values():
                    if not isinstance(entry, tuple) or not entry:
                        continue
                    cname = entry[0]
                    aliases = entry[2] if len(entry) >= 3 else ()
                    if isinstance(cname, str) and len(cname.strip()) >= 3:
                        names.append(cname.strip())
                    for alias in aliases or ():
                        if isinstance(alias, str) and len(alias.strip()) >= 3:
                            names.append(alias.strip())
        except Exception:  # noqa: BLE001 — fault logging never crashes if clients table is absent
            pass
    clients = getattr(platform, "clients", None) if platform is not None else None
    if clients is not None and hasattr(clients, "list_all"):
        try:
            for item in clients.list_all() or ():
                cname = (
                    item.get("name")
                    if isinstance(item, dict)
                    else getattr(item, "name", "")
                )
                if isinstance(cname, str) and len(cname.strip()) >= 3:
                    names.append(cname.strip())
        except Exception:  # noqa: BLE001
            pass
    return list(dict.fromkeys(names))


def _extract_secret_strings(raw: Any, out: list[str], depth: int = 0) -> None:
    if depth > 4:
        return
    if isinstance(raw, str):
        s = raw.strip()
        if len(s) >= 6:
            out.append(s)
            if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
                try:
                    parsed = json.loads(s)
                except ValueError:
                    return
                if isinstance(parsed, (dict, list)):
                    _extract_secret_strings(parsed, out, depth + 1)
    elif isinstance(raw, dict):
        for v in raw.values():
            _extract_secret_strings(v, out, depth + 1)
    elif isinstance(raw, list):
        for item in raw:
            _extract_secret_strings(item, out, depth + 1)


def _vault_secret_values_for_platform(platform: Any) -> list[str]:
    if platform is None:
        return []
    secrets = getattr(platform, "secrets", None)
    if secrets is None or not hasattr(secrets, "get"):
        return []
    values: list[str] = []
    try:
        names: list[str] = []
        if hasattr(secrets, "list"):
            for item in secrets.list() or ():
                if isinstance(item, dict) and item.get("name"):
                    names.append(str(item["name"]))
                elif isinstance(item, str) and item:
                    names.append(item)
        elif hasattr(secrets, "list_names"):
            names = [str(n) for n in (secrets.list_names() or ()) if n]
        for key in names:
            val = secrets.get(key)
            _extract_secret_strings(val, values)
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(values))


def scrub_fault_text(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
    client_names: Sequence[str] = (),
) -> str:
    """Scrub secrets, daemon tokens, query credentials, client names, and PC paths."""
    from ..detections.redact import MASK, mask as redact_mask

    out = str(text or "")
    if not out:
        return ""

    # 1. Exact vault secrets (including leaf values extracted from OAuth JSON).
    for val in sorted(
        {v for v in extra_secrets if isinstance(v, str) and len(v) >= 6},
        key=len,
        reverse=True,
    ):
        if val in out:
            out = out.replace(val, MASK)

    # 2. Daemon bearer/MCP env tokens.
    for env_key in ("IRONJARVIS_TOKEN", "IRONJARVIS_MCP_TOKEN"):
        tok = (os.environ.get(env_key) or "").strip()
        if tok and len(tok) >= 8 and tok in out:
            out = out.replace(tok, MASK)

    # 3. Standard redaction + query credentials + token shapes.
    out = redact_mask(out)
    out = _QUERY_CRED_RX.sub(rf"\1{MASK}", out)
    out = _SECRET_TOKEN_RX.sub(MASK, out)

    # 4. Confirmed & waiting client names BEFORE path scrubbing using a
    # path-safe sentinel token so multi-word client folders stay contiguous
    # during path scrubbing and never leak trailing file names (e.g. "\q4.pdf").
    _client_sentinel = "__IJ_CLIENT_SENTINEL__"
    clean_clients = sorted(
        {c.strip() for c in client_names if isinstance(c, str) and len(c.strip()) >= 3},
        key=len,
        reverse=True,
    )
    if clean_clients:
        alt = "|".join(re.escape(c) for c in clean_clients)
        client_rx = re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.IGNORECASE)
        out = client_rx.sub(_client_sentinel, out)

    # 5. Quoted & unquoted Windows (forward/backslash), UNC, and POSIX paths.
    out = _QUOTED_PATH_RX.sub(lambda m: f"{m.group('q')}<LOCAL_PATH>{m.group('q')}", out)
    out = _UNQUOTED_WIN_PATH_RX.sub("<LOCAL_PATH>", out)
    out = _UNQUOTED_POSIX_PATH_RX.sub("<LOCAL_PATH>", out)
    if _client_sentinel in out:
        out = out.replace(_client_sentinel, "<CLIENT>")

    return " ".join(out.split())


def _scrub_details_dict(
    details: dict[str, Any] | None,
    *,
    extra_secrets: Sequence[str] = (),
    client_names: Sequence[str] = (),
) -> dict[str, Any]:
    if not isinstance(details, dict) or not details:
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in list(details.items())[:24]:
        sk = str(k)[:48]
        if isinstance(v, (int, float, bool)) or v is None:
            cleaned[sk] = v
        elif isinstance(v, list):
            cleaned[sk] = [
                scrub_fault_text(
                    str(item)[:200], extra_secrets=extra_secrets, client_names=client_names
                )
                for item in v[:10]
            ]
        else:
            cleaned[sk] = scrub_fault_text(
                str(v)[:300], extra_secrets=extra_secrets, client_names=client_names
            )
    return cleaned


def _scrub_details(
    details: dict[str, Any] | None,
    *,
    extra_secrets: Sequence[str] = (),
    client_names: Sequence[str] = (),
) -> str:
    cleaned = _scrub_details_dict(
        details, extra_secrets=extra_secrets, client_names=client_names
    )
    if not cleaned:
        return "{}"
    raw = json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    if len(raw.encode("utf-8")) > MAX_DETAILS_BYTES:
        return json.dumps({"note": "details truncated"}, sort_keys=True)
    return raw


def top_app_frame(exc: BaseException) -> str:
    """Return a path-free ``module:func:line`` for the deepest ``iron_jarvis`` frame."""
    tb = exc.__traceback__
    if tb is None:
        return ""
    frames = traceback.extract_tb(tb)
    chosen = None
    for frame in reversed(frames):
        norm = frame.filename.replace("\\", "/")
        if "/iron_jarvis/" in norm:
            chosen = frame
            break
    if chosen is None and frames:
        chosen = frames[-1]
    if chosen is None:
        return ""
    norm = chosen.filename.replace("\\", "/")
    marker = "/iron_jarvis/"
    idx = norm.rfind(marker)
    rel = norm[idx + len(marker) :] if idx != -1 else Path(norm).name
    return f"{rel}:{chosen.name}:{chosen.lineno}"[:MAX_LOCATION_CHARS]


def compute_fingerprint(subsystem: str, kind: str, location: str, summary: str) -> str:
    """Stable short fingerprint grouping identical recurring faults."""
    stem = re.sub(r"\b(?:err|ref)_[0-9a-f]{6,16}\b", "<id>", summary.lower())
    stem = re.sub(r"\b\d+\b", "<n>", stem)[:160]
    raw = f"{subsystem}|{kind}|{location.lower()}|{stem}"
    return "flt_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _serialize_fault(
    row: FaultRecord,
    *,
    extra_secrets: Sequence[str] = (),
    client_names: Sequence[str] = (),
    rescrub: bool = False,
) -> dict[str, Any]:
    try:
        details = json.loads(row.details_json or "{}")
    except ValueError:
        details = {}
    summary = row.summary
    location = row.location
    clean_details = details if isinstance(details, dict) else {}
    if rescrub:
        summary = scrub_fault_text(
            summary, extra_secrets=extra_secrets, client_names=client_names
        )[:MAX_SUMMARY_CHARS]
        location = scrub_fault_text(
            location, extra_secrets=extra_secrets, client_names=client_names
        )[:MAX_LOCATION_CHARS]
        clean_details = _scrub_details_dict(
            clean_details, extra_secrets=extra_secrets, client_names=client_names
        )
    return {
        "fingerprint": row.fingerprint,
        "subsystem": row.subsystem,
        "kind": row.kind,
        "severity": row.severity,
        "summary": summary,
        "location": location,
        "last_trace_id": row.last_trace_id,
        "count": int(row.count or 1),
        "status": row.status,
        "first_seen_at": row.first_seen_at.isoformat() if row.first_seen_at else "",
        "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else "",
        "details": clean_details,
    }


def _prune_ring_buffer(
    db: Session,
    *,
    max_rows: int = MAX_FAULT_ROWS,
    keep_fingerprint: str = "",
) -> None:
    cap = max(1, int(max_rows))
    total = int(db.scalar(select(func.count()).select_from(FaultRecord)) or 0)
    excess = total - cap
    if excess <= 0:
        return
    q = select(FaultRecord.fingerprint)
    if keep_fingerprint:
        q = q.where(FaultRecord.fingerprint != keep_fingerprint)
    # Evict oldest resolved rows first, then oldest open rows.
    victims = list(
        db.scalars(
            q.order_by(
                (FaultRecord.status != "resolved"),  # resolved first (False < True)
                FaultRecord.last_seen_at.asc(),
            ).limit(excess)
        )
    )
    if victims:
        db.execute(delete(FaultRecord).where(FaultRecord.fingerprint.in_(victims)))


def record_fault(
    engine: Engine,
    *,
    subsystem: str,
    kind: str,
    summary: str,
    location: str = "",
    trace_id: str = "",
    severity: str = "error",
    details: dict[str, Any] | None = None,
    platform: Any = None,
    max_rows: int = MAX_FAULT_ROWS,
) -> dict[str, Any] | None:
    """Persist or increment a deduplicated, scrubbed ``FaultRecord`` row.

    BLOCKING (SQLite write): call from sync handlers or via a worker thread.
    Never raises to the caller.
    """
    try:
        sub = _clean_tag(subsystem, _VALID_SUBSYSTEM_RX, "daemon")
        knd = _clean_tag(kind, _VALID_KIND_RX, "error")
        sev = "warning" if str(severity).lower() == "warning" else "error"
        extra_secrets = _vault_secret_values_for_platform(platform)
        client_names = _client_names_from_engine(engine, platform)

        clean_summary = storable_text(
            scrub_fault_text(
                summary, extra_secrets=extra_secrets, client_names=client_names
            )[:MAX_SUMMARY_CHARS]
            or "An unexpected error occurred."
        )
        clean_loc = storable_text(
            scrub_fault_text(
                location, extra_secrets=extra_secrets, client_names=client_names
            )[:MAX_LOCATION_CHARS]
        )
        clean_tid = sanitize_trace_id(trace_id) or sanitize_trace_id(get_trace_id())
        details_json = storable_text(
            _scrub_details(
                details, extra_secrets=extra_secrets, client_names=client_names
            )
        )
        fp = compute_fingerprint(sub, knd, clean_loc, clean_summary)
        now = utcnow()
        cap = max(1, int(max_rows))

        for attempt in range(2):
            try:
                with session_scope(engine) as db:
                    row = db.get(FaultRecord, fp)
                    if row is None:
                        row = FaultRecord(
                            fingerprint=fp,
                            subsystem=sub,
                            kind=knd,
                            severity=sev,
                            summary=clean_summary,
                            location=clean_loc,
                            last_trace_id=clean_tid,
                            count=1,
                            status="open",
                            first_seen_at=now,
                            last_seen_at=now,
                            details_json=details_json,
                        )
                        db.add(row)
                        db.flush()
                        _prune_ring_buffer(db, max_rows=cap, keep_fingerprint=fp)
                    else:
                        row.count = int(row.count or 0) + 1
                        row.last_seen_at = now
                        if clean_tid:
                            row.last_trace_id = clean_tid
                        row.summary = clean_summary
                        row.severity = sev
                        row.details_json = details_json
                        # A resolved fault that recurs automatically reopens.
                        row.status = "open"
                        db.add(row)
                        db.flush()
                    result = _serialize_fault(row)
                    db.commit()
                    return result
            except IntegrityError:
                if attempt == 1:
                    return None
        return None
    except Exception:  # noqa: BLE001 — fault logging never crashes the caller
        return None


def list_faults(
    engine: Engine,
    *,
    status: str = "open",
    subsystem: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """Return filtered faults (newest first) plus summary counts."""
    lim = max(1, min(int(limit or 50), MAX_FAULT_ROWS))
    clean_status = str(status or "open").strip().lower()
    clean_sub = str(subsystem or "").strip().lower()

    with session_scope(engine) as db:
        q = select(FaultRecord)
        if clean_status in ("open", "resolved"):
            q = q.where(FaultRecord.status == clean_status)
        if clean_sub:
            q = q.where(FaultRecord.subsystem == clean_sub)
        q = q.order_by(FaultRecord.last_seen_at.desc()).limit(lim)
        rows = list(db.scalars(q))

        open_count = int(
            db.scalar(
                select(func.count()).select_from(FaultRecord).where(FaultRecord.status == "open")
            )
            or 0
        )
        resolved_count = int(
            db.scalar(
                select(func.count()).select_from(FaultRecord).where(FaultRecord.status == "resolved")
            )
            or 0
        )
        by_sub_rows = db.execute(
            select(FaultRecord.subsystem, func.count())
            .where(FaultRecord.status == "open")
            .group_by(FaultRecord.subsystem)
        ).all()
        by_subsystem = {str(s): int(c) for s, c in by_sub_rows}

    return {
        "issues": [_serialize_fault(r) for r in rows],
        "counts": {
            "open": open_count,
            "resolved": resolved_count,
            "by_subsystem": by_subsystem,
        },
    }


def resolve_fault(engine: Engine, fingerprint: str) -> dict[str, Any] | None:
    """Mark one fault as ``resolved``. Returns updated dict or ``None`` if absent."""
    fp = str(fingerprint or "").strip()
    if not fp:
        return None
    with session_scope(engine) as db:
        row = db.get(FaultRecord, fp)
        if row is None:
            return None
        row.status = "resolved"
        db.add(row)
        db.flush()
        result = _serialize_fault(row)
        db.commit()
        return result


def clear_faults(engine: Engine, *, include_open: bool = False) -> int:
    """Delete resolved faults (or all faults when *include_open* is True)."""
    with session_scope(engine) as db:
        if include_open:
            stmt = delete(FaultRecord)
        else:
            stmt = delete(FaultRecord).where(FaultRecord.status == "resolved")
        res = db.execute(stmt)
        removed = int(res.rowcount or 0)
        db.commit()
        return removed


def build_repro_bundle(
    engine: Engine,
    *,
    fingerprint: str = "",
    trace_id: str = "",
    platform: Any = None,
    app_version: str = "",
) -> dict[str, Any]:
    """Assemble a re-scrubbed, self-contained triage bundle for a problem or trace.

    Safe to copy into a bug report or hand to a coding agent: re-scrubs stored
    faults and error logs against current vault secrets, env tokens, confirmed
    & waiting client names (read from *engine*), and local PC paths. Never
    queries WMI.
    """
    extra_secrets = _vault_secret_values_for_platform(platform)
    client_names = _client_names_from_engine(engine, platform)
    clean_fp = str(fingerprint or "").strip()
    clean_tid = sanitize_trace_id(trace_id)

    matched: list[dict[str, Any]] = []
    window_anchor: datetime | None = None
    with session_scope(engine) as db:
        if clean_fp:
            row = db.get(FaultRecord, clean_fp)
            if row is not None:
                matched.append(
                    _serialize_fault(
                        row,
                        extra_secrets=extra_secrets,
                        client_names=client_names,
                        rescrub=True,
                    )
                )
                window_anchor = row.last_seen_at
                if not clean_tid and row.last_trace_id:
                    clean_tid = row.last_trace_id
        elif clean_tid:
            rows = list(
                db.scalars(
                    select(FaultRecord)
                    .where(FaultRecord.last_trace_id == clean_tid)
                    .order_by(FaultRecord.last_seen_at.desc())
                    .limit(10)
                )
            )
            matched = [
                _serialize_fault(
                    r,
                    extra_secrets=extra_secrets,
                    client_names=client_names,
                    rescrub=True,
                )
                for r in rows
            ]
            if rows:
                window_anchor = rows[0].last_seen_at
        else:
            rows = list(
                db.scalars(
                    select(FaultRecord)
                    .where(FaultRecord.status == "open")
                    .order_by(FaultRecord.last_seen_at.desc())
                    .limit(15)
                )
            )
            matched = [
                _serialize_fault(
                    r,
                    extra_secrets=extra_secrets,
                    client_names=client_names,
                    rescrub=True,
                )
                for r in rows
            ]
            if rows:
                window_anchor = rows[0].last_seen_at

        # Correlated event timeline: event types & timestamps around the fault
        # (never raw event payloads that might hold user text).
        recent_events: list[dict[str, Any]] = []
        anchor = window_anchor or utcnow()
        lo = anchor - timedelta(minutes=5)
        hi = anchor + timedelta(minutes=1)
        try:
            ev_rows = list(
                db.scalars(
                    select(EventRecord)
                    .where(EventRecord.created_at >= lo)
                    .where(EventRecord.created_at <= hi)
                    .order_by(EventRecord.created_at.desc())
                    .limit(15)
                )
            )
            for ev in reversed(ev_rows):
                recent_events.append(
                    {
                        "type": str(ev.type),
                        "created_at": ev.created_at.isoformat() if ev.created_at else "",
                    }
                )
        except Exception:  # noqa: BLE001
            pass

    from .logging import recent_errors as _recent_log_errors

    scrubbed_logs = [
        {
            "ts": item.get("ts", ""),
            "level": item.get("level", ""),
            "logger": item.get("logger", ""),
            "message": scrub_fault_text(
                str(item.get("message") or ""),
                extra_secrets=extra_secrets,
                client_names=client_names,
            )[:300],
        }
        for item in _recent_log_errors(15)
    ]

    return {
        "schema": "ironjarvis.fault_bundle.v1",
        "generated_at": datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "app_version": app_version,
        "environment": {
            "platform": sys.platform,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        },
        "reference_id": clean_tid,
        "issues": matched,
        "recent_event_types": recent_events,
        "recent_error_logs": scrubbed_logs,
    }


__all__ = [
    "MAX_FAULT_ROWS",
    "build_repro_bundle",
    "clear_faults",
    "compute_fingerprint",
    "infer_subsystem",
    "list_faults",
    "record_fault",
    "resolve_fault",
    "scrub_fault_text",
    "top_app_frame",
]
