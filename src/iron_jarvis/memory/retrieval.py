"""Vector retrieval (§22 retrieval pipeline).

``Retriever`` is the storage-agnostic contract. ``SqliteVectorRetriever`` is the
default backend: it keeps each embedding inline on the ``MemoryRecord`` row and
ranks candidates by numpy cosine similarity against the query embedding. Moving
to pgvector swaps this class without touching the layer manager.

**A stored vector carries the identity of the embedder that produced it.**
``build_embedder`` picks per BOOT — the offline ``MockEmbedder`` is 64-dim, a
local ``nomic-embed-text`` is 768-dim — so a daily driver whose Ollama is
sometimes up writes rows under one embedder and queries them under the other.
The old format was a bare JSON list, and the ranker simply DROPPED every row
whose vector length differed from the query's: a week of remembered facts went
permanently invisible to recall while the rows sat intact in SQLite and the
awareness index kept advertising them. That is the project's own named
anti-goal — a degraded retrieval wearing the same face as no-such-memory.

So: a vector is now stored as ``{"model": ..., "dim": n, "v": [...]}`` (a bare
list still decodes, untagged — this is additive, never a migration), a
non-comparable row is ranked LEXICALLY instead of dropped, and
:meth:`SqliteVectorRetriever.search_report` hands back a note saying it
happened. Lexical rescue rather than lazy re-embedding is deliberate: recall is
a READ path, and re-embedding N rows would mean N blocking HTTP calls to Ollama
per search plus writes from a read. Rows repair themselves as they are rewritten.
"""

from __future__ import annotations

import json
import math
import re
import threading
from abc import ABC, abstractmethod
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Engine, func
from sqlmodel import select

from ..core.db import session_scope
from ..core.logging import get_logger
from .embeddings import (
    Embedder,
    _mock_content_tokens,
    embed_query_with_model,
    embed_with_model,
)
from .models import MemoryRecord

_log = get_logger("retrieval")


#: Safety cap on the candidate rows a single recall scores — high enough that a
#: real (layer,scope) never truncates in practice (a scope reaching this takes far
#: longer than "weeks"), low enough to bound memory/parse on a pathological store.
#: Cosine is VECTORIZED (one numpy matmul), so scoring this many stays fast.
_MAX_RECALL_CANDIDATES = 10000

#: A keyword rescue is a WEAKER claim than a real cosine hit, so it is damped into
#: the lower half of the [0,1] band every store here ranks in: surfaced, never
#: allowed to outrank genuine similarity.
_ORPHAN_DAMP = 0.5

_WORD = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_WORD.findall((text or "").lower()))


def _lexical(query_tokens: set[str], text: str) -> float:
    """Fraction of query terms present in the text, in ``[0,1]`` — the same cheap
    offline relevance ``memory/fabric.py`` gives its non-embedded stores. Kept
    local so the retriever stays dependency-free (it is imported at package init).
    """
    if not query_tokens:
        return 0.0
    return len(query_tokens & _tokens(text)) / len(query_tokens)


def embedder_model(embedder: object) -> str:
    """The identity an embedder stamps on the vectors it produces (``""`` when it
    declares none — a test stub, say, which then behaves exactly as before)."""
    return str(getattr(embedder, "model", "") or "")


def encode_embedding(vec: list[float], model: str = "") -> str:
    """JSON for one stored vector, TAGGED with its producing embedder.

    An empty ``model`` writes the legacy bare list, so a caller with no identity
    to record does not fabricate one.
    """
    values = [float(x) for x in vec]
    if not model:
        return json.dumps(values)
    return json.dumps({"model": model, "dim": len(values), "v": values})


def decode_embedding(raw: str | None) -> tuple[list[float], str]:
    """``(vector, producing-model)`` for a stored cell.

    Accepts BOTH shapes: the tagged object and the bare list written before
    v1.192.0 (and still written by other paths). ``""`` means "not recorded",
    which is not the same claim as "written by a different model". Elements are
    left as JSON numbers — the caller coerces, exactly as the old code did, so
    the hot path costs no more than before.
    """
    try:
        data = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return [], ""
    model = ""
    if isinstance(data, dict):
        model = str(data.get("model") or "")
        data = data.get("v")
    return (data if isinstance(data, list) else []), model


def vector_comparable(
    vec: list[float], model: str, *, q_dim: int, q_model: str
) -> bool:
    """Whether a stored vector may be cosine-ranked against the query vector.

    Same dimension AND — when BOTH identities are known — the same model: two
    different 768-dim models produce vectors whose cosine is meaningless. An
    unrecorded identity stays comparable on dimension alone; legacy rows and the
    other bare-list writers must keep ranking exactly as they did.
    """
    if not vec or len(vec) != q_dim:
        return False
    return not (model and q_model and model != q_model)


def _identity_label(model: str, dim: int) -> str:
    if not dim:
        return "no stored vector"
    return f"{model or 'unrecorded embedder'}, {dim} dims"


def _mismatch_note(
    orphans: list[tuple[object, str]],
    total: int,
    rescued: int,
    q_model: str,
    q_dim: int,
) -> str:
    """One honest sentence about rows the active embedder cannot rank."""
    counts: dict[str, int] = {}
    for _row, label in orphans:
        counts[label] = counts.get(label, 0) + 1
    breakdown = ", ".join(f"{n}×[{label}]" for label, n in sorted(counts.items()))
    return (
        f"{len(orphans)} of {total} stored memories carry a vector the active "
        f"embedder ({q_model or 'unrecorded embedder'}, {q_dim} dims) cannot be "
        f"compared against, so they cannot be similarity-ranked: {breakdown}. "
        f"{rescued} matched this query by keyword instead."
    )


def _recency_multiplier(created_at: Any, *, now: datetime | None = None) -> float:
    """Gentle exponential recency multiplier in ``[0.75, 1.0]`` (half-life ~60d)
    so fresh corrections beat stale superseded facts on close relevance while
    freshly written memories keep multiplier ``1.0`` (H8)."""
    if not isinstance(created_at, datetime):
        return 0.90
    dt = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    age_days = max(0.0, (ref - dt).total_seconds() / 86_400.0)
    return 0.75 + 0.25 * math.exp(-age_days / 60.0)


def _stem_match(tok: str, doc_tokens: set[str], doc_stems: set[str]) -> bool:
    if tok in doc_tokens:
        return True
    if "-" not in tok and len(tok) >= 5 and tok[:5] in doc_stems:
        return True
    return False


def _cosine(a: Any, b: Any) -> float:
    from ..core._numpy import np  # lazy one-thread BLAS (PERF-7)

    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


class Retriever(ABC):
    """Storage-agnostic memory index (§22)."""

    @abstractmethod
    def add(self, record: MemoryRecord) -> MemoryRecord:
        """Embed (if needed) and persist a record."""
        ...

    @abstractmethod
    def search(
        self,
        query: str,
        k: int = 5,
        layer: str | None = None,
        scope_id: str | None = None,
    ) -> list[tuple[MemoryRecord, float]]:
        """Return the top-k (record, score) pairs sorted by score desc."""
        ...


#: Maximum cached pre-normalized vector matrices per retriever instance.
_MATRIX_CACHE_MAX = 16
#: Monotonic retriever instance counter (pure int, zero object refs).
_RETRIEVER_SEQ_LOCK = threading.Lock()
_RETRIEVER_SEQ = 0


def _next_retriever_id() -> int:
    global _RETRIEVER_SEQ
    with _RETRIEVER_SEQ_LOCK:
        _RETRIEVER_SEQ += 1
        return _RETRIEVER_SEQ


class SqliteVectorRetriever(Retriever):
    """Default retriever: inline embeddings + numpy cosine ranking (§22)."""

    def __init__(self, engine: Engine, embedder: Embedder) -> None:
        self.engine = engine
        self.embedder = embedder
        self._cache_lock = threading.Lock()
        self._write_epoch = 0
        self._conn_seq = 0
        self._conn_info_key = f"_ij_vec_cid_{_next_retriever_id()}"
        # (layer, scope_id, q_model, q_dim) ->
        #   (fast_token, sig, total_rows, keep, normed_f32_or_None, orphans,
        #    mock_tok_cache_or_None)
        self._matrix_cache: OrderedDict[
            tuple[str | None, str | None, str, int],
            tuple[
                tuple[int, int, int, int] | None,
                tuple[object, ...],
                int,
                list[MemoryRecord],
                Any,
                list[tuple[MemoryRecord, str]],
                tuple[list[frozenset[str]], list[frozenset[str]]] | None,
            ],
        ] = OrderedDict()

    def _invalidate_cache(self) -> None:
        with self._cache_lock:
            self._write_epoch += 1
            self._matrix_cache.clear()

    def _db_fast_token(self, db: Any) -> tuple[int, int, int, int] | None:
        """O(1) SQLite change stamp combining instance write-epoch, monotonic
        per-connection tag in ``sa_conn.connection.info`` (immune to recycled
        ``id(driver)`` across ``NullPool``/``engine.dispose()``),
        ``sqlite3.Connection.total_changes``, and ``PRAGMA data_version``.
        Catches writes from this instance, direct SQL on the same connection
        (including `:memory:`), AND cross-connection/cross-process writes with
        zero table scans or blob reads."""
        try:
            sa_conn = db.connection()
            raw = sa_conn.connection
            driver = getattr(raw, "driver_connection", None) or raw
            total_changes = getattr(driver, "total_changes", None)
            if total_changes is None:
                return None
            info = getattr(raw, "info", None)
            if not isinstance(info, dict):
                return None
            cid = info.get(self._conn_info_key)
            if cid is None:
                with self._cache_lock:
                    self._conn_seq += 1
                    cid = self._conn_seq
                info[self._conn_info_key] = cid
            dv_row = sa_conn.exec_driver_sql("PRAGMA data_version").first()
            dv = int(dv_row[0]) if dv_row is not None else 0
            return (self._write_epoch, int(cid), int(total_changes), dv)
        except Exception:  # noqa: BLE001
            return None

    def _scope_signature(
        self, db: Any, layer: str | None, scope_id: str | None
    ) -> tuple[object, ...]:
        stmt = select(
            func.count(MemoryRecord.id),
            func.max(MemoryRecord.id),
            func.max(MemoryRecord.created_at),
            func.coalesce(func.sum(func.length(MemoryRecord.embedding_json)), 0),
            func.coalesce(func.sum(func.length(MemoryRecord.text)), 0),
        )
        if layer is not None:
            stmt = stmt.where(MemoryRecord.layer == layer)
        if scope_id is not None:
            stmt = stmt.where(MemoryRecord.scope_id == scope_id)
        row = db.exec(stmt).first()
        return tuple(row) if row is not None else (0, None, None, 0, 0)

    def add(self, record: MemoryRecord) -> MemoryRecord:
        if record.embedding_json in ("", "[]"):
            # 16-a: the vector and the name of the model that made it come
            # from ONE base, so a switch in between never mislabels a row.
            vec, made_by = embed_with_model(self.embedder, record.text)
            record.embedding_json = encode_embedding(vec, made_by)
        with session_scope(self.engine) as db:
            db.add(record)
            db.commit()
            db.refresh(record)  # re-load expired attrs before the session closes
        self._invalidate_cache()
        return record

    def search(
        self,
        query: str,
        k: int = 5,
        layer: str | None = None,
        scope_id: str | None = None,
    ) -> list[tuple[MemoryRecord, float]]:
        hits, _note = self.search_report(query, k=k, layer=layer, scope_id=scope_id)
        return hits

    def search_report(
        self,
        query: str,
        k: int = 5,
        layer: str | None = None,
        scope_id: str | None = None,
    ) -> tuple[list[tuple[MemoryRecord, float]], str]:
        """:meth:`search`, plus a note about rows that could NOT be similarity-ranked.

        The note is ``""`` on a clean run. It is non-empty exactly when this store
        holds vectors the ACTIVE embedder cannot compare against (the boot-time
        mock↔Ollama switch), and it names both identities and how many rows the
        keyword fallback rescued — so a caller can tell the user "12 memories are
        here but unrankable" instead of showing them an empty result.
        """
        from ..core._numpy import np  # lazy one-thread BLAS (PERF-7)

        q_vec, q_model = embed_query_with_model(self.embedder, query)
        q = np.asarray(q_vec, dtype=np.float32)
        qn = float(np.linalg.norm(q))
        if qn == 0.0:
            # A query that embeds to nothing is not an embedder mismatch: stay
            # silent rather than blame the store for an empty question.
            return [], ""
        q_dim = int(q.size)
        cache_key = (layer, scope_id, q_model, q_dim)
        with session_scope(self.engine) as db:
            fast_tok = self._db_fast_token(db)
            cached = None
            entry_for_sig = None
            with self._cache_lock:
                entry = self._matrix_cache.get(cache_key)
                if entry is not None:
                    if fast_tok is not None and entry[0] == fast_tok:
                        self._matrix_cache.move_to_end(cache_key)
                        cached = entry
                    else:
                        entry_for_sig = entry
            if cached is not None:
                _ft, _sig, total_rows, keep, normed, orphans, mock_tok_cache = cached
            else:
                sig = self._scope_signature(db, layer, scope_id)
                if sig[0] == 0:
                    return [], ""
                if entry_for_sig is not None and entry_for_sig[1] == sig:
                    _old_ft, _sig, total_rows, keep, normed, orphans, mock_tok_cache = entry_for_sig
                    with self._cache_lock:
                        self._matrix_cache[cache_key] = (
                            fast_tok,
                            sig,
                            total_rows,
                            keep,
                            normed,
                            orphans,
                            mock_tok_cache,
                        )
                        self._matrix_cache.move_to_end(cache_key)
                else:
                    stmt = select(MemoryRecord)
                    if layer is not None:
                        stmt = stmt.where(MemoryRecord.layer == layer)
                    if scope_id is not None:
                        stmt = stmt.where(MemoryRecord.scope_id == scope_id)
                    stmt = stmt.order_by(MemoryRecord.created_at.desc()).limit(_MAX_RECALL_CANDIDATES)
                    rows = list(db.exec(stmt))
                    total_rows = len(rows)
                    if not rows:
                        return [], ""
                    # Vectorized cosine: pre-stack and L2-normalize once per scope
                    # signature so repeated recall turns run one float32 matvec
                    # without re-parsing JSON embeddings on every query.
                    keep = []
                    vecs: list[np.ndarray] = []
                    orphans = []
                    for row in rows:
                        vec, model = decode_embedding(row.embedding_json)
                        if vector_comparable(vec, model, q_dim=q_dim, q_model=q_model):
                            keep.append(row)
                            vecs.append(np.asarray(vec, dtype=np.float32))
                        else:
                            orphans.append((row, _identity_label(model, len(vec))))
                    if vecs:
                        matrix = np.vstack(vecs)
                        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
                        norms[norms == 0.0] = 1.0
                        normed = matrix / norms
                    else:
                        normed = None
                    if q_model == "mock" and keep:
                        doc_tsets = [frozenset(_mock_content_tokens(r.text)) for r in keep]
                        doc_ssets = [
                            frozenset(t[:5] for t in ts if "-" not in t and len(t) >= 5)
                            for ts in doc_tsets
                        ]
                        mock_tok_cache = (doc_tsets, doc_ssets)
                    else:
                        mock_tok_cache = None
                    with self._cache_lock:
                        self._matrix_cache[cache_key] = (
                            fast_tok,
                            sig,
                            total_rows,
                            keep,
                            normed,
                            orphans,
                            mock_tok_cache,
                        )
                        self._matrix_cache.move_to_end(cache_key)
                        while len(self._matrix_cache) > _MATRIX_CACHE_MAX:
                            self._matrix_cache.popitem(last=False)
        scored: list[tuple[MemoryRecord, float]] = []
        now_utc = datetime.now(timezone.utc)
        if normed is not None and keep:
            q_unit = q / qn
            sims = normed @ q_unit
            if q_model == "mock":
                # H8: In offline MockEmbedder mode, combine signed hash cosine
                # with IDF-weighted stopword-stripped lexical overlap so exact
                # facts/codes never drown in 64-dim collisions and disjoint
                # memories stay well below ground()'s 0.05 floor.
                q_list = list(dict.fromkeys(_mock_content_tokens(query)))
                if mock_tok_cache is not None:
                    doc_token_sets, doc_stem_sets = mock_tok_cache
                else:
                    doc_token_sets = [frozenset(_mock_content_tokens(r.text)) for r in keep]
                    doc_stem_sets = [
                        frozenset(t[:5] for t in ts if "-" not in t and len(t) >= 5)
                        for ts in doc_token_sets
                    ]
                n_docs = len(keep)
                idf: dict[str, float] = {}
                for qt in q_list:
                    df = sum(
                        1
                        for ts, ss in zip(doc_token_sets, doc_stem_sets)
                        if _stem_match(qt, ts, ss)
                    )
                    base_idf = math.log((n_docs + 1.5) / (df + 0.5)) + 1.0
                    if "-" in qt or any(ch.isdigit() for ch in qt):
                        base_idf *= 1.35
                    idf[qt] = base_idf
                denom = sum(idf.values()) or 1.0
                for i, row in enumerate(keep):
                    cos = max(0.0, float(sims[i]))
                    ts, ss = doc_token_sets[i], doc_stem_sets[i]
                    lex = (
                        sum(idf[qt] for qt in q_list if _stem_match(qt, ts, ss)) / denom
                        if q_list
                        else 0.0
                    )
                    base = (0.45 * cos + 0.55 * lex) if lex > 0.0 else (cos * 0.10)
                    rec = _recency_multiplier(row.created_at, now=now_utc)
                    scored.append((row, base * rec))
            else:
                for i, row in enumerate(keep):
                    sim = float(sims[i])
                    if sim > 0.0:
                        sim *= _recency_multiplier(row.created_at, now=now_utc)
                    scored.append((row, sim))
        note = ""
        if orphans:
            # These rows are NOT gone — they simply carry a vector this embedder
            # cannot compare against. Rank them by keyword (damped) so a stored
            # fact stays findable, and report the degradation either way.
            qtokens = _tokens(query)
            rescued = 0
            for row, _label in orphans:
                rel = _lexical(qtokens, row.text)
                if rel <= 0.0:
                    continue
                rec = _recency_multiplier(row.created_at, now=now_utc)
                scored.append((row, rel * _ORPHAN_DAMP * rec))
                rescued += 1
            note = _mismatch_note(orphans, total_rows, rescued, q_model, q_dim)
            _log.warning("memory recall degraded: %s", note)
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[: max(0, k)], note
