"""Persistent ``(path, mtime_ns, size)`` SQLite text cache for FileSearchService.

Phase 2 S3: avoids re-extracting PDF/DOCX/XLSX/PPTX/text files across indexing,
semantic chunking, snippet rendering, repeated content searches, and daemon
restarts.

Design guarantees:
- **Two-tier cache (L1 RAM LRU + L2 SQLite WAL)**: hot repeated reads within a
  search/index pass hit L1 in microseconds; fresh service instances / daemon
  restarts hit L2 SQLite in <1 ms.
- **Bounded disk & RAM**: L1 is capped by entry count and total bytes; L2 is
  pruned LRU by ``accessed_at`` so ``filesearch_cache.db`` never grows
  unbounded on disk.
- **Automatic invalidation**: keyed on normalized path + ``(mtime_ns, size)``.
  Any edit that changes mtime or byte size misses immediately and overwrites
  the stale row on ``put``.
- **Zero Windows handle leaks**: SQLite connections live strictly inside
  per-thread reentrant :meth:`session` scopes (or a single-op open/close when
  called outside a session) and are always closed when the scope exits — so
  WAL checkpoints cleanly and Windows temp-dir cleanup in pytest never hits
  ``PermissionError``.
- **Never breaks search**: corrupt, locked, or read-only DB errors are caught
  and degraded gracefully (corrupt DBs are removed and recreated on next write).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..core.fs_policy import is_protected_path
from ..core.logging import get_logger

log = get_logger("filesearch")

#: Default filename inside the daemon state home.
DEFAULT_CACHE_FILENAME = "filesearch_cache.db"

#: Disk bounds for L2 SQLite cache.
DEFAULT_MAX_ROWS = 20_000
DEFAULT_MAX_DISK_BYTES = 256 * 1024 * 1024  # 256 MiB
DEFAULT_MAX_ENTRY_BYTES = 8 * 1024 * 1024  # 8 MiB compressed payload (~30-50 MiB text)

#: RAM bounds for L1 in-memory LRU cache.
DEFAULT_L1_MAX_ENTRIES = 512
DEFAULT_L1_MAX_BYTES = 32 * 1024 * 1024  # 32 MiB
DEFAULT_L1_MAX_ENTRY_BYTES = 4 * 1024 * 1024  # 4 MiB

#: Compress UTF-8 payloads at or above this byte size (level 1 = fast).
_COMPRESS_THRESHOLD = 4096

#: Only bump ``accessed_at`` in SQLite when older than this (avoids write locks
#: on repeated read-only hits).
_TOUCH_INTERVAL_S = 60.0

#: Run LRU pruning every N writes inside a session (and on session commit).
_PRUNE_EVERY_WRITES = 64

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS file_text_cache (
    path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    compressed INTEGER NOT NULL,
    content BLOB NOT NULL,
    content_bytes INTEGER NOT NULL,
    accessed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_file_text_cache_accessed
    ON file_text_cache (accessed_at);
"""

_CORRUPT_MARKERS = (
    "malformed",
    "not a database",
    "corrupt",
    "file is encrypted",
    "disk image is malformed",
)


def normalize_path(path: Path | str) -> str:
    """Stable, case-normalised path key for the cache."""
    return os.path.normcase(os.path.normpath(str(path)))


def _looks_corrupt(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(m in msg for m in _CORRUPT_MARKERS)


class FileTextCache:
    """Thread-safe L1 (RAM LRU) + L2 (optional persistent SQLite) text cache."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        max_rows: int = DEFAULT_MAX_ROWS,
        max_disk_bytes: int = DEFAULT_MAX_DISK_BYTES,
        max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
        l1_max_entries: int = DEFAULT_L1_MAX_ENTRIES,
        l1_max_bytes: int = DEFAULT_L1_MAX_BYTES,
        l1_max_entry_bytes: int = DEFAULT_L1_MAX_ENTRY_BYTES,
    ) -> None:
        self._db_path: Path | None = Path(db_path) if db_path is not None else None
        self._max_rows = max(1, int(max_rows))
        self._max_disk_bytes = max(1024, int(max_disk_bytes))
        self._max_entry_bytes = max(1024, int(max_entry_bytes))
        self._l1_max_entries = max(1, int(l1_max_entries))
        self._l1_max_bytes = max(1024, int(l1_max_bytes))
        self._l1_max_entry_bytes = max(1024, int(l1_max_entry_bytes))

        # L1: norm_path -> (mtime_ns, size, text, approx_bytes)
        self._l1_lock = threading.Lock()
        self._l1: OrderedDict[str, tuple[int, int, str, int]] = OrderedDict()
        self._l1_bytes = 0

        # L2: per-thread active session state so connections never leak across
        # searches and concurrent threads never share a sqlite3.Connection.
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self._tls = threading.local()

    @property
    def db_path(self) -> Path | None:
        return self._db_path

    # -- L1 helpers ---------------------------------------------------------

    def _l1_get(self, key: str, mtime_ns: int, size: int) -> str | None:
        with self._l1_lock:
            entry = self._l1.get(key)
            if entry is None:
                return None
            e_mtime, e_size, text, _ebytes = entry
            if e_mtime == mtime_ns and e_size == size:
                self._l1.move_to_end(key)
                return text
            # Stale metadata -> evict immediately.
            self._l1.pop(key, None)
            self._l1_bytes = max(0, self._l1_bytes - _ebytes)
            return None

    def _l1_put(self, key: str, mtime_ns: int, size: int, text: str) -> None:
        approx = len(text) * 2 + 64
        if approx > self._l1_max_entry_bytes:
            # Remove any stale entry for this key, but don't blow L1 RAM.
            with self._l1_lock:
                old = self._l1.pop(key, None)
                if old is not None:
                    self._l1_bytes = max(0, self._l1_bytes - old[3])
            return
        with self._l1_lock:
            old = self._l1.pop(key, None)
            if old is not None:
                self._l1_bytes = max(0, self._l1_bytes - old[3])
            self._l1[key] = (mtime_ns, size, text, approx)
            self._l1_bytes += approx
            while (
                len(self._l1) > self._l1_max_entries or self._l1_bytes > self._l1_max_bytes
            ) and self._l1:
                _, evicted = self._l1.popitem(last=False)
                self._l1_bytes = max(0, self._l1_bytes - evicted[3])

    def clear_memory(self) -> None:
        """Drop in-memory L1 entries (useful in tests)."""
        with self._l1_lock:
            self._l1.clear()
            self._l1_bytes = 0

    # -- L2 connection & session management ---------------------------------

    def _harden_db_permissions(self) -> None:
        """Enforce owner-only (0o600) permissions on POSIX for the SQLite cache
        and its WAL/SHM sidecars (C15-C8)."""
        if self._db_path is None or os.name == "nt":
            return
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self._db_path}{suffix}")
            try:
                if p.exists():
                    os.chmod(p, 0o600)
            except OSError:
                pass

    def _open_conn(self) -> sqlite3.Connection | None:
        if self._db_path is None:
            return None
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            if os.name != "nt" and not self._db_path.exists():
                try:
                    fd = os.open(str(self._db_path), os.O_CREAT | os.O_RDWR, 0o600)
                    os.close(fd)
                except OSError:
                    pass
            conn = sqlite3.connect(
                str(self._db_path),
                timeout=2.0,
                isolation_level=None,  # explicit/autocommit control
            )
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=2000")
            conn.execute("PRAGMA temp_store=MEMORY")
            if not self._schema_ready:
                with self._schema_lock:
                    if not self._schema_ready:
                        conn.executescript(_SCHEMA_SQL)
                        self._schema_ready = True
            self._harden_db_permissions()
            return conn
        except sqlite3.Error as exc:
            log.debug("filesearch cache open failed (%s): %s", self._db_path, exc)
            if _looks_corrupt(exc):
                self._recover_corrupt()
            return None
        except OSError as exc:
            log.debug("filesearch cache dir failed (%s): %s", self._db_path, exc)
            return None

    def _recover_corrupt(self) -> None:
        """Best-effort removal of a corrupt SQLite cache file so future searches
        rebuild cleanly instead of failing repeatedly."""
        if self._db_path is None:
            return
        self._close_tls_conn()
        with self._schema_lock:
            self._schema_ready = False
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{self._db_path}{suffix}")
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

    def _close_tls_conn(self) -> None:
        conn: sqlite3.Connection | None = getattr(self._tls, "conn", None)
        in_tx = bool(getattr(self._tls, "in_tx", False))
        self._tls.conn = None
        self._tls.dirty = False
        self._tls.writes = 0
        self._tls.in_tx = False
        if conn is not None:
            if in_tx:
                try:
                    conn.execute("ROLLBACK")
                except Exception:  # noqa: BLE001
                    pass
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _get_session_conn(self) -> tuple[sqlite3.Connection | None, bool]:
        """Return ``(conn, owned)``.

        Inside a :meth:`session` block, reuses (or lazily opens) the thread's
        session connection with ``owned=False``. Outside a session block, opens
        a short-lived connection with ``owned=True`` that the caller closes.
        """
        if self._db_path is None:
            return None, False
        depth = getattr(self._tls, "depth", 0)
        if depth > 0:
            conn: sqlite3.Connection | None = getattr(self._tls, "conn", None)
            if conn is None:
                conn = self._open_conn()
                self._tls.conn = conn
                self._tls.dirty = False
                self._tls.writes = 0
                self._tls.in_tx = False
            return conn, False
        return self._open_conn(), True

    def _ensure_session_tx(self, conn: sqlite3.Connection) -> None:
        if not getattr(self._tls, "in_tx", False):
            conn.execute("BEGIN")
            self._tls.in_tx = True

    def _commit_session_tx(self, conn: sqlite3.Connection) -> None:
        if getattr(self._tls, "in_tx", False):
            conn.execute("COMMIT")
            self._tls.in_tx = False
            self._harden_db_permissions()

    @contextmanager
    def session(self) -> Iterator[None]:
        """Batch SQLite reads/writes on the current thread over one connection
        and guarantee clean close on exit (reentrant)."""
        depth = getattr(self._tls, "depth", 0)
        self._tls.depth = depth + 1
        try:
            yield
        finally:
            new_depth = max(0, getattr(self._tls, "depth", 1) - 1)
            self._tls.depth = new_depth
            if new_depth == 0:
                conn: sqlite3.Connection | None = getattr(self._tls, "conn", None)
                dirty = bool(getattr(self._tls, "dirty", False))
                if conn is not None:
                    try:
                        if dirty:
                            self._prune_if_needed(conn)
                        self._commit_session_tx(conn)
                    except sqlite3.Error as exc:
                        log.debug("filesearch cache finalize error: %s", exc)
                        if _looks_corrupt(exc):
                            self._recover_corrupt()
                    finally:
                        self._close_tls_conn()

    def close(self) -> None:
        """Close any active connection on the calling thread."""
        self._close_tls_conn()

    # -- pruning ------------------------------------------------------------

    def _prune_if_needed(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(content_bytes), 0) FROM file_text_cache"
        ).fetchone()
        if row is None:
            return
        total_rows, total_bytes = int(row[0] or 0), int(row[1] or 0)
        if total_rows <= self._max_rows and total_bytes <= self._max_disk_bytes:
            return
        # Evict oldest rows by accessed_at until under both caps (with a small
        # 10% headroom so we don't prune on every single subsequent insert).
        target_rows = max(1, int(self._max_rows * 0.9))
        target_bytes = max(1024, int(self._max_disk_bytes * 0.9))
        if total_rows > self._max_rows:
            excess = total_rows - target_rows
            conn.execute(
                "DELETE FROM file_text_cache WHERE path IN ("
                "SELECT path FROM file_text_cache ORDER BY accessed_at ASC LIMIT ?"
                ")",
                (excess,),
            )
            row = conn.execute(
                "SELECT COALESCE(SUM(content_bytes), 0) FROM file_text_cache"
            ).fetchone()
            total_bytes = int((row[0] if row else 0) or 0)
        if total_bytes > self._max_disk_bytes:
            to_free = total_bytes - target_bytes
            freed = 0
            victims: list[str] = []
            for p, b in conn.execute(
                "SELECT path, content_bytes FROM file_text_cache ORDER BY accessed_at ASC"
            ):
                victims.append(str(p))
                freed += int(b or 0)
                if freed >= to_free:
                    break
            if victims:
                # Batch deletes in chunks of 500 to stay well under SQLite's
                # SQLITE_MAX_VARIABLE_NUMBER limit.
                for i in range(0, len(victims), 500):
                    chunk = victims[i : i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM file_text_cache WHERE path IN ({placeholders})",
                        chunk,
                    )

    # -- public get / put ---------------------------------------------------

    def get(self, path: Path | str, mtime_ns: int, size: int) -> str | None:
        """Return cached text if ``(path, mtime_ns, size)`` matches, else ``None``."""
        if is_protected_path(path):
            return None
        key = normalize_path(path)
        hit = self._l1_get(key, mtime_ns, size)
        if hit is not None:
            return hit
        if self._db_path is None:
            return None
        conn, owned = self._get_session_conn()
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT mtime_ns, size, compressed, content, accessed_at "
                "FROM file_text_cache WHERE path = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            r_mtime, r_size, compressed, content, accessed_at = row
            if int(r_mtime) != mtime_ns or int(r_size) != size:
                return None
            raw = bytes(content)
            if int(compressed):
                raw = zlib.decompress(raw)
            text = raw.decode("utf-8")
            now = time.time()
            if now - float(accessed_at or 0.0) >= _TOUCH_INTERVAL_S:
                try:
                    conn.execute(
                        "UPDATE file_text_cache SET accessed_at = ? WHERE path = ?",
                        (now, key),
                    )
                except sqlite3.Error:
                    pass  # best-effort LRU touch; never fail a read
            self._l1_put(key, mtime_ns, size, text)
            return text
        except (sqlite3.Error, zlib.error, UnicodeDecodeError, ValueError) as exc:
            log.debug("filesearch cache read error for %s: %s", key, exc)
            if isinstance(exc, sqlite3.Error) and _looks_corrupt(exc):
                self._recover_corrupt()
                owned = False
            return None
        finally:
            if owned and conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def put(self, path: Path | str, mtime_ns: int, size: int, text: str) -> None:
        """Store extracted/decoded text for ``(path, mtime_ns, size)``."""
        if is_protected_path(path):
            return
        key = normalize_path(path)
        self._l1_put(key, mtime_ns, size, text)
        if self._db_path is None:
            return
        raw = text.encode("utf-8")
        if len(raw) >= _COMPRESS_THRESHOLD:
            payload = zlib.compress(raw, level=1)
            compressed = 1
        else:
            payload = raw
            compressed = 0
        payload_len = len(payload)
        if payload_len > self._max_entry_bytes:
            return
        conn, owned = self._get_session_conn()
        if conn is None:
            return
        try:
            now = time.time()
            if not owned:
                self._ensure_session_tx(conn)
            conn.execute(
                "INSERT OR REPLACE INTO file_text_cache "
                "(path, mtime_ns, size, compressed, content, content_bytes, accessed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, mtime_ns, size, compressed, payload, payload_len, now),
            )
            if owned:
                self._prune_if_needed(conn)
                self._harden_db_permissions()
            else:
                self._tls.dirty = True
                writes = int(getattr(self._tls, "writes", 0)) + 1
                self._tls.writes = writes
                if writes % _PRUNE_EVERY_WRITES == 0:
                    self._prune_if_needed(conn)
                    self._commit_session_tx(conn)
                else:
                    self._harden_db_permissions()
        except sqlite3.Error as exc:
            log.debug("filesearch cache write error for %s: %s", key, exc)
            if _looks_corrupt(exc):
                self._recover_corrupt()
                owned = False
        finally:
            if owned and conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
