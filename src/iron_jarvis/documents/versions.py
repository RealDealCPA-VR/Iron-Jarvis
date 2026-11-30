"""Versions of a document changed on the canvas (idea 34-a, D-34.1).

Every change made on the canvas keeps the file as it was and as it became, so
"Version 3 of 3" can go back. One ``docversion`` row per version: the file's
path, its number for that file (1, 2, 3…), the bytes' sha256, where the copy
is kept (``<home>/versions/<key>/<n><suffix>``), who made it (``jarvis`` or
``you``: the file as it was before Jarvis's first change, or as it was found
changed since, counts as yours), the chat turn, and one line of what changed.

* The first version is the file as it was before the first change on the
  canvas. A file changed somewhere else since its last version (in Word, by
  an Undo) gets a version of its own before the next change, so nothing is
  ever lost by stepping back.
* Restoring a version writes its copy back (``atomic_write_bytes``) as a NEW
  version, so a restore can itself be undone by restoring the one before.
* D-34.1: the last 50 versions of each document, and none older than 30
  days, on this PC only: ``<home>/versions`` is left out of backups
  (``maintenance.py``). The newest version of a document is always kept. The
  sweep runs when a version is written and in the daily tidy (``daemon/app``).

BLOCKING throughout: callers hop off the loop.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlmodel import Field, SQLModel, select

from ..core.db import session_scope, storable_text
from ..core.ids import new_id, utcnow

log = logging.getLogger(__name__)

DIRNAME = "versions"
#: D-34.1: how many versions of each document are kept.
KEEP_VERSIONS = 50
#: D-34.1: and for how long.
KEEP_DAYS = 30
#: A file larger than this is not copied (a version must not fill the disk).
MAX_COPY_BYTES = 200 * 1024 * 1024

MADE_BY = ("jarvis", "you")


class DocVersion(SQLModel, table=True):
    """One kept state of a document changed on the canvas."""

    __tablename__ = "docversion"

    id: str = Field(default_factory=lambda: new_id("ver"), primary_key=True)
    #: The file, as one short key (``path_key``): its folder in versions/.
    path_key: str = Field(default="", index=True)
    path: str = ""
    #: 1, 2, 3… for this file; never reused.
    n: int = 0
    sha256: str = ""
    size: int = 0
    copy_path: str = ""
    #: jarvis | you
    made_by: str = "jarvis"
    #: The chat turn that made it ("" for yours).
    turn_id: str = ""
    #: One line: what changed ("replaced a table (t:1) with 2 tables").
    words: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


def path_key(path: "str | Path") -> str:
    """One key per file: the absolute path, case folded on Windows."""
    p = os.path.normpath(os.path.abspath(str(path)))
    if os.name == "nt":
        p = p.lower()
    return hashlib.sha256(p.encode("utf-8", "surrogatepass")).hexdigest()[:24]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _row(v: DocVersion) -> "dict[str, Any]":
    return {
        "id": v.id,
        "n": v.n,
        "sha256": v.sha256,
        "size": v.size,
        "made_by": v.made_by,
        "words": v.words,
        "created_at": v.created_at.isoformat() if v.created_at else "",
    }


def versions_of(engine: Any, path: "str | Path") -> "list[DocVersion]":
    key = path_key(path)
    with session_scope(engine) as s:
        rows = list(s.exec(select(DocVersion).where(DocVersion.path_key == key).order_by(DocVersion.n)))
        for r in rows:
            s.expunge(r)
    return rows


def get_version(engine: Any, version_id: str) -> "DocVersion | None":
    with session_scope(engine) as s:
        row = s.get(DocVersion, str(version_id or ""))
        if row is not None:
            s.expunge(row)
        return row


def record(
    engine: Any,
    home: "str | Path",
    path: "str | Path",
    data: bytes,
    *,
    made_by: str = "jarvis",
    turn_id: str = "",
    words: str = "",
) -> "DocVersion | None":
    """Keep *data* as the newest version of *path*, unless the newest already
    holds these exact bytes. Returns the newest version. None (logged) when it
    could not be kept: a version is never worth a failed change."""
    if made_by not in MADE_BY:
        made_by = "jarvis"
    if len(data) > MAX_COPY_BYTES:
        log.info("a version of a %d-byte file was not kept (too large)", len(data))
        return None
    key = path_key(path)
    sha = _sha(data)
    suffix = Path(str(path)).suffix.lower()[:12]
    try:
        existing = versions_of(engine, path)
        if existing and existing[-1].sha256 == sha:
            return existing[-1]
        n = (existing[-1].n + 1) if existing else 1
        folder = Path(home) / DIRNAME / key
        folder.mkdir(parents=True, exist_ok=True)
        copy = folder / f"{n}{suffix}"
        from ..tools.base import atomic_write_bytes

        atomic_write_bytes(copy, data)
        row = DocVersion(
            path_key=key, path=storable_text(str(path)), n=n, sha256=sha, size=len(data),
            copy_path=str(copy), made_by=made_by, turn_id=str(turn_id or "")[:80],
            words=str(words or "")[:300],
        )
        with session_scope(engine) as s:
            s.add(row)
            s.commit()
            s.refresh(row)
            s.expunge(row)
        sweep(engine, home, path=path)
        return row
    except Exception:  # noqa: BLE001
        log.warning("a version of a document could not be kept", exc_info=True)
        return None


def keep_current(engine: Any, home: "str | Path", path: "str | Path") -> "DocVersion | None":
    """Before a change: keep the file as it is now, as YOURS, when no version
    holds it yet (the first change, or the file changed elsewhere since)."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return record(engine, home, path, data, made_by="you")


def listing(engine: Any, path: "str | Path") -> "dict[str, Any]":
    """What the canvas's version line reads: every version, and whether the
    file still holds the newest one."""
    rows = versions_of(engine, path)
    try:
        current = _sha(Path(path).read_bytes())
    except OSError:
        current = ""
    return {
        "path": str(path),
        "versions": [_row(v) for v in rows],
        "current_sha256": current,
        "current_n": next((v.n for v in reversed(rows) if v.sha256 == current), 0),
    }


def read_copy(v: DocVersion) -> bytes:
    p = Path(v.copy_path)
    data = p.read_bytes()
    if _sha(data) != v.sha256:
        raise ValueError("this version's kept copy was changed, so it was not used")
    return data


def restore(engine: Any, home: "str | Path", version_id: str) -> "dict[str, Any]":
    """Write a version back to its file as a NEW version. The file as it is
    now is kept first when no version holds it, so the restore can be undone
    by restoring that one. Raises ``LookupError`` / ``ValueError`` /
    ``OSError`` with plain words."""
    v = get_version(engine, version_id)
    if v is None:
        raise LookupError("that version is not kept any more")
    data = read_copy(v)
    target = Path(v.path)
    if keep_current(engine, home, target) is None and target.exists():
        # 34-a review: the file as it is now could not be kept (too large, a
        # read or disk fault). Writing over it would leave it kept nowhere, so
        # the restore goes on only when an earlier version already holds it.
        try:
            now = _sha(target.read_bytes())
        except OSError:
            now = ""
        if not now or not any(r.sha256 == now for r in versions_of(engine, target)):
            raise OSError(
                "The file as it is now could not be kept first, so it was not "
                "replaced. Nothing was changed."
            )
    from ..tools.base import atomic_write_bytes

    atomic_write_bytes(target, data)
    row = record(
        engine, home, target, data, made_by="you",
        words=f"restored version {v.n}",
    )
    # The restore always shows as its own version, even when the bytes match
    # the newest (a restore of the newest is a no-op and says so).
    return {"restored": v.n, "version": _row(row) if row else None, "path": str(target)}


def sweep(engine: Any, home: "str | Path", *, path: "str | Path | None" = None) -> int:
    """D-34.1: drop versions past the newest 50 of a document, and versions
    older than 30 days, never a document's newest. One document (*path*) or
    all. Returns how many were removed. Never raises."""
    removed = 0
    try:
        cutoff = utcnow() - timedelta(days=KEEP_DAYS)
        with session_scope(engine) as s:
            q = select(DocVersion)
            if path is not None:
                q = q.where(DocVersion.path_key == path_key(path))
            rows = list(s.exec(q.order_by(DocVersion.path_key, DocVersion.n)))
            by_key: dict[str, list[DocVersion]] = {}
            for r in rows:
                by_key.setdefault(r.path_key, []).append(r)
            gone: list[DocVersion] = []
            for _key, vs in by_key.items():
                newest = vs[-1]
                for idx, r in enumerate(vs):
                    if r is newest:
                        continue
                    too_many = idx < len(vs) - KEEP_VERSIONS
                    created = r.created_at
                    if created is not None and created.tzinfo is None and cutoff.tzinfo is not None:
                        created = created.replace(tzinfo=cutoff.tzinfo)
                    too_old = created is not None and created < cutoff
                    if too_many or too_old:
                        gone.append(r)
            for r in gone:
                try:
                    Path(r.copy_path).unlink(missing_ok=True)
                except OSError:
                    continue  # kept until the copy can go
                s.delete(r)
                removed += 1
            s.commit()
        root = Path(home) / DIRNAME
        if root.is_dir():
            for folder in root.iterdir():
                try:
                    if folder.is_dir() and not any(folder.iterdir()):
                        shutil.rmtree(folder, ignore_errors=True)
                except OSError:
                    continue
    except Exception:  # noqa: BLE001 — a tidy-up never fails a change
        log.warning("the document versions could not be tidied", exc_info=True)
    return removed
