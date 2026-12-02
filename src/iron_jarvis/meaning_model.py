"""THE SEARCH MODEL THAT COMES WITH IRON JARVIS: the model itself (next leaps
16-b, build-out plan R3.21, idea 16 "Finds things by meaning from day one").

A small sentence model in ONNX form, shipped inside the installer as the
``meaning-model`` folder beside the app (the ``vosk-model`` pattern: fetched
at build time by ``scripts/fetch_meaning_model.py``, bundled by
electron-builder's ``extraResources``, pointed at by :data:`ENV`, which the
desktop app sets). It runs on the onnxruntime already in the build, on at
most :data:`THREADS` threads. ``memory/builtin_embedder`` makes it the
embedder search by meaning uses (loaded on first use, unloaded when idle);
``memory/meaning`` offers it with its cost measured here.

THE SOURCE (:data:`SOURCE`): only its publisher's official release, pinned to
one revision, every file with its SHA-256. The fetch script checks each hash
as it downloads; :func:`verify` checks them again wherever the folder is
loaded (the daemon, the probe child, the doctor), so a damaged or swapped
file is never run. The licence (Apache-2.0, the publisher's model card says
so) ships beside it as ``LICENSE``, kept in this repository at
``packaging/meaning-model/LICENSE``.

THE TOKENIZER is plain Python (:class:`WordPiece`), read from the model's own
word list (``vocab.txt``): no native library is added.

THE PROBE (:func:`probe_main`, the frozen exe's hidden ``meaning-probe``
subcommand, ``packaging/ironjarvis_entry._fast_path``): a short-lived child
that loads the model, embeds :data:`PROBE_PASSAGES` and reports, as one JSON
line, the memory the model added to the process at its peak. The daemon
starts it through ``core/procs`` in the background lane, bounded
(``memory/builtin_embedder.PROBE_S``), so the cost the offer shows is
MEASURED on this PC, never a published figure. The peak is the child's OWN
(:func:`_peak`): on Linux never ``ru_maxrss``, which carries the peak of the
process that started it (H-2).

This module imports only the standard library at the top (numpy and
onnxruntime inside the functions that need them), so the fetch script can
read :data:`SOURCE` with no install and the probe child stays light.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import unicodedata
from pathlib import Path
from typing import Any

#: The environment variable the desktop app sets to the bundled folder
#: (``desktop/main.js``). A source run without it has no such model.
ENV = "IRONJARVIS_MEANING_MODEL"
#: The folder's name beside the app (``desktop/package.json`` extraResources).
FOLDER = "meaning-model"

MODEL_FILE = "model.onnx"
VOCAB_FILE = "vocab.txt"
CARD_FILE = "README.md"
LICENSE_FILE = "LICENSE"
SOURCE_FILE = "SOURCE.txt"

#: The model's published name (stored vectors and the cache are keyed by it).
MODEL_NAME = "all-MiniLM-L6-v2"
#: Numbers per text.
DIM = 384
#: The longest text it reads, in word pieces with [CLS] and [SEP] (the
#: publisher's ``max_seq_length``); a longer text is cut.
MAX_TOKENS = 256
#: Light on the PC (north star 7): one or two threads.
THREADS = 2

# --------------------------------------------------------------------------- #
# the source: the publisher's official release, pinned, every file hashed
# --------------------------------------------------------------------------- #
PUBLISHER = "sentence-transformers on Hugging Face"
REPOSITORY = "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2"
#: The one revision every file is taken from.
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
LICENSE_NAME = "Apache-2.0"
_BASE = f"{REPOSITORY}/resolve/{REVISION}/"

#: ``{file in the folder: {url, sha256, size}}``. The model is the
#: publisher's 8-bit build for x86-64 (``onnx/model_quint8_avx2.onnx``).
SOURCE: dict[str, dict[str, Any]] = {
    MODEL_FILE: {
        "url": _BASE + "onnx/model_quint8_avx2.onnx",
        "sha256": "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21",
        "size": 23046789,
    },
    VOCAB_FILE: {
        "url": _BASE + "vocab.txt",
        "sha256": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
        "size": 231508,
    },
    # The publisher's model card: where its licence is stated.
    CARD_FILE: {
        "url": _BASE + "README.md",
        "sha256": "dcd602d2fd35c203a247304a06fec6654a12f7941b739f9221a064fe8dc3b7f0",
        "size": 10502,
    },
}
#: The licence text, kept in this repository (``packaging/meaning-model``).
LICENSE_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
#: The files :func:`verify` checks before anything is run.
RUN_FILES = (MODEL_FILE, VOCAB_FILE)


def sha256_of(path: "str | os.PathLike[str]") -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def present(folder: "str | os.PathLike[str] | None") -> bool:
    """Is the model's folder there, with each file the size it was published
    at? Cheap (no hashing): what a look and a start ask. Never raises."""
    if not folder:
        return False
    try:
        base = Path(folder)
        return all(
            (base / name).is_file() and (base / name).stat().st_size == SOURCE[name]["size"]
            for name in RUN_FILES
        )
    except OSError:
        return False


_VERIFIED: dict[tuple[str, int, int], bool] = {}
_VERIFY_LOCK = threading.Lock()


def verify(folder: "str | os.PathLike[str] | None") -> bool:
    """Is every file that is RUN the one the publisher released (SHA-256)?
    Kept per file's path, size and change time, so a folder is hashed once a
    process. Never raises."""
    if not present(folder):
        return False
    base = Path(folder)  # type: ignore[arg-type]
    try:
        for name in RUN_FILES:
            path = base / name
            st = path.stat()
            key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
            with _VERIFY_LOCK:
                known = _VERIFIED.get(key)
            if known is None:
                known = sha256_of(path) == SOURCE[name]["sha256"]
                with _VERIFY_LOCK:
                    _VERIFIED[key] = known
            if not known:
                return False
        return True
    except OSError:
        return False


def folder_bytes(folder: "str | os.PathLike[str] | None") -> "int | None":
    """The folder's size on disk (every file in it), or None. Never raises."""
    if not folder:
        return None
    try:
        return sum(p.stat().st_size for p in Path(folder).iterdir() if p.is_file())
    except OSError:
        return None


def find() -> "Path | None":
    """The bundled folder (:data:`ENV`), when it is there with its files.
    Cheap; :func:`verify` hashes. Never raises."""
    raw = (os.environ.get(ENV) or "").strip()
    if not raw:
        return None
    folder = Path(raw)
    return folder if present(folder) else None


# --------------------------------------------------------------------------- #
# the tokenizer: BERT's WordPiece, in Python, from the model's own word list
# --------------------------------------------------------------------------- #
CLS, SEP, PAD, UNK = "[CLS]", "[SEP]", "[PAD]", "[UNK]"
#: BERT never splits a word longer than this; it is one [UNK].
MAX_WORD_CHARS = 100


def _is_whitespace(ch: str) -> bool:
    if ch in (" ", "\t", "\n", "\r"):
        return True
    return unicodedata.category(ch) == "Zs"


def _is_control(ch: str) -> bool:
    if ch in ("\t", "\n", "\r"):
        return False
    return unicodedata.category(ch) in ("Cc", "Cf")


def _is_punctuation(ch: str) -> bool:
    cp = ord(ch)
    # Every ASCII non-letter, non-number is punctuation here, as in BERT
    # ("$", "^", "`" are not Unicode punctuation but are split all the same).
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    return unicodedata.category(ch).startswith("P")


def _is_cjk(cp: int) -> bool:
    return (
        0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0x20000 <= cp <= 0x2A6DF
        or 0x2A700 <= cp <= 0x2B73F or 0x2B740 <= cp <= 0x2B81F or 0x2B820 <= cp <= 0x2CEAF
        or 0xF900 <= cp <= 0xFAFF or 0x2F800 <= cp <= 0x2FA1F
    )


class WordPiece:
    """The uncased BERT tokenizer this model was trained with (lower case,
    accents taken off, punctuation and CJK characters split, then the
    longest pieces of the word list first, ``##`` marking a piece inside a
    word). Pure Python: no native library."""

    def __init__(self, vocab: dict[str, int]) -> None:
        self.vocab = vocab
        self.cls_id = vocab[CLS]
        self.sep_id = vocab[SEP]
        self.pad_id = vocab.get(PAD, 0)
        self.unk_id = vocab[UNK]

    @classmethod
    def from_file(cls, path: "str | os.PathLike[str]") -> "WordPiece":
        vocab: dict[str, int] = {}
        with open(path, encoding="utf-8") as f:
            for i, line in enumerate(f):
                word = line.rstrip("\n").rstrip("\r")
                if word and word not in vocab:
                    vocab[word] = i
        return cls(vocab)

    @staticmethod
    def _clean(text: str) -> str:
        out = []
        for ch in text:
            cp = ord(ch)
            if cp == 0 or cp == 0xFFFD or _is_control(ch):
                continue
            if _is_cjk(cp):
                out.append(f" {ch} ")
            elif _is_whitespace(ch):
                out.append(" ")
            else:
                out.append(ch)
        return "".join(out)

    @staticmethod
    def _strip_accents(word: str) -> str:
        return "".join(ch for ch in unicodedata.normalize("NFD", word) if unicodedata.category(ch) != "Mn")

    def words(self, text: str) -> list[str]:
        """The basic split: cleaned, lower case, accents off, punctuation on
        its own."""
        out: list[str] = []
        for word in self._clean(text).split():
            word = self._strip_accents(word.lower())
            current: list[str] = []
            for ch in word:
                if _is_punctuation(ch):
                    if current:
                        out.append("".join(current))
                        current = []
                    out.append(ch)
                else:
                    current.append(ch)
            if current:
                out.append("".join(current))
        return out

    def pieces(self, word: str) -> list[str]:
        """One word's pieces, longest first; a word with no split is [UNK]."""
        if len(word) > MAX_WORD_CHARS:
            return [UNK]
        out: list[str] = []
        start = 0
        while start < len(word):
            end = len(word)
            found = None
            while start < end:
                piece = word[start:end] if start == 0 else "##" + word[start:end]
                if piece in self.vocab:
                    found = piece
                    break
                end -= 1
            if found is None:
                return [UNK]
            out.append(found)
            start = end
        return out

    def tokenize(self, text: str) -> list[str]:
        return [p for w in self.words(text) for p in self.pieces(w)]

    def encode(self, text: str, max_tokens: int = MAX_TOKENS) -> list[int]:
        """``[CLS] pieces [SEP]`` as ids, cut to *max_tokens*."""
        ids = [self.vocab.get(p, self.unk_id) for p in self.tokenize(text)]
        return [self.cls_id, *ids[: max(0, max_tokens - 2)], self.sep_id]


# --------------------------------------------------------------------------- #
# the model
# --------------------------------------------------------------------------- #
class ModelError(RuntimeError):
    """The model could not be loaded or run (plain words)."""


class Model:
    """The loaded model: tokenizer + ONNX session. ``embed`` returns
    :data:`DIM` numbers, mean-pooled over the word pieces and normalised to
    length one (the publisher's own pooling: mean tokens, then normalize).
    Thread-safe (onnxruntime's ``run`` is)."""

    def __init__(self, folder: "str | os.PathLike[str]", *, threads: int = THREADS, check: bool = True) -> None:
        base = Path(folder)
        if check and not verify(base):
            raise ModelError("its files are not the ones Iron Jarvis shipped")
        try:
            import onnxruntime as ort  # noqa: PLC0415 — only where the model runs
        except Exception as exc:  # noqa: BLE001
            raise ModelError("the program that runs it is missing from this copy") from exc
        self.tokenizer = WordPiece.from_file(base / VOCAB_FILE)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(threads))
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        # Light on the PC: no memory pool kept between texts.
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 3
        try:
            self.session = ort.InferenceSession(
                str(base / MODEL_FILE), sess_options=opts, providers=["CPUExecutionProvider"]
            )
        except Exception as exc:  # noqa: BLE001
            raise ModelError("it could not be loaded") from exc
        self.inputs = {i.name for i in self.session.get_inputs()}

    def embed(self, text: str) -> list[float]:
        from .core._numpy import np  # noqa: PLC0415

        ids = self.tokenizer.encode(str(text or ""))
        arr = np.asarray([ids], dtype=np.int64)
        mask = np.ones_like(arr)
        feed = {"input_ids": arr, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(arr)
        try:
            hidden = self.session.run(None, feed)[0][0]  # (tokens, DIM)
        except Exception as exc:  # noqa: BLE001
            raise ModelError("it could not read that text") from exc
        vec = hidden.mean(axis=0)
        norm = float(np.linalg.norm(vec))
        if not norm or not np.isfinite(norm):
            raise ModelError("its answer could not be used")
        return (vec / norm).astype(float).tolist()


# --------------------------------------------------------------------------- #
# the probe child: load, embed 16 passages, report the memory it added
# --------------------------------------------------------------------------- #
#: Fixed passages, never the owner's words, of the lengths real searches see.
PROBE_PASSAGES = (
    "The invoice from the supplier was paid last Tuesday.",
    "Please move the meeting with the design team to Thursday afternoon.",
    "The shipment arrived late and two of the boxes were damaged.",
    "Quarterly figures show sales up eight percent on the same period last year.",
    "Remember to renew the domain name before it runs out in March.",
    "The printer on the second floor needs a new toner cartridge.",
    "A short note about the garden: the roses need water every evening in summer.",
    "Our team agreed to try a four-day week for the next two months.",
    "The contract says either side may end it with thirty days' notice in writing.",
    "Backups run every night at two and are kept for ninety days.",
    "The recipe calls for two cups of flour, one egg and a pinch of salt.",
    "The new laptop starts in eight seconds and the battery lasts all day.",
    ("A longer passage, of the kind a document is cut into before it is searched: it talks about "
     "a project's plan, who does what, when each part is due, what it costs and what could go wrong, "
     "and it goes on for a few sentences so the model reads a full window of words, as it does for a "
     "page of a real file. The plan has three parts. The first is research, the second is building "
     "and the third is checking the result with the people who will use it every day."),
    "Train times changed on Monday; the 8:15 now leaves at 8:20.",
    "She asked whether the report could be ready by the end of the week.",
    "The heating comes on at six in the morning and goes off at ten at night.",
)


def _rss() -> int:
    try:
        import psutil  # noqa: PLC0415

        return int(psutil.Process().memory_info().rss)
    except Exception:  # noqa: BLE001
        return 0


#: Where Linux keeps this process's own memory figures.
PROC_STATUS = "/proc/self/status"


def _own_peak_linux(path: str = PROC_STATUS) -> int:
    """Linux: the most memory THIS process has held since its program
    started, ``VmHWM`` (the high-water mark of its resident memory) in
    :data:`PROC_STATUS`, in bytes. 0 when it cannot be read.

    Never ``getrusage``'s ``ru_maxrss`` here (H-2): Linux hands a program the
    peak of the process that started it (``exec`` keeps the old figure), so a
    probe child started by the daemon, or by a test worker, read its
    STARTER's size (1.7 GB on GitHub's Linux runner) and search by meaning
    never turned itself on. ``VmHWM`` belongs to the memory ``exec`` gave
    this program, so it counts nothing of the starter's."""
    try:
        with open(path, "rb") as f:
            for line in f:
                if line.startswith(b"VmHWM:"):
                    fields = line.split()
                    # "VmHWM:     123456 kB": the kernel always says kB.
                    if len(fields) == 3 and fields[2] == b"kB" and fields[1].isdigit():
                        return int(fields[1]) * 1024
                    return 0
    except (OSError, ValueError):
        return 0
    return 0


def _peak() -> int:
    """The most memory this process has held so far (Windows: the peak
    working set, what Task Manager's peak shows; Linux: this process's own
    high-water mark, :func:`_own_peak_linux`; elsewhere the most resident
    memory). 0 when it cannot be read."""
    try:
        if sys.platform == "win32":
            import psutil  # noqa: PLC0415

            return int(getattr(psutil.Process().memory_info(), "peak_wset", 0) or 0)
        if sys.platform.startswith("linux"):
            return _own_peak_linux()
        import resource  # noqa: PLC0415

        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return peak if sys.platform == "darwin" else peak * 1024
    except Exception:  # noqa: BLE001
        return 0


def probe(folder: "str | os.PathLike[str]") -> dict[str, Any]:
    """Load the model, embed :data:`PROBE_PASSAGES`, and say what it took:
    ``{ok, dim, passages, memory_bytes, base_bytes, peak_bytes, disk_bytes,
    seconds}``, or ``{ok: False, why}``. ``memory_bytes`` is THIS process's
    peak minus its memory before the runtime was loaded: what the model adds
    to a process that already runs (the daemon), whoever started it. A peak
    that cannot be read gives no figure (None: "not measured"), never the
    memory held at the end, which can be less than the peak."""
    import time  # noqa: PLC0415

    from .core._numpy import np  # noqa: PLC0415,F401 — the daemon has it already: not the model's cost

    started = time.monotonic()
    base = Path(folder)
    if not present(base):
        return {"ok": False, "why": "its folder is missing"}
    if not verify(base):
        return {"ok": False, "why": "its files are not the ones Iron Jarvis shipped"}
    before = _rss()
    try:
        model = Model(base, check=False)
        dims = {len(model.embed(p)) for p in PROBE_PASSAGES}
    except ModelError as exc:
        return {"ok": False, "why": str(exc)}
    own_peak = _peak()
    peak = max(own_peak, _rss())
    if dims != {DIM}:
        return {"ok": False, "why": "its answer could not be used"}
    added = peak - before if before and own_peak and peak > before else None
    return {
        "ok": True, "dim": DIM, "passages": len(PROBE_PASSAGES),
        "memory_bytes": added, "base_bytes": before or None, "peak_bytes": (peak or None) if own_peak else None,
        "disk_bytes": folder_bytes(base), "seconds": round(time.monotonic() - started, 2),
    }


PROBE_SUBCOMMAND = "meaning-probe"


def probe_main(argv: "list[str] | None" = None) -> int:
    """``meaning-probe <folder>``: one JSON line on stdout. Exit 0 with an
    answer (``ok`` true or false), 2 when no folder was named."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == PROBE_SUBCOMMAND:
        args = args[1:]
    if len(args) != 1 or not args[0].strip():
        sys.stderr.write("meaning-probe: name the model's folder\n")
        return 2
    try:
        out = probe(args[0])
    except Exception as exc:  # noqa: BLE001 — one answer, always
        out = {"ok": False, "why": "it could not be loaded", "detail": type(exc).__name__}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(probe_main())
