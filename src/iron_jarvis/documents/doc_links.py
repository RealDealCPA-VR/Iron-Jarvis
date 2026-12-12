"""Figures in a document Iron Jarvis wrote keep their links (idea 30, phase
30-c, D-30.2).

A reply's figures link to where they were read (30-a) or how they were
worked out (30-b). When Iron Jarvis WRITES a document (``write_document``,
``docx_edit``, ``excel_apply_spec``), the figures it put in it link the same
way, in the preview and on the canvas beside the chat, while THE FILE ITSELF
STAYS CLEAN: the links live in a file beside it, ``<file>.sources.json``
(D-30.2: the file you send holds no odd links).

THE RULE IS 30-a's: a link comes only from Iron Jarvis's own record of what
it read, never from what a model wrote.

* WHAT IS LINKED: after the write, the new file is read back by the same
  readers every read uses (``readers.extract_text`` with its layout,
  ``sources.source_map_for``, ``sources.marks_for_output``), so each figure
  in it has its place in the NEW file (``{paragraph}``, ``{table, row,
  col}``, ``{page, line}``, ``{line}``, ``{row, col}``, ``{sheet, cell}``).
  A figure is linked only when (a) the call itself wrote that value (its key
  is in the content or the operations' new words: :func:`written_keys`; for
  a workbook, it sits in a cell the call wrote), and (b) the turn (a chat
  reply, or an agent run) has a record of it: a mark of the turn's own reads
  or calculations, matched by value (``sources._places``), never a record of
  the written file itself. A value the call wrote links wherever it sits in
  the new file, as a reply's figure links wherever it was read. Nothing is
  dotted as having no record: D-30.1's dotted line is for replies.
* WHAT THE FILE HOLDS: any figure link a model put in the content
  (``[48,210](#source/…)``, a cell's ``#excel/…``) is turned back into its
  words before the write (:func:`clean`), whatever the turn read.
* THE FILE BESIDE IT: one entry per version of the file's bytes, keyed by
  its sha256 (at most :data:`MAX_VERSIONS`, newest kept), so an Undo or a
  restored version that puts earlier bytes back finds that version's links
  again, and a file changed since shows none. It holds the figure as the new
  file writes it, its place there and the record ids: never a line of the
  file it was read from (those stay in the record, behind the read policy).
  Read and written under ONE lock, written atomically; a file of that name
  that is not Iron Jarvis's is never read, written over or removed.
* WHAT THE PAGE IS GIVEN (:func:`links_for`): only the entry for the file's
  bytes NOW; each id must be a record that still exists whose value is the
  figure's, and the figure's words must key to that value, so a file beside
  written by anything else links nothing it should not.
* UNDO (:func:`after_undo`): the file Iron Jarvis made is gone again, so
  its file beside it goes too; a file put back to earlier bytes keeps only
  the entry for those bytes.

BLOCKING throughout (file reads, hashing, SQLite): callers hop off the loop.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..core.numbers import figures

log = logging.getLogger(__name__)

#: The file beside a document that holds its figures' links (D-30.2).
SIDECAR_SUFFIX = ".sources.json"
#: What the file beside says it is (a file of that name written by anything
#: else is never read, changed or removed).
SIDECAR_KIND = "iron-jarvis-figure-links"
SIDECAR_VERSION = 1
#: Figures kept for one version of a file.
MAX_FIGURES = 400
#: Versions of one file's bytes kept in its file beside.
MAX_VERSIONS = 8
#: A file beside larger than this is not read.
MAX_SIDECAR_BYTES = 2 * 1024 * 1024
#: The writers whose documents keep their links (each pinned by a test in
#: ``tests/test_leap30c_sidecar.py``; ``write_file`` is pinned as NOT one).
WRITERS = ("write_document", "docx_edit", "excel_apply_spec")
#: The places a figure may have in the new file (anything else is dropped).
_PLACE_INTS = ("page", "line", "col", "paragraph", "table", "row")
_PLACE_STRS = ("sheet", "cell")
_ID_RX = re.compile(r"^src_[0-9a-f]{8,32}$")

#: Every read-change-write of a file beside a document is under this lock.
_LOCK = threading.Lock()


def sidecar_path(path: "str | Path") -> Path:
    """``<file>.sources.json`` beside ``path``."""
    return Path(str(path) + SIDECAR_SUFFIX)


# --------------------------------------------------------------------------- #
# what the call wrote
# --------------------------------------------------------------------------- #
def clean(value: Any) -> Any:
    """``value`` with every figure link a model wrote turned back into its
    words, in every string inside it (a document's text, a row's cells, a
    sheet's rows, an operation's new words, an option's text). Same shape
    back; a value with no link is returned as it is."""
    from .sources import has_figure_link, strip_model_links

    if isinstance(value, str):
        return strip_model_links(value) if has_figure_link(value) else value
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, tuple):
        return tuple(clean(v) for v in value)
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value


def _strings(value: Any, *, skip: "frozenset[str]" = frozenset()) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, (int, float)):
        yield repr(value) if isinstance(value, float) else str(value)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v, skip=skip)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in skip:
                continue
            yield from _strings(v, skip=skip)


def written_keys(value: Any, *, skip: "Iterable[str]" = ()) -> "set[str]":
    """The figures (as compared) in what a call wrote: every string and
    number inside ``value``, leaving out the keys named in ``skip`` (what an
    operation FINDS, never what it writes)."""
    out: set[str] = set()
    for text in _strings(value, skip=frozenset(skip)):
        if text:
            out.update(f.key for f in figures(text))
    return out


# --------------------------------------------------------------------------- #
# the new file's figures, and which of them link
# --------------------------------------------------------------------------- #
def figures_in_file(path: "str | Path") -> list:
    """Every figure of the file at ``path``, with its place in it, read by
    the same readers as any read (``[]`` for a file they cannot place)."""
    from .readers import extract_text
    from .sources import marks_for_output, source_map_for

    layout: dict[str, Any] = {}
    try:
        text = extract_text(path, layout=layout)
    except Exception:  # noqa: BLE001 — a file that cannot be read back links nothing
        log.info("could not read %s back for its figures", path, exc_info=True)
        return []
    smap = source_map_for(path, text, text, layout)
    return marks_for_output(text, smap) if smap else []


def _same_file(a: str, b: Path) -> bool:
    if not a:
        return False
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(str(b)))
    except (TypeError, ValueError):
        return False


def _clean_place(where: Any) -> "dict[str, Any]":
    out: dict[str, Any] = {}
    if not isinstance(where, dict):
        return out
    for k in _PLACE_INTS:
        v = where.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            out[k] = v
    for k in _PLACE_STRS:
        v = where.get(k)
        if isinstance(v, str) and v and len(v) <= 200:
            out[k] = v
    return out


def build(path: "str | Path", turn_marks: "list[dict]", keys: "set[str] | None", *,
          cells: "set[tuple[str, str]] | None" = None) -> "list[dict[str, Any]]":
    """The figures of the written file at ``path`` that link: each whose key
    the call wrote (``keys``) AND the turn has a record of (``turn_marks``,
    not counting a record of this very file), with its place in the new file
    and the record ids (at most :data:`sources.MAX_IDS_PER_LINK`). ``cells``
    (a workbook): only these ``(sheet, cell)`` the call wrote; ``keys`` None
    then means whatever those cells hold (a formula's result)."""
    from .sources import _places

    if keys is None and cells is None:
        return []
    target = Path(str(path))
    marks = [m for m in turn_marks if not _same_file(str(m.get("path") or ""), target)]
    by_key = _places(marks)
    want = set(by_key) if keys is None else {k for k in keys if k in by_key}
    if not want:
        return []
    out: list[dict[str, Any]] = []
    for m in figures_in_file(target):
        if m.key not in want:
            continue
        where = _clean_place(m.locator)
        if cells is not None and (str(where.get("sheet") or ""), str(where.get("cell") or "")) not in cells:
            continue
        out.append({"shown": m.shown, "key": m.key, "where": where, "ids": list(by_key[m.key])})
        if len(out) >= MAX_FIGURES:
            break
    return out


# --------------------------------------------------------------------------- #
# the file beside
# --------------------------------------------------------------------------- #
def _read(sc: Path) -> "dict[str, Any] | None":
    """The file beside, when it is ours and readable; else None."""
    try:
        if not sc.is_file() or sc.stat().st_size > MAX_SIDECAR_BYTES:
            return None
        data = json.loads(sc.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != SIDECAR_KIND:
        return None
    if not isinstance(data.get("written"), dict):
        data["written"] = {}
    return data


def _write(sc: Path, data: "dict[str, Any]") -> None:
    tmp = sc.with_name(f".{sc.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, sc)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def keep(ctx: Any, path: "str | Path", keys: "set[str] | None", *, writer: str,
         cells: "set[tuple[str, str]] | None" = None) -> "dict[str, Any] | None":
    """After ``writer`` wrote ``path``: the links of the figures it wrote,
    kept in the file beside it, for these bytes. None when nothing links
    (no turn record, no figure it wrote that the turn has a record of), in
    which case the file beside is left as it is (its entries are for other
    bytes and show nothing for these). Never raises: a link is never worth a
    failed write. Returns ``{"path": <the file beside, absolute>, "figures":
    n}``."""
    from .sources import SourceTurn, file_hash

    try:
        turn = getattr(ctx, "source_turn", None)
        if not isinstance(turn, SourceTurn) or (keys is not None and not keys) or (keys is None and not cells):
            return None
        marks, _reads = turn.snapshot()
        if not marks:
            return None
        target = Path(str(path)).resolve()
        found = build(target, marks, keys, cells=cells)
        if not found:
            return None
        sc = sidecar_path(target)
        with _LOCK:
            # The bytes are hashed under the lock, so two writes of one file
            # never keep one's links under the other's bytes.
            sha = file_hash(target)
            if not sha:
                return None
            data = _read(sc) if sc.exists() else None
            if sc.exists() and data is None:
                # A file of that name that is not ours: never written over.
                log.info("left %s as it is: it is not Iron Jarvis's", sc)
                return None
            data = data or {"kind": SIDECAR_KIND, "version": SIDECAR_VERSION, "written": {}}
            data["file"] = target.name
            written = dict(data.get("written") or {})
            written.pop(sha, None)
            written[sha] = {"made_by": str(writer), "at": _now(), "figures": found}
            if len(written) > MAX_VERSIONS:
                # Newest kept (insertion order is the order they were written).
                written = dict(list(written.items())[-MAX_VERSIONS:])
            data["written"] = written
            _write(sc, data)
        return {"path": str(sc), "figures": len(found)}
    except Exception:  # noqa: BLE001
        log.warning("could not keep the figure links of %s", path, exc_info=True)
        return None


def kept_words(kept: "dict[str, Any] | None") -> str:
    """The line a writer adds to its answer: how many figures link and the
    file beside's ABSOLUTE path (a tool that writes a file says where)."""
    if not kept:
        return ""
    n = int(kept.get("figures") or 0)
    words = "figure links to where they were read" if n != 1 else "figure link to where it was read"
    return f"\n{n} {words}, kept beside it in {kept.get('path')}"


def after_undo(path: "str | Path") -> None:
    """An Undo put ``path`` back (or took it away): the file beside keeps
    only the entry for the bytes there now, and goes when none is left or the
    file is gone. Only a file beside that is Iron Jarvis's. Never raises."""
    from .sources import file_hash

    try:
        target = Path(str(path))
        sc = sidecar_path(target)
        with _LOCK:
            data = _read(sc)
            if data is None:
                return
            sha = file_hash(target) if target.is_file() else ""
            entry = (data.get("written") or {}).get(sha) if sha else None
            if not entry:
                sc.unlink(missing_ok=True)
                return
            data["written"] = {sha: entry}
            _write(sc, data)
    except Exception:  # noqa: BLE001
        log.warning("could not tidy the figure links beside %s", path, exc_info=True)


def after_undo_of(undo: Any, ctx: Any) -> None:
    """:func:`after_undo` for the file a writer's Undo record names (its
    workspace-relative path, resolved as the Undo resolved it)."""
    try:
        from ..tools.base import safe_path
        from ..tools.undo import read_envelope

        rel = read_envelope(undo).get("path") if isinstance(undo, dict) else None
        if not rel:
            return
        after_undo(safe_path(ctx.workspace, str(rel)))
    except Exception:  # noqa: BLE001
        log.info("no figure links to tidy after an undo", exc_info=True)


# --------------------------------------------------------------------------- #
# what the page is given
# --------------------------------------------------------------------------- #
def _marks_by_id(engine: Any, ids: "list[str]") -> "dict[str, dict[str, Any]]":
    from .source_store import get_marks

    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        for m in get_marks(engine, chunk, cap=len(chunk)):
            out[str(m["id"])] = m
    return out


def links_for(engine: Any, path: "str | Path", *, sha: str = "") -> "list[dict[str, Any]]":
    """The links the page draws for the file at ``path`` as it is NOW:
    ``[{shown, key, where, ids}]``. Only the entry for the file's bytes now
    (``sha``, when the caller already hashed it); each id a record that
    still exists whose value is the figure's; the figure's own words key to
    that value. ``[]`` when there is nothing (no file beside, another
    version, a record gone with its chat). Never raises."""
    from .sources import MAX_IDS_PER_LINK, file_hash, mark_key

    try:
        target = Path(str(path))
        data = _read(sidecar_path(target))
        if data is None:
            return []
        now = sha or file_hash(target)
        entry = (data.get("written") or {}).get(now) if now else None
        if not isinstance(entry, dict):
            return []
        raw = [f for f in (entry.get("figures") or []) if isinstance(f, dict)][:MAX_FIGURES]
        ids = list(dict.fromkeys(
            str(i) for f in raw for i in (f.get("ids") or []) if isinstance(i, str) and _ID_RX.match(i)
        ))
        if not ids:
            return []
        found = _marks_by_id(engine, ids)
        out: list[dict[str, Any]] = []
        for f in raw:
            shown = str(f.get("shown") or "")
            key = str(f.get("key") or "")
            if not shown or not key or mark_key(shown) != key:
                continue
            good = [i for i in (f.get("ids") or [])
                    if isinstance(i, str) and i in found and str(found[i].get("key") or "") == key]
            if not good:
                continue
            out.append({"shown": shown, "key": key, "where": _clean_place(f.get("where")),
                        "ids": good[:MAX_IDS_PER_LINK]})
        return out
    except Exception:  # noqa: BLE001 — a preview never fails for its links
        log.warning("could not read the figure links beside %s", path, exc_info=True)
        return []


def link_lines(text: str, found: "list[dict[str, Any]]", *, first_line: int = 1) -> str:
    """``text`` (markdown or plain lines, its first line being line
    ``first_line`` of the file) with each linked figure on its own line
    written as ``[48,210](#source/<ids>)``, by the reply linker's own rules:
    never in code, a link, an address or a path. Only figures recorded at a
    line; any other figure is left as it is."""
    from .sources import _line_kinds, _link_line

    by_line: dict[int, dict[str, list[str]]] = {}
    for f in found:
        line = (f.get("where") or {}).get("line")
        if isinstance(line, int) and f.get("key") and f.get("ids"):
            by_line.setdefault(line, {})[str(f["key"])] = list(f["ids"])
    if not by_line or not text:
        return text
    lines = text.split("\n")
    kinds = _line_kinds(lines)
    for i, kind in enumerate(kinds):
        want = by_line.get(first_line + i)
        if want and kind == "prose":
            lines[i] = _link_line(lines[i], want, None, False)
    return "\n".join(lines)


__all__ = [
    "MAX_FIGURES", "MAX_SIDECAR_BYTES", "MAX_VERSIONS", "SIDECAR_KIND", "SIDECAR_SUFFIX", "WRITERS",
    "after_undo", "after_undo_of", "build", "clean", "figures_in_file", "keep", "kept_words",
    "link_lines", "links_for", "sidecar_path", "written_keys",
]
