"""Persistent embedding cache (§22 retrieval — Total Recall).

Embeddings are expensive to recompute (especially over a real local model), so
this module persists every computed vector keyed by ``(source, chunk_id, model)``
in a single :class:`EmbeddingRecord` table. A cached row is reused *only* when its
stored ``text_hash`` and ``model`` still match, so an embedding is recomputed
exactly when the underlying text or the embedding model changes — making repeated
indexing incremental and survive a daemon restart.

Importing this module registers ``EmbeddingRecord`` on ``SQLModel.metadata`` so
the table auto-creates via ``init_db`` (it is imported by ``memory.embeddings``,
which the platform loads before ``init_db`` runs). Dependency-free: it reuses the
shared ``core/db`` SQLite engine only.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import Engine, UniqueConstraint, delete, func
from sqlmodel import Field, Session, SQLModel, select

from ..core.ids import new_uid, utcnow

#: Hard cap on cached rows. Content-addressed rows from edited chunks + ephemeral
#: query embeddings would otherwise grow without bound, so we keep the newest
#: MAX_ROWS by created_at and evict the rest (checked every _PRUNE_EVERY writes).
MAX_ROWS = 50_000
_PRUNE_EVERY = 1000
#: Bounded hot-vector LRU so repeated search queries skip SQLite + JSON decode.
_MEM_CACHE_MAX = 256


def text_hash(text: str) -> str:
    """Stable content hash used to detect when a chunk's text has changed."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class EmbeddingRecord(SQLModel, table=True):
    """One cached embedding vector for a chunk of text under a given model."""

    __table_args__ = (
        UniqueConstraint("source", "chunk_id", "model", name="uq_embedding_chunk"),
    )

    id: str = Field(default_factory=lambda: new_uid("emb"), primary_key=True)
    source: str = Field(default="", index=True)  # logical owner (e.g. a root/file)
    chunk_id: str = Field(default="", index=True)  # stable id within the source
    text_hash: str = Field(default="", index=True)  # sha256 of the embedded text
    model: str = Field(default="", index=True)  # embedder identity (dims differ!)
    vector_json: str = "[]"  # JSON list[float]
    created_at: datetime = Field(default_factory=utcnow)


class EmbeddingStore:
    """Read/write the persistent embedding cache against the shared engine."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._put_count = 0
        self._mem_lock = threading.Lock()
        # (source, chunk_id, model) -> (text_hash, tuple[float, ...])
        self._mem: OrderedDict[tuple[str, str, str], tuple[str, tuple[float, ...]]] = OrderedDict()

    def _mem_get(self, key: tuple[str, str, str], h: str) -> list[float] | None:
        with self._mem_lock:
            hit = self._mem.get(key)
            if hit is not None and hit[0] == h:
                self._mem.move_to_end(key)
                return list(hit[1])
        return None

    def _mem_put(self, key: tuple[str, str, str], h: str, vec: list[float]) -> None:
        frozen = tuple(float(x) for x in vec)
        with self._mem_lock:
            self._mem[key] = (h, frozen)
            self._mem.move_to_end(key)
            while len(self._mem) > _MEM_CACHE_MAX:
                self._mem.popitem(last=False)

    def _prune(self, db: Session) -> None:
        """Evict oldest rows beyond MAX_ROWS so the cache can't grow unbounded."""
        total = db.scalar(select(func.count()).select_from(EmbeddingRecord)) or 0
        if total <= MAX_ROWS:
            return
        excess = total - MAX_ROWS
        old_ids = list(
            db.exec(
                select(EmbeddingRecord.id)
                .order_by(EmbeddingRecord.created_at)
                .limit(excess)
            )
        )
        if old_ids:
            db.exec(delete(EmbeddingRecord).where(EmbeddingRecord.id.in_(old_ids)))
            db.commit()
            with self._mem_lock:
                self._mem.clear()

    @staticmethod
    def _chunk_id(text: str, chunk_id: str | None) -> str:
        # When no explicit chunk id is given (the plain ``embed(text)`` path), key
        # the row by the text hash itself so identical text dedupes to one row.
        return chunk_id if chunk_id is not None else text_hash(text)

    def get(
        self, text: str, *, model: str, source: str = "", chunk_id: str | None = None
    ) -> list[float] | None:
        """Return the cached vector, or None when missing / text or model changed."""
        cid = self._chunk_id(text, chunk_id)
        h = text_hash(text)
        mem_key = (source, cid, model)
        cached = self._mem_get(mem_key, h)
        if cached is not None:
            return cached
        with Session(self.engine) as db:
            row = db.exec(
                select(EmbeddingRecord).where(
                    EmbeddingRecord.source == source,
                    EmbeddingRecord.chunk_id == cid,
                    EmbeddingRecord.model == model,
                )
            ).first()
            if row is not None and row.text_hash == h:
                try:
                    vec = [float(x) for x in json.loads(row.vector_json)]
                except (ValueError, TypeError):
                    return None
                self._mem_put(mem_key, h, vec)
                return vec
        return None

    def put(
        self,
        text: str,
        vector: list[float],
        *,
        model: str,
        source: str = "",
        chunk_id: str | None = None,
    ) -> None:
        """Upsert the cached vector for ``(source, chunk_id, model)``."""
        cid = self._chunk_id(text, chunk_id)
        h = text_hash(text)
        payload = json.dumps([float(x) for x in vector])
        def _find(db):
            return db.exec(
                select(EmbeddingRecord).where(
                    EmbeddingRecord.source == source,
                    EmbeddingRecord.chunk_id == cid,
                    EmbeddingRecord.model == model,
                )
            ).first()

        from sqlalchemy.exc import IntegrityError

        with Session(self.engine) as db:
            row = _find(db)
            if row is None:
                row = EmbeddingRecord(
                    source=source, chunk_id=cid, model=model, text_hash=h, vector_json=payload
                )
            else:
                row.text_hash = h
                row.vector_json = payload
                row.created_at = utcnow()
            db.add(row)
            try:
                db.commit()
            except IntegrityError:
                # A concurrent first-write committed the same unique key between our
                # SELECT and INSERT — converge by updating the now-existing row.
                db.rollback()
                existing = _find(db)
                if existing is not None:
                    existing.text_hash = h
                    existing.vector_json = payload
                    existing.created_at = utcnow()
                    db.add(existing)
                    db.commit()
            self._mem_put((source, cid, model), h, vector)
            self._put_count += 1
            if self._put_count % _PRUNE_EVERY == 0:
                try:
                    self._prune(db)
                except Exception:  # GC is best-effort; never break embedding
                    pass

    def get_or_compute(
        self,
        embed_fn: Callable[[str], list[float]],
        text: str,
        *,
        model: str,
        source: str = "",
        chunk_id: str | None = None,
    ) -> list[float]:
        """Cache-through: return the cached vector or compute, store, and return it.

        A cache read/write failure must never break embedding — on any cache error
        we fall back to computing the vector directly.
        """
        try:
            cached = self.get(text, model=model, source=source, chunk_id=chunk_id)
        except Exception:
            cached = None
        if cached is not None:
            return cached
        vec = embed_fn(text)
        try:
            self.put(text, vec, model=model, source=source, chunk_id=chunk_id)
        except Exception:
            pass  # caching is best-effort; the live vector is what matters
        return vec

    def get_many(
        self, texts: list[str], *, model: str, source: str = ""
    ) -> list[list[float] | None]:
        """Batch lookup for plain (content-hashed) texts in ONE SQL query per
        400 misses. Returns a list aligned with *texts* (``None`` on miss)."""
        if not texts:
            return []
        hashes = [text_hash(t) for t in texts]
        out: list[list[float] | None] = [None] * len(texts)
        missing_by_cid: dict[str, list[int]] = {}
        for i, h in enumerate(hashes):
            mem_key = (source, h, model)
            cached = self._mem_get(mem_key, h)
            if cached is not None:
                out[i] = cached
            else:
                missing_by_cid.setdefault(h, []).append(i)
        if not missing_by_cid:
            return out
        cids = list(missing_by_cid.keys())
        with Session(self.engine) as db:
            for start in range(0, len(cids), 400):
                batch_cids = cids[start : start + 400]
                rows = db.exec(
                    select(EmbeddingRecord).where(
                        EmbeddingRecord.source == source,
                        EmbeddingRecord.model == model,
                        EmbeddingRecord.chunk_id.in_(batch_cids),  # type: ignore[attr-defined]
                    )
                ).all()
                for row in rows:
                    if row.text_hash != row.chunk_id:
                        continue
                    try:
                        vec = [float(x) for x in json.loads(row.vector_json)]
                    except (ValueError, TypeError):
                        continue
                    self._mem_put((source, row.chunk_id, model), row.text_hash, vec)
                    for idx in missing_by_cid.get(row.chunk_id, ()):
                        out[idx] = list(vec)
        return out

    def put_many(
        self,
        texts: list[str],
        vectors: list[list[float]],
        *,
        model: str,
        source: str = "",
    ) -> None:
        """Batch upsert for plain (content-hashed) texts in one transaction."""
        if not texts or len(texts) != len(vectors):
            return
        # Deduplicate by hash within the batch so UNIQUE(source, chunk_id, model)
        # cannot collide inside a single transaction.
        by_hash: dict[str, tuple[str, list[float]]] = {}
        for t, v in zip(texts, vectors):
            h = text_hash(t)
            by_hash[h] = (t, v)
        if not by_hash:
            return
        from sqlalchemy.exc import IntegrityError

        cids = list(by_hash.keys())
        try:
            with Session(self.engine) as db:
                existing: dict[str, EmbeddingRecord] = {}
                for start in range(0, len(cids), 400):
                    batch_cids = cids[start : start + 400]
                    for row in db.exec(
                        select(EmbeddingRecord).where(
                            EmbeddingRecord.source == source,
                            EmbeddingRecord.model == model,
                            EmbeddingRecord.chunk_id.in_(batch_cids),  # type: ignore[attr-defined]
                        )
                    ).all():
                        existing[row.chunk_id] = row
                now = utcnow()
                for h, (_t, vec) in by_hash.items():
                    payload = json.dumps([float(x) for x in vec])
                    row = existing.get(h)
                    if row is None:
                        row = EmbeddingRecord(
                            source=source,
                            chunk_id=h,
                            model=model,
                            text_hash=h,
                            vector_json=payload,
                            created_at=now,
                        )
                    else:
                        row.text_hash = h
                        row.vector_json = payload
                        row.created_at = now
                    db.add(row)
                db.commit()
                for h, (_t, vec) in by_hash.items():
                    self._mem_put((source, h, model), h, vec)
                prev_bucket = self._put_count // _PRUNE_EVERY
                self._put_count += len(by_hash)
                if self._put_count // _PRUNE_EVERY > prev_bucket:
                    try:
                        self._prune(db)
                    except Exception:
                        pass
        except IntegrityError:
            # Concurrent race on a batch insert: converge cleanly per item.
            for _h, (t, vec) in by_hash.items():
                self.put(t, vec, model=model, source=source)
