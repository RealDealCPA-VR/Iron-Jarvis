"""Built-in tools (§18). Workspace-scoped subset for the Phase 0–3 slice.

read_file / write_file / edit_file / list_files / grep operate strictly inside
the session workspace (§17 filesystem=workspace_only). shell is included but
defaults to permission ``ask`` and real isolation lands with the Sandbox Manager
(§16, Phase 4).
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..harness.textedit import EditError, TextFileError, apply_request, line_hash, load_text
from ..harness.verify import (
    JSON_SUFFIXES as _CHECK_JSON_SUFFIXES,
    PYTHON_SUFFIXES as _CHECK_PY_SUFFIXES,
    TOML_SUFFIXES as _CHECK_TOML_SUFFIXES,
    check_line as _code_check,
    check_line_sync as _check_line_sync,
    with_check as _with_check,
)

_DEFAULT_CODE_CHECK = _code_check
_IN_MEMORY_CHECK_SUFFIXES = _CHECK_PY_SUFFIXES | _CHECK_JSON_SUFFIXES | _CHECK_TOML_SUFFIXES
_OWN_SOURCE_ROOT_TTL_S = 5.0
_OWN_SOURCE_ROOT_CACHE_MAX = 128
_own_source_root_lock = threading.Lock()
#: normcase(root) -> (root_mtime_ns, monotonic_ts, manifest_name)
_own_source_root_cache: dict[str, tuple[int, float, str]] = {}
from .base import (
    Reversibility,
    Tool,
    ToolContext,
    ToolResult,
    atomic_write_bytes,
    atomic_write_text,
    safe_path,
    unwritable_workspace_error,
)
from .undo import (
    make_file_descriptor,
    read_envelope,
    revert_workspace_file,
    sha256_bytes,
)


def _text_sha(content: str) -> str:
    """Newline-invariant hash of text content — matches ``sha256_target(mode=text)``."""
    return sha256_bytes(content.encode("utf-8"))


# --------------------------------------------------------------------------- #
# Bounded workspace walking (v1.153.1)
#
# `list_files` and `grep` each did `base.rglob("*")` — an UNBOUNDED recursive
# walk — INLINE on the daemon's single event loop. Pointed at a large folder,
# one call wedged the entire daemon: it kept listening on 8787 but answered
# nothing, so every request hung, the dashboard reported "Daemon offline", retry
# hung identically, and no threads would load. Observed live at 84% CPU with the
# MainThread parked in `pathlib.is_file` under `ListFilesTool.execute`.
#
# ShellTool three definitions below already carried the rule in a comment ("the
# tool runs on the daemon's single event loop — inline it would freeze ALL
# requests"); these two were simply never brought in line with it.
#
# Two independent defects, so two independent fixes: the walk is now BOUNDED
# (caps + a deadline + pruned heavy directories), and it is OFFLOADED to a
# thread so even a pathological tree can only ever slow down its own request.
# --------------------------------------------------------------------------- #

#: Directories never worth walking for a listing or a text search, and the usual
#: reason a workspace walk explodes.
_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".next", ".turbo", "dist", "build", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".gradle", "target", ".idea", ".vscode", "site-packages",
})

#: Hard ceilings. Every one of them is REPORTED when hit — a listing silently
#: truncated is worse than a slow one, because the model treats what it got as
#: the whole picture and confidently concludes a file does not exist.
_MAX_WALK_ENTRIES = 5000
_MAX_GREP_FILES = 2000
_MAX_GREP_HITS = 500
_MAX_GREP_FILE_BYTES = 2_000_000
_WALK_DEADLINE_S = 10.0


#: Bound ONCE on first use to ``documents/readers._decode_bytes`` — this project's
#: single text decoder (utf-8-sig → strict cp1252 → charset-normalizer → latin-1),
#: written so "cp1252/latin-1 office exports survive instead of turning into
#: replacement characters". `grep` hard-coded ``encoding="utf-8"`` and swallowed
#: the UnicodeDecodeError, so an Excel/QuickBooks/Lacerte CSV was invisible to
#: search with no signal. LAZY AND CACHED because importing it pulls in the whole
#: ``iron_jarvis.documents`` package and this runs once per file across up to
#: ``_MAX_GREP_FILES`` files. Same helper as ``filesearch/service._decode_text``;
#: the two live apart because ``tools/`` must not depend on ``filesearch/``.
_DECODER: Any = None


def _decode_text(data: bytes) -> str:
    """Decode arbitrary text bytes with the project's shared decoder."""
    global _DECODER
    if _DECODER is None:
        from ..documents.readers import _decode_bytes

        _DECODER = _decode_bytes
    return _DECODER(data)


def _is_under(path: Path, root: Path) -> bool:
    """True when *path* really sits under *root*.

    ``relative_to`` raises for anything outside, and a walk that followed a
    junction could hand us such a path — a raised ValueError inside the listing
    comprehension would surface as a tool crash rather than a skipped entry.
    """
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _builtins_wall_context(ctx: ToolContext) -> tuple[bool, Any, Any, str, bool]:
    """C7-A4 (P0): Return ``(active, turn, cmap, err, check_text)`` for Client
    Wall checks in built-in workspace readers (``read_file``, ``list_files``,
    ``grep``).

    ``check_text`` is True whenever a turn wall scope is bound
    (``wall.inherited() is not None`` — every chat turn, agent run, spanning
    folder turn, client turn, outside-app turn, or fail-closed turn). For bare
    owner-side workflow tool steps without a bound ``turn_scope``
    (``wall.inherited() is None``), path-level Client Wall still blocks client
    folders/files while preserving 44-b owner workflow reads of non-client
    files whose text mentions a client (caught on egress by ``app_work``).
    Fails closed when ``not turn.ok`` or the client map is unreadable. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, None, None, "", False
    inherited_wall = wall.inherited()
    engine = getattr(ctx, "engine", None)
    if inherited_wall is not None:
        turn = inherited_wall
        cmap_derived = None
    elif engine is not None and getattr(ctx, "workspace", None) is not None:
        # Bare direct tool call outside any turn_scope (e.g. background step or
        # fixture helper writing into a client's own workspace): derive the
        # folder's own turn wall from ctx.workspace so a client's own workspace
        # can still be written while cross-client and spanning workspaces remain
        # walled. Never overrides an explicit turn_scope.
        turn, cmap_derived = wall.turn_and_map(engine, str(ctx.workspace), "")
    else:
        turn = wall.current()
        cmap_derived = None
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        return (
            True,
            turn,
            client_store.EMPTY_MAP,
            "The Client Wall could not be verified, so this file was not read.",
            True,
        )
    if cmap_derived is not None:
        cmap = cmap_derived
    else:
        try:
            cmap = client_store.load_wall_map(engine)
            if not isinstance(cmap, client_store.ClientMap):
                if engine is None and not strict:
                    return False, turn, None, "", False
                return (
                    True,
                    turn,
                    None,
                    "The Client Wall could not be verified, so this file was not read.",
                    True,
                )
        except Exception:  # noqa: BLE001 — fail closed when unreadable
            if engine is None and not strict:
                return False, turn, None, "", False
            return (
                True,
                turn,
                None,
                "The Client Wall could not be verified, so this file was not read.",
                True,
            )
    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )
    if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, "", False
    # Preserve 44-b saved-workflow tool steps reading a non-client file
    # (path wall still blocks client folders/files; app_work inspects the
    # ledger output and holds client-named workflow answers back from the app).
    is_wfrun_outside = (
        str(getattr(ctx, "session_id", "") or "").startswith("wfrun_")
        and bool(getattr(turn, "outside", False))
        and getattr(turn, "owner", None) is None
        and not bool(getattr(turn, "spans", False))
        and bool(getattr(turn, "ok", True))
    )
    check_text = (inherited_wall is not None) and not is_wfrun_outside
    return True, turn, cmap, "", check_text


def _builtins_wall_path_ok(
    path: Path, turn: Any, cmap: Any, *, is_dir: bool = False
) -> bool:
    """C7-A4 (P0): Verify *path* (both as written and resolved) against Client Wall."""
    from ..workmap.clients import wall

    candidates: list[Path] = [path]
    try:
        resolved = path.resolve()
        if str(resolved) != str(path):
            candidates.append(resolved)
    except OSError:
        return False
    for cand in candidates:
        if is_dir:
            if not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
                return False
        else:
            if not wall.may_tell(
                turn, cmap, folder=str(cand.parent), title=cand.stem, files=[str(cand)]
            ):
                return False
            if not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
                return False
    return True


def _builtins_wall_text_ok(
    path: Path, text: str, turn: Any, cmap: Any
) -> bool:
    """C7-A4 (P0): Verify extracted text against Client Wall in overlapping chunks."""
    from ..workmap.clients import wall

    # Pass folder="" so wall.may_tell runs named-attribution over the text even
    # when the file itself sits inside turn.owner's folder.
    full = str(text or "")
    if not wall.may_tell(
        turn,
        cmap,
        folder="",
        title="",
        files=(),
        snippet=full[:_WALL_CHUNK_CHARS],
    ):
        return False
    if len(full) <= _WALL_CHUNK_CHARS:
        return True
    pos = _WALL_CHUNK_STEP
    while pos < len(full):
        if not wall.may_tell(
            turn,
            cmap,
            folder="",
            title="",
            files=(),
            snippet=full[pos : pos + _WALL_CHUNK_CHARS],
        ):
            return False
        pos += _WALL_CHUNK_STEP
    return True


_WALL_FILE_SCAN_MAX_BYTES = 4 * 1024 * 1024


def _builtins_wall_file_text_ok(
    fp: Path, turn: Any, cmap: Any, cache: dict[str, bool]
) -> bool:
    """C7-A4 review fix: Memoized bounded full-file Client Wall text check
    (up to 4 MB, failing closed on unreadable/oversize files) for grep
    post-filters (`_search_v2` and `plain_grep_bounded`) so a match on line N
    of a client-attributed file cannot leak because the attribution was on
    line 1."""
    import os

    key = os.path.normcase(str(fp))
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        if fp.stat().st_size > _WALL_FILE_SCAN_MAX_BYTES:
            cache[key] = False
            return False
        raw = fp.read_bytes()
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = raw.decode("utf-16")
        elif b"\x00" in raw:
            cache[key] = False
            return False
        else:
            text = _decode_text(raw)
        ok = _builtins_wall_text_ok(fp, text, turn, cmap)
    except Exception:  # noqa: BLE001 — fail closed on read/decode error
        ok = False
    cache[key] = ok
    return ok


def _builtins_wall_existing_file_ok(
    fp: Path, turn: Any, cmap: Any
) -> bool:
    """C9-A1 (P0): Verify an existing file's content against the Client Wall
    before modifying, overwriting, or moving/renaming it. Handles both plain
    text files and supported document formats (.pdf/.docx/.xlsx/.pptx), failing
    closed on unreadable/oversize text or document files."""
    if not fp.is_file():
        return True
    if fp.suffix.lower() in _DOC_EXTENSIONS:
        try:
            from ..documents.readers import extract_text

            text = str(extract_text(fp) or "")
            if fp.suffix.lower() == ".pdf":
                from ..documents.redact import _with_pdf_form_text

                text = _with_pdf_form_text(fp, text)
            return _builtins_wall_text_ok(fp, text, turn, cmap)
        except Exception:  # noqa: BLE001 — fail closed on unreadable document
            return False
    try:
        if fp.stat().st_size > _WALL_FILE_SCAN_MAX_BYTES:
            return False
        raw = fp.read_bytes()
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = raw.decode("utf-16")
        elif b"\x00" in raw:
            # Non-document binary file whose path/folder already passed the wall.
            return True
        else:
            text = _decode_text(raw)
        return _builtins_wall_text_ok(fp, text, turn, cmap)
    except Exception:  # noqa: BLE001 — fail closed on read/decode error
        return False


def _builtins_fs_read_allowed(path: Path, cache: dict[str, bool] | None = None) -> tuple[bool, str]:
    """C7-A4 review fix: Enforce ``core.fs_policy.fs_read_ok`` on builtins
    directory listings and grep searches (parity with ``ReadFileTool``)."""
    import os

    from ..core.fs_policy import fs_read_ok

    if cache is not None:
        key = os.path.normcase(str(path))
        cached = cache.get(key)
        if cached is not None:
            return cached, ""
        allowed, why = fs_read_ok(str(path))
        cache[key] = allowed
        return allowed, why
    return fs_read_ok(str(path))


#: How many empty folders a listing names (v1.490.3).
_MAX_EMPTY_DIRS = 40


def _walk_files(base: Path, *, limit: int, deadline_s: float = _WALK_DEADLINE_S,
                empty_dirs: "list[Path] | None" = None,
                prune_dir: Any = None,
                allow_file: Any = None):
    """Yield files under *base*, pruned and bounded.

    Returns ``(paths, truncated_reason)``. Uses ``os.walk`` rather than
    ``rglob`` because only ``os.walk`` can PRUNE — dropping ``node_modules``
    after descending into it is the expensive half of the problem.

    *empty_dirs* (v1.490.3): when given, the folders under *base* that hold
    nothing at all are appended to it (at most :data:`_MAX_EMPTY_DIRS`; never
    *base* itself, never a pruned or hidden folder). A caller that lists
    FILES would otherwise never mention them, and a listing that leaves a
    folder out reads as "that folder does not exist".
    """
    import os
    import time

    from ..core import pathcase
    from .base import _network_spelling, _walk_links_safe

    _isjunction = getattr(os.path, "isjunction", None)

    def _is_link_or_junc(p: Path) -> bool:
        try:
            if os.path.islink(p):
                return True
            if callable(_isjunction) and _isjunction(p):
                return True
        except OSError:
            return True
        return False

    try:
        base_resolved = base.resolve()
    except (OSError, RuntimeError, ValueError):
        base_resolved = base

    def _symlink_escapes(fp: Path) -> bool:
        try:
            raw_target = os.readlink(fp)
        except OSError:
            return True
        if _network_spelling(raw_target):
            return True
        try:
            _walk_links_safe(fp, label=str(fp))
            resolved = fp.resolve()
        except (OSError, PermissionError, RuntimeError, ValueError):
            return True
        if _network_spelling(str(resolved)):
            return True
        return not pathcase.within(resolved, base_resolved)

    started = time.monotonic()
    out: list[Path] = []
    truncated = ""
    for root, dirs, files in os.walk(base, followlinks=False):
        root_p = Path(root)
        # C17-A5: Prune symlinks and Windows NTFS directory junctions before descending.
        kept_dirs = [
            dd for dd in dirs
            if dd not in _SKIP_DIRS
            and not dd.startswith(".")
            and not _is_link_or_junc(root_p / dd)
        ]
        if prune_dir is not None:
            kept_dirs = [dd for dd in kept_dirs if not prune_dir(root_p / dd)]
        if (empty_dirs is not None and not dirs and not files
                and len(empty_dirs) < _MAX_EMPTY_DIRS and root_p != base):
            if prune_dir is None or not prune_dir(root_p):
                empty_dirs.append(root_p)
        dirs[:] = kept_dirs
        if os.name != "nt":
            # Windows' own disks hand names back in order (capitals do not
            # matter); Linux's and macOS's hand them back in whatever order the
            # disk keeps. Ordered here, a listing, a search and the place a
            # limit cuts are the same on every run there too. Windows is left
            # exactly as its disk answers.
            dirs.sort(key=str.upper)
            files.sort(key=str.upper)
        for fn in files:
            fp = root_p / fn
            if _is_link_or_junc(fp) and _symlink_escapes(fp):
                continue
            if allow_file is not None and not allow_file(fp):
                continue
            out.append(fp)
            if len(out) >= limit:
                return out, f"stopped at {limit} files"
        # `>=`, not `>`: on Windows time.monotonic() has ~15ms granularity, so a
        # small tree can finish inside a single tick with elapsed == 0.0 exactly.
        # With `>` a deadline of 0 then meant "no deadline", which is the
        # opposite of what it says. At or past the deadline, stop.
        if time.monotonic() - started >= deadline_s:
            truncated = f"stopped after {deadline_s:.0f}s"
            break
    return out, truncated


#: Office formats that are not plain text. ``read_file`` DELEGATES these to the
#: document extractor rather than failing: the user's expectation is simply
#: "the app reads my documents", and making that depend on the model picking
#: the right tool is a trap it already fell into — a live report had the
#: assistant announce that .docx files were "blocked by the filter" (no such
#: filter exists; the documents extract perfectly) after read_file handed it a
#: bare UnicodeDecodeError. Doing the right thing beats explaining the wrong one.
_DOC_EXTENSIONS = {
    ".docx": "Word", ".doc": "Word", ".pdf": "PDF", ".xlsx": "Excel",
    ".xls": "Excel", ".pptx": "PowerPoint", ".ppt": "PowerPoint",
    ".odt": "OpenDocument", ".rtf": "Rich Text",
}


def _document_body(text: str) -> str:
    """The document's OWN text, with the READER's metadata stripped.

    ``extract_text`` can prepend a ``[NOTE: ...]`` line (an extension that lies
    about its contents) and returns a bracketed sentinel sentence for a file with
    no extractable text. Both are the reader talking ABOUT the file rather than
    text FROM it, so counting them as content is what made an unreadable scan
    look like a successfully read document.
    """
    lines = [
        ln
        for ln in (text or "").splitlines()
        if not ln.startswith("[NOTE:") and not ln.startswith("[no extractable text")
    ]
    body = "\n".join(lines)
    try:
        from ..documents.readers import SCANNED_PDF_SENTINEL

        body = body.replace(SCANNED_PDF_SENTINEL, "")
    except Exception:  # noqa: BLE001 — the prefix filter above already covers it
        pass
    return body.strip()


def _empty_extraction_note(path: Path, text: str) -> str:
    """What to SAY when a document extracted to nothing at all.

    Two different facts, and conflating them would be its own dishonesty: a scan
    holds text we simply cannot reach from here, an empty file holds none. Runs
    ``needs_ocr`` (which parses the PDF), so callers hand it to a thread.
    """
    try:
        from ..documents.ocr import needs_ocr

        scanned = needs_ocr(path, text)
    except Exception:  # noqa: BLE001 — an undecidable file is reported plainly
        scanned = False
    if scanned:
        return (
            "NOTHING WAS READ from this file: its text lives in the page image "
            "(a scan or photo) and no vision model is available on this path, so "
            "it was NOT transcribed. Do not describe or rename it from this "
            "output — read it with read_document, or say plainly that it could "
            "not be read"
        )
    return (
        "NOTHING WAS READ from this file — the extractor returned no text at "
        "all (it may be empty, image-only, or password-protected). Do not treat "
        "the absence of text as a description of its contents"
    )


async def _extract_document(
    path: Path, kind: str, ctx: ToolContext | None = None, resolver: Any = None
) -> ToolResult:
    """Serve a document through the extractor, LABELLED as extracted text.

    The label is not decoration. This is a lossy, read-only view of the file —
    round-tripping it through ``write_file`` would replace a real .docx with
    plain text and destroy the document, so the reply says so explicitly.

    OFF THE EVENT LOOP (v1.174.0). ``extract_text`` parses a whole PDF/DOCX
    synchronously, and this ran INLINE on the daemon's single loop — the exact
    shape of the v1.153.1 outage, and about to get far worse now that an
    unreadable scan can reach a per-page vision call. Every other document tool
    already offloads; this one was simply never brought in line.

    It also routes through the SHARED OCR reach point, so a scanned PDF opened
    with ``read_file`` gets the same treatment (or, with no vision model wired,
    the same honest note) it gets from ``read_document`` — which one of two
    interchangeable tools the model happened to name must not decide whether
    the app can read the user's file at all.
    """
    from ..documents import extract_text

    try:
        text = await asyncio.to_thread(extract_text, str(path))
    except ValueError as exc:  # legacy/protected/oversized — a real, nameable no
        return ToolResult(
            ok=False, error=f"cannot read {path.name}: {exc}"
        )
    except Exception as exc:  # noqa: BLE001 — surface the cause, never a guess
        return ToolResult(
            ok=False, error=f"cannot read {path.name}: {type(exc).__name__}: {exc}"
        )
    ocr_note = ""
    if ctx is not None:
        try:
            from ..documents.tools import _with_ocr

            # (read_file's own extractor: the name tells a reply on which it only
            # stayed to start no new reading of a scan, release 7.)
            text, ocr_note = await _with_ocr(path, text, resolver, ctx, tool="read_file")
        except Exception:  # noqa: BLE001 — recovery is a bonus, never a gate
            ocr_note = ""
    if not ocr_note and not _document_body(text):
        # SILENCE IS NOT AN ANSWER (v1.174.0 review). With no resolver wired,
        # `ocr_if_unreadable` returns immediately and says nothing — so a scanned
        # PDF opened with `read_file` came back ok=True carrying ONLY the
        # "[extracted text from a PDF document ...]" header. A header over an
        # empty body reads as "this document is blank", and the model then
        # renames/summarises a file nobody read. Say what happened instead.
        ocr_note = await asyncio.to_thread(_empty_extraction_note, path, text)
    note = (
        f"[extracted text from a {kind} document — read-only view; to change it "
        f"use write_document, never write_file]\n\n"
    )
    if ocr_note:
        note = f"[{ocr_note}]\n" + note
    return ToolResult(
        ok=True,
        output=note + text,
        data={
            "bytes": len(text),
            "extracted": True,
            "format": kind,
            **({"note": ocr_note} if ocr_note else {}),
        },
    )


#: How many children a "that's a directory" error names before it truncates.
#: Enough to be actionable, few enough that a 5,000-entry folder cannot flood
#: the transcript the budget is trying to protect.
_DIR_HINT_ENTRIES = 12


#: The "same name elsewhere" hint (v1.462.0) is bounded like every walk here:
#: it reads at most this many file names, for at most this long, and names at
#: most this many places.
_ELSEWHERE_FILES = 20_000
_ELSEWHERE_DEADLINE_S = 1.5
_ELSEWHERE_SHOWN = 3


def _builtins_hint_filters(
    wall_active: bool, turn: Any, cmap: Any
) -> tuple[Any, Any, Any]:
    """C16-A2 (P0): Build ``(prune_dir, allow_file, allow_entry)`` filters that
    enforce both ``core.fs_policy.fs_read_ok`` and the active Client Wall on
    error-hint walks (`same_name_elsewhere`) and directory listings
    (`unreadable_reason`), failing closed on any unreadable entry."""
    from ..core.fs_policy import fs_read_ok

    def _prune_dir(d: Path) -> bool:
        try:
            ok, _ = fs_read_ok(str(d))
            if not ok:
                return True
        except Exception:  # noqa: BLE001 — fail closed
            return True
        if wall_active and not _builtins_wall_path_ok(d, turn, cmap, is_dir=True):
            return True
        return False

    def _allow_file(f: Path) -> bool:
        try:
            ok, _ = fs_read_ok(str(f))
            if not ok:
                return False
        except Exception:  # noqa: BLE001 — fail closed
            return False
        if wall_active and not _builtins_wall_path_ok(f, turn, cmap, is_dir=False):
            return False
        return True

    def _allow_entry(p: Path) -> bool:
        try:
            is_d = p.is_dir()
            ok, _ = fs_read_ok(str(p))
            if not ok:
                return False
        except Exception:  # noqa: BLE001 — fail closed
            return False
        if wall_active and not _builtins_wall_path_ok(p, turn, cmap, is_dir=is_d):
            return False
        return True

    return _prune_dir, _allow_file, _allow_entry


def same_name_elsewhere(
    workspace: "Path | None",
    raw: str,
    *,
    prune_dir: Any = None,
    allow_file: Any = None,
) -> str:
    """One sentence naming where a file called like *raw* really is, or "".

    THE MEASURED FAILURE (v1.462.0). In two weeks of real coding work 78
    ``read_file`` calls ended "no such file", and for 41 of them exactly one
    file of that name sat elsewhere in the same folder: the model had the name
    right and the folders wrong (``apps/shared/src/tokens.ts`` for
    ``packages/shared/src/tokens.ts``). It was told only "no such file", so it
    guessed again, or fell back to a search command: one or more wasted steps
    each time on a slow local model. A refusal names what the next call needs.

    Only names INSIDE the workspace are read (what ``list_files`` already
    shows), pruned and bounded by ``_walk_files``. BLOCKING: callers are
    already off the event loop. Never raises; cannot tell means "".
    """
    try:
        if workspace is None:
            return ""
        base = Path(workspace)
        asked = [p for p in str(raw or "").replace("\\", "/").split("/") if p]
        if not asked or not base.is_dir():
            return ""
        name = asked[-1].lower()
        walk_kw: dict[str, Any] = {
            "limit": _ELSEWHERE_FILES,
            "deadline_s": _ELSEWHERE_DEADLINE_S,
        }
        if prune_dir is not None:
            walk_kw["prune_dir"] = prune_dir
        if allow_file is not None:
            walk_kw["allow_file"] = allow_file
        files, _ = _walk_files(base, **walk_kw)
        hits: list[tuple[int, int, str]] = []
        for f in files:
            if f.name.lower() != name:
                continue
            try:
                rel = f.relative_to(base).as_posix()
            except ValueError:
                continue
            parts = rel.lower().split("/")
            shared = 0
            for a, b in zip(reversed([x.lower() for x in asked]), reversed(parts)):
                if a != b:
                    break
                shared += 1
            hits.append((-shared, len(parts), rel))
        if not hits:
            return ""
        hits.sort()
        shown = [rel for _, _, rel in hits[:_ELSEWHERE_SHOWN]]
        if len(hits) == 1:
            return f" A file with that name is at {shown[0]}."
        more = f" (+{len(hits) - len(shown)} more)" if len(hits) > len(shown) else ""
        return f" Files with that name: {', '.join(shown)}{more}."
    except Exception:  # noqa: BLE001 - a hint must never cost the refusal
        return ""


def missing_file_reason(
    target: Path,
    raw: str,
    workspace: "Path | None",
    *,
    prune_dir: Any = None,
    allow_file: Any = None,
    allow_entry: Any = None,
) -> "str | None":
    """:func:`unreadable_reason`, and for a file that is simply not there, where
    a file of that name really is (:func:`same_name_elsewhere`). A separate
    function on purpose: ``unreadable_reason`` keeps its two arguments (tests
    and other callers stand in for it), and it is looked up when called so a
    stand-in is honoured. BLOCKING: call it off the event loop."""
    if allow_entry is None:
        reason = unreadable_reason(target, raw)
    else:
        try:
            reason = unreadable_reason(target, raw, allow_entry=allow_entry)
        except TypeError:
            reason = unreadable_reason(target, raw)
    if reason == f"no such file: {raw}":
        reason += same_name_elsewhere(
            workspace, raw, prune_dir=prune_dir, allow_file=allow_file
        )
    return reason


def unreadable_reason(
    target: Path, raw: str, *, allow_entry: Any = None
) -> "str | None":
    """WHY *target* cannot be read as a file, or ``None`` when it can.

    THE MEASURED FAILURE (v1.177.0). Every reader answered
    ``f"no such file: {path}"`` whenever ``is_file()`` was False — so a
    DIRECTORY THAT EXISTS, a path outside the workspace, and a genuinely absent
    file all produced the same sentence, and the only one of the three the
    sentence is true about is the last. On a real job (rename 26 tax documents)
    the agent called ``read_file`` on the folder, was told "no such file", and
    reasonably concluded it had the path wrong: it then tried the same folder
    five different ways, fell back to ``shell``, and burned 24 of the run's 68
    tool calls before reading anything. The step budget stopped it, and the run
    reported "budget" as the cause — a symptom two layers above a tool that lied
    about what it was looking at.

    This is the v1.174.0 "FAILED TOOLS TELL THE TRUTH" rule applied to the
    readers' OWN errors: a failure has to say which of those three happened, and
    for a directory it names what is inside so the next call can be the right
    one instead of another guess.
    """
    try:
        if target.is_file():
            return None
        if target.is_dir():
            try:
                entries = list(target.iterdir())
                if allow_entry is not None:
                    entries = [p for p in entries if allow_entry(p)]
                names = sorted(p.name + ("/" if p.is_dir() else "") for p in entries)
            except OSError:
                names = []
            shown = ", ".join(names[:_DIR_HINT_ENTRIES])
            more = f" (+{len(names) - _DIR_HINT_ENTRIES} more)" if len(names) > _DIR_HINT_ENTRIES else ""
            inside = f" It contains: {shown}{more}." if names else " It is empty."
            return (
                f"'{raw}' is a DIRECTORY, not a file — this tool reads one file "
                f"at a time.{inside} Use list_files to enumerate it, then read a "
                "file inside it by name."
            )
        if target.exists():
            return (
                f"'{raw}' exists but is not a regular file (it may be a device, "
                "socket, or broken link), so there is nothing to read."
            )
    except OSError as exc:  # an unstattable path is reported, never swallowed
        return f"'{raw}' could not be inspected: {exc}"
    return f"no such file: {raw}"


# --------------------------------------------------------------------------- #
# read_file's line window (v1.364.0, IJ harness Phase 1)
#
# Claude Code's Read returns a numbered window of a file (2000 lines by
# default, `offset`/`limit` for the rest) and says when it cut. read_file
# returned the whole file or nothing. The window is opt-in: a call with NONE
# of offset/limit/numbered returns exactly what it always did (chat, office
# work and their pins read the plain text), and any one of them turns it on.
# --------------------------------------------------------------------------- #

#: Lines shown when the window is on and no `limit` was given.
READ_DEFAULT_LIMIT = 2000
#: The most lines one call shows (a bigger `limit` is clamped; the cut note
#: says exactly which lines came back).
READ_MAX_LIMIT = 10_000
#: A longer line is cut, with a marker saying how long it was.
READ_LINE_MAX = 2000
#: The window's total size; past it the window stops early and says so.
READ_WINDOW_MAX_CHARS = 100_000
#: Counting a huge file's lines stops after this long (the note then says
#: "at least").
_READ_COUNT_DEADLINE_S = 10.0

_WINDOW_KEYS = ("offset", "limit", "numbered", "hashed")

#: v1.425.0 (Wave 5, C5): a windowed read may be given ``max_chars`` — the
#: most characters its WHOLE answer may hold (the numbers in front of the
#: lines and the note included). The IJ harness passes its limit for one tool
#: result (``harness/mode.HarnessTurn.translate_calls``): before, a 2,000-line
#: window stopped at 100,000 characters and the lane then cut ITS middle out
#: (``chat_turn.tool_message_text``), so the model read a note claiming lines
#: it never saw. Not in the schema a model is shown; a model that sends it
#: anyway is held to the same bounds. Room kept for the window's note:
READ_NOTE_CHARS = 200
#: The smallest ``max_chars`` honoured (a smaller one reads as this).
READ_MIN_MAX_CHARS = 2_000


def _max_chars_arg(args: dict[str, Any]) -> "int | None":
    """``max_chars`` as a whole number within [:data:`READ_MIN_MAX_CHARS`,
    :data:`READ_WINDOW_MAX_CHARS`], or None (absent, or not a number —
    ignored, never an error: it is the harness's argument, not the model's)."""
    raw = args.get("max_chars")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        number = _int_arg(raw, "max_chars", minimum=1)
    except ValueError:
        return None
    return max(READ_MIN_MAX_CHARS, min(READ_WINDOW_MAX_CHARS, number))


def _int_arg(value: Any, name: str, *, minimum: int) -> int:
    """An integer argument (a model may send "10"); ValueError in words."""
    if isinstance(value, bool):
        raise ValueError(f"`{name}` must be a whole number, not true/false")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        number = int(value.strip())
    else:
        raise ValueError(f"`{name}` must be a whole number, got {value!r}")
    if number < minimum:
        raise ValueError(f"`{name}` must be at least {minimum}, got {number}")
    return number


def _bool_arg(value: Any, name: str) -> bool:
    """A boolean argument (a model may send "true"); ValueError in words."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
        return value.strip().lower() in ("true", "1", "yes")
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"`{name}` must be true or false, got {value!r}")


def _hashed_arg(args: dict[str, Any]) -> bool:
    """Optional ``hashed`` flag for ``read_file`` (default False)."""
    if args.get("hashed") is None:
        return False
    return _bool_arg(args["hashed"], "hashed")


def _related_arg(args: dict[str, Any], *, default: bool = False) -> bool:
    """Optional ``related`` flag for ``read_file`` (default False unless
    caller supplies ``default=True``, e.g. local coding harness context)."""
    if args.get("related") is None:
        return bool(default)
    return _bool_arg(args["related"], "related")


def _window_spec(args: dict[str, Any]) -> "tuple[int, int, bool] | None":
    """``(first line, limit, numbered)`` when any window argument was given,
    else ``None`` (the plain read). Raises ValueError for a bad value."""
    hashed = _hashed_arg(args)
    if not hashed and not any(args.get(k) is not None for k in ("offset", "limit", "numbered")):
        return None
    offset = args.get("offset")
    first = 1 if offset is None else max(1, _int_arg(offset, "offset", minimum=0))
    limit_raw = args.get("limit")
    limit = READ_DEFAULT_LIMIT if limit_raw is None else _int_arg(limit_raw, "limit", minimum=1)
    numbered = hashed if args.get("numbered") is None else _bool_arg(args["numbered"], "numbered")
    return first, min(limit, READ_MAX_LIMIT), numbered


def _window_line(body: str) -> str:
    if len(body) > READ_LINE_MAX:
        return body[:READ_LINE_MAX] + f"… [line cut: {len(body):,} characters]"
    return body


def _render_window(
    picked: "list[tuple[int, str]]",
    total: int,
    first: int,
    numbered: bool,
    *,
    counted_all: bool,
    cut_by_chars: bool,
    cut_at: int = READ_WINDOW_MAX_CHARS,
    hashed: bool = False,
    line_hashes: "list[str] | None" = None,
) -> "tuple[str, dict[str, Any]]":
    """The window's text and its ``data``: the lines (cat -n style when
    numbered: number right-aligned in 6, then a tab; or ``N:hh\\tbody`` when
    ``hashed=True``) and ONE note whenever the window is not the whole file.
    ``cut_at`` (v1.425.0): the size the window was held to, said when it
    stopped early."""
    if total == 0:
        return "[the file is empty]", {"first_line": 0, "last_line": 0, "total_lines": 0, "truncated": False}
    if not picked:
        of = f"{total:,}" if counted_all else f"at least {total:,}"
        return (
            f"[the file has {of} lines; offset {first:,} is past the end]",
            {"first_line": 0, "last_line": 0, "total_lines": total, "truncated": True},
        )
    if hashed:
        if line_hashes is not None and len(line_hashes) == len(picked):
            lines = [f"{no:>6}:{hh}\t{body}" for (no, body), hh in zip(picked, line_hashes)]
        else:
            lines = [
                f"{no:>6}:{line_hash(body[1:] if no == 1 and body.startswith('\ufeff') else body)}\t{body}"
                for no, body in picked
            ]
    else:
        lines = [f"{no:>6}\t{body}" if numbered else body for no, body in picked]
    a, b = picked[0][0], picked[-1][0]
    whole = a == 1 and b == total and counted_all and not cut_by_chars
    out = "\n".join(lines)
    if not whole:
        of = f"{total:,}" if counted_all else f"at least {total:,} (counting stopped)"
        cut = f" — cut at {cut_at:,} characters" if cut_by_chars else ""
        out += f"\n\n[showing lines {a:,}–{b:,} of {of}{cut}; use offset to read more]"
    return out, {"first_line": a, "last_line": b, "total_lines": total, "truncated": not whole}


def _window_of_file(
    path: Path,
    first: int,
    limit: int,
    *,
    cap: int = READ_WINDOW_MAX_CHARS,
    line_extra: int = 0,
    hashes_out: "list[str] | None" = None,
) -> "tuple[list[tuple[int, str]], int, bool, bool]":
    """Stream a UTF-8 text file and keep lines ``first``..``first+limit-1``.

    BLOCKING (a worker thread runs it) and BOUNDED: memory holds only the
    window, and counting the rest of a huge file stops after
    :data:`_READ_COUNT_DEADLINE_S`. Raises ``UnicodeDecodeError`` for a file
    that is not UTF-8 (the caller then extracts it like the plain read).
    ``cap`` / ``line_extra`` (v1.425.0): the window's size, each line
    counted with ``line_extra`` more characters (its number in front).
    ``hashes_out`` (v1.804.0): when supplied, receives each kept line's
    :func:`line_hash` computed from the UNTRUNCATED line (with leading BOM
    stripped on line 1) so hashes match ``EditFileTool`` (``load_text``)."""
    import time as _time

    started = _time.monotonic()
    picked: list[tuple[int, str]] = []
    chars = 0
    cut_by_chars = False
    counted_all = True
    total = 0
    stop = first + limit
    with open(path, "r", encoding="utf-8", newline=None) as fh:
        for total, line in enumerate(fh, 1):
            if first <= total < stop and not cut_by_chars:
                raw_line = line.rstrip("\n")
                body = _window_line(raw_line)
                if picked and chars + len(body) + line_extra > cap:
                    cut_by_chars = True
                else:
                    picked.append((total, body))
                    if hashes_out is not None:
                        hash_src = raw_line[1:] if total == 1 and raw_line.startswith("\ufeff") else raw_line
                        hashes_out.append(line_hash(hash_src))
                    chars += len(body) + line_extra + 1
            elif total >= stop and _time.monotonic() - started >= _READ_COUNT_DEADLINE_S:
                counted_all = False
                break
    return picked, total, counted_all, cut_by_chars


def _window_of_text(
    text: str,
    first: int,
    limit: int,
    *,
    cap: int = READ_WINDOW_MAX_CHARS,
    line_extra: int = 0,
    hashes_out: "list[str] | None" = None,
) -> "tuple[list[tuple[int, str]], int, bool, bool]":
    """The same window over text already in memory (an extracted document)."""
    lines = text.splitlines()
    picked: list[tuple[int, str]] = []
    chars = 0
    cut_by_chars = False
    for no in range(first, min(first + limit, len(lines) + 1)):
        raw_line = lines[no - 1]
        body = _window_line(raw_line)
        if picked and chars + len(body) + line_extra > cap:
            cut_by_chars = True
            break
        picked.append((no, body))
        if hashes_out is not None:
            hash_src = raw_line[1:] if no == 1 and raw_line.startswith("\ufeff") else raw_line
            hashes_out.append(line_hash(hash_src))
        chars += len(body) + line_extra + 1
    return picked, len(lines), True, cut_by_chars


def _window_budget(
    numbered: bool, max_chars: "int | None", *, hashed: bool = False,
) -> "tuple[int, int, int]":
    """``(cap, line_extra, cut_at)`` for a window (v1.425.0). No
    ``max_chars``: the old bound, line bodies only, exactly as before. With
    one: the whole answer is held to it — each line's number counted, room
    left for the note — and the note says it."""
    if max_chars is None:
        return READ_WINDOW_MAX_CHARS, 0, READ_WINDOW_MAX_CHARS
    extra = 10 if hashed else (7 if numbered else 0)  # "{no:>6}:{hh}\t" or "{no:>6}\t"
    return max(1, max_chars - READ_NOTE_CHARS), extra, max_chars


def _windowed(
    result: ToolResult,
    first: int,
    limit: int,
    numbered: bool,
    max_chars: "int | None" = None,
    *,
    hashed: bool = False,
) -> ToolResult:
    """An extracted document's result, windowed like a text file."""
    if not result.ok:
        return result
    cap, line_extra, cut_at = _window_budget(numbered, max_chars, hashed=hashed)
    line_hashes: "list[str] | None" = [] if hashed else None
    picked, total, counted_all, cut = _window_of_text(
        result.output or "", first, limit, cap=cap, line_extra=line_extra, hashes_out=line_hashes,
    )
    out, extra = _render_window(
        picked, total, first, numbered,
        counted_all=counted_all, cut_by_chars=cut, cut_at=cut_at,
        hashed=hashed, line_hashes=line_hashes,
    )
    data = dict(result.data or {})
    data.update(extra)
    data["bytes"] = len(out)
    return ToolResult(ok=True, output=out, data=data)


# --------------------------------------------------------------------------- #
# SEVERAL FILES IN ONE CALL (IJ harness part 3, Phase 3)
#
# The Phase 1 measurement (Jarvis on Claude, 126 runs) found 291 of its 384
# reads made in batches of 2-16 files in ONE reply — each file one tool call.
# `read_file` takes `paths` now: every file is read EXACTLY as a call naming
# it alone would read it (the same window arguments, the same extraction), in
# the order given, each through the workspace confinement AND `fs_policy`'s
# read gate; the call is bounded by file count and total size, and anything
# left out is SAID (first, so a later cut can never hide it). A call naming
# only `path` is the single read, byte for byte as before. The model is shown
# `paths` only by a harness turn (`multi_read_spec`) and only where read_file
# is offered under its own name — a vendor-shaped tool (Claude Code's `Read`,
# Qwen Code's `read_file`) keeps its vendor's single-file shape.
# --------------------------------------------------------------------------- #

#: The most files one call reads.
READ_MANY_MAX_FILES = 20
#: The most characters of the files' text (their ``==>`` lines included) one
#: call returns — under a harness turn's own cap on one tool result
#: (``chat_turn.HARNESS_TOOL_MESSAGE_MAX``). A file that would pass it is left
#: out and named (the note comes FIRST), or — the first file — cut with a
#: note saying where to read on.
READ_MANY_MAX_CHARS = 30_000

#: The description and argument a harness turn adds to Jarvis's own read_file.
READ_MANY_WORDS = (
    " To read several files at once, pass `paths` (a list of up to "
    f"{READ_MANY_MAX_FILES}) instead of `path`: each file comes back under a "
    "`==> path <==` line, read as a call naming it alone would read it (offset, "
    f"limit and numbered apply to each), at most {READ_MANY_MAX_CHARS:,} characters "
    "in all — the reply names any file that did not fit."
)
READ_MANY_PROPERTY = {
    "type": "array",
    "items": {"type": "string"},
    "description": (
        f"Several files to read in one call (at most {READ_MANY_MAX_FILES}); use "
        "instead of path."
    ),
}


def hashline_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Enrich ``read_file``/``Read``, ``edit_file``/``edit``/``Edit``, or
    ``multi_edit``/``MultiEdit`` specs with optional ``hashline`` parameters
    (``hashed``, ``start_ref``, ``end_ref``) for local coding turns without
    mutating registered or dialect tool schemas."""
    if not isinstance(spec, dict):
        return spec
    name = spec.get("name")
    schema = spec.get("input_schema")
    if not isinstance(schema, dict):
        return spec
    props = dict(schema.get("properties") or {})
    if name in ("read_file", "Read"):
        props["hashed"] = {
            "type": "boolean",
            "description": "Prefix each line with line_number:2-hex-hash and a tab for start_ref/end_ref edits.",
        }
        return {**spec, "input_schema": {**schema, "properties": props}}
    if name in ("edit_file", "edit", "Edit"):
        props["start_ref"] = {
            "type": "string",
            "description": "Instead of `old`: first line anchor 'N:hh' from read_file(hashed=true).",
        }
        props["end_ref"] = {
            "type": "string",
            "description": "With `start_ref`: last line anchor 'N:hh' (omit to replace start_ref line alone).",
        }
        return {**spec, "input_schema": {**schema, "properties": props}}
    if name in ("multi_edit", "MultiEdit"):
        edits_prop = props.get("edits")
        if isinstance(edits_prop, dict) and isinstance(edits_prop.get("items"), dict):
            items = dict(edits_prop["items"])
            item_props = dict(items.get("properties") or {})
            item_props["start_ref"] = {"type": "string"}
            item_props["end_ref"] = {"type": "string"}
            items["properties"] = item_props
            props["edits"] = {**edits_prop, "items": items}
            return {**spec, "input_schema": {**schema, "properties": props}}
    return spec


#: Bounded O(1) related-file hint settings (v1.804.0).
_RELATED_MAX_ITEMS = 6
_RELATED_HEAD_BYTES = 4096
_RELATED_MAX_IMPORTS = 10
_PY_REL_IMPORT_RE = re.compile(r"^\s*from\s+(\.+)([A-Za-z_][\w.]*)?\s+import\s+(.+)$")
_PY_ABS_IMPORT_RE = re.compile(r"^\s*(?:from\s+([A-Za-z_][\w.]*)\s+import\b|import\s+([A-Za-z_][\w.]*))")


def related_files_hint(workspace: Path, target: Path, *, source: "str | None" = None) -> str:
    """Return a compact 1-line ``Related: ...`` footer using O(1) stat checks only.

    NEVER walks directories (no ``os.walk`` / ``rglob`` / ``iterdir`` / ``scandir``).
    Checks:
      * companion test file (``tests/test_<stem>.py``, ``__tests__/<stem>.test.ts(x)``, etc.);
      * direct local Python imports from the top of ``target`` (relative & local top-level).
    Every candidate is confined to ``workspace`` (no symlink/junction escapes or ``.git``).
    Returns ``""`` when no related workspace files exist. BLOCKING (stats only).
    """
    try:
        root = Path(workspace).resolve()
        tgt = Path(target).resolve()
        if not tgt.is_relative_to(root):
            return ""
        tgt_rel = tgt.relative_to(root).as_posix()
    except (OSError, ValueError):
        return ""

    found: list[str] = []
    seen: set[str] = {tgt_rel}

    def _probe(cand: Path) -> None:
        if len(found) >= _RELATED_MAX_ITEMS:
            return
        try:
            if cand.is_symlink():
                return
            is_j = getattr(cand, "is_junction", None)
            if callable(is_j) and is_j():
                return
            if not cand.is_file():
                return
            res = cand.resolve()
            if not res.is_relative_to(root):
                return
            rel = res.relative_to(root).as_posix()
        except (OSError, ValueError):
            return
        if not rel or rel in seen or ".git" in Path(rel).parts:
            return
        seen.add(rel)
        found.append(rel)

    suffix = tgt.suffix.lower()
    stem = tgt.stem
    parent = tgt.parent

    # 1. Companion test / implementation file probes (strictly O(1) stat checks).
    if suffix in (".py", ".pyi", ".pyw"):
        if stem.startswith("test_") and len(stem) > 5:
            base_stem = stem[5:]
            _probe(parent / f"{base_stem}.py")
            _probe(root / "src" / f"{base_stem}.py")
        elif not stem.startswith("__"):
            _probe(root / "tests" / f"test_{stem}.py")
            _probe(parent / f"test_{stem}.py")
            _probe(parent / "tests" / f"test_{stem}.py")
    elif suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        is_test = stem.endswith((".test", ".spec"))
        if not is_test:
            for ext in (".test.ts", ".test.tsx", ".test.js", ".test.jsx"):
                _probe(parent / "__tests__" / f"{stem}{ext}")
                _probe(parent / f"{stem}{ext}")
                if parent != root and parent.parent.is_relative_to(root):
                    _probe(parent.parent / "__tests__" / f"{stem}{ext}")
                _probe(root / "__tests__" / f"{stem}{ext}")

    # 2. Direct Python local imports (head-bounded, capped to _RELATED_MAX_IMPORTS).
    if suffix in (".py", ".pyi", ".pyw") and len(found) < _RELATED_MAX_ITEMS:
        head_text = source
        if head_text is None:
            try:
                with open(tgt, "rb") as fh:
                    raw = fh.read(_RELATED_HEAD_BYTES)
                if b"\x00" not in raw:
                    head_text = raw.decode("utf-8-sig", errors="ignore")
            except OSError:
                head_text = ""
        if head_text:
            checked = 0
            for raw_ln in head_text.splitlines()[:80]:
                if checked >= _RELATED_MAX_IMPORTS or len(found) >= _RELATED_MAX_ITEMS:
                    break
                m_rel = _PY_REL_IMPORT_RE.match(raw_ln)
                if m_rel:
                    checked += 1
                    dots = len(m_rel.group(1))
                    mod = m_rel.group(2) or ""
                    base_dir = parent
                    ok_dir = True
                    for _ in range(dots - 1):
                        if base_dir == root or not base_dir.parent.is_relative_to(root):
                            ok_dir = False
                            break
                        base_dir = base_dir.parent
                    if not ok_dir:
                        continue
                    if mod:
                        rel_parts = Path(*mod.split("."))
                        _probe(base_dir / rel_parts.with_suffix(".py"))
                        _probe(base_dir / rel_parts / "__init__.py")
                    else:
                        names = [
                            tok.strip().split(" as ")[0].strip("() ")
                            for tok in m_rel.group(3).split(",")
                        ]
                        for nm in names[:3]:
                            if nm and re.match(r"^[A-Za-z_]\w*$", nm):
                                _probe(base_dir / f"{nm}.py")
                                _probe(base_dir / nm / "__init__.py")
                    continue
                m_abs = _PY_ABS_IMPORT_RE.match(raw_ln)
                if m_abs:
                    mod = m_abs.group(1) or m_abs.group(2) or ""
                    if not mod:
                        continue
                    checked += 1
                    rel_parts = Path(*mod.split("."))
                    for anchor in (root, root / "src", parent):
                        _probe(anchor / rel_parts.with_suffix(".py"))
                        _probe(anchor / rel_parts / "__init__.py")

    return f"Related: {', '.join(found)}" if found else ""


def multi_read_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """``read_file``'s spec as a harness turn shows it: ``paths`` added and
    ``path`` no longer required (one of the two is). Any other spec is
    returned unchanged; the registered spec is never mutated."""
    if not isinstance(spec, dict) or spec.get("name") != "read_file":
        return spec
    schema = spec.get("input_schema")
    if not isinstance(schema, dict):
        return spec
    props = dict(schema.get("properties") or {})
    props["paths"] = dict(READ_MANY_PROPERTY)
    required = [k for k in (schema.get("required") or []) if k != "path"]
    return {
        **spec,
        "description": str(spec.get("description") or "") + READ_MANY_WORDS,
        "input_schema": {**schema, "properties": props, "required": required},
    }


# --------------------------------------------------------------------------- #
# A FILE'S TEXT IS OUTSIDE TEXT (v1.502.0, north-star D5)
#
# ``read_file``, ``grep`` and ``shell`` return words someone else may have
# written (a client's document, a downloaded file, a command's output), so they
# are ``returns_untrusted_content``: fenced, scanned, and a flagged result
# taints the run. The ONE exception is a coding session reading its OWN
# repository: a plain-text file inside the session's workspace when that
# workspace is a Git repository. Its result carries ``data["own_source"]``
# (read by every fence through :func:`is_own_source`), so the session's own
# code is neither fenced nor able to taint it. An extracted document, a file
# outside the workspace (the task's scratch folder included), a ``.git``
# internal and every command's output are always outside text.
# --------------------------------------------------------------------------- #

#: The ``ToolResult.data`` key that marks a result as the session's own source
#: (defined in ``tools.base``; H-31, review 10: kept only from a tool whose
#: class declares ``marks_own_source``, so a remote answer cannot send it).
from .base import OWN_SOURCE_KEY  # noqa: E402


def is_own_source(result: Any) -> bool:
    """Did the tool say this result is the session's own repository text?
    Only an exact ``True`` under :data:`OWN_SOURCE_KEY` counts. Never raises."""
    data = getattr(result, "data", None)
    return isinstance(data, dict) and data.get(OWN_SOURCE_KEY) is True


#: Root manifest files that identify a non-git folder as a real code project
#: (as opposed to a bare client/notes folder).
_CODE_PROJECT_MANIFESTS: frozenset[str] = frozenset({
    "pyproject.toml",
    "package.json",
    "cargo.toml",
    "go.mod",
    "tsconfig.json",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "makefile",
    "cmakelists.txt",
    "composer.json",
    "gemfile",
})
_CODE_PROJECT_SUFFIXES: frozenset[str] = frozenset({".sln", ".csproj"})

#: Recognized source/config extensions eligible for ``own_source_path`` inside a
#: non-git coding workspace (plain client notes like ``.txt``/``.md``/``.csv``/
#: ``.doc*``/``.pdf``/``.rtf`` are NEVER marked ``own_source`` without ``.git``).
_CODING_OWN_SOURCE_SUFFIXES: frozenset[str] = frozenset({
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".rs", ".go", ".java", ".c", ".cpp", ".h", ".hpp", ".cs",
    ".rb", ".php", ".sh", ".css", ".scss", ".html", ".sql",
    ".toml", ".json", ".yaml", ".yml", ".xml",
})


def _find_code_project_manifest(root: Path) -> str:
    """Return the first recognized code-project manifest filename in ``root``, or ``""``."""
    try:
        for entry in root.iterdir():
            name_low = entry.name.lower()
            if name_low in _CODE_PROJECT_MANIFESTS:
                return entry.name
            if entry.suffix.lower() in _CODE_PROJECT_SUFFIXES:
                return entry.name
    except OSError:
        return ""
    return ""


def _has_code_project_manifest(root: Path) -> bool:
    """True when ``root`` contains an explicit code-project manifest file."""
    return bool(_find_code_project_manifest(root))


def _workspace_own_source_flags(root: Path, coding_workspace: bool) -> tuple[bool, bool]:
    """Directory-mtime-validated short-TTL cache for workspace code-manifest checks.

    ``is_git`` (``(root / ".git").exists()``) is always checked live (1 stat)
    so creating or deleting ``.git`` takes effect immediately even within one
    15.6ms Windows NTFS clock tick. For non-git coding roots, manifest presence
    is keyed by ``root.stat().st_mtime_ns`` and positive hits re-stat the
    matched manifest file (1 stat) so deleting a manifest revokes trust
    immediately without running ``root.iterdir()`` on unchanged roots.
    """
    is_git = (root / ".git").exists()
    if is_git or not coding_workspace:
        return is_git, False
    try:
        root_mtime_ns = root.stat().st_mtime_ns
    except OSError:
        return False, False
    key = os.path.normcase(str(root))
    now = time.monotonic()
    with _own_source_root_lock:
        hit = _own_source_root_cache.get(key)
    if hit is not None and hit[0] == root_mtime_ns and (now - hit[1]) < _OWN_SOURCE_ROOT_TTL_S:
        manifest_name = hit[2]
        if manifest_name and (root / manifest_name).exists():
            return False, True
    manifest_name = _find_code_project_manifest(root)
    with _own_source_root_lock:
        if manifest_name:
            if len(_own_source_root_cache) >= _OWN_SOURCE_ROOT_CACHE_MAX and key not in _own_source_root_cache:
                _own_source_root_cache.pop(next(iter(_own_source_root_cache)), None)
            _own_source_root_cache[key] = (root_mtime_ns, now, manifest_name)
        else:
            # Never negative-cache: on Windows NTFS (15.6ms dir-mtime granularity),
            # creating a manifest right after a negative check must be seen live.
            _own_source_root_cache.pop(key, None)
    return False, bool(manifest_name)


def own_source_path(workspace: Path, target: Path, coding_workspace: bool = False) -> bool:
    """Is ``target`` inside ``workspace`` (not under its ``.git``), with the
    workspace either:
      * a Git repository (a ``.git`` folder or worktree file at its root), OR
      * an explicit non-git code project in a coding session
        (``coding_workspace=True``, passed ONLY for canonical ``build:<id>``
        sessions) whose root holds a recognized code-project manifest
        (:data:`_CODE_PROJECT_MANIFESTS` / ``.sln`` / ``.csproj``) AND, for file
        targets, whose suffix is a recognized source/config extension
        (:data:`_CODING_OWN_SOURCE_SUFFIXES`) — never bare non-git client/notes
        folders or plain ``.txt``/``.md``/office documents.
    BLOCKING (stats): call it off the event loop. Never raises."""
    try:
        root = Path(workspace).resolve()
        resolved = Path(target).resolve()
        if resolved != root and not resolved.is_relative_to(root):
            return False
        if ".git" in resolved.relative_to(root).parts:
            return False
        is_git, has_manifest = _workspace_own_source_flags(root, coding_workspace)
        if is_git:
            return True
        if not coding_workspace:
            return False
        if not has_manifest:
            return False
        if resolved != root and not resolved.is_dir():
            if resolved.suffix.lower() not in _CODING_OWN_SOURCE_SUFFIXES:
                return False
        return True
    except (OSError, ValueError):
        return False


def _as_own_source(result: ToolResult) -> ToolResult:
    """``result`` with :data:`OWN_SOURCE_KEY` set (a new result; never mutated)."""
    data = dict(result.data or {})
    data[OWN_SOURCE_KEY] = True
    return ToolResult(
        ok=result.ok, output=result.output, data=data, error=result.error,
        created_paths=result.created_paths, images=result.images,
    )


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a file from the session workspace: UTF-8 text (code, .md, .txt, "
        ".json) directly, and Word/PDF/Excel/PowerPoint/RTF by extracting their "
        "text automatically. read_document does the same with page/sheet "
        "selection for large documents. For a long file pass `offset` (the "
        "1-based line to start at) and/or `limit` (lines, default 2000), and "
        "`numbered: true` for line numbers; the reply says which lines it "
        "showed and how many the file has."
    )
    reversibility = Reversibility.READONLY  # a read has no side effect to undo
    #: v1.502.0 (D5): a file's text is outside text — a coding session's own
    #: repository file excepted, per result (:func:`is_own_source`).
    returns_untrusted_content = True
    #: H-31 (review 10): it says when a result is the session's own source
    #: (``OWN_SOURCE_KEY``); declared here, in code, so the registry keeps it.
    marks_own_source = True
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "offset": {
                "type": "integer",
                "description": "1-based line number to start reading at.",
            },
            "limit": {
                "type": "integer",
                "description": "How many lines to read (default 2000 when offset, limit or numbered is given).",
            },
            "numbered": {
                "type": "boolean",
                "description": "Prefix each line with its line number and a tab (cat -n style).",
            },
        },
        "required": ["path"],
    }
    #: Part 3, Phase 3: a call that names ``paths`` satisfies the required
    #: ``path`` (``ToolRegistry._argument_shape_error`` reads this). The
    #: declared schema above is unchanged, so every lane that shows the
    #: registered spec (plain chat, agents) shows exactly what it did.
    required_alternatives = {"path": ("paths",)}
    #: Runtime/harness-injected optional arguments handled by ``execute()``
    #: (``max_chars`` from ``harness/mode.py``, ``hashed`` from ``with_hashline_schema``).
    arg_aliases = ("max_chars", "hashed")

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter, when the caller wired one. Same
        #: shape as ReadDocumentTool/ExtractPDFTool: it powers the scanned-file
        #: OCR fallback. Optional so ``default_registry()`` and every bare
        #: construction in the tests still work unchanged — with no resolver the
        #: unreadable-scan path degrades to the honest note, never to silence.
        self._router_resolver = router_resolver

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if args.get("paths") is not None:
            return await self._read_many(args, ctx)
        from ..harness import edit_memory
        from ..harness.command_env import is_build_call

        raw_path = args["path"]
        coding_ws = is_build_call(getattr(ctx, "session_id", ""))

        def _read_single() -> tuple[str, Any]:
            from ..core.fs_policy import fs_read_ok

            path = safe_path(ctx.workspace, raw_path)
            # C7-A4 (P0): Enforce fs_read_ok on single-file read_file as well
            # as multi-file read_file(paths=...) so a workspace like Path.home()
            # cannot read protected files (.ssh, vault, etc.).
            fs_ok, fs_why = fs_read_ok(str(path))
            if not fs_ok:
                return (
                    "done",
                    _as_own_source(
                        ToolResult(ok=False, error=f"'{raw_path}' cannot be read here: {fs_why}")
                    ),
                )
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return ("done", _as_own_source(ToolResult(ok=False, error=wall_err)))
                if not _builtins_wall_path_ok(path, turn, cmap, is_dir=False):
                    return (
                        "done",
                        _as_own_source(
                            ToolResult(
                                ok=False,
                                error="That file belongs to a client and cannot be shared here.",
                            )
                        ),
                    )
            prune_dir, allow_file, allow_entry = _builtins_hint_filters(wall_active, turn, cmap)
            reason = missing_file_reason(
                path,
                str(raw_path),
                ctx.workspace,
                prune_dir=prune_dir,
                allow_file=allow_file,
                allow_entry=allow_entry,
            )
            if reason is not None:
                return ("done", _as_own_source(ToolResult(ok=False, error=reason)))
            try:
                hashed = _hashed_arg(args)
                related = _related_arg(args, default=bool(getattr(ctx, "local_coding", False)))
                window = _window_spec(args)
            except ValueError as exc:
                return ("done", _as_own_source(ToolResult(ok=False, error=str(exc))))
            kind = _DOC_EXTENSIONS.get(path.suffix.lower())
            max_chars = _max_chars_arg(args) if window is not None else None
            if kind:
                return ("extract", (path, kind, window, max_chars, hashed, wall_active and wall_check_text, turn, cmap))
            if window is not None:
                first, limit, numbered = window
                cap, line_extra, cut_at = _window_budget(numbered, max_chars, hashed=hashed)
                line_hashes: "list[str] | None" = [] if hashed else None
                try:
                    picked, total, counted_all, cut = _window_of_file(
                        path, first, limit, cap=cap, line_extra=line_extra, hashes_out=line_hashes,
                    )
                except UnicodeDecodeError:
                    return ("extract", (path, "binary", window, max_chars, hashed, wall_active and wall_check_text, turn, cmap))
                except OSError as exc:
                    return (
                        "done",
                        _as_own_source(ToolResult(ok=False, error=f"could not read {path.name}: {exc}")),
                    )
                out, data = _render_window(
                    picked, total, first, numbered,
                    counted_all=counted_all, cut_by_chars=cut, cut_at=cut_at,
                    hashed=hashed, line_hashes=line_hashes,
                )
                if wall_active and wall_check_text:
                    # C16-A2 (P0): Fail closed on files larger than the bounded
                    # full-file Client Wall scan cap (matching
                    # `_builtins_wall_file_text_ok`), so slicing offset>1 can
                    # never skip a client header on line 1.
                    try:
                        file_size = path.stat().st_size
                    except OSError:
                        return (
                            "done",
                            _as_own_source(
                                ToolResult(
                                    ok=False,
                                    error="That file could not be verified against the Client Wall.",
                                )
                            ),
                        )
                    if file_size > _WALL_FILE_SCAN_MAX_BYTES:
                        return (
                            "done",
                            _as_own_source(
                                ToolResult(
                                    ok=False,
                                    error=(
                                        "That file is too large to verify against the Client Wall "
                                        "and cannot be shared here."
                                    ),
                                )
                            ),
                        )
                    try:
                        full_text = path.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        return (
                            "done",
                            _as_own_source(
                                ToolResult(
                                    ok=False,
                                    error="That file could not be verified against the Client Wall.",
                                )
                            ),
                        )
                    if not _builtins_wall_text_ok(path, full_text, turn, cmap) or not _builtins_wall_text_ok(
                        path, out, turn, cmap
                    ):
                        return (
                            "done",
                            _as_own_source(
                                ToolResult(
                                    ok=False,
                                    error="That file references client work and cannot be shared here.",
                                )
                            ),
                        )
                if related:
                    head_src = "\n".join(b for _n, b in picked[:80]) if first == 1 else None
                    hint = related_files_hint(ctx.workspace, path, source=head_src)
                    if hint:
                        out = f"{out}\n\n{hint}" if out else hint
                        data["related"] = hint
                data["bytes"] = len(out)
                res = ToolResult(ok=True, output=out, data=data)
            else:
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    return ("extract", (path, "binary", None, None, False, wall_active and wall_check_text, turn, cmap))
                except OSError as exc:
                    return (
                        "done",
                        _as_own_source(ToolResult(ok=False, error=f"could not read {path.name}: {exc}")),
                    )
                if wall_active and wall_check_text and not _builtins_wall_text_ok(path, text, turn, cmap):
                    return (
                        "done",
                        _as_own_source(
                            ToolResult(
                                ok=False,
                                error="That file references client work and cannot be shared here.",
                            )
                        ),
                    )
                data = {"bytes": len(text)}
                out_text = text
                if related:
                    hint = related_files_hint(ctx.workspace, path, source=text[:_RELATED_HEAD_BYTES])
                    if hint:
                        out_text = f"{text}\n\n{hint}" if text else hint
                        data["related"] = hint
                        data["bytes"] = len(out_text)
                res = ToolResult(ok=True, output=out_text, data=data)
            if own_source_path(ctx.workspace, path, coding_ws):
                res = _as_own_source(res)
            edit_memory.note_seen(ctx, path)
            return ("done", res)

        # Single worker-thread hop for safe_path + stat + read + own_source +
        # edit_memory on every plain-text / windowed read (zero on-loop syscalls).
        tag, payload = await asyncio.to_thread(_read_single)
        if tag == "done":
            return payload
        path, kind, window, max_chars, hashed, wall_active, turn, cmap = payload
        result = await _extract_document(path, kind, ctx, self._router_resolver)
        if result.ok and wall_active:
            text_ok = await asyncio.to_thread(
                _builtins_wall_text_ok, path, str(result.output or ""), turn, cmap
            )
            if not text_ok:
                return _as_own_source(
                    ToolResult(
                        ok=False,
                        error="That document references client work and cannot be shared here.",
                    )
                )
        if window is not None:
            result = _windowed(result, *window, max_chars, hashed=hashed)
        if not result.ok:
            return _as_own_source(result)
        await asyncio.to_thread(edit_memory.note_seen, ctx, path)
        return result

    async def _read_one_of_many(self, raw: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """One file of a ``paths`` call: confined to the workspace AND through
        ``fs_policy``'s read gate, then read by :meth:`execute` exactly as a
        call naming it alone. Never raises (a failure is the file's result)."""
        from ..core.fs_policy import fs_read_ok

        def _gate() -> tuple[bool, str]:
            target = safe_path(ctx.workspace, raw)
            return fs_read_ok(str(target))

        try:
            allowed, why = await asyncio.to_thread(_gate)
        except PermissionError as exc:
            return ToolResult(ok=False, error=str(exc))
        except (OSError, ValueError) as exc:
            return ToolResult(ok=False, error=f"'{raw}' could not be inspected: {exc}")
        if not allowed:
            return ToolResult(ok=False, error=f"'{raw}' cannot be read here: {why}")
        single = {k: args[k] for k in (*_WINDOW_KEYS, "related") if args.get(k) is not None}
        single["path"] = raw
        try:
            return await self.execute(single, ctx)
        except Exception as exc:  # noqa: BLE001 — one file's failure is its own result
            return ToolResult(ok=False, error=f"could not read {raw}: {type(exc).__name__}: {exc}")

    async def _read_many(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Several files in one call (part 3, Phase 3 — see READ_MANY_*)."""
        raw = args.get("paths")
        if isinstance(raw, str):
            raw = [raw]  # a model that sent one path as a string
        if not isinstance(raw, list) or not raw or not all(
            isinstance(p, str) and p.strip() for p in raw
        ):
            return ToolResult(
                ok=False,
                error=f"`paths` must be a list of file paths (1 to {READ_MANY_MAX_FILES})",
            )
        first = args.get("path")
        names: list[str] = []
        for p in ([first] if isinstance(first, str) and first.strip() else []) + list(raw):
            if p not in names:
                names.append(p)
        if len(names) > READ_MANY_MAX_FILES:
            return ToolResult(
                ok=False,
                error=(
                    f"`paths` names {len(names)} files; one call reads at most "
                    f"{READ_MANY_MAX_FILES} — split them over several calls"
                ),
            )
        try:
            _window_spec(args)  # a bad offset/limit is refused once, for every file
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        sections: list[str] = []
        files: list[dict[str, Any]] = []
        left_out: list[str] = []
        used = 0
        # v1.502.0 (D5): the call is the session's own source only when every
        # file it read is.
        own = True
        for name in names:
            if used >= READ_MANY_MAX_CHARS:
                left_out.append(name)
                continue
            res = await self._read_one_of_many(name, args, ctx)
            if res.ok and not is_own_source(res):
                own = False
            body = (res.output if res.ok else f"[not read: {res.error or 'it could not be read'}]") or ""
            head = f"==> {name} <=="
            room = READ_MANY_MAX_CHARS - used - len(head) - 2
            cut = False
            if len(body) > room:
                if sections:
                    left_out.append(name)
                    continue
                # The FIRST file alone is over the limit: its start, and where
                # to read on (never a silent cut).
                body = body[: max(0, room - 120)] + (
                    f"\n[cut at {READ_MANY_MAX_CHARS:,} characters — read the rest of this "
                    "file in a call of its own, with offset and limit]"
                )
                cut = True
            sections.append(f"{head}\n{body}")
            used += len(head) + len(body) + 2
            files.append({"path": name, "ok": bool(res.ok), "cut": cut,
                          **({"error": str(res.error or "")} if not res.ok else {})})
        read_ok = [f for f in files if f["ok"]]
        lead = ""
        if left_out:
            # FIRST, so a later cut of the output can never hide it.
            lead = (
                f"[read {len(files)} of {len(names)} files — this call's "
                f"{READ_MANY_MAX_CHARS:,}-character limit was reached; not read: "
                + ", ".join(left_out) + " — read them in another call]\n\n"
            )
        out = lead + "\n\n".join(sections)
        data: dict[str, Any] = {
            "files": files, "not_read": left_out, "bytes": len(out),
        }
        if not read_ok:
            # Every file failed: the text is the reasons only (our words).
            data[OWN_SOURCE_KEY] = True
            return ToolResult(ok=False, error=out or "no file could be read", data=data)
        if own:
            data[OWN_SOURCE_KEY] = True
        return ToolResult(ok=True, output=out, data=data)


class WriteFileTool(Tool):
    name = "write_file"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('path',)
    description = "Create or overwrite a UTF-8 text file in the session workspace."
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior bytes are captured
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
    }

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """Snapshot the inverse of the write: prior bytes when overwriting an
        existing file (``file_restore``), or a delete of the path we are about to
        CREATE (``file_delete``). ``post_sha256`` is the newline-invariant hash of
        the content we will write, so a later external edit is detected on undo."""
        try:
            target = safe_path(ctx.workspace, args["path"])
        except Exception:
            return None

        # OFF THE EVENT LOOP (v1.153.1's rule, applied here at last). This hook
        # is awaited by ``registry.invoke`` BEFORE ``execute`` runs, so its
        # stat + full read of the prior file blocks every other request in the
        # daemon exactly like ``read_file`` used to — and then ``execute``
        # blocks on the same file a second time.
        def _capture() -> "dict[str, Any] | None":
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err or not _builtins_wall_path_ok(target, turn, cmap, is_dir=False):
                    return None
                if target.is_file() and wall_check_text and not _builtins_wall_existing_file_ok(target, turn, cmap):
                    return None
            post = _text_sha(args["content"])
            if target.is_file():
                # v1.370.0: the prior bytes are kept EXACTLY as they were
                # (``exact``), not read back through universal newlines —
                # an Undo (and a Build session's rewind) used to put an LF
                # file back with the OS's line endings, so the file was not
                # the one the user had, and an older raw edit of it then
                # read as "changed since". The hash stays newline-invariant.
                exact = False
                try:
                    prior = target.read_bytes()
                    prior.decode("utf-8")
                    mode, exact = "text", True
                except (UnicodeDecodeError, OSError):
                    prior = target.read_bytes()
                    mode, post_ = "raw", None  # can't predict text bytes for binary
                else:
                    post_ = post
                return make_file_descriptor(
                    ctx.config.home,
                    kind="file_restore",
                    path=args["path"],
                    mode=mode,
                    prior_bytes=prior,
                    pre_sha256=sha256_bytes(prior),
                    post_sha256=post_,
                    exact=exact,
                )
            return make_file_descriptor(
                ctx.config.home,
                kind="file_delete",
                path=args["path"],
                mode="text",
                post_sha256=post,
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path = safe_path(ctx.workspace, args["path"])
        content = args["content"]

        # mkdir + write are BOTH filesystem calls, and a write onto an
        # unhydrated OneDrive path or a dead network share stalls for as long
        # as the OS takes — on the loop that presents as "Daemon offline"
        # (v1.153.1), not as a slow write.
        def _write() -> str | None:
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return wall_err
                if not _builtins_wall_path_ok(path, turn, cmap, is_dir=False):
                    return "That file belongs to a client and cannot be changed here."
                if path.is_file() and wall_check_text and not _builtins_wall_existing_file_ok(path, turn, cmap):
                    return "That file references client work and cannot be changed here."
            path.parent.mkdir(parents=True, exist_ok=True)
            # v1.504.0 (4.4): saved beside, then swapped — a failure half-way
            # leaves the old file whole, never truncated.
            atomic_write_text(path, content, encoding="utf-8")
            return None

        try:
            wall_refusal = await asyncio.to_thread(_write)
        except PermissionError as exc:
            # v1.228.0 (audit T3): say the FOLDER is not writable, not the
            # OS's "Permission denied: '<path>'" the model then relays.
            return ToolResult(
                ok=False, error=unwritable_workspace_error(exc, ctx.workspace)
            )
        if wall_refusal is not None:
            return ToolResult(ok=False, error=wall_refusal)
        from ..harness import edit_memory

        # v1.508.0: what this session wrote is what it knows the file holds.
        await asyncio.to_thread(edit_memory.note_seen, ctx, path)
        data: dict[str, Any] = {"path": args["path"], "bytes": len(content)}
        # v1.364.0 (IJ harness): a CODE file gets one pure in-process syntax/AST
        # check line; never spawn an external checker subprocess inside a file
        # write (honors ask_first / low_trust / deny / checkers_once).
        check = await _code_check(path)
        if check:
            data["check"] = check
        return ToolResult(
            ok=True,
            output=_with_check(f"wrote {len(content)} bytes to {args['path']}", check),
            data=data,
            # v1.166.0: safe again — registry._record skips post-hoc journaling
            # when capture_undo already owns this invocation's UndoJournal slot,
            # so created_paths only feeds chat's documents/ArtifactsRail merge.
            created_paths=[str(path)],
        )


def _strict_edit(args: dict[str, Any]) -> "tuple[str, str, bool]":
    """``(old, new, replace_all)`` from an edit_file call; ValueError in words
    for a bad ``replace_all``."""
    replace_all = False
    if args.get("replace_all") is not None:
        replace_all = _bool_arg(args["replace_all"], "replace_all")
    return str(args.get("old", "")), str(args.get("new", "")), replace_all


#: v1.632.0: what an edit that names neither says.
NO_EDIT_TARGET = (
    "give `old` (the exact text to replace), or `start` and `end` (the first and the last line "
    "of the block to replace)"
)


def edit_request(args: dict[str, Any], label: str = "") -> "Any":
    """An edit call's arguments as a ``textedit.EditRequest`` (v1.632.0):
    ``old`` -> ``new``, or the block from the line ``start`` through the line
    ``end`` -> ``new``. ValueError in words for a call that names neither, or
    a bad ``replace_all`` / ``near_line``. ``label`` prefixes the argument
    names (``edits[2].``) for ``multi_edit``."""
    from ..harness.textedit import EditRequest

    replace_all = False
    if args.get("replace_all") is not None:
        replace_all = _bool_arg(args["replace_all"], f"{label}replace_all")
    near = 0
    if args.get("near_line") is not None:
        near = _int_arg(args["near_line"], f"{label}near_line", minimum=1)
    old = "" if args.get("old") is None else str(args.get("old"))
    start = "" if args.get("start") is None else str(args.get("start"))
    end = "" if args.get("end") is None else str(args.get("end"))
    start_ref = "" if args.get("start_ref") is None else str(args.get("start_ref"))
    end_ref = "" if args.get("end_ref") is None else str(args.get("end_ref"))
    if args.get("old") is None and not start.strip() and not start_ref.strip():
        # (An `old` that was given EMPTY is the engine's own refusal.)
        raise ValueError(NO_EDIT_TARGET)
    return EditRequest(old=old, new="" if args.get("new") is None else str(args.get("new")),
                       replace_all=replace_all, start=start, end=end, near_line=near,
                       start_ref=start_ref, end_ref=end_ref)


def edit_output(output: str, note: str) -> str:
    """An edit's answer with how it matched (v1.632.0): a span's lines in
    brackets, a spacing-only match as a sentence the model must read."""
    if not note:
        return output
    return f"{output} ({note})" if note.endswith("replaced") else f"{output}. {note}"


class EditFileTool(Tool):
    """Replace text in one workspace file — STRICTLY (v1.364.0).

    It used to replace the FIRST occurrence of ``old``, so an edit whose text
    appeared twice landed in whichever came first and said "edited". Claude
    Code's ``Edit`` refuses that, and so does this tool now: ``old`` must
    occur EXACTLY ONCE, or the call says how many times it occurs and asks
    for more context or ``replace_all: true``; text that is not there is
    refused with the file's nearest line. The engine is
    :mod:`iron_jarvis.harness.textedit` (shared with ``multi_edit`` and
    ``apply_patch``), which also keeps the file's line endings and BOM.
    """

    name = "edit_file"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('path',)
    description = (
        "Replace `old` with `new` in a workspace text file. `old` must match "
        "the file EXACTLY ONCE (copy it with its indentation): the edit is "
        "refused when the text is not there or appears more than once — add "
        "surrounding lines to make it unique, or pass replace_all: true to "
        "change every occurrence. To replace a block of several lines without "
        "retyping it, give `start` and `end` instead of `old`: the block's "
        "first and last line (a line or two each); every line from one through the "
        "other is replaced by `new`. Line endings are kept. Reversible."
    )
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior bytes are captured
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old": {"type": "string", "description": "The exact text to replace."},
            "new": {"type": "string", "description": "The text to put in its place."},
            "replace_all": {
                "type": "boolean",
                "description": "Replace every occurrence of `old` (default false: it must occur exactly once).",
            },
            "start": {
                "type": "string",
                "description": "Instead of `old`: the first line of the block to replace (a line or two, not the block).",
            },
            "end": {
                "type": "string",
                "description": "With `start`: the last line of the block (omit to replace the `start` line alone).",
            },
            "near_line": {
                "type": "integer",
                "description": "With `start`: the block's line number, when the file holds several like it.",
            },
        },
        "required": ["path", "new"],
    }
    #: Hashline anchor arguments added dynamically by ``with_hashline_schema``.
    arg_aliases = ("start_ref", "end_ref")

    _preimage_lock = threading.Lock()

    def _preimage_store(self) -> dict[tuple[int, str], tuple[int, int, int, int, Any]]:
        store = getattr(self, "_captured_preimages", None)
        if store is None:
            store = {}
            self._captured_preimages = store
        return store

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """Snapshot the pre-edit BYTES. ``post_sha256`` is the hash of the exact
        bytes ``execute`` will write (the same strict engine), so a concurrent
        edit is caught on undo. No-op when the edit won't apply (file missing,
        ``old`` absent or ambiguous) — nothing will change, so there is
        nothing to undo. RAW mode: the bytes go back exactly as they were,
        line endings included (``write_text`` in text mode turned an LF file
        into CRLF on Windows)."""
        try:
            req = edit_request(args)
        except Exception:
            return None

        # Offloaded: safe_path + stat + pre-image read happen in one thread hop.
        # Stash the verified (mtime_ns, size, ino, ctime_ns, TextFile) preimage
        # under `_preimage_lock` for immediate reuse+eviction in `execute`.
        def _capture() -> "dict[str, Any] | None":
            try:
                target = safe_path(ctx.workspace, args["path"])
            except Exception:
                return None
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err or not _builtins_wall_path_ok(target, turn, cmap, is_dir=False):
                    return None
            if not target.is_file():
                return None
            try:
                st = target.stat()
                tf = load_text(target, str(args["path"]))
                if wall_active and wall_check_text and not _builtins_wall_text_ok(target, tf.text, turn, cmap):
                    return None
                new_text = apply_request(tf.text, req).text
            except (OSError, TextFileError, EditError):
                return None
            pkey = (id(ctx), os.path.normcase(str(target)))
            entry = (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns, tf)
            with self._preimage_lock:
                store = self._preimage_store()
                if len(store) >= 16 and pkey not in store:
                    store.pop(next(iter(store)), None)
                store[pkey] = entry
            return make_file_descriptor(
                ctx.config.home,
                kind="file_restore",
                path=args["path"],
                mode="raw",
                prior_bytes=tf.raw,
                pre_sha256=sha256_bytes(tf.raw),
                post_sha256=sha256_bytes(tf.encode(new_text)),
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            req = edit_request(args)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        replace_all = req.replace_all
        where = str(args["path"])
        from ..harness import edit_memory
        from ..harness.command_env import is_build_call

        use_inline_check = _code_check is _DEFAULT_CODE_CHECK
        coding_ws = is_build_call(getattr(ctx, "session_id", ""))

        def _edit_all() -> tuple[str, Any]:
            path = safe_path(ctx.workspace, args["path"])
            pkey = (id(ctx), os.path.normcase(str(path)))
            # Always pop immediately under lock so preimages never linger (tools.md:1271).
            with self._preimage_lock:
                cached = self._preimage_store().pop(pkey, None)
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return ("error", ToolResult(ok=False, error=wall_err))
                if not _builtins_wall_path_ok(path, turn, cmap, is_dir=False):
                    return (
                        "error",
                        ToolResult(
                            ok=False,
                            error="That file belongs to a client and cannot be changed here.",
                        ),
                    )
            prune_dir, allow_file, allow_entry = _builtins_hint_filters(wall_active, turn, cmap)
            reason = missing_file_reason(
                path,
                where,
                ctx.workspace,
                prune_dir=prune_dir,
                allow_file=allow_file,
                allow_entry=allow_entry,
            )
            if reason is not None:
                return ("error", ToolResult(ok=False, error=reason))
            gated = edit_memory.gate(ctx, path, where)
            if gated:
                return ("error", ToolResult(ok=False, error=gated, data={"path": where, "gated": True}))
            if req.is_span:
                stale = edit_memory.stale_view(ctx, path, where)
                if stale:
                    return ("error", ToolResult(ok=False, error=stale, data={"path": where, "stale": True}))
            try:
                tf = None
                if cached is not None:
                    try:
                        st = path.stat()
                        # Check (mtime_ns, size, ino, ctime_ns): `st_ino` changes
                        # on every `atomic_write_bytes`/`os.replace`, preventing
                        # false hits inside a 15.625ms Windows NTFS mtime tick.
                        if (
                            st.st_mtime_ns == cached[0]
                            and st.st_size == cached[1]
                            and st.st_ino == cached[2]
                            and st.st_ctime_ns == cached[3]
                        ):
                            tf = cached[4]
                    except OSError:
                        tf = None
                if tf is None:
                    tf = load_text(path, where)
                if wall_active and wall_check_text and not _builtins_wall_text_ok(path, tf.text, turn, cmap):
                    return (
                        "error",
                        ToolResult(
                            ok=False,
                            error="That file references client work and cannot be changed here.",
                        ),
                    )
                done = apply_request(tf.text, req, where=where)
                atomic_write_bytes(path, tf.encode(done.text))  # v1.504.0 (4.4)
            except EditError as exc:
                note = edit_memory.note_failed_edit(ctx, path, where)
                return ("error", ToolResult(ok=False, error=edit_memory.with_note(str(exc), note)))
            except TextFileError as exc:
                return ("error", ToolResult(ok=False, error=str(exc)))
            except PermissionError as exc:  # v1.228.0: name the folder (audit T3)
                return ("error", ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace)))
            edit_memory.note_seen(ctx, path)
            inline_check: "str | None" = None
            need_async_check = True
            if use_inline_check and path.suffix.lower() in _IN_MEMORY_CHECK_SUFFIXES:
                inline_check = _check_line_sync(path, source=done.text)
                need_async_check = False
            return ("ok", (path, done, inline_check, need_async_check))

        status, payload = await asyncio.to_thread(_edit_all)
        if status != "ok":
            return payload
        path, done, check, need_async_check = payload
        count = done.count
        data: dict[str, Any] = {"path": where, "abs_path": str(path)}
        output = f"edited {where}"
        if replace_all:
            # Said only for replace_all: a strict single edit keeps the exact
            # output and data it always had.
            data["replacements"] = count
            output += f" ({count} replacement{'s' if count != 1 else ''})"
        if done.note:
            # v1.632.0 / v1.804.0: how it matched (hashline, span, or spacing).
            data["matched"] = "hashline" if req.is_hashline else ("span" if req.is_span else "spacing")
            output = edit_output(output, done.note)
        if getattr(done, "snippet", "") and coding_ws:
            output = f"{output}\n{done.snippet}"
        if need_async_check:
            check = await _code_check(path)
        if check:
            data["check"] = check
        return ToolResult(ok=True, output=_with_check(output, check), data=data)


def _case_only_rename(src: Path, dst: Path) -> bool:
    """True when ``dst`` is ``src`` respelled with different CAPITALIZATION.

    On Windows the filesystem folds case, so equal ``os.path.normcase`` strings
    mean both names denote the SAME on-disk entry: the caller is fixing
    capitalization ("2025_w2.pdf" -> "2025_W2.pdf"), which is a legitimate
    rename that the plain ``dst.exists()`` clobber guard would refuse. On a
    case-SENSITIVE filesystem ``normcase`` is the identity, so this is never
    taken and such a rename stays an ordinary one. Pure string work — no I/O,
    so it is safe to call on the event loop.
    """
    if str(src) == str(dst):
        return False
    if os.path.normcase(str(src)) == os.path.normcase(str(dst)):
        return True
    # macOS folds case too, but ``normcase`` only does so on Windows: there a
    # capitalization fix was refused as "already exists". The caller still
    # confirms the two names are ONE entry on disk
    # (``_denotes_a_different_file``), so on a case-sensitive disk (Linux)
    # two real files are never treated as one.
    return os.name != "nt" and str(src).casefold() == str(dst).casefold()


def _denotes_a_different_file(src: Path, dst: Path) -> bool:
    """True when ``dst`` is a SEPARATE on-disk file from ``src``.

    ``_case_only_rename`` is a string test, and ``os.path.normcase`` folds case
    on Windows REGARDLESS of whether the directory actually is case-insensitive
    — per-directory case sensitivity on NTFS, and a mounted Samba/NAS share with
    ``case sensitive = yes``, both make ``foo.pdf`` and ``FOO.pdf`` two distinct
    files while the string test still says "same entry". Taking the case-only
    branch there would rename straight over the other file with no
    ``overwrite=true``, so the string test is CONFIRMED against the filesystem
    before the clobber refusal is allowed to stand down.

    ``OSError`` answers "different" on purpose: not knowing must land on the
    refusal, never on the silent overwrite (permissions FAIL CLOSED). Does real
    I/O — call it from a worker thread.
    """
    try:
        if not dst.exists():
            return False
        return not os.path.samefile(str(src), str(dst))
    except OSError:
        return True


def _with_requested_case(resolved: Path, wanted: str) -> Path:
    """Put the SPELLING the caller asked for back onto a resolved path.

    ``safe_path`` calls ``.resolve()``, and on Windows that answers with the
    ON-DISK spelling whenever a case variant of the name already exists — so
    "2025_W2.pdf" comes back as "2025_w2.pdf" and the capitalization the caller
    asked for is destroyed before anyone looks at it. Only a PURE case
    difference is restored (same parent, same letters), so anything else
    ``resolve()`` decided (symlinks, "..") and the containment ``safe_path``
    just proved are both left exactly as they are. One predicate, because the
    forward rename and its undo must agree about what was asked for.
    """
    if wanted and resolved.name != wanted and resolved.name.lower() == wanted.lower():
        return resolved.with_name(wanted)
    return resolved


def _rename_via_temp(src: Path, dst: Path) -> None:
    """Do a capitalization-only rename in TWO steps, through a unique temporary
    name, which is what a case-folding filesystem requires: renaming straight
    onto a name the OS considers identical to the source is not portable (it can
    report success and leave the old spelling on disk). After step one no entry
    with ``dst``'s name exists, so step two writes the exact spelling asked for.
    A failing second step rolls the first one back, so a failure never leaves
    the user's file parked under the temporary name.
    """
    tmp = dst.with_name(f"{dst.name}.ij-case-{uuid4().hex[:8]}")
    src.replace(tmp)
    try:
        tmp.replace(dst)
    except OSError:
        try:
            tmp.replace(src)
        except OSError:  # nothing more we can do; report the real failure
            pass
        raise


def _keep_replaced(home: Any, dst: Path) -> str:
    """MOVE the file a rename is about to replace into the app's trash and
    return where it went (v1.473.0 review). BLOCKING. Raises ``OSError``.

    ``overwrite=true`` used to replace the file outright: the rename's Undo
    moves the renamed file back, and what the replaced file held was in no
    journal and no trash. On a folder of client documents that is the one
    copy, gone. The app's rule for a destructive change is to MOVE, never to
    delete, so the file goes to ``<home>/trash/<stamp>/replaced-by-rename/``
    and the result says where."""
    import shutil as _shutil

    target = _trash_slot(home, dst, "replaced-by-rename")
    _shutil.move(str(dst), str(target))
    return str(target)


def _trash_slot(home: Any, dst: Path, folder_name: str) -> Path:
    """A free name for *dst* in ``<home>/trash/<stamp>/<folder_name>/``
    (created). BLOCKING."""
    import time as _time

    folder = Path(home) / "trash" / _time.strftime("%Y%m%d-%H%M%S") / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / dst.name
    n = 1
    while target.exists():
        target = folder / f"{dst.stem} ({n}){dst.suffix}"
        n += 1
    return target


def _copy_to_trash(src: Path, dest: Path) -> None:
    import shutil as _shutil

    _shutil.copy2(str(src), str(dest))


def keep_replaced_copy(home: Any, dst: Path, tool: str) -> str:
    """COPY the file *tool* is about to write over into the app's trash and
    return where it went (v1.504.0, north-star 4.5). BLOCKING. Raises
    ``OSError``.

    ``convert_document``, ``image_convert`` and ``image_resize`` (whose default
    is to overwrite its own source) replaced an existing file with nothing kept
    and nothing said. The same rule as :func:`_keep_replaced`, as a COPY: the
    tool may still need to read the file (a resize in place reads its source).
    The copy goes to ``<home>/trash/<stamp>/replaced-by-<tool>/``."""
    target = _trash_slot(home, dst, f"replaced-by-{tool}")
    _copy_to_trash(dst, target)
    return str(target)


async def keep_before_overwrite(
    ctx: ToolContext, target: Path, tool: str
) -> "tuple[bool, str, str | None]":
    """Before *tool* writes over *target*: ``(replacing, kept, error)``.

    ``replacing`` — a file is there now. ``kept`` — where the copy of it went
    (:func:`keep_replaced_copy`; "" when nothing is there, or the context has
    no app home to keep it in). ``error`` — the plain refusal when the copy
    could not be made: the caller then changes NOTHING (never a silent
    overwrite)."""
    if not await asyncio.to_thread(target.is_file):
        return False, "", None
    home = getattr(getattr(ctx, "config", None), "home", None)
    if not home:
        return True, "", None
    try:
        kept = await asyncio.to_thread(keep_replaced_copy, home, target, tool)
    except OSError as exc:
        return True, "", (
            f"nothing was changed: '{target.name}' is already there and could not be "
            f"kept before it was replaced ({exc})"
        )
    return True, kept, None


def replaced_words(kept: str) -> str:
    """The line an answer adds when it wrote over an existing file."""
    if kept:
        return f"\nIt replaced a file that was already there; the earlier one is kept at: {kept}"
    return "\nIt replaced a file that was already there."


class RenameFileTool(Tool):
    """Rename or move ONE file inside the workspace (v1.177.2).

    THE CAPABILITY THAT WAS NOT THERE. "Rename all files in this folder to a
    name that is more appropriate given the content" is this app's own
    acceptance job, run four times, and the roster held read_file, write_file,
    edit_file, list_files, grep — and nothing that can rename a file. So the
    agent did what a person would: it shelled out. The measured run spent 25
    ``shell`` calls, several of them writing PyMuPDF scripts to re-extract PDFs
    ``read_file`` had ALREADY read successfully, and renamed nothing.

    Every wave before this one built scaffolding around the hole — honest
    directory errors, OCR, a durable worklist, a deterministic plan — and all of
    it was necessary, and none of it could put a new name on a file. This is the
    same lesson v1.174.0 wrote down and did not finish applying: the agent was
    not confused, it was compensating for a missing capability.

    Doing it as a TOOL rather than a shell command buys the three things shell
    cannot: the workspace confinement every other file tool obeys, an entry in
    the undo journal (a rename is trivially reversible — rename back), and a
    refusal to clobber. `move` is the same operation, so this serves both.
    """

    name = "rename_file"
    description = (
        "Rename or move ONE file inside the workspace. Give `path` (the file "
        "now) and `new_path` (what it should be called, or where it should go — "
        "a bare filename keeps it in the same folder). Refuses to overwrite an "
        "existing file unless overwrite=true. Reversible."
    )
    reversibility = Reversibility.REVERSIBLE
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "new_path": {"type": "string"},
            "overwrite": {"type": "boolean"},
        },
        "required": ["path", "new_path"],
    }

    preflight_state_tests = ()

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: in a rehearsal, the refusal :meth:`_targets` would
        give (both names inside the work folder, plus Client Wall), in its own words."""
        try:
            src, dst = self._targets(args, ctx)
        except (PermissionError, ValueError, OSError) as exc:
            return str(exc) or "the file cannot be renamed there"
        except (KeyError, TypeError):
            return ""  # the shape check already spoke
        wall_active, turn, cmap, wall_err, _wct = _builtins_wall_context(ctx)
        if wall_active:
            if wall_err:
                return wall_err
            if not _builtins_wall_path_ok(src, turn, cmap, is_dir=False):
                return "That file belongs to a client and cannot be moved or renamed here."
            if not _builtins_wall_path_ok(dst, turn, cmap, is_dir=False):
                return "That destination belongs to a client and cannot be written here."
        return ""

    @staticmethod
    def _targets(args: dict[str, Any], ctx: ToolContext) -> "tuple[Path, Path]":
        src = safe_path(ctx.workspace, args["path"])
        raw_new = str(args["new_path"]).strip()
        # A BARE NAME KEEPS THE FOLDER. Resolving "2025_W2.pdf" against the
        # workspace root would silently move a file out of the subfolder it
        # lives in — on a rename job over a nested folder that is data loss the
        # user never asked for and would not notice until the folder was empty.
        if not Path(raw_new).parent.parts:
            dst = safe_path(ctx.workspace, str(Path(args["path"]).parent / raw_new))
        else:
            dst = safe_path(ctx.workspace, raw_new)
        # THE REQUESTED CASING SURVIVES RESOLUTION (see _with_requested_case) —
        # without this the capitalization fix the user asked for is gone before
        # the tool ever looks at it.
        dst = _with_requested_case(dst, Path(raw_new).name)
        return src, dst

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """The inverse of a rename is a rename back — no pre-image needed.

        The destination path is what the revert must move FROM, so it is stored
        as the descriptor's ``path`` and the ORIGINAL rides in ``mode``'s slot
        via a dedicated envelope field.
        """
        def _capture() -> "dict[str, Any] | None":
            try:
                src, dst = self._targets(args, ctx)
            except Exception:  # noqa: BLE001 — an unresolvable pair is not journaled
                return None
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if (
                    wall_err
                    or not _builtins_wall_path_ok(src, turn, cmap, is_dir=False)
                    or not _builtins_wall_path_ok(dst, turn, cmap, is_dir=False)
                ):
                    return None
            if not src.is_file():
                return None
            if wall_active and wall_check_text and not _builtins_wall_existing_file_ok(src, turn, cmap):
                return None
            descriptor = make_file_descriptor(
                ctx.config.home,
                kind="file_rename",
                path=str(dst),
                mode="rename",
                pre_sha256=None,
                post_sha256=None,
            )
            # Carry the original path alongside; read_envelope hands it back.
            import json as _json

            meta = _json.loads(descriptor["pre_inline"])
            meta["rename_from"] = str(src)
            descriptor["pre_inline"] = _json.dumps(meta)
            return descriptor

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """A CASE-ONLY RENAME MUST UNDO LIKE ANY OTHER (v1.192.0).

        This tool declares ``Reversibility.REVERSIBLE`` and the undo-journal
        entry is one of the three reasons it exists as a tool rather than a
        shell call, so the new capability may NOT quietly exempt itself from
        that contract on a folder of client documents. The shared
        ``file_rename`` branch cannot serve it: it does
        ``back = safe_path(ctx.workspace, origin)``, and on Windows that
        resolves the OLD spelling straight back to the NEW on-disk one — so
        ``back.exists()`` is True and the revert refuses with "…already exists
        again", naming the NEW spelling as the obstacle to restoring the old
        one. That is not a cautious refusal, it is a refusal that describes the
        wrong file.

        So the case-only pair is handled HERE, in the same terms the forward
        rename used, and everything else falls through unchanged.
        """
        if undo.get("kind") == "file_rename":
            meta = read_envelope(undo)
            rel, origin = meta.get("path"), meta.get("rename_from")
            if rel and origin:
                try:
                    target = safe_path(ctx.workspace, str(rel))
                    back = safe_path(ctx.workspace, str(origin))
                except Exception as exc:  # noqa: BLE001 — never write outside it
                    return ToolResult(ok=False, error=f"undo: unsafe path: {exc}")
                # Same restoration _targets does. Without it ``back`` comes back
                # spelled like ``target`` and the case-only branch below could
                # never be taken.
                back = _with_requested_case(back, Path(str(origin)).name)
                # CONFIRMED against the filesystem, exactly as execute does it:
                # this branch deliberately skips the ``back.exists()`` clobber
                # guard, so on a case-SENSITIVE directory an unconfirmed match
                # would destroy a genuinely different file DURING AN UNDO. When
                # the two are not one entry, fall through to
                # ``revert_workspace_file`` and let it refuse.
                if _case_only_rename(target, back) and not await asyncio.to_thread(
                    _denotes_a_different_file, target, back
                ):
                    # The "no longer there" check still applies; the clobber
                    # guard does not — it would be answering about the very
                    # file being renamed.
                    if not await asyncio.to_thread(target.exists):
                        return ToolResult(
                            ok=False,
                            error=(
                                f"undo: {rel} is no longer there "
                                "(renamed or removed since)"
                            ),
                        )
                    try:
                        await asyncio.to_thread(_rename_via_temp, target, back)
                    except OSError as exc:
                        return ToolResult(
                            ok=False, error=f"undo: could not rename back: {exc}"
                        )
                    return ToolResult(
                        ok=True, output=f"undo: renamed {rel} back to {origin}"
                    )
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            src, dst = self._targets(args, ctx)
        except PermissionError as exc:
            return ToolResult(ok=False, error=str(exc))

        def _wall_check_paths() -> tuple[str | None, bool, Any, Any, bool]:
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if not wall_active:
                return None, False, None, None, False
            if wall_err:
                return wall_err, True, turn, cmap, wall_check_text
            if not _builtins_wall_path_ok(src, turn, cmap, is_dir=False):
                return (
                    "That file belongs to a client and cannot be moved or renamed here.",
                    True,
                    turn,
                    cmap,
                    wall_check_text,
                )
            if not _builtins_wall_path_ok(dst, turn, cmap, is_dir=False):
                return (
                    "That destination belongs to a client and cannot be written here.",
                    True,
                    turn,
                    cmap,
                    wall_check_text,
                )
            return None, True, turn, cmap, wall_check_text

        wall_err_msg, wall_active, wall_turn, wall_cmap, wall_check_text = await asyncio.to_thread(
            _wall_check_paths
        )
        if wall_err_msg is not None:
            return ToolResult(ok=False, error=wall_err_msg)
        _prune_d, _allow_f, _allow_e = _builtins_hint_filters(wall_active, wall_turn, wall_cmap)

        def _check_src_unreadable() -> "str | None":
            try:
                return unreadable_reason(src, str(args["path"]), allow_entry=_allow_e)
            except TypeError:
                return unreadable_reason(src, str(args["path"]))

        reason = await asyncio.to_thread(_check_src_unreadable)
        if reason is not None:
            return ToolResult(ok=False, error=reason)
        if wall_active and wall_check_text:
            src_ok = await asyncio.to_thread(_builtins_wall_existing_file_ok, src, wall_turn, wall_cmap)
            if not src_ok:
                return ToolResult(
                    ok=False,
                    error="That file references client work and cannot be moved or renamed here.",
                )
        # Compared as STRINGS: on Windows ``Path`` equality folds case, so
        # ``src == dst`` was True for a case variant and a capitalization fix
        # was rejected as "the same name" — which it is not.
        if str(src) == str(dst):
            return ToolResult(
                ok=False, error=f"the new name is the same as the old one: {src.name}"
            )
        # A CASE-ONLY RENAME IS A REAL RENAME. Its destination is by definition
        # the source itself, so neither the folder check nor the clobber refusal
        # applies (both would answer about the file being renamed), and the
        # rename has to go through a temporary name. But the name test alone may
        # NOT disarm the clobber refusal — ``normcase`` folds case even where the
        # directory does not (see ``_denotes_a_different_file``), so the pair is
        # confirmed to be ONE on-disk entry first. When it is not, this stays an
        # ordinary rename and the checks below give the normal refusal.
        case_only = _case_only_rename(src, dst) and not await asyncio.to_thread(
            _denotes_a_different_file, src, dst
        )
        if not case_only:
            if not await asyncio.to_thread(lambda: dst.parent.is_dir()):
                return ToolResult(
                    ok=False,
                    error=f"the destination folder does not exist: {dst.parent}",
                )
            if await asyncio.to_thread(dst.exists) and not args.get("overwrite"):
                # NEVER silently. Two documents whose contents suggest the same
                # name is the NORMAL case on a tax folder (two 1099-NECs from
                # one payer), and a clobber there destroys a client's file.
                return ToolResult(
                    ok=False,
                    error=(
                        f"'{dst.name}' already exists in that folder — refusing to "
                        "overwrite it. Choose a different name (add a distinguishing "
                        "detail), or pass overwrite=true if replacing it is intended."
                    ),
                )
            if wall_active and wall_check_text and await asyncio.to_thread(dst.is_file):
                dst_ok = await asyncio.to_thread(_builtins_wall_existing_file_ok, dst, wall_turn, wall_cmap)
                if not dst_ok:
                    return ToolResult(
                        ok=False,
                        error="That destination file references client work and cannot be replaced here.",
                    )
        # THE FILE BEING REPLACED IS KEPT (v1.473.0 review): moved to the
        # app's trash before the rename, never destroyed (`_keep_replaced`).
        kept = ""
        home = getattr(getattr(ctx, "config", None), "home", None)
        if (
            not case_only
            and args.get("overwrite")
            and home
            and await asyncio.to_thread(dst.is_file)
        ):
            try:
                kept = await asyncio.to_thread(_keep_replaced, home, dst)
            except OSError as exc:
                return ToolResult(
                    ok=False,
                    error=(
                        f"nothing was changed: '{dst.name}' could not be kept before "
                        f"it was replaced ({exc})"
                    ),
                )
        try:
            if case_only:
                await asyncio.to_thread(_rename_via_temp, src, dst)
            else:
                await asyncio.to_thread(src.replace, dst)
        except OSError as exc:
            if kept:
                # The rename did not happen: put the kept file back.
                try:
                    await asyncio.to_thread(Path(kept).replace, dst)
                except OSError:
                    return ToolResult(
                        ok=False,
                        error=(
                            f"could not rename: {exc}. The file that was at "
                            f"{dst} is kept at {kept}"
                        ),
                    )
            return ToolResult(ok=False, error=f"could not rename: {exc}")
        # ABSOLUTE paths (the v1.153.2 rule): a workspace-relative answer is a
        # bare filename whenever the file sits in the workspace root, and the
        # user then looks for it next to the original.
        output = f"renamed:\n  from: {src}\n  to:   {dst}"
        data = {"from": str(src), "to": str(dst), "abs_path": str(dst)}
        if kept:
            output += (
                f"\n  the file that was there before was replaced; it is kept at: {kept}"
                "\n  (Undo moves the renamed file back; it does not put the replaced one back.)"
            )
            data["replaced_kept"] = kept
        return ToolResult(ok=True, output=output, data=data)


class ListFilesTool(Tool):
    name = "list_files"
    description = "List files under a workspace directory (default: workspace root)."
    reversibility = Reversibility.READONLY  # a listing has no side effect
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        import asyncio

        def _list():
            base = safe_path(ctx.workspace, args.get("path", "."))
            if not base.exists():
                return None, "no such directory", [], ""
            fs_ok, fs_why = _builtins_fs_read_allowed(base)
            if not fs_ok:
                return None, fs_why, [], ""
            wall_active, turn, cmap, wall_err, _wall_ct = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return None, wall_err, [], ""
                if not _builtins_wall_path_ok(base, turn, cmap, is_dir=base.is_dir()):
                    return None, "That folder belongs to a client and cannot be shared here.", [], ""
            root = ctx.workspace.resolve()
            hollow: list[Path] = []
            fs_cache: dict[str, bool] = {}

            def _prune_dir(d: Path) -> bool:
                if not _builtins_fs_read_allowed(d, fs_cache)[0]:
                    return True
                return bool(wall_active and not _builtins_wall_path_ok(d, turn, cmap, is_dir=True))

            def _allow_file(f: Path) -> bool:
                if not _builtins_fs_read_allowed(f, fs_cache)[0]:
                    return False
                return not (wall_active and not _builtins_wall_path_ok(f, turn, cmap, is_dir=False))

            paths, truncated = _walk_files(
                base,
                limit=_MAX_WALK_ENTRIES,
                empty_dirs=hollow,
                prune_dir=_prune_dir,
                allow_file=_allow_file,
            )
            names = sorted(
                str(p.relative_to(root)).replace("\\", "/")
                for p in paths
                if _is_under(p, root)
            )
            folders = sorted(
                str(p.relative_to(root)).replace("\\", "/") + "/"
                for p in hollow
                if _is_under(p, root)
            )
            return names, "", folders, truncated

        # Offloaded for the same reason ShellTool is: this runs on the daemon's
        # single event loop, and inline it freezes every other request.
        entries, err, empty, truncated = await asyncio.to_thread(_list)
        if entries is None:
            return ToolResult(ok=False, error=err)
        out = "\n".join(entries)
        if empty:
            # v1.490.3, seen live: asked to move files "into the Facturen 2026
            # folder" (there, and empty), Jarvis listed the files, did not see
            # the folder and told the user it did not exist. A listing of
            # FILES says which folders it found with nothing in them.
            out += (
                ("\n\n" if out else "")
                + "[empty folders, nothing in them: " + ", ".join(empty)
                + (" (and possibly more)" if len(empty) >= _MAX_EMPTY_DIRS else "")
                + "]"
            )
        if truncated:
            # Said OUT LOUD. A silently-truncated listing reads as complete, and
            # the model then reports that a file is not there.
            out += (
                f"\n\n[listing truncated — {truncated}. This is NOT the whole "
                f"directory; narrow `path` to see the rest.]"
            )
        return ToolResult(
            ok=True,
            output=out,
            data={"count": len(entries), "truncated": bool(truncated), "empty_folders": empty},
        )


def _plain_grep(
    base: Path, root: Path, rx: "re.Pattern[str]", *, deadline_s: "float | None" = None,
    max_files: "int | None" = None, max_bytes: "int | None" = None, max_hits: "int | None" = None,
    hits: "list[str] | None" = None, on_file: Any = None, line_limit: "int | None" = None,
    prune_dir: Any = None, allow_file: Any = None, allow_text: Any = None,
) -> "tuple[list[str], str, int, int]":
    """``grep``'s ORIGINAL search (pattern and path only), lifted out of
    the tool (v1.516.0, second review S4) so the search program
    (``harness/search.plain_grep_bounded``) runs this very code for a
    pattern that can backtrack. The limits are this module's, read when
    called; ``hits`` collects the matches; ``on_file(rel, unreadable,
    oversize)`` is called before a file is matched. BLOCKING."""
    import time

    deadline_s = _WALK_DEADLINE_S if deadline_s is None else deadline_s
    max_files = _MAX_GREP_FILES if max_files is None else max_files
    max_bytes = _MAX_GREP_FILE_BYTES if max_bytes is None else max_bytes
    max_hits = _MAX_GREP_HITS if max_hits is None else max_hits
    started = time.monotonic()
    hits = [] if hits is None else hits
    # Files we opened and could NOT turn into text. Counted, not dropped:
    # the truncation note below already proves this tool reports what it
    # could not cover, and a skipped file is the same kind of hole.
    unreadable = 0
    # Files over the size cap (v1.232.0, audit T7) — the same kind of
    # hole, and it used to be silent: a 3 MB log the search "did not
    # find" read exactly like one with no match.
    oversize = 0
    if base.is_file():
        files, truncated = ([base] if (allow_file is None or allow_file(base)) else []), ""
    else:
        files, truncated = _walk_files(
            base,
            limit=max_files,
            deadline_s=deadline_s,
            prune_dir=prune_dir,
            allow_file=allow_file,
        )
    for fp in files:
        if time.monotonic() - started > deadline_s:
            truncated = truncated or f"stopped after {deadline_s:.0f}s"
            break
        try:
            # Skip anything too big to be worth scanning line-by-line;
            # reading a 300MB log into memory on this path is what turns
            # a slow search into an unresponsive app. Counted (v1.232.0).
            if fp.stat().st_size > max_bytes:
                oversize += 1
                continue
            raw = fp.read_bytes()
        except (OSError, ValueError):
            unreadable += 1
            continue
        # UTF-16 BEFORE the NUL sniff (v1.232.0, audit T7): every other
        # byte of a UTF-16 file is a NUL, so a log PowerShell 5.1 wrote
        # with `>` read as binary. The BOM says what it is.
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            try:
                text = raw.decode("utf-16")
            except UnicodeDecodeError:
                unreadable += 1
                continue
        # The decoder below is TOTAL (latin-1 maps all 256 bytes), so it
        # can no longer be the thing that keeps binaries out — the
        # UnicodeDecodeError used to do that by accident. Sniff for NUL
        # explicitly instead, exactly as `filesearch/service._read_text`
        # does; without it every .png and .exe in the tree would be
        # scanned as latin-1 mojibake and could produce junk matches.
        elif b"\x00" in raw:
            continue
        else:
            try:
                text = _decode_text(raw)
            except Exception:  # noqa: BLE001 — the decoder is total; this
                # only fires if the documents package fails to import, which
                # must degrade to a REPORTED skip, not a silent miss.
                unreadable += 1
                continue
        if allow_text is not None and not allow_text(fp, text):
            continue
        if on_file is not None:
            try:
                shown = str(fp.relative_to(root)).replace("\\", "/")
            except ValueError:
                shown = fp.name
            on_file(shown, unreadable, oversize)
        try:
            for i, line in enumerate(text.splitlines(), 1):
                if line_limit is not None:
                    # Lead's review of S4 (``search.in_process_line_limit``):
                    # in this process a pattern with a repeat matches short
                    # lines only, and the time limit is read between lines.
                    if len(line) > line_limit:
                        from ..harness.search import LineTooLong

                        raise LineTooLong(str(fp))
                    if not i % 64 and time.monotonic() - started > deadline_s:
                        return hits, f"stopped after {deadline_s:.0f}s", unreadable, oversize
                if rx.search(line):
                    rel = str(fp.relative_to(root)).replace("\\", "/")
                    hits.append(f"{rel}:{i}: {line.strip()}")
                    if len(hits) >= max_hits:
                        return (
                            hits,
                            f"stopped at {max_hits} matches",
                            unreadable,
                            oversize,
                        )
        except ValueError:  # a path outside root -> relative_to
            continue
    return hits, truncated, unreadable, oversize


def _grep_output_paths(output: str) -> list[str]:
    """Extract matched file paths from grep output lines."""
    paths: list[str] = []
    if not output:
        return paths
    for line in output.splitlines():
        s = line.strip()
        if not s or s == "--" or s.startswith("[") or s == "No matches found.":
            continue
        # Formats: "path:12:text", "path-12-text", "path:text", "path:3", or bare "path".
        rel = s.split(":", 1)[0]
        if "-" in rel:
            m = re.match(r"^(.+?)-\d+-", s)
            if m:
                rel = m.group(1)
        paths.append(rel.strip())
    return paths


def _grep_output_has_doc_file(output: str) -> bool:
    """True when any matched file path in grep output has a suffix in
    :data:`_DOC_EXTENSIONS` (e.g. ``.rtf``, ``.pdf``, ``.docx``). Used by
    ``GrepTool.execute`` so grepping a coding workspace never marks document
    matches as ``own_source=True``."""
    return any(Path(rel).suffix.lower() in _DOC_EXTENSIONS for rel in _grep_output_paths(output))


def _grep_output_has_non_code_file(output: str) -> bool:
    """True when any matched file path in grep output lacks a recognized
    source/config suffix (:data:`_CODING_OWN_SOURCE_SUFFIXES`). Used for
    non-git coding workspaces so matching ``.txt``/``.md``/notes stays fenced."""
    return any(
        Path(rel).suffix.lower() not in _CODING_OWN_SOURCE_SUFFIXES
        for rel in _grep_output_paths(output)
    )


class GrepTool(Tool):
    name = "grep"
    description = (
        "Regex-search workspace files; returns matching path:line entries. "
        "Optional: output_mode (content | files_with_matches | count), "
        "context / before_context / after_context lines, case_insensitive, a "
        "`glob` file filter ('*.py', 'src/**/*.ts') or a `type` ('py', 'ts'), "
        "head_limit (default 250) with offset to page, multiline, and "
        "line_numbers. Skips .git, node_modules, hidden folders and build output; "
        "the reply says when it could not cover everything."
    )
    reversibility = Reversibility.READONLY  # a search has no side effect
    #: v1.502.0 (D5): matching lines are the files' own words — outside text,
    #: a search of a coding session's own repository excepted.
    returns_untrusted_content = True
    #: H-31 (review 10): it says when a result is the session's own source
    #: (``OWN_SOURCE_KEY``); declared here, in code, so the registry keeps it.
    marks_own_source = True
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string"},
            "output_mode": {
                "type": "string",
                "enum": ["content", "files_with_matches", "count"],
                "description": "content (matching lines, the default), files_with_matches (paths, newest first) or count (matches per file).",
            },
            "context": {"type": "integer", "description": "Lines of context before and after each match."},
            "before_context": {"type": "integer", "description": "Lines of context before each match."},
            "after_context": {"type": "integer", "description": "Lines of context after each match."},
            "case_insensitive": {"type": "boolean"},
            "glob": {"type": "string", "description": "Only files matching this glob ('*.py' matches by name at any depth)."},
            "type": {"type": "string", "description": "Only files of this type: py, js, ts, md, json, go, rust, java, …"},
            "head_limit": {"type": "integer", "description": "Show at most this many lines/entries (default 250; 0 = up to 5000)."},
            "offset": {"type": "integer", "description": "Skip this many lines/entries first (to page)."},
            "multiline": {"type": "boolean", "description": "Let the pattern span lines ('.' matches newlines)."},
            "line_numbers": {"type": "boolean", "description": "Show line numbers in content mode (default true)."},
        },
        "required": ["pattern"],
    }

    @staticmethod
    def _mark_grep_own_source(
        result: ToolResult, base: Path, ctx: ToolContext, coding_ws: bool
    ) -> ToolResult:
        """Apply own-source marking for a successful grep inside the worker thread."""
        if not result.ok:
            return _as_own_source(result)
        if base.is_file() and base.suffix.lower() in _DOC_EXTENSIONS:
            return result
        if base.is_dir() and _grep_output_has_doc_file(result.output or ""):
            return result
        if base.is_dir() and coding_ws and not (Path(ctx.workspace) / ".git").exists():
            if _grep_output_has_non_code_file(result.output or ""):
                return result
        if own_source_path(ctx.workspace, base, coding_ws):
            return _as_own_source(result)
        return result

    async def _search_v2(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """The full form (v1.364.0): any argument beyond pattern/path."""
        from ..harness.command_env import is_build_call
        from ..harness.search import SearchError, grep, parse_grep_options, render_grep

        raw_path = args.get("path", ".")
        coding_ws = is_build_call(getattr(ctx, "session_id", ""))

        def _run_v2() -> ToolResult:
            base = safe_path(ctx.workspace, raw_path)
            if not base.exists():
                return _as_own_source(ToolResult(ok=False, error=f"no such file or folder: {raw_path}"))
            fs_ok, fs_why = _builtins_fs_read_allowed(base)
            if not fs_ok:
                return _as_own_source(ToolResult(ok=False, error=fs_why))
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return _as_own_source(ToolResult(ok=False, error=wall_err))
                if not _builtins_wall_path_ok(base, turn, cmap, is_dir=base.is_dir()):
                    return _as_own_source(
                        ToolResult(
                            ok=False,
                            error="That path belongs to a client and cannot be shared here.",
                        )
                    )
            root = ctx.workspace.resolve()
            try:
                opts = parse_grep_options(args)
                report = grep(base, root, opts)
            except SearchError as exc:
                return _as_own_source(ToolResult(ok=False, error=str(exc)))
            if report.entries:
                kept_entries: list[str] = []
                kept_files: set[str] = set()
                fs_cache: dict[str, bool] = {}
                text_cache: dict[str, bool] = {}
                dropped_any = False
                for entry in report.entries:
                    if entry == "--":
                        if kept_entries and kept_entries[-1] != "--":
                            kept_entries.append(entry)
                        continue
                    rel = _grep_output_paths(entry)[0] if _grep_output_paths(entry) else ""
                    fp = (root / rel) if rel else base
                    if not _builtins_fs_read_allowed(fp, fs_cache)[0]:
                        dropped_any = True
                        continue
                    if wall_active:
                        if not _builtins_wall_path_ok(fp, turn, cmap, is_dir=False):
                            dropped_any = True
                            continue
                        if wall_check_text and (
                            not _builtins_wall_text_ok(fp, entry, turn, cmap)
                            or not _builtins_wall_file_text_ok(fp, turn, cmap, text_cache)
                        ):
                            dropped_any = True
                            continue
                    kept_entries.append(entry)
                    if rel:
                        kept_files.add(rel)
                if dropped_any:
                    while kept_entries and kept_entries[-1] == "--":
                        kept_entries.pop()
                    report.entries = kept_entries
                    report.total_entries = sum(1 for e in kept_entries if e != "--")
                    report.files_matched = len(kept_files)
                    if opts.output_mode == "content":
                        report.matches = sum(
                            1
                            for e in kept_entries
                            if e != "--" and not re.match(r"^.+?-\d+-", e)
                        )
                    elif opts.output_mode == "files_with_matches":
                        report.matches = len(kept_entries)
                    elif opts.output_mode == "count":
                        total_count = 0
                        for e in kept_entries:
                            if ":" in e:
                                try:
                                    total_count += int(e.rsplit(":", 1)[1].strip())
                                except ValueError:
                                    pass
                        report.matches = total_count
            res = ToolResult(
                ok=True,
                output=render_grep(report, opts),
                data={
                    "mode": opts.output_mode,
                    "matches": report.matches,
                    "files": report.files_matched,
                    "entries": report.total_entries,
                    "shown": sum(1 for e in report.entries if e != "--"),
                    "truncated": bool(report.walk_truncated),
                    "skipped_unreadable": report.unreadable,
                    "skipped_oversize": report.oversize,
                },
            )
            return self._mark_grep_own_source(res, base, ctx, coding_ws)

        return await asyncio.to_thread(_run_v2)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        result = await self._grep(args, ctx)
        if not result.ok:
            return _as_own_source(result)
        if is_own_source(result):
            return result
        # Fallback only if a subclass/test overrode `_grep` without marking own source.
        if type(self)._grep is GrepTool._grep:
            return result
        from ..harness.command_env import is_build_call

        coding_ws = is_build_call(getattr(ctx, "session_id", ""))

        def _check_own() -> ToolResult:
            try:
                base = safe_path(ctx.workspace, args.get("path", "."))
            except (OSError, ValueError):
                return result
            return self._mark_grep_own_source(result, base, ctx, coding_ws)

        return await asyncio.to_thread(_check_own)

    async def _grep(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        import asyncio

        from ..harness.command_env import is_build_call
        from ..harness.search import wants_new_grep

        # v1.364.0: any new argument takes the full form; pattern + path
        # alone run the original search below, byte for byte.
        if wants_new_grep(args):
            return await self._search_v2(args, ctx)

        try:
            rx = re.compile(args["pattern"])
        except re.error as exc:
            return ToolResult(ok=False, error=f"bad regex: {exc}")
        from ..harness.search import SearchError, plain_grep_bounded, plain_pattern

        raw_path = args.get("path", ".")
        coding_ws = is_build_call(getattr(ctx, "session_id", ""))

        def _search() -> ToolResult:
            base = safe_path(ctx.workspace, raw_path)
            root = ctx.workspace.resolve()
            if base.exists():
                fs_ok, fs_why = _builtins_fs_read_allowed(base)
                if not fs_ok:
                    return _as_own_source(ToolResult(ok=False, error=fs_why))
            wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return _as_own_source(ToolResult(ok=False, error=wall_err))
                if base.exists() and not _builtins_wall_path_ok(base, turn, cmap, is_dir=base.is_dir()):
                    return _as_own_source(
                        ToolResult(
                            ok=False,
                            error="That path belongs to a client and cannot be shared here.",
                        )
                    )
            fs_cache: dict[str, bool] = {}

            def prune_dir(d: Path) -> bool:
                if not _builtins_fs_read_allowed(d, fs_cache)[0]:
                    return True
                return bool(wall_active and not _builtins_wall_path_ok(d, turn, cmap, is_dir=True))

            def allow_file(f: Path) -> bool:
                if not _builtins_fs_read_allowed(f, fs_cache)[0]:
                    return False
                return not (wall_active and not _builtins_wall_path_ok(f, turn, cmap, is_dir=False))

            allow_text = (
                (lambda f, txt: _builtins_wall_text_ok(f, txt, turn, cmap))
                if (wall_active and wall_check_text)
                else None
            )
            # v1.516.0 (S4): a pattern that can backtrack is matched by the
            # search program, killed at the limit (``re`` holds the
            # interpreter lock: in this process it froze the whole daemon).
            # Lead's review: ``plain_grep_bounded`` itself keeps a pattern
            # that is safe on short lines in this process.
            if plain_pattern(args["pattern"]):
                hits, truncated, unreadable, oversize = _plain_grep(
                    base,
                    root,
                    rx,
                    prune_dir=prune_dir,
                    allow_file=allow_file,
                    allow_text=allow_text,
                )
            else:
                hits, truncated, unreadable, oversize = plain_grep_bounded(base, root, args["pattern"])
                if hits:
                    filtered_hits: list[str] = []
                    text_cache: dict[str, bool] = {}
                    for h in hits:
                        rel = _grep_output_paths(h)[0] if _grep_output_paths(h) else ""
                        fp = (root / rel) if rel else base
                        if not _builtins_fs_read_allowed(fp, fs_cache)[0]:
                            continue
                        if wall_active:
                            if not _builtins_wall_path_ok(fp, turn, cmap, is_dir=False):
                                continue
                            if wall_check_text and (
                                not _builtins_wall_text_ok(fp, h, turn, cmap)
                                or not _builtins_wall_file_text_ok(fp, turn, cmap, text_cache)
                            ):
                                continue
                        filtered_hits.append(h)
                    hits = filtered_hits
            out = "\n".join(hits)
            if truncated:
                out += f"\n\n[search truncated — {truncated}. Narrow `path` or the pattern.]"
            if unreadable:
                out += (
                    f"\n\n[{unreadable} file(s) skipped — unreadable encoding or "
                    f"denied access. This search did NOT cover them.]"
                )
            if oversize:
                out += (
                    f"\n\n[{oversize} file(s) skipped as oversize (over "
                    f"{_MAX_GREP_FILE_BYTES // 1_000_000} MB each). This search did NOT "
                    f"cover them; open one directly with read_file if it matters.]"
                )
            res = ToolResult(
                ok=True,
                output=out,
                data={
                    "matches": len(hits),
                    "truncated": bool(truncated),
                    "skipped_unreadable": unreadable,
                    "skipped_oversize": oversize,
                },
            )
            return self._mark_grep_own_source(res, base, ctx, coding_ws)

        # Offloaded: safe_path + search + own_source_path in ONE worker thread hop.
        try:
            return await asyncio.to_thread(_search)
        except SearchError as exc:  # the search program could not run: said, never a crash
            return ToolResult(ok=False, error=str(exc))


class ShellTool(Tool):
    """The PLACEHOLDER shell — superseded in the running app.

    ``platform.py`` registers ``SandboxedShellTool`` under the same name and
    overwrites this one, so in the packaged daemon nothing here executes: the
    real command path is ``sandbox/shell_tool.py`` over ``sandbox/native.py``
    (which already carries partial output into ``SandboxResult.output``, so
    contract 1 composes a timeout's diagnostic there too). This class still runs
    in ``default_registry()`` and in every test that builds a bare registry —
    which is the only reason the timeout below is worth fixing here rather than
    deleting. Do not read a fix in this file as a fix in production.
    """

    name = "shell"
    description = "Run a shell command in the workspace. (Sandboxing arrives in Phase 4.)"
    permission_key = "shell"  # defaults to 'ask' — fail-closed in headless mode
    #: v1.502.0 (D5): what a command prints is outside text (it can print any
    #: file, page or message). Same as ``sandbox/shell_tool``.
    returns_untrusted_content = True
    input_schema = {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        import asyncio

        try:
            # Offload to a thread: subprocess.run blocks its OS thread for up to 60s,
            # and the tool runs on the daemon's single event loop — inline it would
            # freeze ALL requests, WS event delivery, and every other session.
            proc = await asyncio.to_thread(
                lambda: subprocess.run(
                    args["command"],
                    shell=True,
                    cwd=ctx.workspace,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            )
        except subprocess.TimeoutExpired as exc:
            # Hand back whatever the command DID print before it hung. A bare
            # "command timed out" is the same dead end as a bare "exit 1": the
            # partial output is usually the only clue about which stage stalled.
            # (`.stdout`/`.stderr` are bytes or str depending on the platform's
            # buffering, so decode defensively.)
            def _text(raw: Any) -> str:
                if isinstance(raw, bytes):
                    return raw.decode("utf-8", "replace")
                return str(raw or "")

            partial = (
                _text(getattr(exc, "stdout", ""))
                + _text(getattr(exc, "stderr", ""))
            ).strip()
            return ToolResult(
                ok=False,
                output=partial,
                error="command timed out after 60s",
                data={"returncode": None, "timed_out": True},
            )
        out = proc.stdout + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
        return ToolResult(
            ok=proc.returncode == 0,
            output=out.strip(),
            data={"returncode": proc.returncode},
            error=None if proc.returncode == 0 else f"exit {proc.returncode}",
        )


def default_registry():
    """Build a registry populated with the built-in tools."""
    from .registry import ToolRegistry

    registry = ToolRegistry()
    for tool_cls in (
        ReadFileTool,
        WriteFileTool,
        EditFileTool,
        RenameFileTool,
        ListFilesTool,
        GrepTool,
        ShellTool,
    ):
        registry.register(tool_cls())
    return registry
