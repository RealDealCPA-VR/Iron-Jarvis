"""Data models and size/format constants for On-Demand Sealed Micro-Apps."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from typing import Any

from sqlmodel import Field, SQLModel

from ..core.ids import utcnow

#: Canonical identifier format: ``ma_<12 lowercase hex>``.
MICROAPP_ID_RE = re.compile(r"^ma_[0-9a-f]{12}$")

#: Hard byte/count ceilings for persisted micro-apps.
MAX_HTML_BYTES = 256 * 1024  # 256 KiB
MAX_STATE_BYTES = 64 * 1024  # 64 KiB
MAX_VERSIONS = 10
MAX_TITLE_CHARS = 120


def new_microapp_id() -> str:
    """Mint a new ``ma_<12 hex>`` micro-app identifier."""
    return f"ma_{uuid.uuid4().hex[:12]}"


class MicroAppRecord(SQLModel, table=True):
    """Persisted interactive micro-app attached to a chat thread."""

    __tablename__ = "microapprecord"

    id: str = Field(default_factory=new_microapp_id, primary_key=True)
    thread_id: str = Field(default="", index=True)
    title: str = Field(default="Interactive view")
    version: int = Field(default=1)
    html: str = Field(default="")
    versions_json: str = Field(default="[]")
    state_json: str = Field(default="{}")
    project_id: str | None = Field(default=None, index=True)
    workspace: str = Field(default="")
    local_only: bool = Field(default=False)
    pinned_kit_id: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


def _iso_dt(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or "")


def parse_versions(record: MicroAppRecord) -> list[dict[str, Any]]:
    """Decode ``versions_json`` into a normalized list of snapshot dicts."""
    try:
        raw = json.loads(record.versions_json or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        ver = item.get("version")
        if not isinstance(ver, int) or isinstance(ver, bool) or ver < 1:
            continue
        entry: dict[str, Any] = {
            "version": ver,
            "title": str(item.get("title") or record.title or "Interactive view"),
            "html": str(item.get("html") or ""),
            "updated_at": str(item.get("updated_at") or item.get("saved_at") or ""),
        }
        if isinstance(item.get("restored_from"), int):
            entry["restored_from"] = item["restored_from"]
        out.append(entry)
    return out[-MAX_VERSIONS:]


def versions_summary(record: MicroAppRecord) -> list[dict[str, Any]]:
    """Return lightweight version descriptors ``[{version, title, updated_at}]``."""
    out: list[dict[str, Any]] = []
    for snap in parse_versions(record):
        row: dict[str, Any] = {
            "version": snap["version"],
            "title": snap["title"],
            "updated_at": snap["updated_at"],
        }
        if "restored_from" in snap:
            row["restored_from"] = snap["restored_from"]
        out.append(row)
    return out


def parse_state(record: MicroAppRecord) -> dict[str, Any]:
    """Decode ``state_json`` into a plain dict (fail-safe empty dict)."""
    try:
        raw = json.loads(record.state_json or "{}")
    except (TypeError, ValueError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def record_to_dict(record: MicroAppRecord) -> dict[str, Any]:
    """Serialize metadata of a :class:`MicroAppRecord` for JSON responses."""
    return {
        "id": record.id,
        "thread_id": record.thread_id,
        "title": record.title,
        "version": int(record.version),
        "project_id": record.project_id,
        "workspace": record.workspace,
        "local_only": bool(record.local_only),
        "pinned_kit_id": record.pinned_kit_id,
        "created_at": _iso_dt(record.created_at),
        "updated_at": _iso_dt(record.updated_at),
    }


__all__ = [
    "MAX_HTML_BYTES",
    "MAX_STATE_BYTES",
    "MAX_TITLE_CHARS",
    "MAX_VERSIONS",
    "MICROAPP_ID_RE",
    "MicroAppRecord",
    "new_microapp_id",
    "parse_state",
    "parse_versions",
    "record_to_dict",
    "versions_summary",
]
