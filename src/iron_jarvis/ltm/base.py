"""Long-term memory connectors (§21 external knowledge stores).

An :class:`LTMConnector` is a thin adapter over an *external* knowledge store —
an Obsidian vault, a generic markdown "brain" folder, a Notion database — that
the agent can search and append to. Every connector returns a uniform hit shape:
``{"title", "snippet", "ref", "source"}``.

This module also ships the shared, fully-offline markdown-folder implementation
(:class:`MarkdownDirConnector`) reused by both the Obsidian and brain connectors.
"""

from __future__ import annotations

import math
import os
import re
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..core._numpy import np  # one-thread BLAS (v1.333.0)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SNIPPET_LEN = 200
#: Minimum cosine similarity for a purely semantic hit (zero lexical overlap)
#: in :class:`MarkdownDirConnector`. Calibrated so unrelated notes don't flood
#: top-k while genuine semantic matches still surface.
_MIN_SEMANTIC_COSINE = 0.25


class LTMWriteRefused(ValueError):
    """An LTM write that would MISPLACE or DESTROY the user's notes, refused.

    Subclasses :class:`ValueError` on purpose: every append caller already
    handles that (``LTMAppendTool.execute`` -> ``ok=False``, ``POST /ltm/append``
    and ``/ltm/ingest-document`` -> HTTP 400), so the refusal surfaces as an
    honest error everywhere instead of a 500 or a swallowed exception.
    """


def _mask_ltm_text(text: str) -> str:
    """C8-A9 (P1): Mask secret-shaped values before writing durable LTM notes."""
    if not text:
        return text
    from ..detections.redact import mask as _redact_mask

    return str(_redact_mask(text))


def slugify(title: str) -> str:
    """Filesystem-safe slug for a note title (``My Note!`` -> ``my-note``)."""
    slug = re.sub(r"[^\w\s-]", "", title.strip().lower())
    slug = re.sub(r"[\s_]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug or "untitled"


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _snippet(text: str, query: str, length: int = _SNIPPET_LEN) -> str:
    """A short excerpt centred on the first query match, else the head of the text."""
    flat = " ".join(text.split())
    if not flat:
        return ""
    needle = query.lower().strip()
    idx = flat.lower().find(needle) if needle else -1
    if idx < 0:
        for tok in _tokens(query):
            idx = flat.lower().find(tok)
            if idx >= 0:
                break
    if idx < 0:
        return flat[:length]
    start = max(0, idx - length // 3)
    end = min(len(flat), start + length)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(flat) else ""
    return f"{prefix}{flat[start:end]}{suffix}"


class LTMConnector(ABC):
    """A searchable/appendable connector to one external knowledge store."""

    name: str = ""

    @abstractmethod
    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        """Return up to ``k`` hits as ``{title, snippet, ref, source}`` dicts."""

    @abstractmethod
    def append(self, title: str, content: str) -> str:
        """Create/append a note; return a ref (path/id) to the stored item."""

    # -- optional note operations (v1.406.0, Brain Profiles) ----------------
    # A base that cannot do one of these raises :class:`NoteOpUnsupported`
    # with a sentence that names the base, so the brain tools can say so
    # instead of guessing. They are NOT abstract: every existing connector
    # (and every test double) keeps working untouched.
    def read(self, ref: str) -> str:
        """The full text of one note (by the ``ref`` a search hit carried)."""
        raise NoteOpUnsupported(f"{self.name}: this memory base cannot read a note back")

    def update(self, ref: str, content: str) -> str:
        """ADD ``content`` to an EXISTING note; return its ref. Never replaces
        what the note already says."""
        raise NoteOpUnsupported(
            f"{self.name}: this memory base cannot add to an existing note"
        )

    def change(self, action: str, ref: str, to: str = "") -> str:
        """A structural change: ``archive`` | ``delete`` | ``rename`` | ``move``.
        Callers ask the user first (``brain_change`` cards every call)."""
        raise NoteOpUnsupported(
            f"{self.name}: this memory base cannot {action} a note from Iron Jarvis"
        )


def _embed_query_tagged(embedder: Any, text: str) -> tuple[list[float], str]:
    """Duck-typed ``embed_query`` + model identity without importing ``memory``."""
    tagged = getattr(embedder, "embed_query_tagged", None)
    if callable(tagged):
        vec, model = tagged(text)
        return list(vec), str(model or "")
    current = getattr(embedder, "current", None)
    base = current() if callable(current) else embedder
    eq = getattr(base, "embed_query", None)
    vec = eq(text) if callable(eq) else base.embed(text)
    return list(vec), str(getattr(base, "model", "") or "")


def _embed_many_tagged(embedder: Any, texts: list[str]) -> tuple[list[list[float]], str]:
    """Duck-typed batched ``embed_many`` + model identity without importing ``memory``."""
    if not texts:
        return [], str(getattr(embedder, "model", "") or "")
    tagged = getattr(embedder, "embed_many_tagged", None)
    if callable(tagged):
        vecs, model = tagged(texts)
        return [list(v) for v in vecs], str(model or "")
    current = getattr(embedder, "current", None)
    base = current() if callable(current) else embedder
    em = getattr(base, "embed_many", None)
    vecs = list(em(texts)) if callable(em) else [base.embed(t) for t in texts]
    return [list(v) for v in vecs], str(getattr(base, "model", "") or "")


class NoteOpUnsupported(RuntimeError):
    """A memory base that has no way to do a note operation (v1.406.0)."""


#: Structural actions ``change`` understands (v1.406.0).
CHANGE_ACTIONS = ("archive", "delete", "rename", "move")


class MarkdownDirConnector(LTMConnector):
    """Shared offline implementation: a folder of ``.md`` files as an LTM store.

    Search ranks notes by case-insensitive filename + content match count, with
    an optional injected ``embedder`` (``.embed(text) -> list[float]``) adding a
    semantic-similarity boost. Append writes/extends ``<slug(title)>.md``.
    """

    name = "markdown"

    def __init__(
        self,
        directory: Path | str,
        embedder: Any = None,
        recursive: bool = True,
        create: bool = True,
    ) -> None:
        self._raw_dir = str(directory or "")
        self._unsafe_dir = _is_unsafe_local_path(self._raw_dir)
        self.dir = Path(directory)
        self.embedder = embedder
        self.recursive = recursive
        # REFUSE, DON'T RECREATE (v1.172.0). This mkdir used to be
        # unconditional, so a USER's vault that had moved, been renamed, sat on
        # an unmounted drive, or de-synced from a cloud folder was silently
        # re-created EMPTY at the old path — after which every read honestly
        # returned nothing and the connector looked perfectly healthy. The app
        # went blind and said nothing. Only the app's OWN store (the built-in
        # brain, under the state home) is created on demand; a configured user
        # path is left alone and reports itself missing.
        self.create = bool(create)
        if self.create and not self._unsafe_dir:
            self.dir.mkdir(parents=True, exist_ok=True)
        # Instance-level (mtime_ns, size) cache for note text + normalized
        # float32 embedding matrix so repeated search / _expanded_search passes
        # avoid re-reading and re-embedding the whole vault.
        self._cache_lock = threading.Lock()
        # path_str -> (mtime_ns, size, title, text, title_lower, text_lower)
        self._doc_cache: dict[str, tuple[int, int, str, str, str, str]] = {}
        # (path_str, model) -> (mtime_ns, size, unit_f32_vec)
        self._vec_cache: dict[tuple[str, str], tuple[int, int, np.ndarray]] = {}
        # (model, dim, docs_sig=(path, mtime_ns, size)..., matrix_f32)
        self._matrix_cache: tuple[str, int, tuple[tuple[str, int, int], ...], np.ndarray] | None = None

    @property
    def missing(self) -> bool:
        """True when a user-configured directory is not there right now (or
        uses a blocked UNC/SMB/device path spelling, C22-B15)."""
        if self._unsafe_dir:
            return True
        try:
            return not self.dir.is_dir()
        except OSError:  # unreadable/offline share — treat as missing, loudly
            return True

    def health(self) -> dict[str, Any]:
        """Availability for the UI: a base that cannot be read SAYS SO, with
        the path, instead of blending into 'no matches' (v1.172.0)."""
        if not self.missing:
            return {"available": True, "detail": "", "path": str(self.dir)}
        return {
            "available": False,
            "path": str(self.dir),
            "detail": (
                f"folder not found: {self.dir} — it was moved, renamed, or is "
                "on a drive/cloud folder that isn't available right now "
                "(nothing was created in its place)"
            ),
        }

    # -- helpers ----------------------------------------------------------
    def _scan_files(self) -> list[tuple[str, Path, int, int]]:
        """Fast ``os.scandir`` pass returning sorted ``(path_str, Path, mtime_ns, size)``
        for every ``.md`` note inside ``self.dir``, pruning ``.trash`` and
        skipping symlinks and Windows NTFS junctions that escape ``self.dir``
        (C17-B14)."""
        if self._unsafe_dir:
            return []
        if not self.dir.is_dir():
            return []
        try:
            base = self.dir.resolve()
        except OSError:
            return []
        is_junction_path = getattr(os.path, "isjunction", None)
        found: list[tuple[str, Path, int, int]] = []
        stack: list[Path] = [self.dir]
        while stack:
            folder = stack.pop()
            try:
                it = os.scandir(folder)
            except OSError:
                continue
            with it:
                for entry in it:
                    name = entry.name
                    try:
                        entry_is_junc = getattr(entry, "is_junction", None)
                        is_junc = (
                            bool(entry_is_junc())
                            if callable(entry_is_junc)
                            else bool(is_junction_path is not None and is_junction_path(entry.path))
                        )
                        if entry.is_dir(follow_symlinks=False):
                            if is_junc:
                                continue
                            if self.recursive and name != ".trash":
                                p = Path(entry.path)
                                try:
                                    p.resolve().relative_to(base)
                                except (OSError, ValueError):
                                    continue
                                stack.append(p)
                        elif name.lower().endswith(".md") and entry.is_file():
                            if is_junc:
                                continue
                            p = Path(entry.path)
                            try:
                                p.resolve().relative_to(base)
                            except (OSError, ValueError):
                                continue
                            st = entry.stat()
                            found.append((entry.path, p, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        found.sort(key=lambda item: item[1])
        return found

    def _files(self) -> list[Path]:
        return [item[1] for item in self._scan_files()]

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""

    @staticmethod
    def _lexical_score(name: str, text: str, query: str) -> float:
        q = query.lower().strip()
        if not q:
            return 0.0
        return MarkdownDirConnector._lexical_score_lower(name.lower(), text.lower(), q, set(_tokens(q)))

    @staticmethod
    def _lexical_score_lower(
        name_l: str, text_l: str, q: str, q_tokens: set[str]
    ) -> float:
        if not q:
            return 0.0
        # whole-query substring matches (filename weighted highest)
        score = name_l.count(q) * 5.0 + text_l.count(q) * 2.0
        # per-token matches
        for tok in q_tokens:
            score += name_l.count(tok) * 3.0
            score += float(text_l.count(tok))
        return score

    def _load_docs(
        self, scanned: list[tuple[str, Path, int, int]]
    ) -> list[tuple[str, str, str, str, str, int, int]]:
        """Refresh changed/added files from disk and prune deleted ones."""
        live_keys = {pstr for pstr, _p, _m, _s in scanned}
        out: list[tuple[str, str, str, str, str, int, int]] = []
        to_read: list[tuple[int, str, Path, int, int]] = []
        with self._cache_lock:
            stale = [k for k in self._doc_cache if k not in live_keys]
            for k in stale:
                self._doc_cache.pop(k, None)
            if stale:
                self._vec_cache = {
                    vk: vv for vk, vv in self._vec_cache.items() if vk[0] in live_keys
                }
                self._matrix_cache = None
            for idx, (pstr, path, mtime_ns, size) in enumerate(scanned):
                hit = self._doc_cache.get(pstr)
                if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                    out.append((pstr, hit[2], hit[3], hit[4], hit[5], mtime_ns, size))
                else:
                    out.append((pstr, path.stem, "", path.stem.lower(), "", mtime_ns, size))
                    to_read.append((idx, pstr, path, mtime_ns, size))
        if to_read:
            fresh: list[tuple[int, str, int, int, str, str, str, str]] = []
            for idx, pstr, path, mtime_ns, size in to_read:
                text = self._read(path)
                title = path.stem
                title_l = title.lower()
                text_l = text.lower()
                fresh.append((idx, pstr, mtime_ns, size, title, text, title_l, text_l))
            with self._cache_lock:
                for idx, pstr, mtime_ns, size, title, text, title_l, text_l in fresh:
                    self._doc_cache[pstr] = (mtime_ns, size, title, text, title_l, text_l)
                    out[idx] = (pstr, title, text, title_l, text_l, mtime_ns, size)
                self._matrix_cache = None
        return out

    def _semantic_scores(
        self,
        docs: list[tuple[str, str, str, str, str, int, int]],
        query: str,
    ) -> list[float] | None:
        """Vectorized cosine similarities against cached normalized float32 rows."""
        if self.embedder is None or not query.strip() or not docs:
            return None

        q_raw, q_model = _embed_query_tagged(self.embedder, query)
        qv = np.asarray(q_raw, dtype=np.float32)
        qn = float(np.linalg.norm(qv))
        if qn == 0.0:
            return None
        q_unit = qv / qn
        q_dim = int(q_unit.size)
        docs_sig = tuple((d[0], d[5], d[6]) for d in docs)

        with self._cache_lock:
            mc = self._matrix_cache
            if (
                mc is not None
                and mc[0] == q_model
                and mc[1] == q_dim
                and mc[2] == docs_sig
            ):
                return (mc[3] @ q_unit).tolist()
            missing: list[tuple[int, str, int, int, str]] = []
            cached_vecs: list[np.ndarray | None] = [None] * len(docs)
            for idx, (pstr, title, text, _tl, _xl, mtime_ns, size) in enumerate(docs):
                vhit = self._vec_cache.get((pstr, q_model))
                if vhit is not None and vhit[0] == mtime_ns and vhit[1] == size:
                    cached_vecs[idx] = vhit[2]
                else:
                    missing.append((idx, pstr, mtime_ns, size, f"{title}\n{text}"))

        if missing:
            raw_vecs, made_by = _embed_many_tagged(
                self.embedder, [m[4] for m in missing]
            )
            eff_model = made_by or q_model
            with self._cache_lock:
                for (idx, pstr, mtime_ns, size, _body), raw_v in zip(missing, raw_vecs):
                    arr = np.asarray(raw_v, dtype=np.float32)
                    nrm = float(np.linalg.norm(arr))
                    unit = (arr / nrm) if nrm > 0.0 else arr
                    self._vec_cache[(pstr, eff_model)] = (mtime_ns, size, unit)
                    if eff_model == q_model:
                        cached_vecs[idx] = unit

        rows: list[np.ndarray] = []
        valid_mask: list[bool] = []
        for vec in cached_vecs:
            if vec is not None and int(vec.size) == q_dim:
                rows.append(vec)
                valid_mask.append(True)
            else:
                rows.append(np.zeros(q_dim, dtype=np.float32))
                valid_mask.append(False)
        matrix = np.vstack(rows)
        if all(valid_mask):
            with self._cache_lock:
                self._matrix_cache = (q_model, q_dim, docs_sig, matrix)
        return (matrix @ q_unit).tolist()

    # -- LTMConnector -----------------------------------------------------
    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        scanned = self._scan_files()
        if not scanned:
            return []
        docs = self._load_docs(scanned)
        q_low = (query or "").lower().strip()
        q_tokens = set(_tokens(q_low)) if q_low else set()
        cos_scores = self._semantic_scores(docs, query)
        scored: list[tuple[float, dict[str, Any]]] = []
        for idx, (pstr, title, text, title_l, text_l, _m, _s) in enumerate(docs):
            lex = self._lexical_score_lower(title_l, text_l, q_low, q_tokens)
            cos = float(cos_scores[idx]) if cos_scores is not None else 0.0
            if lex > 0.0:
                score = lex + max(0.0, cos) * 10.0
            elif cos >= _MIN_SEMANTIC_COSINE:
                score = cos * 10.0
            else:
                continue
            scored.append(
                (
                    score,
                    {
                        "title": title,
                        "snippet": _snippet(text, query),
                        "ref": pstr,
                        "source": self.name,
                    },
                )
            )
        scored.sort(key=lambda item: item[0], reverse=True)
        return [hit for _, hit in scored[:k]]

    def append(self, title: str, content: str) -> str:
        # REFUSE, DON'T RECREATE — ON THE WRITE PATH TOO. v1.172.0 put that
        # invariant in __init__ only, and this mkdir stayed UNCONDITIONAL: an
        # append against a user vault that had moved, been renamed, or sat on an
        # unmounted/de-synced drive re-created it EMPTY at the old path, filed
        # the note there, split the vault across two folders — and because
        # `missing` then went False, health() flipped back to available:True and
        # masked the breakage permanently. Only the app's OWN store (create=True,
        # the built-in brain under the state home) still self-creates.
        if self._unsafe_dir:
            raise LTMWriteRefused(
                f"{self.name}: {self._raw_dir} is a network or device path, not a valid local folder"
            )
        if self.create:
            self.dir.mkdir(parents=True, exist_ok=True)
        elif self.missing:
            raise LTMWriteRefused(f"cannot append: {self.health()['detail']}")
        # C8-A9 (P1): Mask secret-shaped tokens in both title and content
        # before persisting to durable markdown notes.
        title = _mask_ltm_text(str(title or ""))
        content = _mask_ltm_text(str(content or ""))
        path = self.dir / f"{slugify(title)}.md"
        # C17-B14 (P1): Refuse symlinks escaping self.dir before reading or
        # replacing the target (matching _note_path containment).
        try:
            base = self.dir.resolve()
            path.resolve().relative_to(base)
        except (OSError, ValueError) as exc:
            raise LTMWriteRefused(
                f"{self.name}: {path.name} is not a note inside {self.dir}"
            ) from exc
        if path.exists():
            # AN APPEND-ONLY TOOL MUST NEVER DELETE. This rewrites the WHOLE
            # file, so the prior text has to be read in full first — and `_read`
            # swallows OSError AND UnicodeDecodeError to "" (right for search,
            # catastrophic here): a cp1252/ANSI note written by Notepad, or one
            # momentarily locked by antivirus, was silently replaced by the new
            # paragraph alone. Unrecoverably: LTMAppendTool.capture_undo hits the
            # same error and journals reversible=False, so no pre-image exists.
            # Distinguish ABSENT (write a new note) from UNREADABLE (refuse).
            try:
                existing = path.read_text(encoding="utf-8").rstrip()
            except (OSError, UnicodeDecodeError) as exc:
                raise LTMWriteRefused(
                    f"cannot append to {path}: its existing contents could not be "
                    f"read ({exc}). An append rewrites the whole note, so this "
                    "would have destroyed it — nothing was written. Check the "
                    "file's encoding (UTF-8 expected) or whether it is locked."
                ) from exc
            body = f"{existing}\n\n{content.rstrip()}\n"
        else:
            body = f"# {title}\n\n{content.rstrip()}\n"
        # Atomic write: a crash mid-write must not lose the ENTIRE prior note (this
        # rewrites the whole file). Stage to a sibling temp then os.replace.
        import os
        import tempfile

        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return str(path)

    # -- note operations (v1.406.0) ----------------------------------------
    def _note_path(self, ref: str) -> Path:
        """``ref`` (an absolute path a search hit carried, a path inside the
        folder, or a title) as a ``.md`` file INSIDE this folder — anything
        that resolves outside it is refused, never read or written."""
        raw = str(ref or "").strip()
        if not raw:
            raise LTMWriteRefused(f"{self.name}: no note was named")
        # v1.406.0 review: refused BEFORE anything touches the disk. A network
        # or device spelling would be opened by the existence check and the
        # resolve below — an SMB connection that hands the user's sign-in hash
        # to whatever host a model (or a note) named.
        _refuse_network_path(self.name, raw)
        base = self.dir.resolve()
        cand = Path(raw)
        if not cand.is_absolute():
            cand = self.dir / raw
        if not _lexically_inside(cand, self.dir, base):
            raise LTMWriteRefused(f"{self.name}: {raw} is not a note inside {self.dir}")
        if cand.suffix.lower() != ".md":
            # ADD ".md", never ``with_suffix``: "Plan v1.2" is not "Plan v1" —
            # a with_suffix turned the one into the other, so a read or a
            # DELETE reached a different note than the card named.
            named = Path(str(cand) + ".md")
            cand = named if named.exists() else self.dir / f"{slugify(raw)}.md"
        try:
            resolved = cand.resolve()
            resolved.relative_to(base)
        except (OSError, ValueError) as exc:
            raise LTMWriteRefused(
                f"{self.name}: {raw} is not a note inside {self.dir}"
            ) from exc
        return resolved

    def read(self, ref: str) -> str:
        if self.missing:
            raise LTMWriteRefused(f"cannot read: {self.health()['detail']}")
        path = self._note_path(ref)
        if not path.is_file():
            raise LTMWriteRefused(f"{self.name}: no note at {path.name}")
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise LTMWriteRefused(f"{self.name}: {path.name} could not be read ({exc})") from exc

    def update(self, ref: str, content: str) -> str:
        if self.missing:
            raise LTMWriteRefused(f"cannot add to a note: {self.health()['detail']}")
        path = self._note_path(ref)
        if not path.is_file():
            raise LTMWriteRefused(f"{self.name}: no note at {path.name} to add to")
        try:
            raw = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise LTMWriteRefused(
                f"cannot add to {path}: its existing contents could not be read "
                f"({exc}) — nothing was written"
            ) from exc
        # v1.406.0 review: the note keeps its OWN line endings. A text-mode
        # write turned every LF note in an Obsidian vault into CRLF on the
        # first save that added to it.
        content = _mask_ltm_text(str(content or ""))
        nl = "\r\n" if "\r\n" in raw else "\n"
        add = content.rstrip().replace("\r\n", "\n").replace("\n", nl)
        _atomic_write(path, f"{raw.rstrip()}{nl}{nl}{add}{nl}", newline="")
        return str(path)

    def change(self, action: str, ref: str, to: str = "") -> str:
        """Archive/delete MOVE the note into the folder's ``.trash`` (Obsidian's
        own trash folder) — never an unlink (the v1.256.0 rule); rename/move
        stay inside this folder."""
        action = str(action or "").strip().lower()
        if action not in CHANGE_ACTIONS:
            raise LTMWriteRefused(f"{self.name}: unknown change {action!r}")
        if self.missing:
            raise LTMWriteRefused(f"cannot change a note: {self.health()['detail']}")
        path = self._note_path(ref)
        if not path.is_file():
            raise LTMWriteRefused(f"{self.name}: no note at {path.name}")
        import os
        import time as _time

        base = self.dir.resolve()
        is_junc = getattr(os.path, "isjunction", lambda _p: False)
        if action in ("archive", "delete"):
            trash = base / ".trash"
            if trash.is_symlink() or is_junc(trash):
                raise LTMWriteRefused(f"{self.name}: .trash is outside {self.dir}")
            trash.mkdir(exist_ok=True)
            if trash.is_symlink() or is_junc(trash):
                raise LTMWriteRefused(f"{self.name}: .trash is outside {self.dir}")
            try:
                trash.resolve().relative_to(base)
            except (OSError, ValueError) as exc:
                raise LTMWriteRefused(f"{self.name}: .trash is outside {self.dir}") from exc
            dest = trash / path.name
            if dest.exists():
                dest = trash / f"{path.stem}-{_time.strftime('%Y%m%d-%H%M%S')}{path.suffix}"
            try:
                dest.resolve().relative_to(base)
            except (OSError, ValueError) as exc:
                raise LTMWriteRefused(f"{self.name}: .trash is outside {self.dir}") from exc
            if dest.is_symlink() or is_junc(dest):
                raise LTMWriteRefused(f"{self.name}: {dest.name} is outside {self.dir}")
        else:
            target = str(to or "").strip()
            if not target:
                raise LTMWriteRefused(f"{self.name}: {action} needs a new name or folder")
            if action == "rename":
                dest = path.with_name(f"{slugify(target)}.md")
            else:
                _refuse_network_path(self.name, target)
                dest = (base / target / path.name)
                if not _lexically_inside(dest, base):
                    raise LTMWriteRefused(f"{self.name}: {target} is outside {self.dir}")
            try:
                dest.resolve().relative_to(base)
            except (OSError, ValueError) as exc:
                raise LTMWriteRefused(f"{self.name}: {target} is outside {self.dir}") from exc
            if dest.exists():
                raise LTMWriteRefused(f"{self.name}: {dest.name} already exists there")
            dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, dest)
        return str(dest)


def _is_unsafe_local_path(raw: str) -> bool:
    """True when *raw* is blank, contains control/NUL characters, or uses a
    UNC/SMB network or Windows device path spelling (``\\\\...``, ``//...``,
    ``\\\\.\\...``, ``\\\\?\\...``, ``\\??\\...``, ``/??/...``, C22-B15).
    Pure string check: never touches disk or network."""
    text = str(raw or "")
    if not text.strip():
        return True
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return True
    norm = text.strip().replace("/", "\\")
    return norm.startswith("\\\\") or norm.startswith("\\??\\")


def validate_local_source_path(raw: str, *, label: str = "path") -> str:
    """Validate a local markdown source path or MCP stdio command/cwd against
    blank values, control/NUL characters, and UNC/SMB/Windows device spellings
    without touching the filesystem (C22-B15)."""
    text = str(raw or "")
    stripped = text.strip()
    if not stripped:
        raise ValueError(f"{label} is required")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError(f"{label} contains control characters")
    norm = stripped.replace("/", "\\")
    if norm.startswith("\\\\") or norm.startswith("\\??\\"):
        raise ValueError(
            f"{label} cannot use a network (UNC/SMB) or Windows device path"
        )
    return stripped


def _refuse_network_path(source: str, raw: str) -> None:
    """Refuse a network or device spelling (a UNC share, a forward-slash
    share, a long-path or device prefix including ``\\??\\UNC\\...`` and
    ``/??/UNC/...``) before it is looked up (v1.406.0 review, C19-B11).
    Pure string work: never touches the disk or the network."""
    s = str(raw or "").strip().replace("/", "\\")
    if s.startswith("\\\\") or s.startswith("\\??\\"):
        raise LTMWriteRefused(
            f"{source}: {raw} is a network or device path, not a note in this memory base"
        )


def _lexically_inside(cand: Path, *roots: Path) -> bool:
    """``cand`` sits inside one of ``roots`` by its SPELLING alone — ``..``
    folded, made absolute, no filesystem call (v1.406.0 review). The resolve
    that follows still catches a link that leads out."""
    import os

    here = Path(os.path.normpath(os.path.abspath(str(cand))))
    for root in roots:
        try:
            here.relative_to(Path(os.path.normpath(os.path.abspath(str(root)))))
            return True
        except ValueError:
            continue
    return False


def _atomic_write(path: Path, body: str, *, newline: "str | None" = None) -> None:
    import os
    import tempfile

    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(body)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
