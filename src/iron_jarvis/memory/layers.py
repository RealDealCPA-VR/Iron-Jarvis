"""Layered memory manager (§21).

``MemoryLayers`` is the front door to the four-tier hierarchy
(session < project < user < org). It owns a ``SqliteVectorRetriever`` for
similarity search and provides upsert-by-key reads/writes on top of it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Engine, func
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from .embeddings import Embedder, MockEmbedder, embed_with_model
from .models import MemoryRecord
from .retrieval import SqliteVectorRetriever, decode_embedding, encode_embedding

if TYPE_CHECKING:
    from ..core.config import Config


class MemoryLayers:
    """Read/write/search across the layered memory hierarchy (§21, §22)."""

    LAYERS = ("session", "project", "user", "org")

    def __init__(
        self,
        engine: Engine,
        embedder: Embedder | None = None,
        config: "Config | None" = None,
    ) -> None:
        self.engine = engine
        # The SHARED embedder (real Ollama when reachable, else the offline mock)
        # is threaded in from the platform so working-memory recall ranks against
        # the SAME vectors as file search + Total Recall. None degrades gracefully
        # to the deterministic offline MockEmbedder (today's default behavior).
        self.embedder = embedder or MockEmbedder()
        self.config = config
        self.retriever = SqliteVectorRetriever(engine, self.embedder)

    def _check_layer(self, layer: str) -> None:
        if layer not in self.LAYERS:
            raise ValueError(
                f"unknown memory layer '{layer}'; expected one of {self.LAYERS}"
            )

    def write(
        self,
        layer: str,
        key: str,
        text: str,
        scope_id: str | None = None,
        *,
        origin: "tuple[str | None, str | None] | None" = None,
        local_only: bool | None = None,
    ) -> MemoryRecord:
        """Upsert by (layer, key, scope_id): update text in place if present, else insert.

        v1.499.3: a secret-looking value in *text* (``sk-…``, ``password=…``,
        ``Bearer …``) is stored MASKED (``detections.redact.mask``): memory is
        retrieved into later prompts.

        v1.501.0 (north-star 1.2): ``origin`` = ``(origin_session,
        origin_folder)`` stamps where the entry was written (``memory_write``
        passes it; ``memory/origin.py`` reads it). None leaves the columns as
        they are (every other caller: the Memory page, the CLI).

        C11-A4: ``local_only=True`` preserves Local-only protection on restores
        and updates even outside an active Local-only scope."""
        self._check_layer(layer)
        from ..detections.redact import mask

        text = mask(text) if isinstance(text, str) else text
        # C6-A6 (P0) / C11-A4 (P0): Stamp Local-only whenever written inside a
        # Local-only scope (failing closed to True if egress scope cannot be
        # read) or explicitly marked local_only=True by the caller (e.g. undo).
        try:
            from ..providers import egress as _egress

            _sc = _egress.current_scope()
            _scope_local = bool(_sc.on or _sc.unread)
        except Exception:  # noqa: BLE001 — fail closed
            _scope_local = True
        _is_local = bool(_scope_local or local_only is True)
        conds = [MemoryRecord.layer == layer, MemoryRecord.key == key]
        if scope_id is None:
            conds.append(MemoryRecord.scope_id.is_(None))
        else:
            conds.append(MemoryRecord.scope_id == scope_id)
        with session_scope(self.engine) as db:
            row = db.exec(select(MemoryRecord).where(*conds)).first()
            if row is not None:
                cur_model = str(getattr(self.embedder, "model", "") or "")
                old_vec, old_model = decode_embedding(row.embedding_json)
                unchanged_vec = (
                    row.text == text
                    and bool(old_vec)
                    and bool(cur_model)
                    and old_model == cur_model
                )
                row.text = text
                if not unchanged_vec:
                    # 16-a: tagged with the model that made it (as a new row is),
                    # so a change of search model can tell this row needs reading
                    # again (memory/meaning.reread_pass) instead of ranking it
                    # against another model's vectors of the same length.
                    vec, made_by = embed_with_model(self.embedder, text)
                    row.embedding_json = encode_embedding(vec, made_by)
                row.created_at = utcnow()
                if origin is not None:
                    row.origin_session, row.origin_folder = origin
                if _is_local:
                    row.local_only = True
                db.add(row)
                db.commit()
                db.refresh(row)  # re-load expired attrs before the session closes
                self.retriever._invalidate_cache()
                return row
        # new record -> let the retriever embed + persist it
        record = MemoryRecord(
            layer=layer,
            scope_id=scope_id,
            key=key,
            text=text,
            local_only=_is_local,
        )
        if origin is not None:
            record.origin_session, record.origin_folder = origin
        return self.retriever.add(record)

    def find(self, layer: str, key: str, scope_id: str | None = None) -> MemoryRecord | None:
        """The one row for (layer, key, scope_id), or None (v1.501.0: the
        undo capture and the wall read the whole row, not only its text)."""
        self._check_layer(layer)
        return self._find(layer, key, scope_id)

    def read(self, layer: str, key: str, scope_id: str | None = None) -> str | None:
        """Return the stored text for (layer, key, scope_id) or None if absent."""
        record = self._find(layer, key, scope_id)
        return record.text if record is not None else None

    def list(
        self,
        layer: str,
        scope_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[MemoryRecord]:
        """List records in a layer; scope_id filters by scope when given."""
        stmt = select(MemoryRecord).where(MemoryRecord.layer == layer)
        if scope_id is not None:
            stmt = stmt.where(MemoryRecord.scope_id == scope_id)
        if limit is not None:
            stmt = stmt.limit(max(0, int(limit)))
        with session_scope(self.engine) as db:
            return list(db.exec(stmt))

    def counts_by_layer(self) -> dict[str, int]:
        """Row count per layer in ONE SQL ``GROUP BY`` query — avoids loading
        every ``MemoryRecord`` and its 15-20 KB ``embedding_json`` blob."""
        counts: dict[str, int] = {layer: 0 for layer in self.LAYERS}
        with session_scope(self.engine) as db:
            rows = db.exec(
                select(MemoryRecord.layer, func.count(MemoryRecord.id)).group_by(
                    MemoryRecord.layer
                )
            ).all()
        for layer, n in rows:
            counts[str(layer)] = int(n or 0)
        return counts

    def search(
        self,
        query: str,
        k: int = 5,
        layer: str | None = None,
        scope_id: str | None = None,
    ) -> list[tuple[MemoryRecord, float]]:
        """Cosine-similarity search across (optionally) a single layer/scope (§22)."""
        return self.retriever.search(query, k=k, layer=layer, scope_id=scope_id)

    def delete(self, layer: str, key: str, scope_id: str | None = None) -> bool:
        """Remove one remembered row. Returns False when nothing matched —
        the graph's node-delete wants a 404 it can trust, not a silent no-op
        that leaves the node on screen after a refresh."""
        self._check_layer(layer)
        conds = [MemoryRecord.layer == layer, MemoryRecord.key == key]
        if scope_id is None:
            conds.append(MemoryRecord.scope_id.is_(None))
        else:
            conds.append(MemoryRecord.scope_id == scope_id)
        with session_scope(self.engine) as db:
            r = db.exec(select(MemoryRecord).where(*conds)).first()
            if r is None:
                return False
            db.delete(r)
            db.commit()
        self.retriever._invalidate_cache()
        return True

    def _find(
        self, layer: str, key: str, scope_id: str | None
    ) -> MemoryRecord | None:
        conds = [MemoryRecord.layer == layer, MemoryRecord.key == key]
        if scope_id is None:
            conds.append(MemoryRecord.scope_id.is_(None))
        else:
            conds.append(MemoryRecord.scope_id == scope_id)
        with session_scope(self.engine) as db:
            return db.exec(select(MemoryRecord).where(*conds)).first()
