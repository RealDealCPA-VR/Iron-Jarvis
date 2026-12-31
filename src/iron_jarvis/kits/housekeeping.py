"""Plug-in housekeeping: failure circuit breaker and post-update health check
(plug-in plan P10, ``docs/PACKS-PLAN-2026-12-19.md``).

Rules:
* Five consecutive failures automatically switch the item off ONCE and emit a
  plain-English notice naming it (at most one notice per item per 24 hours).
* After an Iron Jarvis app update, every installed kit and configured
  extension is validated non-destructively: anything broken is switched off
  and named, NEVER deleted.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .contract import parse_manifest, validate_manifest
from .lifecycle import KITS_DIR, MANIFEST_FILE, STATE_FILE, _ID_RX, disable_kit

HOUSEKEEPING_REL = Path("kits") / "housekeeping.json"
FAILURE_THRESHOLD = 5
NOTICE_COOLDOWN_S = 86_400.0

_LOCK = threading.RLock()
_clock: Callable[[], float] = time.time


def _utc_now(ts: float | None = None) -> str:
    when = _clock() if ts is None else ts
    return datetime.fromtimestamp(when, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _store_path(home: Path | str) -> Path:
    return Path(home) / HOUSEKEEPING_REL


def _read_store(home: Path | str) -> dict[str, Any]:
    path = _store_path(home)
    if not path.is_file():
        return {"version": 1, "items": {}, "notices": [], "last_checked_app_version": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("items", {})
            data.setdefault("notices", [])
            data.setdefault("last_checked_app_version", "")
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "items": {}, "notices": [], "last_checked_app_version": ""}


def _write_store(home: Path | str, data: dict[str, Any]) -> None:
    path = _store_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".housekeeping.{os.getpid()}.{threading.get_ident()}.tmp"
    encoded = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        tmp.write_text(encoded, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _item_key(kind: str, item_id: str) -> str:
    return f"{kind}:{item_id}"


def _disable_on_platform(platform: Any, kind: str, item_id: str) -> bool:
    if platform is None:
        return False
    try:
        if kind == "extension":
            from ..mcp.pack_door import set_pack_enabled

            set_pack_enabled(platform, item_id, False)
            return True
        if kind == "web_service":
            platform.integrations.set_enabled(item_id, False)
            return True
        if kind == "kit":
            disable_kit(platform.config.home, item_id, platform=platform)
            return True
    except Exception:  # noqa: BLE001 — housekeeping never crashes the caller
        return False
    return False


def record_success(home: Path | str, kind: str, item_id: str) -> None:
    """Reset the consecutive failure counter for ``(kind, item_id)``."""
    ik = _item_key(kind, item_id)
    with _LOCK:
        store = _read_store(home)
        rec = store["items"].get(ik)
        if not isinstance(rec, dict) or rec.get("consecutive_failures", 0) == 0:
            return
        rec["consecutive_failures"] = 0
        rec["auto_disabled"] = False
        rec["last_ok_at"] = _utc_now()
        store["items"][ik] = rec
        _write_store(home, store)


def record_failure(
    home: Path | str,
    kind: str,
    item_id: str,
    reason: str = "",
    *,
    platform: Any = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Record a failure for ``(kind, item_id)``.

    On the 5th consecutive failure, switches the item off once and appends a
    notice (at most once per 24 hours per item). Returns status metadata.
    """
    now_fn = clock or _clock
    now_ts = float(now_fn())
    ik = _item_key(kind, item_id)
    clean_reason = str(reason or "repeated errors").strip()[:240]

    with _LOCK:
        store = _read_store(home)
        rec = dict(store["items"].get(ik) or {})
        fails = int(rec.get("consecutive_failures") or 0) + 1
        rec["consecutive_failures"] = fails
        rec["last_error"] = clean_reason
        rec["last_failed_at"] = _utc_now(now_ts)

        disabled_now = False
        notice_emitted = False
        notice_text = ""

        if fails >= FAILURE_THRESHOLD and not rec.get("auto_disabled"):
            actually_disabled = True if platform is None else _disable_on_platform(platform, kind, item_id)
            if actually_disabled:
                rec["auto_disabled"] = True
                rec["auto_disabled_at"] = _utc_now(now_ts)
                disabled_now = True

            last_notice_ts = float(rec.get("last_notice_ts") or 0.0)
            if (now_ts - last_notice_ts) >= NOTICE_COOLDOWN_S:
                if actually_disabled:
                    notice_text = (
                        f"'{item_id}' failed {fails} times in a row and was switched off "
                        f"(last error: {clean_reason}). Its files and settings were kept."
                    )
                else:
                    notice_text = (
                        f"'{item_id}' failed {fails} times in a row and could not be switched off automatically "
                        f"(last error: {clean_reason}). Check its settings on Tools."
                    )
                rec["last_notice_ts"] = now_ts
                notices = list(store.get("notices") or [])
                notices.append({
                    "kind": kind,
                    "id": item_id,
                    "message": notice_text,
                    "created_at": _utc_now(now_ts),
                    "reason": "consecutive_failures",
                })
                store["notices"] = notices[-50:]
                notice_emitted = True

        store["items"][ik] = rec
        _write_store(home, store)

    # Track 0: mirror plug-in failures into the unified fault ledger when an
    # engine is attached, never raising into the caller.
    engine = getattr(platform, "engine", None) if platform is not None else None
    if engine is not None:
        try:
            from ..core.faults import record_fault

            record_fault(
                engine,
                subsystem="plugins",
                kind="plugin_circuit_breaker" if disabled_now else "plugin_failure",
                summary=f"{kind} '{item_id}' failed: {clean_reason}",
                location=f"{kind}:{item_id}",
                severity="error" if disabled_now else "warning",
                details={"kind": kind, "item_id": item_id, "consecutive_failures": fails, "disabled": disabled_now},
                platform=platform,
            )
        except Exception:  # noqa: BLE001
            pass

    return {
        "kind": kind,
        "id": item_id,
        "consecutive_failures": fails,
        "disabled": disabled_now,
        "notice_emitted": notice_emitted,
        "notice": notice_text,
    }


def list_notices(home: Path | str) -> list[dict[str, Any]]:
    return list(_read_store(home).get("notices") or [])


def dismiss_notice(home: Path | str, kind: str, item_id: str) -> int:
    with _LOCK:
        store = _read_store(home)
        before = len(store.get("notices") or [])
        store["notices"] = [
            n for n in (store.get("notices") or [])
            if not (n.get("kind") == kind and n.get("id") == item_id)
        ]
        removed = before - len(store["notices"])
        if removed:
            _write_store(home, store)
        return removed


def post_update_check(
    platform: Any,
    previous_version: str,
    current_version: str,
    *,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Validate installed kits after an Iron Jarvis update.

    Any kit whose manifest or files are broken is switched off (never deleted)
    and named in the returned report and notices list.
    """
    home = Path(platform.config.home)
    now_fn = clock or _clock
    now_ts = float(now_fn())
    checked: list[str] = []
    disabled: list[dict[str, str]] = []

    kits_root = home / KITS_DIR
    if kits_root.is_dir():
        for child in sorted(kits_root.iterdir(), key=lambda p: p.name.casefold()):
            if not child.is_dir() or child.is_symlink() or not _ID_RX.fullmatch(child.name):
                continue
            kit_id = child.name
            checked.append(kit_id)
            manifest_path = child / MANIFEST_FILE
            state_path = child / STATE_FILE
            broken_reason = ""
            if not manifest_path.is_file():
                broken_reason = "missing manifest file"
            else:
                try:
                    raw = manifest_path.read_bytes()
                    data, parse_ref = parse_manifest(raw)
                    if parse_ref or data is None:
                        broken_reason = "unreadable manifest"
                    else:
                        refusals = validate_manifest(data)
                        if refusals:
                            broken_reason = f"manifest failed check ({refusals[0].code})"
                        else:
                            for unit in data.get("units") or []:
                                rel = str(unit.get("path") or "")
                                target = child / Path(*rel.split("/"))
                                if not target.exists():
                                    broken_reason = f"missing file '{rel}'"
                                    break
                except OSError as exc:
                    broken_reason = f"could not read files ({type(exc).__name__})"

            if broken_reason:
                # Switch off cleanly — NEVER delete.
                if state_path.is_file():
                    try:
                        st = json.loads(state_path.read_text(encoding="utf-8"))
                        if isinstance(st, dict):
                            st["enabled"] = False
                            st["disabled_reason"] = f"Update to {current_version}: {broken_reason}"
                            state_path.write_text(json.dumps(st, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                    except (OSError, ValueError):
                        pass
                disabled.append({"id": kit_id, "reason": broken_reason})

    with _LOCK:
        store = _read_store(home)
        store["last_checked_app_version"] = str(current_version)
        notices = list(store.get("notices") or [])
        for item in disabled:
            notices.append({
                "kind": "kit",
                "id": item["id"],
                "message": (
                    f"After updating to {current_version}, '{item['id']}' could not pass its health check "
                    f"({item['reason']}) and was switched off. Nothing was deleted."
                ),
                "created_at": _utc_now(now_ts),
                "reason": "post_update_check",
            })
        store["notices"] = notices[-50:]
        _write_store(home, store)

    return {
        "previous_version": previous_version,
        "current_version": current_version,
        "checked": checked,
        "disabled": disabled,
    }


def post_update_check_if_changed(
    platform: Any,
    current_version: str,
) -> dict[str, Any] | None:
    """Run :func:`post_update_check` once per app version upgrade when kits
    exist. Same-version restarts return ``None`` with no writes."""
    home = Path(platform.config.home)
    if not (home / KITS_DIR).is_dir():
        return None
    prev = str(_read_store(home).get("last_checked_app_version") or "")
    if prev == str(current_version):
        return None
    return post_update_check(platform, prev, str(current_version))


__all__ = [
    "FAILURE_THRESHOLD",
    "NOTICE_COOLDOWN_S",
    "dismiss_notice",
    "list_notices",
    "post_update_check",
    "post_update_check_if_changed",
    "record_failure",
    "record_success",
]
