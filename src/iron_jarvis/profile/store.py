"""Read/write the single :class:`UserProfileRecord` (v1.144.0).

Two behaviours worth stating up front, because the seams depend on them:

* **A read never writes.** :meth:`ProfileStore.get` returns an in-memory
  default record when the row does not exist yet. Every chat turn, every agent
  run, and every phone message calls this — a get-or-create would mint a row
  (and a write lock) on a machine where the user never opened /you.
* **A save is a partial update.** The /you page PUTs only the fields it edited;
  anything absent from the payload keeps its stored value. That keeps a future
  field (or a second editor, like v1.145.0's voice card) from being blanked by
  an older client that doesn't know about it.
"""

from __future__ import annotations

import threading
import weakref
from typing import Any

from sqlalchemy import Engine, text

from ..core.db import session_scope
from ..core.ids import utcnow
from .models import PROFILE_ID, UserProfileRecord
from .presets import ACCESSIBILITY

#: Per-engine migration tracker (weakly held so engines are never pinned).
_MIGRATED_ENGINES: "weakref.WeakSet[Engine]" = weakref.WeakSet()
_MIGRATE_LOCK = threading.Lock()


def _ensure_office_style_column(engine: Engine) -> None:
    """Idempotent SQLite additive column migration for ``office_style``.

    Fresh databases and ``init_db`` already include the column; this safely
    upgrades an existing SQLite table opened directly through ``ProfileStore``
    without creating any row on a read. Never holds a strong ref to *engine*.
    """
    try:
        if engine in _MIGRATED_ENGINES:
            return
    except TypeError:
        return
    with _MIGRATE_LOCK:
        try:
            if engine in _MIGRATED_ENGINES:
                return
        except TypeError:
            return
        try:
            with engine.connect() as conn:
                rows = conn.execute(text('PRAGMA table_info("userprofilerecord")')).all()
                if not rows:
                    return
                cols = {str(r[1]) for r in rows}
                if "office_style" not in cols:
                    conn.execute(
                        text('ALTER TABLE "userprofilerecord" ADD COLUMN "office_style" VARCHAR DEFAULT \'\'')
                    )
                    conn.commit()
            _MIGRATED_ENGINES.add(engine)
        except Exception:  # noqa: BLE001 — never block profile reads/writes
            pass

#: field -> max characters. Everything the user types is capped at the STORE,
#: not at the renderer, so the cap is visible in the API response and cannot be
#: bypassed by a direct PUT. The prompt-side budget is separate (see block.py).
_LIMITS: dict[str, int] = {
    "about": 2000,
    "formatting_rules": 1200,
    "office_style": 1200,
    "voice_card": 1500,
    "voice_source": 200,
    "tone": 200,
    "writing_style": 200,
    "formatting": 120,
    "reading_level": 120,
    "response_length": 120,
    "accessibility": 120,
    "language": 16,
}

_BOOLS = ("enabled", "enforce_language")

#: Everything a client may write.
EDITABLE = tuple(_LIMITS) + _BOOLS


class ProfileStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def get(self) -> UserProfileRecord:
        """The stored profile, or a default (UNSAVED) record — never writes."""
        _ensure_office_style_column(self.engine)
        with session_scope(self.engine) as db:
            row = db.get(UserProfileRecord, PROFILE_ID)
            if row is not None:
                # Detach a plain copy: callers read this outside the session.
                data = row.model_dump()
                for key in _LIMITS:
                    if data.get(key) is None:
                        data[key] = ""
                return UserProfileRecord(**data)
        return UserProfileRecord(id=PROFILE_ID)

    def save(self, values: dict[str, Any]) -> UserProfileRecord:
        """Partial-update the profile. Unknown keys are ignored; strings are
        stripped + capped; booleans are coerced. Returns the saved record."""
        _ensure_office_style_column(self.engine)
        clean: dict[str, Any] = {}
        for key, raw in (values or {}).items():
            if key in _BOOLS:
                clean[key] = bool(raw)
            elif key in _LIMITS:
                text_val = str(raw or "")
                if key == "office_style" and text_val.strip():
                    from ..detections.redact import mask

                    text_val = str(mask(text_val) or "")
                clean[key] = text_val.strip()[: _LIMITS[key]]
        with session_scope(self.engine) as db:
            row = db.get(UserProfileRecord, PROFILE_ID)
            if row is None:
                row = UserProfileRecord(id=PROFILE_ID)
            for key, val in clean.items():
                setattr(row, key, val)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            data = row.model_dump()
            for key in _LIMITS:
                if data.get(key) is None:
                    data[key] = ""
            saved = UserProfileRecord(**data)
        # v1.306.0: a switched-on "share with Build" re-renders (debounced).
        from .share import notify_changed

        notify_changed()
        return saved

    def accessibility_values(self, name: str) -> dict[str, Any]:
        """Compute the partial-update dict for turning an accessibility mode
        on/off without writing it yet (shared by :meth:`apply_accessibility`
        and the ``POST /profile/accessibility`` route through ``ConfigWriter``)."""
        name = (name or "").strip()
        spec = ACCESSIBILITY.get(name)
        current = self.get()
        values: dict[str, Any] = {"accessibility": name if spec else ""}
        if spec:
            defaults = spec.get("defaults") or {}
            if isinstance(defaults, dict):
                for key, val in defaults.items():
                    if key in _LIMITS and not str(getattr(current, key, "") or "").strip():
                        values[key] = val
        return values

    def apply_accessibility(self, name: str) -> UserProfileRecord:
        """Turn on an accessibility mode AND seed its editable companion fields.

        Only fields the user has left EMPTY are seeded: a mode must never
        silently overwrite a preference they set on purpose. Everything it fills
        is an ordinary editable field afterwards — that is the whole point (the
        brief asked for these preferences to be customizable and saved).
        """
        return self.save(self.accessibility_values(name))


def as_dict(record: UserProfileRecord) -> dict[str, Any]:
    """The wire shape the /profile routes return (and /you consumes)."""
    return {
        "enabled": bool(record.enabled),
        "about": record.about,
        "tone": record.tone,
        "writing_style": record.writing_style,
        "formatting": record.formatting,
        "formatting_rules": record.formatting_rules,
        "office_style": str(getattr(record, "office_style", "") or ""),
        "reading_level": record.reading_level,
        "response_length": record.response_length,
        "accessibility": record.accessibility,
        "language": record.language,
        "enforce_language": bool(record.enforce_language),
        "voice_card": record.voice_card,
        "voice_source": record.voice_source,
        "updated_at": record.updated_at,
    }
