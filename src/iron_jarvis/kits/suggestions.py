"""Night-review capability gap detection and capped plug-in suggestions
(plug-in plan P9, ``docs/PACKS-PLAN-2026-12-19.md``).

Rules:
* When the user asks TWICE for a capability Iron Jarvis cannot do yet, match
  against curated Directory / HOSTED entries with minimum-necessary reach.
* Suggest at most :data:`MAX_PER_NIGHT` (2) items per 24-hour window.
* A suggestion NEVER adds or installs itself — the user always decides.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

GAP_THRESHOLD = 2
MAX_PER_NIGHT = 2
NIGHT_WINDOW_S = 86_400.0
STORE_REL = Path("kits") / "suggestions.json"

_LOCK = threading.RLock()
_clock: Callable[[], float] = time.time
_WORD_RX = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"a", "an", "the", "to", "for", "my", "in", "on", "of", "with", "and", "or", "from", "can", "you"})


def _utc_now(ts: float | None = None) -> str:
    when = _clock() if ts is None else ts
    return datetime.fromtimestamp(when, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _store_path(home: Path | str) -> Path:
    return Path(home) / STORE_REL


def _read_store(home: Path | str) -> dict[str, Any]:
    path = _store_path(home)
    if not path.is_file():
        return {"version": 1, "gaps": {}, "suggestions": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("gaps", {})
            data.setdefault("suggestions", [])
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "gaps": {}, "suggestions": []}


def _write_store(home: Path | str, data: dict[str, Any]) -> None:
    path = _store_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".suggestions.{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _keywords(text: str) -> set[str]:
    return {w for w in _WORD_RX.findall(str(text or "").lower()) if len(w) >= 3 and w not in _STOP}


def _gap_key(topic: str) -> str:
    words = sorted(_keywords(topic))[:4]
    return "-".join(words) if words else re.sub(r"[^a-z0-9]+", "-", str(topic or "").lower()).strip("-")[:40]


def _match_catalog_for_gap(topic: str) -> dict[str, Any] | None:
    from ..connectors.catalog import CATALOG, HOSTED, connector_maker

    q = _keywords(topic)
    if not q:
        return None
    best: tuple[int, Any, bool] | None = None
    # Prefer HOSTED sign-in entries on ties (lower friction, least local privilege).
    for is_hosted, pool in ((True, HOSTED), (False, CATALOG)):
        for c in pool:
            hay = _keywords(f"{c.id} {c.name} {c.category} {c.blurb} {c.unlocks} {' '.join(c.scopes)}")
            score = len(q & hay)
            if c.id.replace("_", "") in q or c.name.lower() in str(topic or "").lower():
                score += 5
            if score <= 0:
                continue
            if best is None or score > best[0] or (score == best[0] and is_hosted and not best[2]):
                best = (score, c, is_hosted)
    if best is None:
        return None
    _, c, is_hosted = best
    return {
        "catalog_id": c.id,
        "name": c.name,
        "maker": connector_maker(c),
        "blurb": c.blurb,
        "hosted": is_hosted,
        "reach": "may_reach" if (is_hosted or c.url or c.connect_via in ("oauth", "api_key")) else "sealed",
        "auto_installed": False,
    }


def record_capability_gap(
    home: Path | str,
    topic: str,
    *,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Record a capability gap asked by the user. Once asked twice, generate
    a read-only suggestion if under the nightly cap (never installs anything)."""
    now_fn = clock or _clock
    now_ts = float(now_fn())
    key = _gap_key(topic)
    if not key:
        return {"recorded": False, "suggestion": None}

    with _LOCK:
        store = _read_store(home)
        gaps = store["gaps"]
        rec = dict(gaps.get(key) or {"topic": topic, "count": 0, "suggested": False})
        rec["count"] = int(rec.get("count") or 0) + 1
        rec["last_seen_at"] = _utc_now(now_ts)
        rec["topic"] = str(topic)[:200]
        gaps[key] = rec

        created_suggestion: dict[str, Any] | None = None
        if rec["count"] >= GAP_THRESHOLD and not rec.get("suggested"):
            recent_count = sum(
                1 for s in (store.get("suggestions") or [])
                if (now_ts - float(s.get("created_ts") or 0.0)) < NIGHT_WINDOW_S
            )
            if recent_count < MAX_PER_NIGHT:
                match = _match_catalog_for_gap(topic)
                if match is not None:
                    already = any(
                        s.get("catalog_id") == match["catalog_id"] and s.get("status") == "pending"
                        for s in (store.get("suggestions") or [])
                    )
                    if not already:
                        created_suggestion = {
                            "id": f"sug-{match['catalog_id']}-{int(now_ts)}",
                            "gap_key": key,
                            "topic": rec["topic"],
                            "catalog_id": match["catalog_id"],
                            "name": match["name"],
                            "maker": match["maker"],
                            "blurb": match["blurb"],
                            "reach": match["reach"],
                            "status": "pending",
                            "auto_installed": False,
                            "created_at": _utc_now(now_ts),
                            "created_ts": now_ts,
                        }
                        store["suggestions"].append(created_suggestion)
                        rec["suggested"] = True
                        gaps[key] = rec

        _write_store(home, store)

    return {
        "recorded": True,
        "gap_key": key,
        "count": rec["count"],
        "suggestion": created_suggestion,
    }


def list_suggestions(home: Path | str, *, status: str = "pending") -> list[dict[str, Any]]:
    items = list(_read_store(home).get("suggestions") or [])
    if status:
        items = [s for s in items if s.get("status") == status]
    return items


def dismiss_suggestion(home: Path | str, suggestion_id: str) -> bool:
    with _LOCK:
        store = _read_store(home)
        changed = False
        for s in store.get("suggestions") or []:
            if s.get("id") == suggestion_id:
                s["status"] = "dismissed"
                changed = True
        if changed:
            _write_store(home, store)
        return changed


__all__ = [
    "GAP_THRESHOLD",
    "MAX_PER_NIGHT",
    "dismiss_suggestion",
    "list_suggestions",
    "record_capability_gap",
]
