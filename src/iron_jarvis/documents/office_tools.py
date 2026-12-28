"""The office capability tools: edit a Word file, compare two documents, read
and fill PDF forms.

Each one follows this package's existing discipline rather than inventing its
own: sources are READ from anywhere through ``fs_read_ok``, outputs are WRITTEN
only inside the session workspace through ``safe_path``, every write is TX-01
undoable and reports the ABSOLUTE path it wrote (the v1.153.2 rule — a
workspace-relative name is a bare filename in the workspace root and the model
relays it verbatim), and every blocking step runs off the event loop.

The engines live beside this module (``docx_edit``, ``compare``, ``pdf_forms``);
this file is the agent-facing surface only.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from pathlib import Path
from typing import Any

from ..core.fs_policy import fs_read_ok
from ..tools.base import (
    Reversibility,
    RiskClass,
    Tool,
    ToolContext,
    ToolResult,
    marks_its_failures,
    own_words,
    refused,
    safe_path,
    said_apart,
    unwritable_workspace_error,
)
from ..tools.undo import make_file_descriptor, revert_workspace_file, sha256_bytes
from . import doc_links as _doc_links
from .tools import (
    _resolve_read_path,
    _wall_check_full_file,
    _wall_check_path,
    _wall_check_text,
)

log = logging.getLogger(__name__)

#: H-31 (B2): the copy a call chose for itself when it named none, by the
#: call's own arguments object (the registry hands ``capture_undo`` and
#: ``execute`` the same one, the H-16 rule), so the Undo it keeps and the
#: file it writes are one file even when another copy appears in between.
_CHOSEN: "dict[int, tuple[dict[str, Any], Path]]" = {}
_CHOSEN_MAX = 64
_CHOSEN_LOCK = threading.Lock()

#: The most copies of one original a folder holds by these names
#: ("Deck (edited).pptx", "Deck (edited 2).pptx", …) before a call must name
#: its own.
COPIES_MAX = 999


class NoFreeCopyName(PermissionError):
    """Every copy name of an original is taken (:data:`COPIES_MAX`)."""


def _free_copy(workspace: Path, stem: str, label: str, suffix: str) -> Path:
    """H-31 (B2): ``<stem> (<label>)<suffix>`` in the chat's folder or, when a
    file has that name already, ``<stem> (<label> 2)<suffix>``, 3, …: a second
    change to the same original never writes over the first copy. BLOCKING
    (stats)."""
    for n in range(1, COPIES_MAX + 1):
        name = f"{stem} ({label}){suffix}" if n == 1 else f"{stem} ({label} {n}){suffix}"
        target = safe_path(workspace, name)
        if not target.exists():
            return target
    raise NoFreeCopyName(
        f"this folder already holds {COPIES_MAX} copies of {stem}{suffix}; name the new copy with output"
    )


def _own_copy(args: dict[str, Any], workspace: Path, stem: str, label: str, suffix: str) -> Path:
    """The copy THIS call writes when it names none: the one chosen when its
    Undo was kept (:data:`_CHOSEN`), else the first free name, kept for it."""
    with _CHOSEN_LOCK:
        kept = _CHOSEN.get(id(args))
    if kept is not None and kept[0] is args:
        return kept[1]
    target = _free_copy(workspace, stem, label, suffix)
    with _CHOSEN_LOCK:
        while len(_CHOSEN) >= _CHOSEN_MAX:
            _CHOSEN.pop(next(iter(_CHOSEN)))
        _CHOSEN[id(args)] = (args, target)
    return target


def _appeared(args: dict[str, Any], target: Path) -> "ToolResult | None":
    """H-31 (B2): a copy name chosen as FREE (no ``output``, not in place)
    that a file took meanwhile is never written over: its Undo was kept as
    "take the new copy away", which would take that file away too. BLOCKING
    (a stat)."""
    if (str(args.get("output") or "").strip() or args.get("in_place") or args.get("scope_blocks")
            or not target.exists()):
        return None
    return ToolResult(ok=False, error=(
        f"{target.name} appeared in the folder while this change was being prepared, so it was not "
        "written over and nothing was changed. Ask again"
    ))


def _forget_copy(args: dict[str, Any]) -> None:
    """The call is over: its chosen copy is not kept any longer."""
    with _CHOSEN_LOCK:
        kept = _CHOSEN.get(id(args))
        if kept is not None and kept[0] is args:
            _CHOSEN.pop(id(args), None)


def _replaced_words(args: dict[str, Any], target: Path, existed: bool) -> str:
    """H-31 (B2): the line a reply adds when the copy the call NAMED was
    already there: said plainly, with the way back."""
    if not existed or bool(args.get("in_place")) or not str(args.get("output") or "").strip():
        return ""
    return f"\nIt replaced the earlier {target.name}; Undo brings that back."


def _failed_unexpectedly(what: str, exc: BaseException) -> ToolResult:
    """H-31 (B3): a failure no rule foresaw, said without the library's own
    words (a class name, an in-memory file, the parser's text); the detail
    goes to the log."""
    log.warning("%s failed unexpectedly: %s: %s", what, type(exc).__name__, exc)
    return ToolResult(ok=False, error=f"{what} could not be changed because of an unexpected problem, "
                                      "so nothing was changed")


#: What a ``docx_edit`` operation FINDS or names, never what it writes: a
#: figure there is not one the call wrote (idea 30-c), and a figure link
#: there is left as it is (it must match the file's own text).
_FINDS = frozenset({"op", "find", "anchor", "block", "table", "row", "column", "part", "section",
                    "count", "match_case", "style"})


#: What a ``pptx_edit`` operation FINDS or names (32-c review 4): its
#: ``find``, the ``slide``, ``shape`` and table cell it names, and the words it
#: ``expect``s there must still match the deck, so only what it writes
#: (``replace``, ``text``, ``value``) is cleaned.
_DECK_FINDS = frozenset({"op", "find", "slide", "shape", "expect", "table", "row", "column", "count",
                         "match_case"})


def _written_operations(operations: "list[dict[str, Any]]",
                        finds: "frozenset[str]" = _FINDS) -> "list[dict[str, Any]]":
    """Idea 30-c (D-30.2): each operation with any figure link a model put in
    the words it WRITES turned back into those words (what it finds, *finds*,
    is left alone: it must match the file). BLOCKING: on the worker thread."""
    return [{k: (v if k in finds else _doc_links.clean(v)) for k, v in op.items()} for op in operations]


def _rel(target: Path, ctx: ToolContext) -> str:
    try:
        return str(target.resolve().relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
    except ValueError:  # in_place on a file the workspace holds by another route
        return str(target)


async def _capture_output_undo(target: Path, rel: str, ctx: ToolContext) -> "dict[str, Any] | None":
    """The inverse of writing *target*: restore its prior bytes, or delete it.

    One hop for the whole hook — the read, the sha256 AND the pre-image spill
    all block (``documents/tools.WriteDocumentTool.capture_undo``'s note)."""

    def _capture() -> "dict[str, Any] | None":
        if target.is_file():
            try:
                prior = target.read_bytes()
            except OSError:
                return None
            return make_file_descriptor(
                ctx.config.home, kind="file_restore", path=rel, mode="raw",
                prior_bytes=prior, pre_sha256=sha256_bytes(prior),
            )
        return make_file_descriptor(ctx.config.home, kind="file_delete", path=rel, mode="raw")

    return await asyncio.to_thread(_capture)


@marks_its_failures
class DocxEditTool(Tool):
    name = "docx_edit"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('output',)
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior bytes / created file
    risk_class = RiskClass.PAGE_ACTION
    #: H-31 (B1): its answers can quote the document (a paragraph outside the
    #: selected part, a style's name), so they are fenced and scanned as data
    #: in both chat lanes and in agent runs; every failure it gives is marked
    #: (``quoting_content``) so the chat lanes fence that too.
    returns_untrusted_content = True
    #: H-31 (review 10): its answers say apart its own words and the call's
    #: (``tools.base.own_words``) from what it read from the file; declared
    #: here, in code, so the registry keeps that mark and the fence reads it.
    marks_own_words = True
    description = (
        "Edit an EXISTING Word document while keeping how it looks — its "
        "letterhead, fonts, styles, headers, footers and numbering all stay as "
        "they are (write_document would retype the file and lose them). "
        "Operations: `replace` (swap exact text; formatting kept even when the "
        "text is split across runs), `set_cell` (one table cell, 1-based table/"
        "row/column), `insert_after` (new paragraph(s) after the paragraph "
        "containing `anchor`), `set_header_footer`. Saves a copy named "
        "'<name> (edited).docx' (or '(edited 2)', … when that is taken) in the workspace unless `in_place` is true, "
        "which is allowed only for a document already in the workspace. If any "
        "`replace` finds nothing the whole call FAILS and no file is written — "
        "never report such a call as done. Undoable. "
        "A part the user SELECTED on the canvas beside the chat is changed with "
        "`scope_blocks` (the selected block ids, e.g. [\"t:1\"]) and "
        "`replace_block` (that block rebuilt from markdown in its own look); the "
        "file is then changed in place, everything outside those blocks is proven "
        "unchanged by code (or nothing is written), and a version is kept. This "
        "also works for a markdown (.md) file."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The .docx to edit (absolute or workspace-relative)."},
            "operations": {
                "type": "array",
                "description": (
                    "In order. {op:'replace', find, replace, count?('all'|n), "
                    "match_case?} | {op:'set_cell', table, row, column, value} | "
                    "{op:'insert_after', anchor, text, style?} | "
                    "{op:'set_header_footer', part:'header'|'footer', text, section?} | "
                    "{op:'replace_block', block:'t:1', markdown} (the block rebuilt "
                    "from markdown: paragraphs, # headings, - items, | tables |; "
                    "empty markdown removes it)"
                ),
                "items": {"type": "object"},
            },
            "scope_blocks": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "The block ids the user selected on the canvas (p:3, t:1, l:4-9). "
                    "Only these may change; the file is changed in place."
                ),
            },
            "base_sha256": {
                "type": "string",
                "description": "The file's sha256 the selection was made on (given with the selection).",
            },
            "output": {
                "type": "string",
                "description": "Optional workspace-relative name for the edited copy.",
            },
            "in_place": {
                "type": "boolean",
                "description": "Overwrite the document itself (workspace files only).",
            },
        },
        "required": ["path", "operations"],
    }

    def _paths(self, args: dict[str, Any], ctx: ToolContext) -> tuple[Path, Path]:
        source = _resolve_read_path(str(args.get("path") or ""), ctx)
        workspace = Path(ctx.workspace)
        # Idea 34-a: a change to the part selected on the canvas changes the
        # file on the canvas itself, never a copy beside it.
        if bool(args.get("in_place")) or bool(args.get("scope_blocks")):
            return source, safe_path(workspace, str(source))
        wanted = str(args.get("output") or "").strip()
        if wanted:
            return source, safe_path(workspace, wanted)
        # H-31 (B2): never over an earlier copy of the same original.
        return source, _own_copy(args, workspace, source.stem, "edited", ".docx")

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        from .tools import _wall_check_existing_target, _wall_check_path

        try:
            source, target = await asyncio.to_thread(self._paths, args, ctx)
        except Exception:  # noqa: BLE001 — execute reports the real reason
            return None
        ws_ok, _ = await asyncio.to_thread(_wall_check_path, source, ctx)
        wt_ok, _ = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
        if not ws_ok or not wt_ok:
            return None
        return await _capture_output_undo(target, _rel(target, ctx), ctx)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        res = await revert_workspace_file(undo, ctx)
        if res.ok:
            # Idea 30-c: the figure links beside the file follow the Undo.
            await asyncio.to_thread(_doc_links.after_undo_of, undo, ctx)
        return res

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """H-31: the copy chosen for this call let go (every failure is
        marked by ``marks_its_failures``: the chat lanes fence it)."""
        try:
            return await self._execute(args, ctx)
        finally:
            _forget_copy(args)

    async def _execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .docx_edit import DocxEditError, edit_docx

        raw = args.get("operations")
        # Idea 30-c: cleaned on the worker (every string of every operation).
        operations = await asyncio.to_thread(
            _written_operations, [op for op in (raw or []) if isinstance(op, dict)])
        if not operations:
            return ToolResult(ok=False, error="pass at least one operation (replace, set_cell, insert_after, set_header_footer)")
        try:
            source, target = await asyncio.to_thread(self._paths, args, ctx)
        except NoFreeCopyName as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError:
            if args.get("scope_blocks"):
                return ToolResult(ok=False, error=(
                    "a selected part can only be changed in a document in this conversation's "
                    "folder, and this one is not, so nothing was changed. Open the folder that "
                    "holds it for this chat, or ask for a changed copy instead"
                ))
            return ToolResult(
                ok=False,
                error=(
                    "the document itself can be changed only when it is already in this "
                    "conversation's folder — an edited copy can be saved there instead"
                ) if args.get("in_place") else "the edited copy can be saved only in this conversation's folder",
            )
        except Exception as exc:  # noqa: BLE001
            return _failed_unexpectedly(str(args.get("path") or "the document"), exc)
        allowed, reason = fs_read_ok(source)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        from .tools import _wall_check_existing_target, _wall_check_full_file, _wall_check_path

        w_ok, w_err = await asyncio.to_thread(_wall_check_path, source, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        wt_ok, wt_err = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
        if not wt_ok:
            return ToolResult(ok=False, error=wt_err)
        if not source.is_file():
            return ToolResult(ok=False, error=f"no such document: {args.get('path')}")
        wf_ok, wf_err = await asyncio.to_thread(_wall_check_full_file, source, ctx)
        if not wf_ok:
            return ToolResult(ok=False, error=wf_err)
        if args.get("scope_blocks"):
            return await self._scoped(args, ctx, source, target, operations)
        if source.suffix.lower() != ".docx":
            extra = (
                " — convert it to .docx first with convert_document"
                if source.suffix.lower() == ".doc" else ""
            )
            return ToolResult(ok=False, error=f"only a Word document (.docx) is changed here, not "
                                              f"{source.suffix or source.name}{extra}")
        if target.suffix.lower() != ".docx":
            return ToolResult(ok=False, error="the copy's name must end in .docx")
        taken = await asyncio.to_thread(_appeared, args, target)
        if taken is not None:
            return taken
        existed = target.is_file()
        links: dict[str, Any] = {}

        def _edit() -> "list[str]":
            # Idea 30-c: what the file held where a figure may sit, read
            # just before the edit (only when a figure it writes has a
            # record), so only a place the edit makes is linked.
            self._before(ctx, source, operations, links)
            return edit_docx(source, target, operations)

        try:
            lines = await asyncio.to_thread(_edit)
        except DocxEditError as exc:
            return refused(exc)
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        except Exception as exc:  # noqa: BLE001 — a real file must never crash the runtime
            return _failed_unexpectedly(source.name, exc)
        abs_path = str(target.resolve())
        kept = await self._keep_links(ctx, target, links)
        # H-31 (review 9): every word of this answer is the tool's or the
        # call's own (what it replaced, set or inserted, by the call's own
        # words and numbers; the copy's path): none is fenced or scanned.
        own = (f"edited {source.name}: " + "; ".join(lines) + f"\nSaved to: {abs_path}"
               + _replaced_words(args, target, existed) + _doc_links.kept_words(kept))
        return own_words(ToolResult(
            ok=True,
            output=own,
            data={"path": _rel(target, ctx), "abs_path": abs_path, "source": str(source), "applied": lines,
                  **({"figure_links": kept} if kept else {})},
            created_paths=None if existed else [abs_path],
        ), own)

    @staticmethod
    def _before(ctx: ToolContext, source: Path, operations: "list[dict[str, Any]]",
                links: "dict[str, Any]") -> None:
        """Idea 30-c, on the worker just before the edit: the figures the
        operations write that the turn has a record of (``keys``) and, when
        there are any, what the file holds where a figure may sit
        (``before``). Never raises: a link is never worth a failed edit."""
        try:
            keys = _doc_links.linkable_keys(ctx, operations, skip=_FINDS)
            links["keys"] = keys
            links["before"] = _doc_links.place_texts(source) if keys else None
        except Exception:  # noqa: BLE001
            links["keys"] = set()

    async def _keep_links(self, ctx: ToolContext, target: Path,
                          links: "dict[str, Any]") -> "dict[str, Any] | None":
        """Idea 30-c: the figures the operations wrote that the turn read keep
        their links beside the file, only in the places the edit made (off the
        loop; never fails the edit)."""
        keys = links.get("keys") or set()
        if not keys:
            return None
        return await asyncio.to_thread(
            _doc_links.keep, ctx, target, keys, writer=self.name, before=links.get("before"))

    async def _scoped(
        self, args: dict[str, Any], ctx: ToolContext, source: Path, target: Path,
        operations: "list[dict[str, Any]]",
    ) -> ToolResult:
        """Idea 34-a: change ONLY the blocks the user selected on the canvas,
        in place, proven by code; keep a version before and after."""
        from . import versions
        from .block_edit import ScopeError, clean_scope, edit_markdown
        from .blocks import file_sha256
        from .docx_edit import DocxEditError, edit_docx

        try:
            scope = clean_scope(args.get("scope_blocks"))
        except ScopeError as exc:
            return ToolResult(ok=False, error=str(exc))
        suffix = source.suffix.lower()
        if suffix not in (".docx", ".md", ".markdown"):
            return ToolResult(
                ok=False,
                error=(
                    "a selected part can be changed in a Word document or a markdown "
                    f"file, not {suffix or source.name}"
                ),
            )
        base = str(args.get("base_sha256") or "").strip().lower()
        engine = ctx.engine
        home = ctx.config.home
        links: dict[str, Any] = {}

        def _run() -> "tuple[list[str], Any]":
            # 34-b: checked and written under the file's one lock, which what
            # the user types on the canvas and a restore take too; a Word
            # document Word has open is changed there, never here.
            with versions.file_lock(target):
                if suffix == ".docx" and versions.open_in_word(source):
                    raise ScopeError(
                        "this document is open in Word, so nothing was changed here. Change it "
                        "there (word_live_edit changes the open document), or close it in Word first"
                    )
                if base and file_sha256(source) != base:
                    raise ScopeError(
                        "the file changed after the part was selected, so nothing was changed. "
                        "Open it again on the canvas and select the part"
                    )
                # The file as it is now is kept first (as yours), so the change
                # can be stepped back from on the canvas. 34-b review: like
                # typing and a restore, a change is never written over a state
                # kept nowhere.
                if (
                    versions.keep_current(engine, home, source) is None
                    and versions._lock_key(source) == versions._lock_key(target)
                ):
                    raise ScopeError(
                        "the file as it is now could not be kept as a version first, so nothing "
                        "was changed"
                    )
                # Idea 30-c: what it held where a figure may sit, just before
                # the edit, under the same lock.
                self._before(ctx, source, operations, links)
                if suffix == ".docx":
                    done = edit_docx(source, target, operations, scope_blocks=scope)
                else:
                    done = edit_markdown(source, target, operations, scope)
                row = versions.record(
                    engine, home, target, target.read_bytes(), made_by="jarvis",
                    turn_id=getattr(ctx, "turn_id", "") or "", words="; ".join(done),
                )
                return done, row

        try:
            lines, row = await asyncio.to_thread(_run)
        except (ScopeError, DocxEditError) as exc:
            return refused(exc)
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        except Exception as exc:  # noqa: BLE001 — a real file must never crash the runtime
            return _failed_unexpectedly(source.name, exc)
        abs_path = str(target.resolve())
        kept = await self._keep_links(ctx, target, links)
        try:
            await ctx.event_bus.publish(
                "document.version", {"path": abs_path, "n": getattr(row, "n", 0)},
            )
        except Exception:  # noqa: BLE001 — the canvas also reads it when it opens
            pass
        version_words = f" Kept as version {row.n}." if row is not None else " No version could be kept."
        # H-31 (review 9): the call's own words and numbers, the block ids it
        # was given and the path: none is fenced or scanned.
        own = (
            f"changed only {', '.join(scope)} in {source.name}: " + "; ".join(lines)
            + f". Everything else in the file is unchanged.{version_words}\nSaved to: {abs_path}"
            + _doc_links.kept_words(kept)
        )
        return own_words(ToolResult(
            ok=True,
            output=own,
            data={
                "path": _rel(target, ctx), "abs_path": abs_path, "source": str(source),
                "applied": lines, "scope_blocks": scope,
                "version": getattr(row, "n", None),
                **({"figure_links": kept} if kept else {}),
            },
        ), own)


#: Idea 32-c: what each ``pptx_edit`` call's Undo saw of the file it writes,
#: by the call's own arguments object (the registry hands ``capture_undo``
#: and ``execute`` the same one, the H-16 rule). The write checks, under the
#: file's one lock, that the file is still what Undo will put back.
_PPTX_SEEN: "dict[int, tuple[dict[str, Any], str, str]]" = {}
_PPTX_SEEN_MAX = 64
_PPTX_SEEN_LOCK = threading.Lock()


#: What a call's Undo "saw" of a target over ``pptx_edit.MAX_BYTES``: it was
#: not read (no Undo kept), and the write refuses that target, or one that
#: changed since.
_PPTX_OVER = "not read: over the size limit"


def _file_sha(path: Path) -> str:
    """The file's sha256, or "" when there is no file, read a piece at a
    time (a deck is never held whole to be hashed)."""
    try:
        if not path.is_file():
            return ""
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return "?"


@marks_its_failures
class PptxEditTool(Tool):
    """Idea 32-c: change the words of a SAVED deck and keep its look."""

    name = "pptx_edit"
    workspace_paths = ('output',)
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior bytes / created file
    risk_class = RiskClass.PAGE_ACTION
    #: H-31 (B1): its answers quote the deck (a shape's name, read from the
    #: file, in what it set and in the list a refusal gives), so they are
    #: fenced and scanned as data in both chat lanes and in agent runs; every
    #: failure it gives is marked (``quoting_content``) so the chat lanes
    #: fence that too.
    returns_untrusted_content = True
    #: H-31 (review 10): its answers say apart its own words and the call's
    #: (``tools.base.own_words``) from what it read from the file; declared
    #: here, in code, so the registry keeps that mark and the fence reads it.
    marks_own_words = True
    description = (
        "Edit a SAVED PowerPoint deck (.pptx) while keeping how it looks: its theme, "
        "layouts, master and pictures are kept byte for byte (write_document would "
        "retype the deck and lose them). Operations: `replace` (swap exact text on "
        "every slide and in its speaker notes, or only on one `slide`; formatting kept "
        "even when the text is split across runs), `set_text` (one shape's words: "
        "`slide` plus `shape`, its name or \"title\", and/or `expect`, its words now), "
        "`set_cell` (one table cell: slide, table, row, column, 1-based), `set_notes` "
        "(a slide's speaker notes, when it has some). Read one slide first with "
        "read_document and page_range (\"3\" is slide 3). Saves a copy named "
        "'<name> (edited).pptx' (or '(edited 2)', … when that is taken) in the workspace unless `in_place` is "
        "true, which is "
        "allowed only for a deck already in the workspace. If any operation finds "
        "nothing the whole call FAILS and no file is written: never report such a call "
        "as done. Undoable. Slides are not added, copied, moved or removed here; a deck "
        "OPEN in PowerPoint is changed there with slides_live_edit (this tool changes "
        "the file as last saved)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The .pptx to edit (absolute or workspace-relative)."},
            "operations": {
                "type": "array",
                "description": (
                    "In order. {op:'replace', find, replace, slide?, count?('all'|n), "
                    "match_case?} | {op:'set_text', slide, shape?, expect?, text} | "
                    "{op:'set_cell', slide, table?, row, column, value} | "
                    "{op:'set_notes', slide, text}. Slides are numbered from 1 as "
                    "read_document's page_range numbers them; a new line in text is a "
                    "new paragraph."
                ),
                "items": {"type": "object"},
            },
            "output": {
                "type": "string",
                "description": "Optional workspace-relative name for the edited copy.",
            },
            "in_place": {
                "type": "boolean",
                "description": "Overwrite the deck itself (workspace files only).",
            },
        },
        "required": ["path", "operations"],
    }

    def _paths(self, args: dict[str, Any], ctx: ToolContext) -> tuple[Path, Path]:
        source = _resolve_read_path(str(args.get("path") or ""), ctx)
        workspace = Path(ctx.workspace)
        if bool(args.get("in_place")):
            return source, safe_path(workspace, str(source))
        wanted = str(args.get("output") or "").strip()
        if wanted:
            return source, safe_path(workspace, wanted)
        # H-31 (B2): never over an earlier copy of the same original.
        return source, _own_copy(args, workspace, source.stem, "edited", ".pptx")

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        from .pptx_edit import too_big
        from .tools import _wall_check_existing_target, _wall_check_path

        try:
            source, target = await asyncio.to_thread(self._paths, args, ctx)
        except Exception:  # noqa: BLE001 — execute reports the real reason
            return None
        ws_ok, _ = await asyncio.to_thread(_wall_check_path, source, ctx)
        wt_ok, _ = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
        if not ws_ok or not wt_ok:
            return None
        if too_big(target):
            # Never read whole to keep an Undo: the write refuses this target
            # (and one that shrank meanwhile, as changed), so nothing is
            # written that an Undo would need.
            self._keep_seen(args, target, _PPTX_OVER)
            return None
        undo = await _capture_output_undo(target, _rel(target, ctx), ctx)
        if undo is not None:
            # What this Undo will put back: the write refuses if the file is
            # no longer that by the time it runs (a change made in between
            # would otherwise be lost by an Undo of this one).
            seen = undo.get("pre_sha256") if undo.get("kind") == "file_restore" else ""
            self._keep_seen(args, target, str(seen or ""))
        return undo

    @staticmethod
    def _keep_seen(args: dict[str, Any], target: Path, seen: str) -> None:
        with _PPTX_SEEN_LOCK:
            while len(_PPTX_SEEN) >= _PPTX_SEEN_MAX:
                _PPTX_SEEN.pop(next(iter(_PPTX_SEEN)))
            _PPTX_SEEN[id(args)] = (args, str(target), seen)

    @staticmethod
    def _take_seen(args: dict[str, Any], target: Path) -> "str | None":
        """What the Undo captured for THIS call saw of *target* ("" = no file),
        or None when no capture was made for it."""
        with _PPTX_SEEN_LOCK:
            kept = _PPTX_SEEN.pop(id(args), None)
        if kept is None or kept[0] is not args or kept[1] != str(target):
            return None
        return kept[2]

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """H-31: the copy chosen for this call let go (every failure is
        marked by ``marks_its_failures``: the chat lanes fence it)."""
        try:
            return await self._execute(args, ctx)
        finally:
            _forget_copy(args)

    async def _execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import versions
        from .office_live import deck_has_open
        from .pptx_edit import SUFFIXES, PptxEditError, edit_pptx, too_big

        operations = [op for op in (args.get("operations") or []) if isinstance(op, dict)]
        if not operations:
            return ToolResult(ok=False, error="pass at least one operation (replace, set_text, set_cell, set_notes)")
        try:
            source, target = await asyncio.to_thread(self._paths, args, ctx)
        except NoFreeCopyName as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError:
            return ToolResult(
                ok=False,
                error=(
                    "the deck itself can be changed only when it is already in this conversation's "
                    "folder — an edited copy can be saved there instead"
                ) if args.get("in_place") else "the edited copy can be saved only in this conversation's folder",
            )
        except Exception as exc:  # noqa: BLE001
            return _failed_unexpectedly(str(args.get("path") or "the deck"), exc)
        allowed, reason = fs_read_ok(source)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        from .tools import _wall_check_existing_target, _wall_check_full_file, _wall_check_path

        w_ok, w_err = await asyncio.to_thread(_wall_check_path, source, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        wt_ok, wt_err = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
        if not wt_ok:
            return ToolResult(ok=False, error=wt_err)
        if not source.is_file():
            return ToolResult(ok=False, error=f"no such deck: {args.get('path')}")
        if source.suffix.lower() not in SUFFIXES:
            extra = (
                " — convert it to .pptx first with convert_document"
                if source.suffix.lower() in (".ppt", ".odp") else
                " (a deck with macros, a template or a slide show is not changed here)"
                if source.suffix.lower() in (".pptm", ".potx", ".potm", ".ppsx", ".ppsm") else ""
            )
            return ToolResult(ok=False, error=f"only a PowerPoint deck saved as .pptx is changed here, not "
                                              f"{source.suffix or source.name}{extra}")
        wf_ok, wf_err = await asyncio.to_thread(_wall_check_full_file, source, ctx)
        if not wf_ok:
            return ToolResult(ok=False, error=wf_err)
        if target.suffix.lower() != ".pptx":
            # A deck's bytes under another kind's name would open as nothing.
            return ToolResult(ok=False, error="the copy's name must end in .pptx")
        taken = await asyncio.to_thread(_appeared, args, target)
        if taken is not None:
            return taken
        seen = self._take_seen(args, target)

        def _edit() -> "tuple[list[str], bool, bool]":
            # A figure link a model put in the words an operation writes goes
            # in as its words (the 30-c rule: a written file keeps none in it).
            written = _written_operations(operations, _DECK_FINDS)
            # The check and the write under the file's ONE lock (the canvas's
            # writers take it too), so nothing writes the deck in between.
            with versions.file_lock(target):
                open_now = deck_has_open(source)
                if open_now and versions._lock_key(source) == versions._lock_key(target):
                    raise PptxEditError(
                        f"{source.name} is open in PowerPoint, so nothing was changed here. Change it there "
                        "(slides_live_edit changes the open deck), or close it in PowerPoint first"
                    )
                if versions._lock_key(source) != versions._lock_key(target) and deck_has_open(target):
                    # The copy's own name is open in PowerPoint (an earlier
                    # copy, say): never written over under it.
                    raise PptxEditError(
                        f"{target.name} is open in PowerPoint, so it was not written over and nothing was "
                        "changed. Close it there, or give the copy another name"
                    )
                over = too_big(target)
                if over:
                    # Its Undo was never read whole (capture_undo), so it is
                    # never written over.
                    raise PptxEditError(
                        f"{over} — nothing was changed" if versions._lock_key(source) == versions._lock_key(target)
                        else f"{over}, so it was not written over and nothing was changed. Give the copy another name"
                    )
                if seen is not None and _file_sha(target) != seen:
                    raise PptxEditError(
                        f"{target.name} changed while this change was being prepared, so nothing was changed. "
                        "Read it again and ask once more"
                    )
                existed = target.is_file()
                return edit_pptx(source, target, written), open_now, existed

        try:
            lines, open_now, existed = await asyncio.to_thread(_edit)
        except PptxEditError as exc:
            return refused(exc)
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        except Exception as exc:  # noqa: BLE001 — a real file must never crash the runtime
            return _failed_unexpectedly(source.name, exc)
        from .pptx_edit import own_of, read_of

        abs_path = str(target.resolve())
        note = (
            f"\nNote: {source.name} is open in PowerPoint; this copy was made from the file as last saved, "
            "so changes not saved there are not in it."
        ) if open_now else ""
        # H-31 (review 9): what was done, where, the words the call asked for
        # and the copy's absolute path are the tool's and the call's own,
        # said first and never fenced, scanned or withheld; the shapes' names
        # read from the deck come after, apart, and only they are data.
        own = (f"edited {source.name}: " + "; ".join(own_of(line) for line in lines)
               + ". Its theme, layouts, master and pictures are unchanged."
               + f"\nSaved to: {abs_path}" + _replaced_words(args, target, existed) + note)
        named = [f"operation {k}: {read_of(line)}" for k, line in enumerate(lines, 1) if read_of(line)]
        read = ("The shapes whose words were set, by the deck's own names: " + "; ".join(named)) if named else ""
        return own_words(ToolResult(
            ok=True,
            output=said_apart(own, read),
            data={"path": _rel(target, ctx), "abs_path": abs_path, "source": str(source),
                  "applied": [str(line) for line in lines]},
            created_paths=None if existed else [abs_path],
        ), own)


@marks_its_failures
class CompareDocumentsTool(Tool):
    name = "compare_documents"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True  # both documents are third-party content
    description = (
        "Compare TWO documents and report exactly what differs — never from "
        "memory. Spreadsheets (.xlsx/.xls/.csv) are compared cell by cell per "
        "sheet; pass `label_column` (a header name or column letter) to match "
        "rows by their label so an inserted row does not read as everything "
        "changing. Other documents are compared paragraph by paragraph, with a "
        "table of the numbers that moved. `mode` overrides the choice: text, "
        "cells or figures. Reads only — write the report with write_document if "
        "the user wants it saved."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path_a": {"type": "string", "description": "The first (earlier) document."},
            "path_b": {"type": "string", "description": "The second (later) document."},
            "mode": {"type": "string", "enum": ["auto", "text", "cells", "figures"]},
            "label_column": {
                "type": "string",
                "description": "Spreadsheets: header name, column letter or 1-based index to match rows on.",
            },
        },
        "required": ["path_a", "path_b"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .compare import CompareError, compare_documents, render_report
        from .excel_tools import _excel_wall_check_workbook

        raw_pairs = [(key, args.get(key)) for key in ("path_a", "path_b")]
        paths = [_resolve_read_path(str(raw or ""), ctx) for _key, raw in raw_pairs]

        def _preflight_inputs() -> tuple[bool, str]:
            for (_key, raw), p in zip(raw_pairs, paths):
                allowed, reason = fs_read_ok(p)
                if not allowed:
                    return False, reason
                # C4-A9 (P2): Run Client Wall path check BEFORE p.is_file() so
                # client folders cannot be probed as a file-existence oracle.
                w_ok, w_err = _wall_check_path(p, ctx)
                if not w_ok:
                    return False, w_err
                if not p.is_file():
                    return False, f"no such document: {raw}"
                if p.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
                    c_ok, c_err = _excel_wall_check_workbook(p, ctx)
                else:
                    c_ok, c_err = _wall_check_full_file(p, ctx)
                if not c_ok:
                    return False, c_err
            return True, ""

        wall_ok, wall_err = await asyncio.to_thread(_preflight_inputs)
        if not wall_ok:
            return ToolResult(ok=False, error=wall_err)
        try:
            result = await asyncio.to_thread(
                compare_documents, paths[0], paths[1],
                str(args.get("mode") or "auto"),
                str(args.get("label_column") or "") or None,
            )
        except CompareError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        report = render_report(result)
        rep_ok, rep_err = await asyncio.to_thread(_wall_check_text, paths[0], report, ctx)
        if not rep_ok:
            return ToolResult(ok=False, error=rep_err)
        return ToolResult(ok=True, output=report, data=result)


@marks_its_failures
class PdfFormFieldsTool(Tool):
    name = "pdf_form_fields"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True
    description = (
        "List the fillable fields of a PDF form (W-9, 8879, an application): "
        "each field's name, type, current value and, where the form defines "
        "them, the allowed options. Read-only — pdf_form_fill does the filling. "
        "A PDF with no fields is a flat page and says so."
    )
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .pdf_forms import FormError, list_fields

        raw_path = args.get("path")
        path = _resolve_read_path(str(raw_path or ""), ctx)

        def _preflight_pdf() -> tuple[bool, str]:
            allowed, reason = fs_read_ok(path)
            if not allowed:
                return False, reason
            # C4-A9 (P2): Check Client Wall BEFORE path.is_file() (off the loop).
            w_ok, w_err = _wall_check_path(path, ctx)
            if not w_ok:
                return False, w_err
            if not path.is_file():
                return False, f"no such file: {raw_path}"
            return _wall_check_full_file(path, ctx)

        wall_ok, wall_err = await asyncio.to_thread(_preflight_pdf)
        if not wall_ok:
            return ToolResult(ok=False, error=wall_err)
        try:
            fields = await asyncio.to_thread(list_fields, path)
        except FormError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        if not fields:
            return ToolResult(
                ok=True,
                output=(
                    f"{path.name} has no fillable form fields — it is a flat PDF. "
                    "Nothing can be typed into it; fill it in a PDF editor, or ask "
                    "for the answers as a list."
                ),
                data={"path": str(path), "fields": []},
            )
        lines = [f"{len(fields)} field(s) in {path.name}:"]
        for f in fields:
            opts = f" [{', '.join(f['options'])}]" if f.get("options") else ""
            value = f" = {f['value']}" if f.get("value") else ""
            lines.append(f"- {f['name']} ({f['type']}){opts}{value}")
        rendered = "\n".join(lines)
        f_ok, f_err = await asyncio.to_thread(_wall_check_text, path, rendered, ctx)
        if not f_ok:
            return ToolResult(ok=False, error=f_err)
        return ToolResult(ok=True, output=rendered, data={"path": str(path), "fields": fields})


@marks_its_failures
class PdfFormFillTool(Tool):
    name = "pdf_form_fill"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('output',)
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    #: H-31 (B1): its answers quote the form (its fields' names and choices,
    #: read from the file, in what it filled, what is still empty and the list
    #: a refusal gives), so they are fenced and scanned as data in both chat
    #: lanes and in agent runs; every failure it gives is marked
    #: (``quoting_content``) so the chat lanes fence that too.
    returns_untrusted_content = True
    #: H-31 (review 10): its answers say apart its own words and the call's
    #: (``tools.base.own_words``) from what it read from the file; declared
    #: here, in code, so the registry keeps that mark and the fence reads it.
    marks_own_words = True
    description = (
        "Fill a PDF form's fields into a COPY (the original is never changed): "
        "pass `values` as {field name: value}; checkboxes take yes/no or a "
        "state name. The copy is saved as '<name> (filled).pdf' (or '(filled 2)', …) in the "
        "workspace unless `output` says otherwise, then RE-OPENED to verify "
        "every value took — if any did not, the copy is deleted and the call "
        "fails. Use pdf_form_fields first to see the names. Undoable."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The PDF form to fill (absolute or workspace-relative)."},
            "values": {"type": "object", "description": "{field name: value} — text, or yes/no for a checkbox."},
            "output": {"type": "string", "description": "Optional workspace-relative name for the filled copy."},
        },
        "required": ["path", "values"],
    }

    def _paths(self, args: dict[str, Any], ctx: ToolContext) -> tuple[Path, Path]:
        source = _resolve_read_path(str(args.get("path") or ""), ctx)
        wanted = str(args.get("output") or "").strip()
        if wanted:
            return source, safe_path(Path(ctx.workspace), wanted)
        # H-31 (B2): never over an earlier filled copy of the same form.
        return source, _own_copy(args, Path(ctx.workspace), source.stem, "filled", ".pdf")

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        from .tools import _wall_check_existing_target, _wall_check_path

        try:
            source, target = await asyncio.to_thread(self._paths, args, ctx)
        except Exception:  # noqa: BLE001
            return None
        ws_ok, _ = await asyncio.to_thread(_wall_check_path, source, ctx)
        wt_ok, _ = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
        if not ws_ok or not wt_ok:
            return None
        return await _capture_output_undo(target, _rel(target, ctx), ctx)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """H-31: the copy chosen for this call let go (every failure is
        marked by ``marks_its_failures``: the chat lanes fence it)."""
        try:
            return await self._execute(args, ctx)
        finally:
            _forget_copy(args)

    async def _execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .pdf_forms import FormError, fill_form

        values = args.get("values")
        if not isinstance(values, dict) or not values:
            return ToolResult(ok=False, error="pass `values` as {field name: value} — nothing to fill")
        try:
            source, target = await asyncio.to_thread(self._paths, args, ctx)
        except NoFreeCopyName as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError:
            return ToolResult(ok=False, error="the filled copy can be saved only in this conversation's folder")
        except Exception as exc:  # noqa: BLE001
            return _failed_unexpectedly(str(args.get("path") or "the form"), exc)
        allowed, reason = fs_read_ok(source)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        from .tools import _wall_check_existing_target, _wall_check_full_file, _wall_check_path

        w_ok, w_err = await asyncio.to_thread(_wall_check_path, source, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        wt_ok, wt_err = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
        if not wt_ok:
            return ToolResult(ok=False, error=wt_err)
        if not source.is_file():
            return ToolResult(ok=False, error=f"no such file: {args.get('path')}")
        if source.suffix.lower() != ".pdf":
            return ToolResult(ok=False, error=f"pdf_form_fill only fills PDFs, not {source.suffix or source.name}")
        wf_ok, wf_err = await asyncio.to_thread(_wall_check_full_file, source, ctx)
        if not wf_ok:
            return ToolResult(ok=False, error=wf_err)
        if target.suffix.lower() != ".pdf":
            return ToolResult(ok=False, error="the output name must end in .pdf")
        try:
            same = target.resolve() == source.resolve()
        except OSError:
            same = False
        if same:
            return ToolResult(ok=False, error="the filled copy must be a different file from the form itself")
        taken = await asyncio.to_thread(_appeared, args, target)
        if taken is not None:
            return taken
        existed = target.is_file()
        try:
            result = await asyncio.to_thread(fill_form, source, target, dict(values))
        except FormError as exc:
            return refused(exc)
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        except Exception as exc:  # noqa: BLE001
            return _failed_unexpectedly(source.name, exc)
        abs_path = str(target.resolve())
        # H-31 (review 9): the fields and values as the CALL gave them, and
        # the copy's path, are its own, said first and never fenced, scanned
        # or withheld; the form's own names for the fields, when one differs,
        # and the fields still empty are read from the file: said after,
        # apart, and only they are data.
        given = list(values.items())
        filled = ", ".join(f"{k} = {v}" for k, v in given[:12])
        more = f" (+{len(given) - 12} more)" if len(given) > 12 else ""
        own = (f"filled {result['filled']} field(s) in a copy of {source.name}: "
               f"{filled}{more}\nSaved to: {abs_path}{_replaced_words(args, target, existed)}")
        names = list(result["values"])
        read: list[str] = []
        if [str(k) for k, _v in given] != names:
            read.append("The form's own names for them: " + ", ".join(names[:12])
                        + (f" (+{len(names) - 12} more)" if len(names) > 12 else ""))
        empty = result.get("still_empty") or []
        if empty:
            read.append(f"Still empty: {', '.join(empty[:8])}" + (f" (+{len(empty) - 8} more)" if len(empty) > 8 else ""))
        return own_words(ToolResult(
            ok=True,
            output=said_apart(own, "\n".join(read)),
            data={
                "path": _rel(target, ctx), "abs_path": abs_path, "source": str(source),
                "filled": result["filled"], "values": result["values"],
                "still_empty": empty,
            },
            created_paths=None if existed else [abs_path],
        ), own)


def _version_words(row: "dict[str, Any]") -> str:
    who = "made by Jarvis" if row.get("made_by") == "jarvis" else "yours"
    when = str(row.get("created_at") or "")[:16].replace("T", " ")
    what = str(row.get("words") or "").strip()
    return f"version {row.get('n')} ({who}{', ' + when if when else ''}){': ' + what if what else ''}"


@marks_its_failures
class DocumentVersionsTool(Tool):
    """Idea 34-a review: the versions the canvas keeps, reachable from chat
    ("what versions of this report are there?"). Reads Iron Jarvis's own
    record and the file's sha; changes nothing."""

    name = "document_versions"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: 34-b: with ``compare`` it returns the document's own words.
    returns_untrusted_content = True
    description = (
        "List the versions Iron Jarvis kept of a document, workbook or chart "
        "changed on the canvas beside the chat (by Jarvis, or typed there by the "
        "user): each version's number, who made it (yours or made by Jarvis), "
        "when, and what changed, and which version the file holds now (or that "
        "it changed after the newest). With `compare` (a version number) it also "
        "says what changed in that version, line by line, compared with the "
        "version before it. Reads only. To put an earlier version back, use "
        "restore_document_version."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The file (.docx, .md, .xlsx or .chart.json)."},
            "compare": {
                "type": "integer",
                "description": "A version number: also say what changed in it, compared with the version before it.",
            },
        },
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import versions
        from .excel_tools import _excel_wall_check_workbook

        source = _resolve_read_path(str(args.get("path") or ""), ctx)
        allowed, reason = fs_read_ok(source)
        if not allowed:
            return ToolResult(ok=False, error=reason)

        def _wall_check_source_and_copy(p: Path) -> tuple[bool, str]:
            if p.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
                return _excel_wall_check_workbook(p, ctx)
            return _wall_check_full_file(p, ctx)

        def _wall_check_initial() -> tuple[bool, str]:
            w_ok, w_err = _wall_check_path(source, ctx)
            if not w_ok:
                return False, w_err
            if source.is_file():
                return _wall_check_source_and_copy(source)
            return True, ""

        wall_ok, wall_err = await asyncio.to_thread(_wall_check_initial)
        if not wall_ok:
            return ToolResult(ok=False, error=wall_err)
        try:
            got = await asyncio.to_thread(versions.listing, ctx.engine, source)
        except Exception as exc:  # noqa: BLE001 — a lookup never crashes the runtime
            return ToolResult(ok=False, error=f"the versions could not be read: {exc}")
        rows = got.get("versions") or []
        if not rows:
            return ToolResult(
                ok=True,
                output=(
                    f"no versions are kept of {source.name}: a version is kept when a part "
                    "of it is changed on the canvas beside the chat"
                ),
                data={"path": str(source), "versions": [], "current_n": 0},
            )
        now = int(got.get("current_n") or 0)
        lines = [f"{len(rows)} version{'s' if len(rows) != 1 else ''} of {source.name}:"]
        lines += [f"- {_version_words(r)}" for r in rows]
        lines.append(
            f"The file holds version {now} now." if now
            else f"The file changed after version {rows[-1].get('n')}, outside the canvas."
        )
        data: dict[str, Any] = {"path": str(source), "versions": rows, "current_n": now}
        if args.get("compare") not in (None, ""):
            try:
                n = int(args.get("compare"))
            except (TypeError, ValueError):
                return ToolResult(ok=False, error="say which version to compare, as a number (1, 2, 3...)")
            # Also verify the stored version copy files (matching versions.compare:
            # recs[idx] and recs[idx - 1], even when version numbers are non-contiguous)
            # so truncated or unchanged client headers cannot leak.
            def _wall_check_compared_copies() -> tuple[bool, str]:
                recs = versions.versions_of(ctx.engine, source)
                idx = next((i for i, r in enumerate(recs) if int(r.n) == n), None)
                if idx is None:
                    return True, ""
                targets = [recs[idx]]
                if idx > 0:
                    targets.append(recs[idx - 1])
                for rec in targets:
                    if rec.copy_path:
                        cp = Path(rec.copy_path)
                        if cp.is_file():
                            c_ok, c_err = _wall_check_source_and_copy(cp)
                            if not c_ok:
                                return False, c_err
                return True, ""

            cp_ok, cp_err = await asyncio.to_thread(_wall_check_compared_copies)
            if not cp_ok:
                return ToolResult(ok=False, error=cp_err)
            try:
                diff = await asyncio.to_thread(versions.compare, ctx.engine, source, n)
            except LookupError as exc:
                return ToolResult(ok=False, error=str(exc))
            except Exception as exc:  # noqa: BLE001 — a lookup never crashes the runtime
                return ToolResult(ok=False, error=f"version {n} could not be compared: {exc}")
            lines.append("")
            # 34-b review: a version longer than Compare reads is compared in
            # its first part only, and the words say so; "No words changed"
            # is never said over lines nobody read.
            part = (
                f"This document is long, so only its first {diff['compared']:,} lines were compared; "
                "the rest was not read."
            ) if diff.get("cut") else ""
            if not diff["lines"] and part:
                lines.append(
                    f"{part} In those lines, version {diff['n']} has the same words as version "
                    f"{diff['before']}: what changed may be in the rest."
                )
            elif not diff["lines"] and diff.get("other_changed"):
                # 34-b review (round 4): the same words, but something
                # Compare does not read (beyond the look and the settings)
                # differs: never "No words changed" over it.
                lines.append(
                    f"The words Compare reads are the same in version {diff['n']} and version "
                    f"{diff['before']}, but something else in the file changed that Compare does not "
                    "read, such as a picture, a link or embedded content."
                )
            elif not diff["lines"]:
                lines.append(
                    f"No words changed in version {diff['n']} compared with version {diff['before']} "
                    "(only the look or the settings may differ)."
                )
            else:
                if part:
                    lines.append(part)
                lines.append(
                    f"What changed in version {diff['n']}, compared with version {diff['before']} "
                    f"({diff['removed']} line{'s' if diff['removed'] != 1 else ''} taken out, "
                    f"{diff['added']} put in):"
                )
                lines += [f"{sign} {text}" for sign, text in diff["lines"]]
                if diff["more"]:
                    lines.append(f"(and {diff['more']} more changed lines)")
            data["compare"] = {k: diff[k] for k in ("n", "before", "removed", "added", "more", "cut")}
        rendered = "\n".join(lines)
        out_ok, out_err = await asyncio.to_thread(_wall_check_text, source, rendered, ctx)
        if not out_ok:
            return ToolResult(ok=False, error=out_err)
        return ToolResult(ok=True, output=rendered, data=data)


class RestoreDocumentVersionTool(Tool):
    """Idea 34-a review: "put back version 2" from chat, the same restore as
    the canvas's "Restore this version": the version's copy is written back as
    a NEW version (the file as it is now is kept first), and the chat's Undo
    puts the file back as it was before the restore."""

    name = "restore_document_version"
    workspace_paths = ("path",)
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior bytes; and a new version
    risk_class = RiskClass.PAGE_ACTION
    description = (
        "Put an earlier version of a document, workbook or chart back, as "
        "kept by the canvas beside the chat (see document_versions for the "
        "numbers). The version is written back to the file itself as a new "
        "version, the file as it is now is kept first, and Undo puts it back. "
        "Only a document in this conversation's folder."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The file (.docx, .md, .xlsx or .chart.json)."},
            "version": {"type": "integer", "description": "The version number to put back (1, 2, 3...)."},
        },
        "required": ["path", "version"],
    }

    def _target(self, args: dict[str, Any], ctx: ToolContext) -> Path:
        source = _resolve_read_path(str(args.get("path") or ""), ctx)
        return safe_path(Path(ctx.workspace), str(source))

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        try:
            target = self._target(args, ctx)
        except Exception:  # noqa: BLE001 — execute reports the real reason
            return None
        w_ok, _w_err = await asyncio.to_thread(_wall_check_path, target, ctx)
        if not w_ok:
            return None
        return await _capture_output_undo(target, _rel(target, ctx), ctx)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1: the file the version was written back over, by its absolute
        path (the call may name it relative to the chat's folder), for the
        record of file changes."""
        return str((result.data or {}).get("abs_path") or "")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import versions

        try:
            n = int(args.get("version"))
        except (TypeError, ValueError):
            return ToolResult(ok=False, error="say which version to put back, as a number (1, 2, 3...)")
        try:
            target = self._target(args, ctx)
        except PermissionError:
            return ToolResult(ok=False, error=(
                "a version can only be put back in a document in this conversation's folder, "
                "and this one is not, so nothing was changed. Restore it on the canvas, or "
                "open the folder that holds it for this chat"
            ))
        allowed, reason = fs_read_ok(target)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        from .excel_tools import _excel_wall_check_workbook

        def _wall_check_copy(p: Path) -> tuple[bool, str]:
            if p.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
                return _excel_wall_check_workbook(p, ctx)
            return _wall_check_full_file(p, ctx)

        def _wall_check_initial() -> tuple[bool, str]:
            w_ok, w_err = _wall_check_path(target, ctx)
            if not w_ok:
                return False, w_err
            if target.is_file():
                return _wall_check_copy(target)
            return True, ""

        # C8-A4 (P0): Enforce Client Wall on target path & document content
        # before reading versions or restoring an earlier copy.
        wall_ok, wall_err = await asyncio.to_thread(_wall_check_initial)
        if not wall_ok:
            return ToolResult(ok=False, error=wall_err)

        def _run() -> "dict[str, Any]":
            rows = versions.versions_of(ctx.engine, target)
            v = next((r for r in rows if r.n == n), None)
            if v is None:
                have = ", ".join(str(r.n) for r in rows) or "none"
                raise LookupError(
                    f"{target.name} has no version {n} (kept: {have}), so nothing was changed"
                )
            if getattr(v, "copy_path", None):
                cp = Path(v.copy_path)
                if cp.is_file():
                    c_ok, c_err = _wall_check_copy(cp)
                    if not c_ok:
                        raise LookupError(c_err)
            return versions.restore(ctx.engine, ctx.config.home, v.id)

        try:
            out = await asyncio.to_thread(_run)
        except LookupError as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        except (OSError, ValueError) as exc:
            return ToolResult(ok=False, error=f"version {n} could not be put back, so nothing was changed: {exc}")
        abs_path = str(target.resolve())
        now = (out.get("version") or {}).get("n", 0)
        try:
            await ctx.event_bus.publish("document.version", {"path": abs_path, "n": now})
        except Exception:  # noqa: BLE001 — the canvas also reads it when it opens
            pass
        return ToolResult(
            ok=True,
            output=(
                f"put version {n} of {target.name} back; it is now version {now}. "
                f"Undo puts the file back as it was.\nSaved to: {abs_path}"
            ),
            data={"path": _rel(target, ctx), "abs_path": abs_path, "restored": n, "version": now},
        )


def office_tools() -> list[Tool]:
    """The office capability tools (registered by ``document_tools``)."""
    return [
        DocxEditTool(), CompareDocumentsTool(), PdfFormFieldsTool(), PdfFormFillTool(),
        DocumentVersionsTool(), RestoreDocumentVersionTool(),
        PptxEditTool(),  # idea 32-c: a saved deck's words, its look kept
    ]
