"""The browser's downloads, remembered — so Iron Jarvis knows where a file went.

v1.444.0, the user's request: "when the browser is needed and items are pulled
from a site like a download, the app should be aware of where the file was
downloaded and have the capability of working with these files in a safe way
and can rename, modify or move them."

Before this, a completed download reached the daemon (the add-on reports it,
:func:`~iron_jarvis.browser.extension_backend.download_bus_payload` verifies
the path is absolute and publishes ``browser.download_completed``) and was
then remembered in MEMORY, 16 at most, for one browser connection: a restart,
a reconnect or the seventeenth download forgot it, and no tool could list
them. :class:`DownloadLedger` keeps the verified ones on disk, bounded, with
where each file is NOW (a rename or move through ``download_manage`` updates
it), so a later turn — or the user — can find "the PDF I downloaded this
morning".

WHAT IS KEPT is what the browser said and the daemon verified: the absolute
path, the file name, the site it came from (scheme + host + path only — never
the query string, which is where download links carry their access tokens),
the type, the size, when. Nothing is read from the file. The list lives at
``<home>/downloads-seen.json`` (NOT under ``<home>/browser``, a protected root
that holds the add-on's key material), at most :data:`MAX_KEPT` entries,
newest kept, written atomically under a lock.

THE LIST IS ALSO THE SAFETY LINE for ``download_manage``: it acts only on a
file this list names (by its id or its current path). A model cannot point it
at an arbitrary file on the disk — only at something the user's own browser
downloaded.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

#: How many downloads are remembered (newest kept).
MAX_KEPT = 200
#: The file the list is kept in, under the state home.
FILE_NAME = "downloads-seen.json"
#: The bus event the add-on's verified completions arrive on.
EVENT_TYPE = "browser.download_completed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def site_of(url: Any) -> str:
    """``scheme://host/path`` of a download URL — never its query or fragment
    (download links carry access tokens there). ``""`` for anything else."""
    try:
        parts = urlsplit(str(url or ""))
        scheme = parts.scheme
        host = parts.hostname
    except Exception:  # noqa: BLE001
        return ""
    if scheme not in ("http", "https") or not host:
        return ""
    try:
        port = parts.port
    except ValueError:
        port = None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port:
        host = f"{host}:{port}"
    return f"{scheme}://{host}{parts.path or ''}"[:300]


def _next_id(rows: list[dict[str, Any]]) -> str:
    """``dl_<n>``, one past the highest kept number (ids are never reused
    while their entry is kept)."""
    top = 0
    for row in rows:
        tail = str(row.get("id") or "").removeprefix("dl_")
        if tail.isdigit():
            top = max(top, int(tail))
    return f"dl_{top + 1}"


def same_path(a: str, b: str) -> bool:
    """Do two absolute paths name one file (Windows folds case)?"""
    if not a or not b:
        return False
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _is_network_or_device(path: str) -> bool:
    """True for UNC network shares or Windows device / NT paths (C10-C11)."""
    s = str(path or "").strip()
    if not s:
        return False
    if s.startswith(("\\\\", "//", "\\??\\", "/??/")):
        return True
    return len(s) >= 2 and s[0] in ("\\", "/") and s[1] in ("\\", "/")


def _has_ntfs_ads_colon(path: str) -> bool:
    """True when *path* carries an NTFS Alternate Data Stream colon (C14-C13)."""
    after_drive = path[2:] if len(path) >= 2 and path[0].isalpha() and path[1] == ":" else path
    return ":" in after_drive


def _is_link_or_junction(path: str) -> bool:
    """True when *path* or any ancestor directory component is a symlink or
    Windows NTFS junction (C14-C13). Walks top-down from root/anchor so a
    symlink/junction targeting a UNC share is refused BEFORE any child
    component is lstat'd through it."""
    is_junc = getattr(os.path, "isjunction", lambda _: False)
    parts = Path(path).parts
    if not parts:
        return False
    if len(parts) > 129:
        return True
    os_skip = frozenset({"/var", "/tmp", "/etc"}) if os.name != "nt" else frozenset()
    cur = Path(parts[0])
    for part in parts[1:]:
        cur = cur / part
        if os_skip and str(cur) in os_skip:
            continue
        try:
            if os.path.islink(cur) or is_junc(cur):
                return True
        except OSError:
            return True
    return False


def _is_safe_download_path(path: str) -> bool:
    """Validate a candidate download path before admitting it to DownloadLedger's
    safety allowlist (C10-C11 + C14-C13)."""
    if not path or "\x00" in path or _is_network_or_device(path) or _has_ntfs_ads_colon(path):
        return False
    if os.name == "nt":
        # Require drive-anchored X:\... (reject drive-relative /... on Windows).
        if not PureWindowsPath(path).is_absolute():
            return False
    elif not os.path.isabs(path):
        return False
    if _is_link_or_junction(path):
        return False
    from ..core import fs_policy

    if fs_policy.is_protected_path(path):
        return False
    return True


class DownloadLedger:
    """The kept list of the browser's verified downloads. Thread-safe;
    every method is BLOCKING (a small JSON file) — call it off the loop."""

    def __init__(self, home: str | Path) -> None:
        self.path = Path(home) / FILE_NAME
        self._lock = threading.Lock()

    # -- storage ------------------------------------------------------------
    def _read(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except Exception:  # noqa: BLE001 — a damaged list starts again, said in the log
            log.warning("downloads list unreadable; starting a new one", exc_info=True)
            return []
        rows = raw.get("downloads") if isinstance(raw, dict) else None
        return [r for r in rows or [] if isinstance(r, dict) and r.get("id") and r.get("path")]

    def _write(self, rows: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"downloads": rows[-MAX_KEPT:]}, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    # -- writes -------------------------------------------------------------
    def record(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Remember one VERIFIED completion (``local_path`` present); returns
        the entry, or ``None`` when the payload carries no verified path. A
        repeat of the same download (the click result and the event frame both
        carry it) updates the one entry instead of adding a second."""
        path = str((payload or {}).get("local_path") or "").strip()
        if not _is_safe_download_path(path):
            return None
        download_id = payload.get("download_id")
        entry = {
            "id": "",
            "download_id": download_id,
            "path": path,
            "original_path": path,
            "name": Path(path).name,
            "site": site_of(payload.get("final_url") or payload.get("source_url")),
            "mime": str(payload.get("mime") or "")[:120],
            "bytes": payload.get("bytes") if isinstance(payload.get("bytes"), int) else None,
            "at": str(payload.get("timestamp") or "") or _now(),
            "recorded_at": _now(),
        }
        with self._lock:
            rows = self._read()
            for row in rows:
                if same_path(row.get("original_path", ""), path) and (
                    download_id is None or row.get("download_id") in (None, download_id)
                ):
                    row.update({k: v for k, v in entry.items() if k not in ("id", "path")})
                    self._write(rows)
                    return dict(row)
            entry["id"] = _next_id(rows)
            rows.append(entry)
            self._write(rows)
            return dict(entry)

    def moved(self, entry_id: str, new_path: str) -> None:
        """The file of ``entry_id`` is now at ``new_path`` (a rename or move)."""
        cleaned = str(new_path or "").strip()
        if not _is_safe_download_path(cleaned):
            raise ValueError("Refused unsafe download path")
        with self._lock:
            rows = self._read()
            for row in rows:
                if row.get("id") == entry_id:
                    row["path"] = cleaned
                    row["name"] = Path(cleaned).name
                    self._write(rows)
                    return

    # -- reads --------------------------------------------------------------
    def entries(self) -> list[dict[str, Any]]:
        """Every kept download, newest first, each with ``exists`` (is the
        file still where the list says)."""
        with self._lock:
            rows = self._read()
        out = []
        for row in reversed(rows):
            item = dict(row)
            raw_path = str(item.get("path") or "").strip()
            if not _is_safe_download_path(raw_path):
                item["exists"] = False
            else:
                try:
                    item["exists"] = os.path.isfile(raw_path)
                except OSError:
                    item["exists"] = False
            out.append(item)
        return out

    def find(self, ref: str) -> dict[str, Any] | None:
        """The entry ``ref`` names: its id (``dl_3``), its current or original
        path, or — when exactly one kept download has it — its file name."""
        ref = str(ref or "").strip().strip('"')
        if not ref:
            return None
        rows = self.entries()
        for row in rows:
            if row.get("id") == ref:
                return row
        for row in rows:
            if same_path(row.get("path", ""), ref):
                return row
        for row in rows:
            if same_path(row.get("original_path", ""), ref):
                return row
        named = [r for r in rows if str(r.get("name", "")).lower() == Path(ref).name.lower()]
        if len(named) == 1 and not os.path.dirname(ref):
            return named[0]
        return None


def handler_for(ledger: DownloadLedger):
    """An event-bus handler that records every verified browser download.
    Never raises (a bus handler runs beside every other one)."""

    def _on_event(event: Any) -> None:
        try:
            if getattr(event, "type", "") != EVENT_TYPE:
                return
            ledger.record(dict(getattr(event, "payload", None) or {}))
        except Exception:  # noqa: BLE001
            log.warning("could not remember a browser download", exc_info=True)

    return _on_event
