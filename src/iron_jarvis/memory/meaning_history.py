"""SEARCH BY MEANING REACHES PAST CHATS AND PAST WORK (next leaps 16-c,
build-out plan R5.9, idea 16 "Finds things by meaning from day one").

16-a and 16-b gave search by meaning to memory, project knowledge and File
Search. Past conversations, past agent runs and the work record were still
found by their WORDS only: "the angry email about shipping" never found the
chat where a customer was furious that a parcel came late. This module is
the piece that reaches them.

THE RULES (pinned in ``tests/test_next_leaps_16c_history.py``):

* **Their own table.** One vector per indexed history doc (a chat, phone or
  round-table message, or an agent run's summary: the rows of the history
  index, ``search/models.SearchDocRecord``), per work title and per kept
  recap, in :class:`MeaningVector` ``(kind, ref, seq, model, dim, v, sig,
  at)``: never the 50,000-row embedding cache, which they would push out.
  Each row names the model that made it; only the LIVE model's rows are ever
  read. ``sig`` is a hash of the text it was made from: a row whose source
  text changed (or is gone) is never used. The pass finds a changed source
  ON ITS OWN, with no search in between: its to-do list is every source with
  no row for the live model WHOSE HASH IS THE SOURCE'S TEXT NOW (SQLite
  computes :func:`sig_of` itself, :data:`SIG_SQL`), and storing the new row
  replaces the stale one in the same transaction. A regenerated reply and a
  retitled piece of work are made again. A message whose TEXT did not change
  but whose position did (a long chat's live messages all move when the
  oldest leave the window; those become older messages) is never sent to the
  model again: :func:`move_vectors` copies the vector made from that same
  text, of the same chat and model, to its new position, before any sweep
  can drop it. Two docs under
  one position: the newest (highest ``n``) is the one, for the pass and the
  reader alike.
* **Only while search by meaning is on, and only with a model on this PC or
  the owner's network** (:func:`live`, the gate of ``meaning.reread_pass``):
  nothing is embedded with the stand-in, and a Local only chat's messages are
  embedded only by a model on this network, because no other model is ever
  used. Off: nothing is embedded and every search answers exactly as before
  (:func:`blend` hands back the keyword list itself).
* **The pass** (:func:`history_pass`) runs from the meaning loop's own pass
  (``meaning.one_pass``: the idle pacing, a fixed number a pass,
  :data:`PASS_BATCH`), newest first, checks :func:`meaning.replying` BEFORE
  EVERY ROW and stops with ``more`` while a chat reply is being written. It
  keeps no cursor: what it still has to do is read from the table itself
  (a source with no row for the live model), so it carries on after a
  restart where it stopped. The source is embedded with the live base
  itself, never through the cache. A text the model refuses while it still
  answers is kept as an empty row (``dim`` 0) and never asked again; a model
  that does not answer ends the pass with no ``more``. At most
  :data:`HISTORY_MAX` history rows and :data:`WORK_MAX` work rows a model
  (the newest; the oldest are dropped first), and rows of another model or
  of a source that is gone are swept, :data:`SWEEP_MAX` a pass.
* **What asks by meaning**: recall (``MemoryFabric.recall``: the ``recall`` tool and
  the Memory page), Ctrl K (``GET /search/history``, and ``/search/all``'s
  conversation lane), the ``history_search`` tool, and "ask the record"
  (``workmap/lookup``, the ``work_history`` tool: a vector match is a third
  way a row can match the tool's ``query``). What is pushed into a prompt
  unasked keeps its strict word rule: ``MemoryFabric.ground`` (the automatic
  memory block) and ``workmap.block`` never use these vectors.
* **A meaning match only FINDS.** Every hit then passes the same Local only
  rule and client wall a keyword hit passes, after it is found: the callers
  merge the meaning hits into their keyword hits BEFORE those filters.
* **Which hits count**: a vector is a match only when it is nearer the query
  than fixed plain sentences are (:data:`BASELINE_TEXTS`, the query's own
  baseline on this model) by :data:`MARGIN`, so a short "ok" or a chat about
  something else is never "found by meaning". Its score sits in the history
  index's band (:func:`_score`), and a hit found both ways gets
  :data:`BOTH_BONUS` over the better of the two.

Everything here is BLOCKING (SQLite, numpy, the search model): callers run it
off the event loop. Nothing here raises to a caller: a meaning search that
cannot run answers with no meaning hits, and the words still answer.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections import OrderedDict
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Sequence

from sqlalchemy import Column, Index, LargeBinary, UniqueConstraint
from sqlmodel import Field, SQLModel

from ..core.ids import utcnow

log = logging.getLogger("iron_jarvis.memory.meaning_history")

#: The history index's kinds that get a vector (every kind it holds).
HISTORY_KINDS: tuple[str, ...] = ("chat", "comm", "round", "session")
#: A work entry's title, and a work entry's kept recap.
KIND_WORK = "work"
KIND_RECAP = "recap"
WORK_KINDS: tuple[str, ...] = (KIND_WORK, KIND_RECAP)

#: Sources embedded in one pass, at most (history docs, then work).
PASS_BATCH = 200
#: Characters of one source sent to the search model.
TEXT_MAX = 2000
#: A history message shorter than this says nothing to search by ("ok").
MIN_CHARS = 12
#: History vectors kept a model, at most (the newest messages and runs).
HISTORY_MAX = 10_000
#: Work-title and recap vectors kept a model, each, at most (the newest;
#: ``workmap.index.LIGHT_MAX`` is how far the tool's words look).
WORK_MAX = 3_000
#: Rows swept a pass, at most, per kind of sweep.
SWEEP_MAX = 500
#: Chats (or runs) whose moved messages get their vectors moved a pass, at
#: most (every moved message of each, in one transaction).
MOVE_REFS = 50
#: How much nearer the query than the plain sentences a match must be.
MARGIN = 0.08
#: Above the threshold by this much (cosine) is the top of the band.
SPREAD = 0.4
#: A hit found by its words AND by meaning gets this over the better score.
BOTH_BONUS = 0.05
#: Meaning candidates looked at per hit wanted (a thread has many messages).
OVERSCAN = 4
#: Plain sentences about nothing in particular: how near ANY text is to the
#: query on this model. Fixed words, never the owner's; sent only to the
#: live search model, which is on this PC or the owner's network.
BASELINE_TEXTS: tuple[str, ...] = (
    "The weather was mild and the sky was clear.",
    "A list of numbers from one to ten.",
    "Hello, how are you today?",
    "This is an ordinary sentence with nothing in it.",
    "Please continue.",
    "Thanks!",
)


class MeaningVector(SQLModel, table=True):
    """One source's vector, made by one search model (16-c).

    ``kind`` is a history index kind (``chat``, ``comm``, ``round``,
    ``session``) or ``work`` / ``recap``; ``ref`` + ``seq`` name the source
    (the history doc's ``ref`` and ``seq``; a work entry's id and 0). ``v`` is
    float32 bytes, ``dim`` long (0 = the model refused this text: never asked
    again, never matched). ``sig`` is the hash of the text it was made from;
    ``at`` the source's own time (the oldest are dropped first). Rows are never
    updated in place (``n`` is never reused), so a reader's cache can tell a
    change by the count and the highest ``n``."""

    __tablename__ = "meaningvector"
    __table_args__ = (
        UniqueConstraint("kind", "ref", "seq", "model", name="uq_meaningvector_source"),
        # move_vectors: the row made from this same text, of this chat, by
        # this model (``model`` and ``seq`` too, so "one other row of this
        # text" stops at the first: never a walk over every copy of a text).
        Index("ix_meaningvector_text", "kind", "ref", "sig", "model", "seq"),
        {"sqlite_autoincrement": True},
    )

    n: int | None = Field(default=None, primary_key=True)
    kind: str = Field(default="", index=True)
    ref: str = Field(default="", index=True)
    seq: int = 0
    model: str = Field(default="", index=True)
    dim: int = 0
    v: bytes = Field(default=b"", sa_column=Column(LargeBinary, nullable=False, default=b""))
    sig: str = ""
    at: datetime = Field(default_factory=utcnow, index=True)


# --------------------------------------------------------------------------- #
# small pieces
# --------------------------------------------------------------------------- #
def sig_of(text: Any) -> str:
    """The hash a row keeps of the text it was made from."""
    return hashlib.sha1(str(text or "").encode("utf-8", "replace")).hexdigest()[:20]


#: The SQL name of :func:`sig_of` on the pass's own connection.
SIG_SQL = "ij_meaning_sig"


def _with_sig(db: Any) -> None:
    """Let SQLite compute :func:`sig_of` (the same hash) in this session's
    queries, so the to-do list can tell a changed source by itself."""
    raw = db.connection().connection
    conn = getattr(raw, "driver_connection", None) or raw
    conn.create_function(SIG_SQL, 1, sig_of, deterministic=True)


def _aware(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _private(where: str) -> bool:
    from .meaning import _private as private

    return private(where)


def live(embedder: Any, *, d: Any = None) -> "tuple[Any, str] | None":
    """``(base, model)`` of the live search model when search by meaning can
    be used for this: a real model (never the stand-in, never a held choice,
    which serves the stand-in) on this PC or the owner's network. None
    otherwise. Never raises."""
    try:
        if embedder is None:
            return None
        from .embeddings import _resolve_upstream_place
        from .meaning import KIND_BUILTIN, KIND_OLLAMA, KIND_OPENAI, _stays_local

        current = getattr(embedder, "current", None)
        base = current() if callable(current) else embedder
        model = str(getattr(base, "model", "") or "")
        where = str(getattr(base, "base_url", "") or "")
        kind = (
            KIND_BUILTIN
            if getattr(base, "builtin", False) is True
            else KIND_OLLAMA
            if type(base).__name__ == "OllamaEmbedder"
            else KIND_OPENAI
        )
        base_up = _resolve_upstream_place(
            getattr(base, "_upstream_place", None), where, model
        )
        emb_up = (
            _resolve_upstream_place(
                getattr(embedder, "_upstream_place", None), where, model
            )
            if embedder is not base
            else None
        )
        inner_sw = getattr(embedder, "base", None)
        sw_up = (
            _resolve_upstream_place(
                getattr(inner_sw, "_upstream_place", None), where, model
            )
            if inner_sw is not None and inner_sw is not base and inner_sw is not embedder
            else None
        )
        if (
            not model
            or model == "mock"
            or not where
            or "cloud" in (base_up, emb_up, sw_up)
            or not _stays_local(kind, model, where, d=d)
        ):
            return None
        return base, model
    except Exception:  # noqa: BLE001 — cannot tell: words only
        return None


#: H-21 (16-c): said beside an answer found by words when the search model
#: did not answer the search: the model by its name and place, and that the
#: answer is by words (a model that is down is refused BY NAME; never a
#: made-up hit). Every door that asks by meaning says it.
DOWN_WORDS = "Your search model ({name}) did not answer, so this search matched words only, not meaning."


def _note(notes: "list[str] | None", name: str) -> None:
    """Add ``name`` (a search model that did not answer) to ``notes``."""
    if notes is not None and name and name not in notes:
        notes.append(name)


def model_words(base: Any, model: str = "") -> str:
    """"nomic-embed-text on this PC": a search model as the owner reads it.
    The search model that comes with Iron Jarvis is said in its own words
    (``builtin_embedder.WORDS``, as ``meaning.choice_words`` says it): its
    engine name is never shown (VOCABULARY.md)."""
    from .meaning import where_words

    if getattr(base, "builtin", False) is True:
        from .builtin_embedder import WORDS

        return WORDS
    name = model or str(getattr(base, "model", "") or "")
    return f"{name} {where_words(str(getattr(base, 'base_url', '') or ''))}".strip()


def held_down(embedder: Any) -> str:
    """The search model the owner chose that did not answer (held: the
    stand-in serves for it, ``meaning.HELD_NO_ANSWER``), as the owner reads
    it; "" when none is. Never raises."""
    try:
        from .meaning import HELD_NO_ANSWER, choice_words, held_why

        sw = embedder
        for _ in range(3):  # the cache over the switch, as the daemon wires them
            if sw is None or (callable(getattr(sw, "switch", None)) and hasattr(sw, "held")):
                break
            sw = getattr(sw, "base", None)
        held = str(getattr(sw, "held", "") or "") if sw is not None else ""
        if not held or held_why(sw) != HELD_NO_ANSWER:
            return ""
        return choice_words(held) or ""
    except Exception:  # noqa: BLE001 — cannot tell: nothing said
        return ""


def down_words(notes: "Iterable[str] | None") -> str:
    """:data:`DOWN_WORDS` for the search model in ``notes``, "" for none."""
    for name in notes or ():
        if name:
            return DOWN_WORDS.format(name=name)
    return ""


def _embed(base: Any, text: str, down: "list[str] | None" = None) -> "list[float] | None":
    try:
        vec = base.embed(text)
    except Exception:  # noqa: BLE001
        if down is not None:
            down.append("no answer")
        return None
    try:
        out = [float(x) for x in vec]
    except (TypeError, ValueError):
        return None
    return out or None


_Q_LOCK = threading.Lock()
#: (model, query) -> the query's unit vector and its threshold, newest last.
_QUERIES: "OrderedDict[tuple[str, str], tuple[Any, float]]" = OrderedDict()
_QUERIES_MAX = 64
#: (model, length) -> the plain sentences' unit vectors.
_BASELINES: dict[tuple[str, int], Any] = {}


def _unit(vec: Any) -> Any:
    from ..core._numpy import np

    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 0 else None


def _query(base: Any, model: str, query: str, notes: "list[str] | None" = None) -> "tuple[Any, float] | None":
    """The query's unit vector and its threshold on this model (the nearest
    plain sentence plus :data:`MARGIN`), or None when the model cannot embed
    it. A few recent queries are kept (one recall asks for chats and runs).
    H-21: a model that did not answer (its call raised) is named in
    ``notes`` (:func:`model_words`)."""
    from ..core._numpy import np

    key = (model, query)
    with _Q_LOCK:
        got = _QUERIES.get(key)
        if got is not None:
            _QUERIES.move_to_end(key)
            return got
    down: list[str] = []
    vec = _embed(base, query, down)
    q = _unit(vec) if vec else None
    if q is None:
        if down:
            _note(notes, model_words(base, model))
        return None
    # The plain sentences, per model name AND length (a model pulled again
    # under the same name may not give the same length).
    with _Q_LOCK:
        plain = _BASELINES.get((model, int(q.shape[0])))
    if plain is None:
        rows = []
        for text in BASELINE_TEXTS:
            got_vec = _embed(base, text, down)
            if down:
                _note(notes, model_words(base, model))
                return None
            unit = _unit(got_vec) if got_vec else None
            if unit is None or unit.shape[0] != q.shape[0]:
                return None
            rows.append(unit)
        plain = np.vstack(rows)
        with _Q_LOCK:
            _BASELINES[(model, int(q.shape[0]))] = plain
    threshold = float(np.max(plain @ q)) + MARGIN
    with _Q_LOCK:
        _QUERIES[key] = (q, threshold)
        while len(_QUERIES) > _QUERIES_MAX:
            _QUERIES.popitem(last=False)
    return q, threshold


def _score(cos: float, threshold: float) -> float:
    """A meaning hit's score, in the history index's band [0.35, 0.95]."""
    lift = (cos - threshold) / SPREAD
    return round(0.35 + 0.6 * max(0.0, min(1.0, lift)), 4)


# --------------------------------------------------------------------------- #
# the history vectors a model has (kept per engine and model)
# --------------------------------------------------------------------------- #
class _Matrix:
    __slots__ = ("version", "ns", "kinds", "refs", "seqs", "sigs", "mat")

    def __init__(self, version: tuple, ns: list, kinds: list, refs: list, seqs: list, sigs: list,
                 mat: Any) -> None:
        self.version = version
        self.ns, self.kinds, self.refs, self.seqs, self.sigs, self.mat = ns, kinds, refs, seqs, sigs, mat


_M_LOCK = threading.Lock()
_MATRICES: "OrderedDict[tuple[int, str, str], _Matrix]" = OrderedDict()
_MATRICES_MAX = 2


def _kind_clause(kinds: Sequence[str], prefix: str = "k") -> tuple[str, dict[str, Any]]:
    keys = {f"{prefix}{i}": k for i, k in enumerate(kinds)}
    return ", ".join(f":{k}" for k in keys), keys


def _matrix(engine: Any, model: str) -> "_Matrix | None":
    """Every history vector of *model* (unit rows), read again only when the
    table changed (its count or its highest ``n``)."""
    from ..core._numpy import np
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    marks, params = _kind_clause(HISTORY_KINDS)
    params["m"] = model
    where = f"model = :m AND dim > 0 AND kind IN ({marks})"
    with _M_LOCK:
        with session_scope(engine) as db:
            count, top = db.execute(sa_text(
                f"SELECT COUNT(*), COALESCE(MAX(n), 0) FROM meaningvector WHERE {where}"), params).one()
            version = (int(count or 0), int(top or 0))
            # The engine by its identity AND its database: never another
            # database's rows under a reused object id.
            key = (id(engine), str(getattr(engine, "url", "")), model)
            got = _MATRICES.get(key)
            if got is not None and got.version == version:
                _MATRICES.move_to_end(key)
                return got
            if not version[0]:
                _MATRICES.pop(key, None)
                return None
            rows = db.execute(sa_text(
                f"SELECT n, kind, ref, seq, sig, dim, v FROM meaningvector WHERE {where} ORDER BY n"),
                params).all()
        dims = {int(r[5]) for r in rows}
        if len(dims) != 1:
            # Two lengths under one model name (a model replaced under the
            # same name): only the newest length is read.
            newest = int(rows[-1][5])
            rows = [r for r in rows if int(r[5]) == newest]
        mat = np.frombuffer(b"".join(bytes(r[6]) for r in rows), dtype=np.float32).reshape(len(rows), -1)
        norms = np.linalg.norm(mat, axis=1)
        norms[norms == 0] = 1.0
        mat = mat / norms[:, None]
        built = _Matrix(version, [int(r[0]) for r in rows], [str(r[1]) for r in rows],
                        [str(r[2]) for r in rows], [int(r[3] or 0) for r in rows],
                        [str(r[4]) for r in rows], mat)
        _MATRICES[key] = built
        while len(_MATRICES) > _MATRICES_MAX:
            _MATRICES.popitem(last=False)
        return built


def _forget_stale(engine: Any, stale: "list[tuple[int, str]]") -> None:
    """Delete rows whose source changed or is gone (only while the row is
    still the one that was read: ``n`` and ``sig`` both), so the pass makes
    them again. Never raises."""
    if not stale:
        return
    try:
        from sqlalchemy import text as sa_text

        from ..core.db import session_scope

        with session_scope(engine) as db:
            for n, sig in stale:
                db.execute(sa_text("DELETE FROM meaningvector WHERE n = :n AND sig = :s"), {"n": n, "s": sig})
            db.commit()
    except Exception:  # noqa: BLE001 — the pass sweeps it later
        log.debug("search by meaning: stale vectors could not be dropped", exc_info=True)


# --------------------------------------------------------------------------- #
# reading: history
# --------------------------------------------------------------------------- #
def similar_history(
    engine: Any,
    embedder: Any,
    query: str,
    kinds: "Iterable[str] | None" = None,
    *,
    project_id: "str | None" = None,
    after: Any = None,
    before: Any = None,
    limit: int = 20,
    notes: "list[str] | None" = None,
) -> list[Any]:
    """History index rows that mean what *query* means, as ``SearchHit``
    (score in the index's band), best first: only with the live search model
    (:func:`live`), only rows whose text is still the one their vector was
    made from, filtered by ``kinds``, ``project_id`` and the INCLUSIVE
    ``after``/``before`` bounds like ``SearchIndex.search``. [] whenever
    meaning cannot answer. BLOCKING. Never raises. It only FINDS: the caller
    applies the Local only rule and the client wall after it. H-21: the
    search model that did not answer (the live one asked now, or the chosen
    one held since it did not answer) is named in ``notes``, so the caller
    says the answer is by words (:func:`down_words`)."""
    try:
        q = " ".join(str(query or "").split())[:TEXT_MAX]
        if not q or engine is None:
            return []
        got = live(embedder)
        if got is None:
            _note(notes, held_down(embedder))
            return []
        base, model = got
        if isinstance(kinds, str):
            kinds = [k.strip() for k in kinds.split(",")]
        want = [k for k in (kinds if kinds is not None else HISTORY_KINDS) if k in HISTORY_KINDS]
        if not want:
            return []
        mx = _matrix(engine, model)
        if mx is None:
            return []
        asked = _query(base, model, q, notes)
        if asked is None or asked[0].shape[0] != mx.mat.shape[1]:
            return []
        qv, threshold = asked
        return _resolve(engine, mx, qv, threshold, set(want), project_id, after, before,
                        max(1, min(200, int(limit or 20))))
    except Exception:  # noqa: BLE001 — meaning is extra; the words still answer
        log.debug("search by meaning: history could not be searched", exc_info=True)
        return []


def _resolve(engine: Any, mx: _Matrix, qv: Any, threshold: float, want: set[str],
             project_id: "str | None", after: Any, before: Any, limit: int) -> list[Any]:
    from ..core._numpy import np
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope
    from ..search.index import _clip, _coerce_dt
    from ..search.models import SearchHit

    cos = mx.mat @ qv
    order = [int(i) for i in np.argsort(-cos)]
    picked = [i for i in order if float(cos[i]) >= threshold and mx.kinds[i] in want][: limit * OVERSCAN]
    if not picked:
        return []
    lo, hi = _aware(_coerce_dt(after)), _aware(_coerce_dt(before))
    pid = str(project_id or "").strip()
    refs = sorted({mx.refs[i] for i in picked})
    seqs = sorted({mx.seqs[i] for i in picked})
    docs: dict[tuple[str, str, int], Any] = {}
    with session_scope(engine) as db:
        # Only the candidates' own messages (by ref AND seq), never every
        # message of their threads.
        smarks = {f"s{j}": q for j, q in enumerate(seqs[:400])}
        for at in range(0, len(refs), 400):
            part = refs[at:at + 400]
            marks = {f"r{j}": r for j, r in enumerate(part)}
            seq_sql = f" AND seq IN ({', '.join(':' + k for k in smarks)})" if len(seqs) <= 400 else ""
            for row in db.execute(sa_text(
                "SELECT kind, ref, thread_id, seq, role, text, project_id, at, title FROM searchdocrecord "
                f"WHERE ref IN ({', '.join(':' + k for k in marks)}){seq_sql} ORDER BY n"),
                {**marks, **smarks}).all():
                # ORDER BY n: two docs under one position, the newest is the
                # one (as the pass's to-do list takes it).
                docs[(str(row[0]), str(row[1]), int(row[3] or 0))] = row

    def holds_its_text(i: int) -> bool:
        row = docs.get((mx.kinds[i], mx.refs[i], mx.seqs[i]))
        return row is not None and sig_of(row[5]) == mx.sigs[i]

    misses = [(mx.refs[i], mx.sigs[i]) for i in picked if not holds_its_text(i)]
    moved = _moved_docs(engine, misses) if misses else {}
    hits: list[Any] = []
    stale: list[tuple[int, str]] = []
    seen: set[tuple[str, str, int]] = set()
    for i in picked:
        row = docs.get((mx.kinds[i], mx.refs[i], mx.seqs[i]))
        if not holds_its_text(i):
            # The position holds other text. The message the row was made
            # from may only have MOVED (a long chat shifts every exchange):
            # answer with it, and leave the row for the pass to move. Only
            # a row whose text no current message of its chat has is gone.
            row = moved.get((mx.kinds[i], mx.refs[i], mx.sigs[i]))
            if row is None:
                stale.append((mx.ns[i], mx.sigs[i]))
                continue
        pos = (str(row[0]), str(row[1]), int(row[3] or 0))
        if pos in seen:
            continue
        seen.add(pos)
        when = _aware(_coerce_dt(row[7]))
        if pid and str(row[6] or "") != pid:
            continue
        if lo is not None and (when is None or when < lo):
            continue
        if hi is not None and (when is None or when > hi):
            continue
        text = str(row[5] or "")
        hits.append(SearchHit(
            kind=str(row[0]), ref=str(row[1]), thread_id=str(row[2] or ""), title=str(row[8] or ""),
            snippet=_clip(text),
            role=str(row[4] or ""), at=when, project_id=str(row[6] or ""),
            score=_score(float(cos[i]), threshold), seq=int(row[3] or 0),
        ))
        if len(hits) >= limit:
            break
    _forget_stale(engine, stale)
    return hits


def _moved_docs(engine: Any, wanted: "list[tuple[str, str]]") -> "dict[tuple[str, str, str], Any]":
    """The CURRENT doc (the newest of its position) of each chat or run in
    *wanted* (``(ref, sig)``) whose text has that sig, keyed ``(kind, ref,
    sig)``; of two, the newest. Reads only those chats, through their
    ``ref``."""
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    refs = sorted({r for r, _s in wanted})
    sigs = sorted({g for _r, g in wanted})
    out: dict[tuple[str, str, str], Any] = {}
    with session_scope(engine) as db:
        _probe_index(db)
        _with_sig(db)
        gmarks = {f"g{j}": g for j, g in enumerate(sigs)}
        for at in range(0, len(refs), 400):
            marks = {f"r{j}": r for j, r in enumerate(refs[at:at + 400])}
            for row in db.execute(sa_text(
                "SELECT d.kind, d.ref, d.thread_id, d.seq, d.role, d.text, d.project_id, d.at, d.title "
                f"FROM searchdocrecord d WHERE d.ref IN ({', '.join(':' + k for k in marks)}) "
                f"AND {SIG_SQL}(d.text) IN ({', '.join(':' + k for k in gmarks)}) AND NOT EXISTS "
                "(SELECT 1 FROM searchdocrecord d2 WHERE d2.ref = d.ref AND d2.seq = d.seq "
                "AND +d2.kind = d.kind AND d2.n > d.n) ORDER BY d.n"), {**marks, **gmarks}).all():
                out[(str(row[0]), str(row[1]), sig_of(row[5]))] = row
    return out


def blend(keyword: list[Any], meaning: list[Any], limit: "int | None" = None) -> list[Any]:
    """The keyword hits and the meaning hits as one ranked list. With no
    meaning hits it is the keyword list ITSELF (search by meaning off, or
    nothing found by it: results are exactly today's). One hit per message
    (``kind``, ``ref``, ``seq``): one found both ways keeps the keyword hit's
    snippet with the better score plus :data:`BOTH_BONUS`. Sorted by score,
    ties in the keyword order."""
    if not meaning:
        return keyword if limit is None else keyword[:limit]
    at: dict[tuple[str, str, int], int] = {}
    out: list[Any] = []
    for h in keyword:
        at.setdefault((h.kind, h.ref, int(h.seq or 0)), len(out))
        out.append(h)
    for m in meaning:
        key = (m.kind, m.ref, int(m.seq or 0))
        if key in at:
            k = out[at[key]]
            out[at[key]] = replace(k, score=round(min(0.99, max(k.score, m.score) + BOTH_BONUS), 4))
        else:
            at[key] = len(out)
            out.append(m)
    out = sorted(out, key=lambda h: h.score, reverse=True)
    return out if limit is None else out[:limit]


def history_hits(platform: Any, index: Any, query: str, *, kinds: "list[str] | None" = None,
                 project_id: "str | None" = None, after: Any = None, before: Any = None,
                 limit: int = 20, notes: "list[str] | None" = None) -> list[Any]:
    """``index.search`` with the meaning hits blended in (Ctrl K's
    ``/search/history`` and ``/search/all``'s conversation lane). ``notes``:
    the search model that did not answer (:func:`similar_history`).
    BLOCKING. Never raises."""
    hits = index.search(query, kinds=kinds, project_id=project_id, after=after, before=before,
                        limit=limit) if index is not None else []
    try:
        n = max(1, min(200, int(limit or 20)))
    except (TypeError, ValueError):
        n = 20
    extra = similar_history(getattr(platform, "engine", None), getattr(platform, "embedder", None), query,
                            kinds, project_id=project_id, after=after, before=before, limit=n, notes=notes)
    return blend(hits, extra, n) if extra else hits


# --------------------------------------------------------------------------- #
# reading: the work record
# --------------------------------------------------------------------------- #
def work_matches(engine: Any, embedder: Any, query: str, titles: "dict[str, str]",
                 recaps: "dict[str, str] | None" = None, *,
                 notes: "list[str] | None" = None) -> "dict[str, float]":
    """``{entry id: score}`` for the work entries among ``titles`` (id ->
    title as the reader sees it now) and ``recaps`` (id -> kept recap text,
    ONLY for rows whose recap this turn may be told) whose title or recap
    means what *query* means. A vector whose text is not the one given is
    never used (and is dropped). {} whenever meaning cannot answer. H-21:
    the search model that did not answer is named in ``notes``
    (:func:`similar_history`). BLOCKING. Never raises."""
    try:
        from ..core._numpy import np
        from sqlalchemy import text as sa_text

        from ..core.db import session_scope

        q = " ".join(str(query or "").split())[:TEXT_MAX]
        if not q or engine is None or not (titles or recaps):
            return {}
        got = live(embedder)
        if got is None:
            _note(notes, held_down(embedder))
            return {}
        base, model = got
        recaps = recaps or {}
        wanted = [(KIND_WORK, i) for i in titles] + [(KIND_RECAP, i) for i in recaps]
        rows: list[Any] = []
        with session_scope(engine) as db:
            for kind in WORK_KINDS:
                ids = [i for k, i in wanted if k == kind]
                for at in range(0, len(ids), 400):
                    part = ids[at:at + 400]
                    marks = {f"r{j}": r for j, r in enumerate(part)}
                    rows += db.execute(sa_text(
                        "SELECT n, kind, ref, sig, dim, v FROM meaningvector WHERE model = :m AND kind = :k "
                        f"AND dim > 0 AND ref IN ({', '.join(':' + k for k in marks)})"),
                        {"m": model, "k": kind, **marks}).all()
        if not rows:
            return {}
        asked = _query(base, model, q, notes)
        if asked is None:
            return {}
        qv, threshold = asked
        out: dict[str, float] = {}
        stale: list[tuple[int, str]] = []
        for n, kind, ref, sig, dim, v in rows:
            source = titles.get(ref) if kind == KIND_WORK else recaps.get(ref)
            if source is None:
                continue
            if sig_of(source) != sig:
                stale.append((int(n), str(sig)))
                continue
            vec = np.frombuffer(bytes(v), dtype=np.float32)
            if vec.shape[0] != int(dim) or vec.shape[0] != qv.shape[0]:
                continue
            norm = float(np.linalg.norm(vec))
            if norm <= 0:
                continue
            cos = float(vec @ qv) / norm
            if cos >= threshold:
                out[str(ref)] = max(out.get(str(ref), 0.0), _score(cos, threshold))
        _forget_stale(engine, stale)
        return out
    except Exception:  # noqa: BLE001 — meaning is extra; the words still answer
        log.debug("search by meaning: the work record could not be searched", exc_info=True)
        return {}


# --------------------------------------------------------------------------- #
# the pass (BLOCKING; the meaning loop paces it)
# --------------------------------------------------------------------------- #
def _model_answers(base: Any) -> bool:
    from .meaning import PROBE_TEXT

    return _embed(base, PROBE_TEXT) is not None


def _stamp(at: Any) -> str:
    """A time as SQLAlchemy keeps it in SQLite (naive UTC text), so the
    caps compare like with like: a source's own stored time passes as is."""
    if isinstance(at, datetime):
        when = at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at
        return when.strftime("%Y-%m-%d %H:%M:%S.%f")
    text = str(at or "").strip()
    return text or _stamp(utcnow())


def _store(engine: Any, kind: str, ref: str, seq: int, model: str, vec: "list[float] | None",
           sig: str, at: Any) -> bool:
    """Insert one row, in ONE transaction: a row this source and model have
    that was made from OTHER text is deleted first (the source changed); a
    row made from this same text is kept (the insert does nothing). True
    when a row was written."""
    from ..core._numpy import np
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    blob = np.asarray(vec, dtype=np.float32).tobytes() if vec else b""
    key = {"kind": kind, "ref": ref, "seq": int(seq), "model": model, "sig": sig}
    with session_scope(engine) as db:
        db.execute(sa_text(
            "DELETE FROM meaningvector WHERE kind = :kind AND ref = :ref AND seq = :seq "
            "AND model = :model AND sig != :sig"), key)
        got = db.execute(sa_text(
            "INSERT INTO meaningvector (kind, ref, seq, model, dim, v, sig, at) "
            "VALUES (:kind, :ref, :seq, :model, :dim, :v, :sig, :at) "
            "ON CONFLICT (kind, ref, seq, model) DO NOTHING"),
            {**key, "dim": len(vec) if vec else 0, "v": blob, "at": _stamp(at)})
        db.commit()
    return bool(getattr(got, "rowcount", 0) or 0)


#: Every lookup of ``searchdocrecord`` in this module writes its kind term as
#: ``+kind``, so a probe for one message never goes through
#: ``ix_searchdocrecord_kind``. With no statistics the planner picks between
#: the one-column indexes on ``kind`` and ``ref`` by their order in the
#: schema, which differs from one database to the next; through ``kind``
#: every probe walks every message of that kind, so a pass costs the square
#: of the history. Through ``ref`` alone a probe still reads its whole chat,
#: and a chat's older messages are never capped, so a pass would cost the
#: square of the longest chat. Every probe for one position goes through
#: :data:`PROBE_INDEX` (``ref`` AND ``seq``): it reads that position only.
#: Pinned by ``test_every_probe_of_the_history_goes_through_the_ref_index``
#: and ``test_a_pass_over_one_very_long_settled_chat_stays_linear``.
PROBE_INDEX = "ix_searchdocrecord_ref_seq"


def _probe_index(db: Any) -> None:
    """Build :data:`PROBE_INDEX` when this database has none (a table made
    before 16-c; a new one gets it from the model). Called by every function
    here that probes positions, only while search by meaning is on or a
    vector exists (never on: never built), so the one read of the table it
    takes runs on a worker thread, never in start-up. Never raises: without
    it the probes are only slower."""
    from sqlalchemy import text as sa_text

    try:
        if db.execute(sa_text("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = :n"),
                      {"n": PROBE_INDEX}).first() is None:
            db.execute(sa_text(f"CREATE INDEX IF NOT EXISTS {PROBE_INDEX} ON searchdocrecord (ref, seq)"))
            db.commit()
    except Exception:  # noqa: BLE001 — the probes still work through ``ref``
        db.rollback()
        log.debug("search by meaning: the position index could not be built", exc_info=True)


def _no_vectors(db: Any) -> bool:
    """True when ``meaningvector`` has no row at all (search by meaning was
    never on, or everything was swept): nothing to move or sweep."""
    from sqlalchemy import text as sa_text

    return db.execute(sa_text("SELECT 1 FROM meaningvector LIMIT 1")).first() is None


def _gone_sql() -> "list[tuple[str, dict[str, Any]]]":
    """The rows (of ANY model) whose source is gone: a deleted chat, run,
    piece of work or recap."""
    hist, hparams = _kind_clause(HISTORY_KINDS)
    return [
        (f"SELECT m.n FROM meaningvector m WHERE m.kind IN ({hist}) AND NOT EXISTS "
         "(SELECT 1 FROM searchdocrecord d WHERE d.ref = m.ref AND d.seq = m.seq AND +d.kind = m.kind) "
         "LIMIT :k", hparams),
        ("SELECT m.n FROM meaningvector m WHERE m.kind = 'work' AND NOT EXISTS "
         "(SELECT 1 FROM workentry e WHERE e.id = m.ref) LIMIT :k", {}),
        ("SELECT m.n FROM meaningvector m WHERE m.kind = 'recap' AND NOT EXISTS "
         "(SELECT 1 FROM workrecap r WHERE r.id = m.ref AND r.state = 'kept') LIMIT :k", {}),
    ]


def _moved_refs(db: Any, hist: str, params: dict[str, Any], n: int) -> list[tuple[str, str]]:
    """``(kind, ref)`` of at most *n* chats or runs with a message whose
    position has no row made from its text, while another position of the
    same chat has one (of the same model).

    Asked once per model (models are few), and per message in the order
    that fails fast for a settled one: first its OWN position (one look-up
    through the unique key), and only when that holds no row of its text,
    one other row of that text (``ix_meaningvector_text``, which stops at
    the first). Never a pairing of every copy of a text with every other
    copy: a chat where one notice came 3,000 times costs what a chat of
    3,000 different messages costs
    (``test_a_pass_over_one_settled_chat_of_one_repeated_text_stays_linear``)."""
    from sqlalchemy import text as sa_text

    models = [str(r[0]) for r in db.execute(sa_text("SELECT DISTINCT model FROM meaningvector")).all()]
    out: list[tuple[str, str]] = []
    for model in models:
        if len(out) >= n:
            break
        for r in db.execute(sa_text(
            "SELECT DISTINCT d.kind, d.ref FROM searchdocrecord d "
            f"WHERE +d.kind IN ({hist}) AND length(trim(d.text)) >= :minc "
            "AND NOT EXISTS (SELECT 1 FROM meaningvector m WHERE m.kind = d.kind AND m.ref = d.ref "
            f"AND m.seq = d.seq AND m.model = :mod AND m.sig = {SIG_SQL}(d.text)) "
            "AND EXISTS (SELECT 1 FROM meaningvector m2 WHERE m2.kind = d.kind AND m2.ref = d.ref "
            f"AND m2.sig = {SIG_SQL}(d.text) AND m2.model = :mod AND m2.seq != d.seq) "
            "AND NOT EXISTS (SELECT 1 FROM searchdocrecord d3 WHERE d3.ref = d.ref AND d3.seq = d.seq "
            "AND +d3.kind = d.kind AND d3.n > d.n) LIMIT :lim"),
                {**params, "minc": MIN_CHARS, "lim": n, "mod": model}).all():
            got = (str(r[0]), str(r[1]))
            if got not in out:
                out.append(got)
    return out[:n]


def move_vectors(engine: Any, *, refs: "int | None" = None) -> tuple[int, bool]:
    """A message whose position moved but whose TEXT did not gets the vector
    already made from that text (same chat or run, same model) at its new
    position, with no model call: ``(rows moved, more)``. A long chat's live
    messages all move one place when the oldest leave the window; without
    this every one would be sent to the model again.

    Every vector a chat needs is read BEFORE any of its rows is replaced, and
    the writes are committed together, so a row that is the source of one
    move and the stale row of another is never lost. (The reads come before
    the write transaction starts; a message changed in between is put right
    by the to-do list and the sweep, as every row keeps the hash of the text
    it was made from.) At most *refs*
    (:data:`MOVE_REFS`) chats a call; ``more`` says others wait. Runs before
    every sweep of gone sources (:func:`sweep_gone`, ``history_pass``), so a
    position that no longer exists still lends its vector first. Embeds
    nothing; any model. BLOCKING. Raises on a real fault."""
    if engine is None:
        return 0, False
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    cap = MOVE_REFS if refs is None else int(refs)
    hist, params = _kind_clause(HISTORY_KINDS)
    moved = 0
    with session_scope(engine) as db:
        if _no_vectors(db):
            return 0, False
        _probe_index(db)
        _with_sig(db)
        chats = _moved_refs(db, hist, params, cap + 1)
        for kind, ref in chats[:cap]:
            key = {"kind": kind, "ref": ref}
            made: set[tuple[str, str]] = set()  # (model, sig) a row of this chat was made from
            at_pos: dict[tuple[int, str], str] = {}
            for row in db.execute(sa_text(
                    "SELECT seq, model, sig FROM meaningvector WHERE kind = :kind AND ref = :ref"), key).all():
                made.add((str(row[1]), str(row[2])))
                at_pos[(int(row[0] or 0), str(row[1]))] = str(row[2])
            newest: dict[int, tuple[str, Any]] = {}
            for row in db.execute(sa_text(
                    "SELECT seq, text, at FROM searchdocrecord WHERE +kind = :kind AND ref = :ref ORDER BY n"),
                    key).all():
                newest[int(row[0] or 0)] = (str(row[1] or ""), row[2])  # the newest doc of a position
            models = {m for m, _s in made}
            todo = [(seq, model, sig_of(text), at) for seq, (text, at) in newest.items()
                    if len(text.strip(" ")) >= MIN_CHARS for model in models]
            todo = [t for t in todo if at_pos.get((t[0], t[1])) != t[2] and (t[1], t[2]) in made]
            # Every vector these moves need, read BEFORE any row is replaced.
            vecs: dict[tuple[str, str], tuple[int, bytes]] = {}
            for _seq, model, sig, _at in todo:
                if (model, sig) not in vecs:
                    row = db.execute(sa_text(
                        "SELECT dim, v FROM meaningvector WHERE kind = :kind AND ref = :ref AND model = :model "
                        "AND sig = :sig ORDER BY n DESC LIMIT 1"), {**key, "model": model, "sig": sig}).one()
                    vecs[(model, sig)] = (int(row[0] or 0), bytes(row[1] or b""))
            for seq, model, sig, at in todo:
                dim, blob = vecs[(model, sig)]
                db.execute(sa_text(
                    "DELETE FROM meaningvector WHERE kind = :kind AND ref = :ref AND seq = :seq "
                    "AND model = :model"), {**key, "seq": seq, "model": model})
                db.execute(sa_text(
                    "INSERT INTO meaningvector (kind, ref, seq, model, dim, v, sig, at) "
                    "VALUES (:kind, :ref, :seq, :model, :dim, :v, :sig, :at)"),
                    {**key, "seq": seq, "model": model, "dim": dim, "v": blob, "sig": sig, "at": _stamp(at)})
                moved += 1
        db.commit()
    return moved, len(chats) > cap


def sweep_gone(engine: Any) -> int:
    """:func:`sweep_pass`'s count of rows dropped."""
    return sweep_pass(engine)[0]


def sweep_pass(engine: Any) -> tuple[int, bool]:
    """Drop the rows whose source is gone, of any model, :data:`SWEEP_MAX`
    at a time each, also while search by meaning is off (the meaning loop's
    pass calls it then): a deleted chat leaves no vector behind. Moved
    messages lend their vectors to their new positions FIRST
    (:func:`move_vectors`). With no vector at all (search by meaning never
    on) it reads nothing else. ``(rows dropped, more)``: H-21, ``more`` when
    a kind stopped at its cap with rows of a gone source still left (a
    deleted 1,200-message chat), so the meaning loop's next pass comes soon
    (``meaning.LOOP_PACE_S``), not an hour later. Embeds nothing. BLOCKING.
    Never raises."""
    if engine is None:
        return 0, False
    try:
        from sqlalchemy import text as sa_text

        from ..core.db import session_scope

        with session_scope(engine) as db:
            if _no_vectors(db):
                return 0, False
    except Exception:  # noqa: BLE001 — the next pass tries again
        log.debug("search by meaning: the vectors could not be counted", exc_info=True)
        return 0, False
    try:
        move_vectors(engine)
    except Exception:  # noqa: BLE001 — the next pass tries again
        log.debug("search by meaning: moved messages could not keep their vectors", exc_info=True)
    try:
        gone = 0
        more = False
        with session_scope(engine) as db:
            _probe_index(db)
            for select_sql, params in _gone_sql():
                got = db.execute(sa_text(f"DELETE FROM meaningvector WHERE n IN ({select_sql})"),
                                 {"k": SWEEP_MAX, **params})
                n = int(getattr(got, "rowcount", 0) or 0)
                gone += n
                # Stopped at its cap: one look (one row at most) says whether
                # rows of a gone source are still left.
                if n >= SWEEP_MAX and not more:
                    more = db.execute(sa_text(select_sql), {"k": 1, **params}).first() is not None
            db.commit()
        return gone, more
    except Exception:  # noqa: BLE001 — the next pass tries again
        log.debug("search by meaning: rows of deleted sources could not be dropped", exc_info=True)
        return 0, False


def _sweep(engine: Any, model: str) -> int:
    """Drop, :data:`SWEEP_MAX` at a time each: rows of another model, rows
    whose source is gone, and the oldest rows past the caps."""
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    hist, hparams = _kind_clause(HISTORY_KINDS)
    gone = 0
    with session_scope(engine) as db:
        _probe_index(db)
        stmts: list[tuple[str, dict[str, Any]]] = [
            ("SELECT n FROM meaningvector WHERE model != :m LIMIT :k", {}),
            *_gone_sql(),
        ]
        for kinds, cap, extra in ((hist, HISTORY_MAX, hparams),
                                  (":w", WORK_MAX, {"w": KIND_WORK}), (":c", WORK_MAX, {"c": KIND_RECAP})):
            count = int(db.execute(sa_text(
                f"SELECT COUNT(*) FROM meaningvector WHERE model = :m AND kind IN ({kinds})"),
                {"m": model, **extra}).one()[0] or 0)
            if count > cap:
                stmts.append((f"SELECT n FROM meaningvector WHERE model = :m AND kind IN ({kinds}) "
                              f"ORDER BY at, n LIMIT {min(SWEEP_MAX, count - cap)}", extra))
        for select_sql, params in stmts:
            got = db.execute(sa_text(f"DELETE FROM meaningvector WHERE n IN ({select_sql})"),
                             {"m": model, "k": SWEEP_MAX, **params})
            gone += int(getattr(got, "rowcount", 0) or 0)
        db.commit()
    return gone


def _room(col: str, kinds: str) -> str:
    """SQL: there is room under the cap, or the source (its time in *col*)
    is newer than the oldest row kept (an older one would be dropped at
    once). ``:m`` the model, ``:cap`` the cap."""
    return (f" AND ((SELECT COUNT(*) FROM meaningvector mm WHERE mm.model = :m AND mm.kind IN ({kinds})) < :cap"
            f" OR {col} > (SELECT MIN(mm.at) FROM meaningvector mm WHERE mm.model = :m "
            f"AND mm.kind IN ({kinds})))")


def _history_todo(engine: Any, model: str, n: int) -> list[tuple[str, str, int, str, Any]]:
    """The newest history docs with no row for *model* made from the text
    they have NOW (``kind, ref, seq, text, at``), at most *n*: a doc never
    embedded, and a doc whose text changed under its row. Of two docs under
    one position, only the newest."""
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    hist, params = _kind_clause(HISTORY_KINDS)
    with session_scope(engine) as db:
        _probe_index(db)
        _with_sig(db)
        rows = db.execute(sa_text(
            "SELECT d.kind, d.ref, d.seq, d.text, d.at FROM searchdocrecord d "
            f"WHERE +d.kind IN ({hist}) AND length(trim(d.text)) >= :minc{_room('d.at', hist)} AND NOT EXISTS "
            "(SELECT 1 FROM meaningvector m WHERE m.kind = d.kind AND m.ref = d.ref AND m.seq = d.seq "
            f"AND m.model = :m AND m.sig = {SIG_SQL}(d.text)) AND NOT EXISTS "
            "(SELECT 1 FROM searchdocrecord d2 WHERE d2.ref = d.ref AND d2.seq = d.seq AND +d2.kind = d.kind "
            "AND d2.n > d.n) ORDER BY d.at DESC, d.n DESC LIMIT :lim"),
            {**params, "m": model, "minc": MIN_CHARS, "lim": n, "cap": HISTORY_MAX}).all()
    return [(str(r[0]), str(r[1]), int(r[2] or 0), str(r[3] or ""), r[4]) for r in rows]


def _work_todo(engine: Any, model: str, n: int) -> list[tuple[str, str, int, str, Any]]:
    """The newest work titles, then kept recaps, with no row for *model*
    made from the title or recap they have NOW."""
    from sqlalchemy import text as sa_text

    from ..core.db import session_scope

    out: list[tuple[str, str, int, str, Any]] = []
    with session_scope(engine) as db:
        _with_sig(db)
        for kind, sql in (
            (KIND_WORK, "SELECT e.id, e.title, e.updated_at FROM workentry e WHERE length(trim(e.title)) > 0"
                        + _room("e.updated_at", ":kk")
                        + " AND NOT EXISTS (SELECT 1 FROM meaningvector m WHERE m.kind = 'work' "
                        f"AND m.ref = e.id AND m.seq = 0 AND m.model = :m AND m.sig = {SIG_SQL}(e.title)) "
                        "ORDER BY e.updated_at DESC, e.id LIMIT :lim"),
            (KIND_RECAP, "SELECT r.id, r.text, r.created_at FROM workrecap r WHERE r.state = 'kept' "
                         "AND length(trim(r.text)) > 0" + _room("r.created_at", ":kk")
                         + " AND NOT EXISTS (SELECT 1 FROM meaningvector m "
                         "WHERE m.kind = 'recap' AND m.ref = r.id AND m.seq = 0 AND m.model = :m "
                         f"AND m.sig = {SIG_SQL}(r.text)) "
                         "ORDER BY r.created_at DESC, r.id LIMIT :lim"),
        ):
            left = n - len(out)
            if left <= 0:
                break
            rows = db.execute(sa_text(sql), {"m": model, "lim": left, "kk": kind, "cap": WORK_MAX}).all()
            out += [(kind, str(r[0]), 0, str(r[1] or ""), r[2]) for r in rows]
    return out


def history_pass(platform: Any, *, limit: int = PASS_BATCH,
                 pause: "Callable[[], bool] | None" = None) -> dict[str, Any]:
    """Embed, with the live search model, at most *limit* sources that have
    no row for it yet: history docs (newest first), then work titles and kept
    recaps. Only while search by meaning is on with a model on this network
    (``skipped`` says why not); paused BEFORE EVERY ROW while a chat reply is
    written (``pause``, default ``meaning.replying``). ``{embedded, more}``
    (+ ``skipped``, + ``refused``, + ``swept``). BLOCKING; raises only on a
    real fault (the loop reports it on its health row)."""
    from . import meaning as M
    from .embeddings import embed_with_model

    wait = pause if pause is not None else M.replying
    engine = getattr(platform, "engine", None)
    sw = M.switch_of(platform)
    if engine is None or sw is None or not M.parse_choice(M.setting_value(platform)) or getattr(sw, "held", ""):
        return {"skipped": "off", "embedded": 0, "more": False}
    got = live(sw, d=M._deps_of(platform))
    if got is None:
        return {"skipped": "not on this network", "embedded": 0, "more": False}
    _base, model = got
    out: dict[str, Any] = {"embedded": 0, "more": False}
    # Moved messages keep their vectors BEFORE the sweep drops positions
    # that no longer exist, and before anything is sent to the model.
    moved, more_moves = move_vectors(engine)
    if moved:
        out["moved"] = moved
    if more_moves:
        out["more"] = True
        return out
    swept = _sweep(engine, model)
    if swept:
        out["swept"] = swept
    todo = _history_todo(engine, model, limit + 1)
    if len(todo) <= limit:
        todo += _work_todo(engine, model, limit + 1 - len(todo))
    done = refused = 0
    for kind, ref, seq, text, at in todo[:limit]:
        if wait():
            out.update({"skipped": M.REPLY_PAUSE, "more": True})
            break
        clipped = text[:TEXT_MAX]
        try:
            vec, made_by = embed_with_model(sw, clipped)
        except Exception:  # noqa: BLE001 — refused, or not answering
            base = sw.current()
            if str(getattr(base, "model", "") or "") != model:
                out.update({"skipped": "the search model changed", "more": True})
                break
            if not _model_answers(base):
                out.update({"skipped": M.NO_ANSWER, "more": False})
                break
            # Refused while it still answers: an empty row, never asked again.
            refused += _store(engine, kind, ref, seq, model, None, sig_of(text), at)
            continue
        if made_by != model:
            out.update({"skipped": "the search model changed", "more": True})
            break
        if not vec:
            refused += _store(engine, kind, ref, seq, model, None, sig_of(text), at)
            continue
        done += _store(engine, kind, ref, seq, model, vec, sig_of(text), at)
    else:
        out["more"] = len(todo) > limit
    out["embedded"] = done
    if refused:
        out["refused"] = refused
    return out


__all__ = [
    "DOWN_WORDS", "down_words", "held_down", "model_words",
    "BASELINE_TEXTS", "BOTH_BONUS", "HISTORY_KINDS", "HISTORY_MAX", "KIND_RECAP", "KIND_WORK", "MARGIN",
    "MIN_CHARS", "MOVE_REFS", "MeaningVector", "PASS_BATCH", "SIG_SQL", "SWEEP_MAX", "TEXT_MAX", "WORK_MAX", "blend",
    "history_hits", "history_pass", "live", "move_vectors", "sig_of", "similar_history", "sweep_gone", "sweep_pass",
    "work_matches",
]
