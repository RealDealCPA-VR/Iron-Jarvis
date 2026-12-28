"""Durable store for code artifacts (v1.95.0).

Mirrors :class:`~iron_jarvis.workflows.store.WorkflowStore`: SQLModel rows, the
refresh-before-detach pattern so a returned record stays usable after the
session closes, and every write bounded so an agent loop cannot grow the DB
without limit.

Dedup matters more here than in the workflow store. An agent often re-runs a
script it is iterating on, and one row per keystroke would bury the useful ones,
so ``save`` UPSERTS on (session_id, name): same script, same session = the same
artifact with a new outcome. A different session always starts a new row —
provenance stays honest.
"""

from __future__ import annotations

import re
import threading
from typing import Iterable

from sqlalchemy import Engine, text as _sql_text
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..tools.runcode import current_code_provenance, mask_code_text
from .models import CodeArtifactRecord

#: Stored source cap. run_code is for small scripts; anything larger is a
#: project, not an artifact. Truncation is visible (a marker is appended).
MAX_SOURCE = 100_000
#: Stored output cap — independent of the tool's own 12k display cap.
MAX_OUTPUT = 20_000


def _tokens(text: str) -> list[str]:
    """Lowercase alphanumeric tokens for relevance ranking (as in skills)."""
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _clip(text: str, limit: int, what: str) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[{what} truncated at {limit} chars]"


def _attach_meta(row: CodeArtifactRecord, local_only: bool, origin_folder: str) -> CodeArtifactRecord:
    object.__setattr__(row, "local_only", bool(local_only))
    object.__setattr__(row, "origin_folder", str(origin_folder or ""))
    return row


class CodeArtifactStore:
    """Persist / list / fetch / re-record / delete saved scripts."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._cols_lock = threading.Lock()
        self._cols_ready = False

    def _ensure_meta_columns(self) -> None:
        """C8-A2 (P0): Ensure additive ``local_only`` and ``origin_folder``
        columns exist on ``codeartifactrecord`` (idempotent across restarts)."""
        if self._cols_ready:
            return
        with self._cols_lock:
            if self._cols_ready:
                return
            with self.engine.begin() as conn:
                existing = {
                    str(r[1])
                    for r in conn.execute(_sql_text("PRAGMA table_info(codeartifactrecord)")).fetchall()
                }
                if "local_only" not in existing:
                    try:
                        conn.execute(
                            _sql_text(
                                "ALTER TABLE codeartifactrecord "
                                "ADD COLUMN local_only INTEGER NOT NULL DEFAULT 0"
                            )
                        )
                    except Exception:  # noqa: BLE001 — concurrent DDL already added it
                        pass
                if "origin_folder" not in existing:
                    try:
                        conn.execute(
                            _sql_text(
                                "ALTER TABLE codeartifactrecord "
                                "ADD COLUMN origin_folder TEXT NOT NULL DEFAULT ''"
                            )
                        )
                    except Exception:  # noqa: BLE001 — concurrent DDL already added it
                        pass
            self._cols_ready = True

    def meta_map(self, artifact_ids: Iterable[str]) -> dict[str, tuple[bool, str]]:
        """Return ``{artifact_id: (local_only, origin_folder)}`` for the given ids."""
        ids = sorted({str(aid) for aid in artifact_ids if aid})
        if not ids:
            return {}
        self._ensure_meta_columns()
        out: dict[str, tuple[bool, str]] = {}
        with self.engine.connect() as conn:
            for start in range(0, len(ids), 400):
                chunk = ids[start : start + 400]
                placeholders = ", ".join(f":id_{i}" for i in range(len(chunk)))
                params = {f"id_{i}": aid for i, aid in enumerate(chunk)}
                rows = conn.execute(
                    _sql_text(
                        f"SELECT id, local_only, origin_folder FROM codeartifactrecord "
                        f"WHERE id IN ({placeholders})"
                    ),
                    params,
                ).fetchall()
                for rid, lo_val, folder_val in rows:
                    out[str(rid)] = (bool(lo_val), str(folder_val or ""))
        return out

    def meta_for(self, artifact_id: str) -> tuple[bool, str]:
        return self.meta_map([artifact_id]).get(str(artifact_id), (False, ""))

    def _hydrate(self, rows: list[CodeArtifactRecord]) -> list[CodeArtifactRecord]:
        if not rows:
            return rows
        meta = self.meta_map(r.id for r in rows)
        for r in rows:
            lo, folder = meta.get(r.id, (False, ""))
            _attach_meta(r, lo, folder)
        return rows

    def save(
        self,
        name: str,
        language: str,
        source: str,
        *,
        description: str = "",
        origin: str = "run_code",
        session_id: str | None = None,
        project_id: str | None = None,
        exit_code: int | None = None,
        output: str = "",
        count_run: bool = True,
        local_only: bool | None = None,
        origin_folder: str | None = None,
    ) -> CodeArtifactRecord:
        """Upsert by (session_id, name) — see the module docstring on why.

        Records the run outcome at the same time, so the common case (an agent
        ran a script) is a single call. ``count_run=False`` stores the source
        WITHOUT claiming it executed — a hand-saved script has not run yet, and
        reporting "1 run, exit None" would be a small lie on the card.
        Returns the refreshed record.

        C8-A2 (P0): masks secret-shaped values in ``source``, ``description``,
        and ``output`` before storing, and stamps ``local_only`` +
        ``origin_folder`` provenance from the active context (monotonic
        upgrade on upsert so a Local-only artifact can never be downgraded).
        """
        self._ensure_meta_columns()
        name = (name or "").strip() or "untitled"
        src = _clip(mask_code_text(source or ""), MAX_SOURCE, "source")
        desc = mask_code_text(description or "")
        out = _clip(mask_code_text(output or ""), MAX_OUTPUT, "output")
        ctx_lo, ctx_folder = current_code_provenance(self.engine, session_id)
        eff_lo = bool(local_only) if local_only is not None else ctx_lo
        eff_folder = (
            str(origin_folder).strip() if origin_folder is not None else ctx_folder
        )
        now = utcnow()
        with session_scope(self.engine) as db:
            row = db.exec(
                select(CodeArtifactRecord)
                .where(CodeArtifactRecord.name == name)
                .where(CodeArtifactRecord.session_id == session_id)
            ).first()
            if row is None:
                row = CodeArtifactRecord(
                    name=name,
                    language=language,
                    source=src,
                    description=desc,
                    origin=origin,
                    session_id=session_id,
                    project_id=project_id,
                )
            else:
                row.language = language
                row.source = src
                if desc:
                    row.description = desc
                if project_id:
                    row.project_id = project_id
                row.updated_at = now
            if count_run:
                row.run_count += 1
                row.last_run_at = now
                row.last_exit_code = exit_code
                row.last_output = out
            db.add(row)
            db.commit()
            db.refresh(row)  # un-expire attrs so the detached record stays usable
            row_id = row.id
        with self.engine.begin() as conn:
            conn.execute(
                _sql_text(
                    "UPDATE codeartifactrecord "
                    "SET local_only = CASE WHEN local_only = 1 THEN 1 ELSE :lo END, "
                    "    origin_folder = CASE WHEN :folder != '' THEN :folder ELSE origin_folder END "
                    "WHERE id = :rid"
                ),
                {"lo": 1 if eff_lo else 0, "folder": eff_folder, "rid": row_id},
            )
            got = conn.execute(
                _sql_text(
                    "SELECT local_only, origin_folder FROM codeartifactrecord WHERE id = :rid"
                ),
                {"rid": row_id},
            ).first()
        final_lo = bool(got[0]) if got else eff_lo
        final_folder = str(got[1] or "") if got else eff_folder
        return _attach_meta(row, final_lo, final_folder)

    def list(self, project_id: str | None = None) -> list[CodeArtifactRecord]:
        """Saved scripts, most recently touched first; optionally one project's."""
        self._ensure_meta_columns()
        stmt = select(CodeArtifactRecord)
        if project_id:
            stmt = stmt.where(CodeArtifactRecord.project_id == project_id)
        with session_scope(self.engine) as db:
            rows = list(db.exec(stmt))
        rows = self._hydrate(rows)
        return sorted(rows, key=lambda r: r.updated_at, reverse=True)

    def get(self, artifact_id: str) -> CodeArtifactRecord | None:
        self._ensure_meta_columns()
        with session_scope(self.engine) as db:
            row = db.get(CodeArtifactRecord, artifact_id)
        if row is None:
            return None
        lo, folder = self.meta_for(row.id)
        return _attach_meta(row, lo, folder)

    def search(self, query: str, k: int = 5) -> list[CodeArtifactRecord]:
        """Rank saved scripts against ``query`` — "has this already been solved?"

        Token overlap over purpose + name + source, mirroring
        ``SkillRegistry.search`` (deterministic, offline, no embedder call on a
        path an agent hits mid-task). The purpose is weighted highest because it
        is the sentence describing the PROBLEM; source matches still count, so
        "openpyxl" finds the script that used it even when the purpose doesn't
        say so.

        A script that last FAILED is not hidden — it may still be the closest
        prior art — but it sorts below working ones, so the agent reaches for
        something proven first. Callers must surface ``last_exit_code`` rather
        than implying every hit is known-good.
        """
        terms = set(_tokens(query))
        if not terms:
            return []
        scored: list[tuple[int, int, CodeArtifactRecord]] = []
        for rec in self.list():
            purpose_hit = len(terms & set(_tokens(f"{rec.description} {rec.name}")))
            source_hit = len(terms & set(_tokens(rec.source or "")))
            score = purpose_hit * 3 + source_hit
            if score:
                # Sort key: score desc, then working-before-broken.
                scored.append((score, 1 if rec.last_exit_code == 0 else 0, rec))
        scored.sort(key=lambda t: (-t[0], -t[1], t[2].name))
        return [rec for _, _, rec in scored[: max(1, int(k))]]

    def record_run(
        self, artifact_id: str, exit_code: int, output: str
    ) -> CodeArtifactRecord | None:
        """Stamp the outcome of a RE-RUN (source untouched), masking secrets
        in ``output`` before persisting (C8-A2)."""
        self._ensure_meta_columns()
        safe_output = _clip(mask_code_text(output or ""), MAX_OUTPUT, "output")
        with session_scope(self.engine) as db:
            row = db.get(CodeArtifactRecord, artifact_id)
            if row is None:
                return None
            row.run_count += 1
            row.last_run_at = utcnow()
            row.last_exit_code = exit_code
            row.last_output = safe_output
            db.add(row)
            db.commit()
            db.refresh(row)
            row_id = row.id
            sid = row.session_id
        ctx_lo, _ = current_code_provenance(self.engine, sid)
        if ctx_lo:
            with self.engine.begin() as conn:
                conn.execute(
                    _sql_text(
                        "UPDATE codeartifactrecord SET local_only = 1 WHERE id = :rid"
                    ),
                    {"rid": row_id},
                )
        lo, folder = self.meta_for(row_id)
        return _attach_meta(row, lo, folder)

    def delete(self, artifact_id: str) -> bool:
        """Remove one saved script; False when the id is unknown."""
        with session_scope(self.engine) as db:
            row = db.get(CodeArtifactRecord, artifact_id)
            if row is None:
                return False
            db.delete(row)
            db.commit()
            return True
