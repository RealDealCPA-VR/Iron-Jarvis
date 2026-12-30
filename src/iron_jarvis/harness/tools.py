"""The IJ harness's new tools (v1.364.0, Phase 1 of ``docs/IJ-HARNESS-PLAN.md``).

Each one is the Jarvis tool behind a capability Claude Code or Codex ships
(the mapping lives in :mod:`iron_jarvis.harness.parity`):

* ``multi_edit`` — several exact edits to ONE file, all or nothing, one undo
  entry (Claude Code's retired ``MultiEdit``; ``Edit`` per file today).
* ``apply_patch`` — Codex's V4A patch over many files, all or nothing, every
  path confined to the workspace, an undo entry per file it touched.
* ``glob`` — files by pattern, newest first, capped and reported (``Glob``).
* ``plan_update`` — the model's own step list (``TodoWrite`` / Codex
  ``update_plan``); writes nothing, the plan rides the result's ``data``.
* ``notebook_edit`` — replace / insert / delete one ``.ipynb`` cell
  (``NotebookEdit``), validated, undoable.
* ``mcp_list_resources`` / ``mcp_read_resource`` — the resources a connected
  app offers (``ListMcpResourcesTool`` / ``ReadMcpResourceTool``, Codex's
  ``list_mcp_resources`` / ``read_mcp_resource``).

Every file step runs off the event loop and is bounded; every write goes
through the undo journal (``capture_undo`` → ``UndoJournal``) and the ledger
(``registry.invoke``), and a write of a code file carries one syntax-check
line (:mod:`iron_jarvis.harness.verify`). None of them is on an agent roster
or auto-armed in chat: the IJ harness session arms them by name.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.ids import new_id
from ..tools.base import (
    Reversibility,
    RiskClass,
    Tool,
    ToolContext,
    ToolResult,
    atomic_write_bytes,
    safe_path,
    unwritable_workspace_error,
)
from ..tools.builtins import _bool_arg, _int_arg, missing_file_reason


class _WallDenied(Exception):
    """Internal sentinel raised when Client Wall or fs_policy refuses access."""


def _harness_fs_and_wall(
    path: Path,
    ctx: ToolContext,
    *,
    is_dir: bool = False,
    action: str = "read",
) -> tuple[bool, str, bool, Any, Any, bool]:
    """C9-A2 (P0): Enforce ``core.fs_policy.fs_read_ok`` AND fail-closed Client
    Wall path checks across all harness file tools. BLOCKING."""
    from ..core.fs_policy import fs_read_ok
    from ..tools.builtins import _builtins_wall_context, _builtins_wall_path_ok

    fs_ok, fs_why = fs_read_ok(str(path))
    if not fs_ok:
        return False, fs_why, False, None, None, False
    wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
    if wall_active:
        if wall_err:
            return False, wall_err, True, turn, cmap, wall_check_text
        if not _builtins_wall_path_ok(path, turn, cmap, is_dir=is_dir):
            if is_dir:
                msg = "That folder belongs to a client and cannot be accessed here."
            elif action == "write":
                msg = "That file belongs to a client and cannot be changed here."
            else:
                msg = "That file belongs to a client and cannot be shared here."
            return False, msg, True, turn, cmap, wall_check_text
    return True, "", wall_active, turn, cmap, wall_check_text


def _check_patch_hunks_access(hunks: list[Any], ctx: ToolContext) -> tuple[bool, str]:
    """C9-A2 (P0): Verify every hunk source and destination path (and existing
    file contents) in an ``apply_patch`` call against ``fs_read_ok`` and the
    active Client Wall BEFORE planning or mutating anything. BLOCKING."""
    from ..core.fs_policy import fs_read_ok
    from ..tools.builtins import (
        _builtins_wall_context,
        _builtins_wall_existing_file_ok,
        _builtins_wall_path_ok,
    )

    wall_active, turn, cmap, wall_err, wall_check_text = _builtins_wall_context(ctx)
    if wall_active and wall_err:
        return False, wall_err
    for hunk in hunks:
        for raw in (hunk.path, hunk.move_to):
            if not raw:
                continue
            try:
                cand = safe_path(ctx.workspace, raw)
            except PermissionError:
                continue  # _plan_patch / rehearsal_preflight gives the workspace error
            fs_ok, fs_why = fs_read_ok(str(cand))
            if not fs_ok:
                return False, fs_why
            if wall_active:
                if not _builtins_wall_path_ok(cand, turn, cmap, is_dir=False):
                    return False, "That file belongs to a client and cannot be changed here."
                if (
                    cand.is_file()
                    and wall_check_text
                    and not _builtins_wall_existing_file_ok(cand, turn, cmap)
                ):
                    return False, "That file references client work and cannot be changed here."
    return True, ""
from ..tools.undo import (
    INLINE_MAX_BYTES,
    PATCH_UNDO_KIND,
    RevertConflict,
    delete_preimage,
    make_file_descriptor,
    patch_entries,
    patch_entry_before,
    read_envelope,
    revert_workspace_file,
    save_preimage,
    sha256_bytes,
)
from .patch import Hunk, PatchError, apply_update, parse_patch
from .search import SearchError, glob_files, render_glob
from .textedit import (
    MAX_EDIT_BYTES,
    EditError,
    TextFile,
    TextFileError,
    apply_request,
    decode_text,
    encode_text,
    load_text,
)
from .verify import check_files, check_line, is_code_file, with_check

# PATCH_UNDO_KIND (the apply_patch journal kind) lives in tools/undo.py,
# shared with its readers (agents/outcome, the chat's changes view).

#: ``multi_edit`` takes at most this many edits in one call.
MAX_MULTI_EDITS = 100


def _list_arg(value: Any, name: str) -> list:
    """A list argument; a JSON string of one is accepted (models stringify)."""
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return parsed
    raise ValueError(f"`{name}` must be a list")


# =========================================================================== #
# multi_edit
# =========================================================================== #


def _multi_plan(path: Path, label: str, edits: list[Any],
                notes: "list[str] | None" = None) -> tuple[TextFile, str, int]:
    """``(file, new text, replacements)`` — every edit applied in order to the
    text in memory, or :class:`EditError` naming the edit that failed.
    v1.632.0: each edit is a ``textedit.EditRequest`` (``old`` -> ``new``, or
    a block by its first and last line); how an edit matched, when that is
    worth saying, is appended to ``notes`` as "edit N: ...". BLOCKING."""
    tf = load_text(path, label)
    text = tf.text
    total = 0
    for n, edit in enumerate(edits, 1):
        try:
            done = apply_request(text, edit, where=label)
        except EditError as exc:
            raise EditError(
                f"edit {n} of {len(edits)}: {exc} Nothing was changed — no edit was applied."
            ) from None
        text = done.text
        total += done.count
        if done.note and notes is not None:
            notes.append(f"edit {n}: {done.note}")
    return tf, text, total


def _parse_edits(args: dict[str, Any]) -> list[dict[str, Any]]:
    edits = _list_arg(args.get("edits"), "edits")
    if not edits:
        raise ValueError("`edits` is empty — give at least one {old, new}")
    if len(edits) > MAX_MULTI_EDITS:
        raise ValueError(f"`edits` has {len(edits)} entries — at most {MAX_MULTI_EDITS} per call")
    from ..tools.builtins import edit_request

    out: list[Any] = []
    for n, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or "new" not in edit or not ("old" in edit or "start" in edit or "start_ref" in edit):
            raise ValueError(
                f"edit {n} must be an object with `old` and `new` (or `start`/`end` or `start_ref`/`end_ref` and `new`)")
        try:
            out.append(edit_request(edit, f"edits[{n}]."))
        except ValueError as exc:
            raise ValueError(f"edit {n}: {exc}") from None
    return out


class MultiEditTool(Tool):
    name = "multi_edit"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('path',)
    description = (
        "Make several exact edits to ONE workspace text file in a single call. "
        "`edits` is an ordered list of {old, new, replace_all?}; each is applied "
        "to the result of the ones before it, with edit_file's rule (`old` must "
        "match exactly once unless replace_all). An edit may name a block by "
        "{start, end, new} instead of `old`: its first and last line (a line or "
        "two each). All or nothing: if any edit fails, the file is not changed and "
        "the reply names that edit. One undo."
    )
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                        "replace_all": {"type": "boolean"},
                        "start": {"type": "string"},
                        "end": {"type": "string"},
                        "near_line": {"type": "integer"},
                    },
                    "required": ["new"],
                },
            },
        },
        "required": ["path", "edits"],
    }

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        try:
            target = safe_path(ctx.workspace, args["path"])
            edits = _parse_edits(args)
        except Exception:  # noqa: BLE001 — a call that cannot run journals nothing
            return None

        def _capture() -> "dict[str, Any] | None":
            from ..tools.builtins import _builtins_wall_text_ok

            ok, _err, wall_active, turn, cmap, wall_check_text = _harness_fs_and_wall(
                target, ctx, is_dir=False, action="write"
            )
            if not ok:
                return None
            if not target.is_file():
                return None
            try:
                tf = load_text(target, str(args["path"]))
                if wall_active and wall_check_text and not _builtins_wall_text_ok(target, tf.text, turn, cmap):
                    return None
                tf, new_text, _n = _multi_plan(target, str(args["path"]), edits)
            except (TextFileError, EditError):
                return None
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
        from ..tools.builtins import _builtins_wall_text_ok

        path = safe_path(ctx.workspace, args["path"])
        label = str(args["path"])
        ok, err, wall_active, turn, cmap, wall_check_text = await asyncio.to_thread(
            _harness_fs_and_wall, path, ctx, is_dir=False, action="write"
        )
        if not ok:
            return ToolResult(ok=False, error=err)
        reason = await asyncio.to_thread(missing_file_reason, path, label, ctx.workspace)
        if reason is not None:
            return ToolResult(ok=False, error=reason)
        try:
            edits = _parse_edits(args)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))

        from . import edit_memory

        # v1.508.0: the same gate and notes as edit_file (`edit_memory`).
        gated = edit_memory.gate(ctx, path, label)
        if gated:
            return ToolResult(ok=False, error=gated, data={"path": label, "gated": True})

        if any(e.is_span for e in edits):
            # v1.632.0: a block named by its first and last line is replaced
            # without comparing the lines between: the view must be current.
            stale = await asyncio.to_thread(edit_memory.stale_view, ctx, path, label)
            if stale:
                return ToolResult(ok=False, error=stale, data={"path": label, "stale": True})
        notes: list[str] = []

        def _apply() -> int:
            if wall_active and wall_check_text:
                tf_check = load_text(path, label)
                if not _builtins_wall_text_ok(path, tf_check.text, turn, cmap):
                    raise _WallDenied("That file references client work and cannot be changed here.")
            tf, new_text, total = _multi_plan(path, label, edits, notes)
            atomic_write_bytes(path, tf.encode(new_text))  # v1.504.0 (4.4)
            return total

        try:
            total = await asyncio.to_thread(_apply)
        except _WallDenied as exc:
            return ToolResult(ok=False, error=str(exc))
        except EditError as exc:
            note = await asyncio.to_thread(edit_memory.note_failed_edit, ctx, path, label)
            return ToolResult(ok=False, error=edit_memory.with_note(str(exc), note))
        except TextFileError as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        await asyncio.to_thread(edit_memory.note_seen, ctx, path)
        check = await check_line(path)
        data: dict[str, Any] = {
            "path": label,
            "abs_path": str(path),
            "edits": len(edits),
            "replacements": total,
        }
        if check:
            data["check"] = check
        n = len(edits)
        output = f"edited {label} ({n} edit{'s' if n != 1 else ''}, {total} replacement{'s' if total != 1 else ''})"
        if notes:
            output += "\n" + "\n".join(notes)  # v1.632.0: how each such edit matched
        return ToolResult(ok=True, output=with_check(output, check), data=data)


# =========================================================================== #
# apply_patch
# =========================================================================== #


@dataclass
class _FileState:
    """One path in the patch's in-memory view of the workspace."""

    target: Path
    rel: str  # workspace-relative, forward slashes
    before: bytes | None  # None = absent before the patch
    style: TextFile | None = None  # the file's encoding/newlines, when text
    text: str | None = None  # LF text now; None = absent now
    exists: bool = False

    def after_bytes(self) -> bytes | None:
        if not self.exists:
            return None
        if self.style is not None:
            return self.style.encode(self.text or "")
        return encode_text(self.text or "")


@dataclass
class PatchPlan:
    """What a patch does to the workspace, computed before any write."""

    states: dict[str, _FileState] = field(default_factory=dict)
    summary: list[str] = field(default_factory=list)  # "A x", "M y", "D z"

    def changes(self) -> list[_FileState]:
        """The paths whose bytes really change (a no-op hunk is left out)."""
        return [s for s in self.states.values() if s.before != s.after_bytes()]


def _key(path: Path) -> str:
    return os.path.normcase(str(path))


def _plan_patch(workspace: Path, hunks: list[Hunk]) -> PatchPlan:
    """Run every hunk against an in-memory view of the files. BLOCKING;
    :class:`PatchError` names the first hunk that does not apply — and
    nothing has been written."""
    root = workspace.resolve()
    plan = PatchPlan()

    def _state(raw: str, hunk: Hunk) -> _FileState:
        try:
            target = safe_path(workspace, raw)
        except PermissionError:
            raise PatchError(
                f"hunk {hunk.index} ({hunk.header()}): '{raw}' is outside the session's "
                "folder — a patch may only change files inside it"
            ) from None
        if target == root:
            raise PatchError(f"hunk {hunk.index} ({hunk.header()}): '{raw}' is the workspace folder itself")
        key = _key(target)
        if key in plan.states:
            return plan.states[key]
        try:
            rel = str(target.relative_to(root)).replace("\\", "/")
        except ValueError:
            rel = raw
        if target.is_dir():
            raise PatchError(f"hunk {hunk.index} ({hunk.header()}): '{raw}' is a folder, not a file")
        before: bytes | None = None
        if target.is_file():
            size = target.stat().st_size
            if size > MAX_EDIT_BYTES:
                raise PatchError(
                    f"hunk {hunk.index} ({hunk.header()}): '{raw}' is {size:,} bytes — over the "
                    f"{MAX_EDIT_BYTES:,}-byte limit for a patch"
                )
            try:
                before = target.read_bytes()
            except OSError as exc:
                raise PatchError(f"hunk {hunk.index} ({hunk.header()}): could not read '{raw}': {exc}") from None
        st = _FileState(target=target, rel=rel, before=before, exists=before is not None)
        plan.states[key] = st
        return st

    def _text_of(st: _FileState, hunk: Hunk) -> str:
        if st.text is not None:
            return st.text
        try:
            st.style = decode_text(st.before or b"", f"'{hunk.path}'")
        except TextFileError as exc:
            raise PatchError(f"hunk {hunk.index} ({hunk.header()}): {exc}") from None
        st.text = st.style.text
        return st.text

    for hunk in hunks:
        if hunk.kind == "add":
            st = _state(hunk.path, hunk)
            if st.exists and st.style is None and st.before is not None:
                # Overwriting a file keeps its encoding and line endings
                # (when it is text; a binary file is simply replaced).
                try:
                    st.style = decode_text(st.before, f"'{hunk.path}'")
                except TextFileError:
                    st.style = None
            st.text = hunk.contents
            st.exists = True
            plan.summary.append(f"A {hunk.path}")
        elif hunk.kind == "delete":
            st = _state(hunk.path, hunk)
            if not st.exists:
                raise PatchError(
                    f"hunk {hunk.index} ({hunk.header()}): '{hunk.path}' does not exist, so it cannot be deleted"
                )
            st.exists = False
            st.text = None
            plan.summary.append(f"D {hunk.path}")
        else:
            st = _state(hunk.path, hunk)
            if not st.exists:
                raise PatchError(
                    f"hunk {hunk.index} ({hunk.header()}): '{hunk.path}' does not exist — use "
                    "'*** Add File:' to create it"
                )
            new_text = apply_update(_text_of(st, hunk), hunk)
            if hunk.move_to:
                dest = _state(hunk.move_to, hunk)
                if dest is not st:
                    if dest.exists:
                        raise PatchError(
                            f"hunk {hunk.index} ({hunk.header()}): cannot move to '{hunk.move_to}' — "
                            "a file already exists there"
                        )
                    dest.style = st.style
                    dest.text = new_text
                    dest.exists = True
                    st.exists = False
                    st.text = None
                    plan.summary.append(f"M {hunk.move_to} (moved from {hunk.path})")
                    continue
            st.text = new_text
            plan.summary.append(f"M {hunk.path}")
    return plan


def _undo_envelope(home: Any, plan: PatchPlan) -> dict[str, Any]:
    """The ``files_patch`` journal descriptor: one entry per changed path
    with its before-image (inline when small, a blob ref otherwise) and the
    hash of what the patch leaves there (``None`` = absent)."""
    files: list[dict[str, Any]] = []
    created: list[str] = []
    changed: list[str] = []
    deleted: list[str] = []
    for st in plan.changes():
        after = st.after_bytes()
        entry: dict[str, Any] = {
            "path": st.rel,
            "existed": st.before is not None,
            "data": None,
            "ref": None,
            "post_sha256": sha256_bytes(after) if after is not None else None,
        }
        if st.before is not None:
            if len(st.before) <= INLINE_MAX_BYTES:
                entry["data"] = base64.b64encode(st.before).decode("ascii")
            else:
                entry["ref"] = save_preimage(home, new_id("undo"), st.before)
        files.append(entry)
        if st.before is None:
            created.append(st.rel)
        elif after is None:
            deleted.append(st.rel)
        else:
            changed.append(st.rel)
    meta = {
        "mode": "raw",
        "files": files,
        "created": created,
        "changed": changed,
        "deleted": deleted,
    }
    return {
        "kind": PATCH_UNDO_KIND,
        "reversible": True,
        "pre_ref": None,
        "pre_inline": json.dumps(meta),
        "pre_sha256": None,
        "post_sha256": None,
    }


def _write_plan(plan: PatchPlan) -> None:
    """Write every changed path: contents first, deletions last. A failure
    part way puts back what was already written, then re-raises.

    The file IN FLIGHT is put back too (v1.364.0 review): ``write_bytes``
    truncates when it opens, so a write that fails part way (a full disk, a
    scanner grabbing the file) left that file cut short while the reply said
    "what it had written was put back". It joins ``done`` BEFORE its write;
    putting back a file whose write never started rewrites the same bytes.

    v1.510.0 (second review T4): every file is saved beside and swapped
    (``tools/base.atomic_write_bytes``), the put-back too, so a crash or a
    Stop in the middle of a write never leaves that file cut short (the
    worker thread runs on after a Stop; a crash runs no put-back at all).
    Deletions stay last."""
    done: list[_FileState] = []
    changes = plan.changes()
    try:
        for st in [s for s in changes if s.exists]:
            st.target.parent.mkdir(parents=True, exist_ok=True)
            done.append(st)
            atomic_write_bytes(st.target, st.after_bytes() or b"")
        for st in [s for s in changes if not s.exists]:
            done.append(st)
            st.target.unlink()
    except BaseException:
        for st in reversed(done):
            try:
                if st.before is None:
                    st.target.unlink(missing_ok=True)
                else:
                    atomic_write_bytes(st.target, st.before)
            except OSError:
                pass
        raise


class ApplyPatchTool(Tool):
    """Codex's ``apply_patch`` (V4A format), all or nothing (v1.364.0)."""

    name = "apply_patch"
    description = (
        "Change files with a patch in Codex's apply_patch format. The patch "
        "starts with '*** Begin Patch' and ends with '*** End Patch'; between "
        "them, one hunk per file: '*** Add File: <path>' followed by '+' lines; "
        "'*** Delete File: <path>'; or '*** Update File: <path>' (optionally "
        "'*** Move to: <new path>') followed by chunks: an optional '@@ <a line "
        "near the change>' header, then lines starting with ' ' (unchanged "
        "context, 3 lines around each change), '-' (removed) or '+' (added). "
        "Paths are relative to the workspace. ALL OR NOTHING: every hunk is "
        "checked against the files first, and if any does not fit nothing is "
        "written and the reply names that hunk. Reversible."
    )
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    input_schema = {
        "type": "object",
        "properties": {
            "patch": {
                "type": "string",
                "description": "The whole patch, from '*** Begin Patch' to '*** End Patch'.",
            },
        },
        "required": ["patch"],
    }

    @staticmethod
    def _patch_text(args: dict[str, Any]) -> str:
        # Codex's freeform tool sends the patch as its input; a JSON caller
        # may name it `input` or `patch`.
        for key in ("patch", "input"):
            if isinstance(args.get(key), str):
                return args[key]
        return ""

    preflight_state_tests = ("every hunk applies to the file as it is now",)

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: the refusal ``execute`` would give: every file
        the patch names inside the folder (always), every hunk applying to
        the file as it is (only before this rehearsal held a change: after
        one, the file is not what the real run would patch). Nothing is
        written. BLOCKING."""
        try:
            hunks = parse_patch(self._patch_text(args))
            for hunk in hunks:
                for raw in (hunk.path, hunk.move_to):
                    if not raw:
                        continue
                    try:
                        safe_path(ctx.workspace, raw)
                    except PermissionError:
                        raise PatchError(
                            f"hunk {hunk.index} ({hunk.header()}): '{raw}' is outside the session's "
                            "folder — a patch may only change files inside it"
                        ) from None
            ok, err = _check_patch_hunks_access(hunks, ctx)
            if not ok:
                return err
            if after_held:
                return ""
            _plan_patch(ctx.workspace, hunks)
        except PatchError as exc:
            return f"apply_patch verification failed — nothing was changed. {exc}"
        except PermissionError as exc:
            return unwritable_workspace_error(exc, ctx.workspace)
        except OSError as exc:
            return str(exc)
        return ""

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        def _capture() -> "dict[str, Any] | None":
            try:
                hunks = parse_patch(self._patch_text(args))
                ok, _err = _check_patch_hunks_access(hunks, ctx)
                if not ok:
                    return None
                plan = _plan_patch(ctx.workspace, hunks)
            except (PatchError, OSError):
                return None
            if not plan.changes():
                return None
            return _undo_envelope(ctx.config.home, plan)

        try:
            return await asyncio.to_thread(_capture)
        except Exception:  # noqa: BLE001 — capture never blocks the tool
            return None

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if undo.get("kind") != PATCH_UNDO_KIND:
            return await revert_workspace_file(undo, ctx)
        home = ctx.config.home
        from ..tools.undo import INTERRUPTED_KEY

        if read_envelope(undo).get(INTERRUPTED_KEY):
            return await asyncio.to_thread(self._revert_interrupted, undo, ctx)

        def _revert() -> ToolResult:
            files = patch_entries(read_envelope(undo))
            if not files:
                return ToolResult(ok=False, error="undo: no files recorded for this patch")
            targets: list[tuple[dict[str, Any], Path, bytes | None]] = []
            # 1) EVERY file must still be as the patch left it — checked for
            #    all of them before any is touched (all or nothing, like the
            #    patch itself).
            for entry in files:
                rel = str(entry.get("path") or "")
                try:
                    target = safe_path(ctx.workspace, rel)
                except Exception as exc:  # noqa: BLE001 — never write outside it
                    return ToolResult(ok=False, error=f"undo: unsafe path: {exc}")
                want = entry.get("post_sha256")
                try:
                    now = sha256_bytes(target.read_bytes()) if target.is_file() else None
                except OSError:
                    now = None
                if now != want:
                    raise RevertConflict(
                        f"{rel} changed since the patch — refusing to undo it "
                        "(it would overwrite a newer change); nothing was undone"
                    )
                # Every before-image is loaded BEFORE any file is touched
                # (v1.364.0 review): a missing blob used to raise half way,
                # after earlier files were already put back.
                try:
                    before = patch_entry_before(home, entry)
                except (OSError, ValueError) as exc:
                    return ToolResult(
                        ok=False,
                        error=(
                            f"undo: the saved copy of {rel} could not be read ({exc}); "
                            "nothing was undone"
                        ),
                    )
                if before is None and entry.get("existed"):
                    return ToolResult(
                        ok=False,
                        error=f"undo: no saved copy of {rel} was kept; nothing was undone",
                    )
                targets.append((entry, target, before))
            # 2) Put every file back.
            restored = 0
            for entry, target, before in targets:
                try:
                    if before is None:
                        if target.exists():
                            target.unlink()
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        # v1.510.0 (T4): saved beside, then swapped.
                        atomic_write_bytes(target, before)
                    restored += 1
                except OSError as exc:
                    return ToolResult(
                        ok=False,
                        error=f"undo: could not restore {entry.get('path')}: {exc} ({restored} restored before it)",
                    )
            for entry, _t, _b in targets:
                delete_preimage(home, entry.get("ref"))
            return ToolResult(ok=True, output=f"undo: put back {restored} file(s) the patch changed")

        return await asyncio.to_thread(_revert)

    @staticmethod
    def _revert_interrupted(undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """The Undo of a patch STOPPED while it was writing (v1.510.0, second
        review T4; the one-file model is ``tools/undo._revert_interrupted``).
        BLOCKING.

        Nobody knows how far it got, so each file is judged on its own: one
        still as it was is left alone; one exactly as the patch meant it is
        put back; anything else (a later edit, a write it never finished) is
        MOVED to the app's trash first, then put back — never overwritten
        blind. Every file all still as it was is "nothing to undo yet", a
        refusal: the stopped patch's worker may still write, so the row and
        its copies stay (the next boot settles it). Every saved copy is read
        before any file is touched."""
        from ..tools.undo import move_to_trash

        home = ctx.config.home
        files = patch_entries(read_envelope(undo))
        if not files:
            return ToolResult(ok=False, error="undo: no files recorded for this patch")
        plan: list[tuple[dict[str, Any], Path, "bytes | None", bool]] = []
        for entry in files:
            rel = str(entry.get("path") or "")
            try:
                target = safe_path(ctx.workspace, rel)
            except Exception as exc:  # noqa: BLE001 — never write outside it
                return ToolResult(ok=False, error=f"undo: unsafe path: {exc}")
            try:
                before = patch_entry_before(home, entry)
            except (OSError, ValueError) as exc:
                return ToolResult(
                    ok=False,
                    error=f"undo: the saved copy of {rel} could not be read ({exc}); nothing was undone",
                )
            if before is None and entry.get("existed"):
                return ToolResult(ok=False, error=f"undo: no saved copy of {rel} was kept; nothing was undone")
            try:
                now = sha256_bytes(target.read_bytes()) if target.is_file() else None
            except OSError:
                now = None
            if now == (sha256_bytes(before) if before is not None else None) and (
                before is not None or not target.exists()
            ):
                continue  # still as it was
            plan.append((entry, target, before, now is not None and now == entry.get("post_sha256")))
        if not plan:
            return ToolResult(
                ok=False,
                error="nothing to undo yet: every file is as it was before the stopped patch",
            )
        restored = 0
        kept: list[str] = []
        for entry, target, before, proven in plan:
            rel = str(entry.get("path") or "")
            try:
                if target.exists() and not proven:
                    kept.append(str(move_to_trash(home, target, rel)))
                if before is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(target, before)
                restored += 1
            except OSError as exc:
                return ToolResult(
                    ok=False,
                    error=f"undo: could not put {rel} back: {exc} ({restored} put back before it)",
                )
        for entry in files:
            delete_preimage(home, entry.get("ref"))
        words = f"undo: put back {restored} file(s) the stopped patch changed"
        if kept:
            words += f" (the versions that were there are kept in the trash: {', '.join(kept)})"
        return ToolResult(ok=True, output=words)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        text = self._patch_text(args)

        def _run() -> PatchPlan:
            hunks = parse_patch(text)
            ok, err = _check_patch_hunks_access(hunks, ctx)
            if not ok:
                raise _WallDenied(err)
            plan = _plan_patch(ctx.workspace, hunks)
            _write_plan(plan)
            return plan

        try:
            plan = await asyncio.to_thread(_run)
        except _WallDenied as exc:
            return ToolResult(ok=False, error=str(exc))
        except PatchError as exc:
            return ToolResult(
                ok=False,
                error=f"apply_patch verification failed — nothing was changed. {exc}",
            )
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        except OSError as exc:
            return ToolResult(
                ok=False,
                error=f"apply_patch could not write the files ({exc}); what it had written was put back",
            )
        changes = plan.changes()
        written = [s for s in changes if s.exists]
        check = await asyncio.to_thread(
            check_files,
            [(s.rel, s.target) for s in written if is_code_file(s.target)],
        ) if any(is_code_file(s.target) for s in written) else None
        output = "Success. Updated the following files:\n" + "\n".join(plan.summary)
        if not changes:
            output += "\n(the patch left every file as it was)"
        data: dict[str, Any] = {
            "files": [s.rel for s in changes],
            "created": [s.rel for s in changes if s.before is None],
            "changed": [s.rel for s in changes if s.before is not None and s.exists],
            "deleted": [s.rel for s in changes if not s.exists],
            "abs_paths": [str(s.target) for s in written],
        }
        if check:
            data["check"] = check
        created = [str(s.target) for s in changes if s.before is None]
        return ToolResult(
            ok=True,
            output=with_check(output, check),
            data=data,
            created_paths=created or None,
        )


# =========================================================================== #
# glob
# =========================================================================== #


class GlobTool(Tool):
    name = "glob"
    description = (
        "Find files by name pattern under a workspace folder (default: the "
        "workspace). `**` matches any number of folders ('**/*.py', "
        "'src/**/*.ts'); '*' stays inside one folder ('*.md' = only that "
        "folder). Newest first, at most 100 (the reply says how many more). "
        "Skips .git, node_modules, hidden folders and build output."
    )
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "description": "Folder to search in, relative to the workspace."},
        },
        "required": ["pattern"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        base = safe_path(ctx.workspace, args.get("path") or ".")
        pattern = str(args.get("pattern", ""))

        def _run():
            from ..tools.builtins import (
                _builtins_fs_read_allowed,
                _builtins_wall_path_ok,
                _walk_files,
            )
            from .globmatch import GlobError, literal_prefix, matches_path, normalize_pattern
            from .search import (
                GLOB_MAX_FILES,
                GLOB_MAX_RESULTS,
                SEARCH_DEADLINE_S,
                GlobReport,
                _rel,
                _safe_glob_start,
                glob_files as _real_glob_files,
            )

            ok, err, wall_active, turn, cmap, _wct = _harness_fs_and_wall(
                base, ctx, is_dir=True, action="read"
            )
            if not ok:
                raise _WallDenied(err)
            if not base.is_dir():
                return None
            ws_res = ctx.workspace.resolve()
            fs_cache: dict[str, bool] = {}

            def _skip_dir(d: Path) -> bool:
                if not _builtins_fs_read_allowed(d, fs_cache)[0]:
                    return True
                return bool(wall_active and not _builtins_wall_path_ok(d, turn, cmap, is_dir=True))

            def _include_file(f: Path) -> bool:
                if not _builtins_fs_read_allowed(f, fs_cache)[0]:
                    return False
                return not (wall_active and not _builtins_wall_path_ok(f, turn, cmap, is_dir=False))

            # Preserve monkeypatching of `harness.tools.glob_files` in unit tests
            # while pruning forbidden/walled directories during real walks so
            # hidden client files never count toward totals or crowd out results.
            if glob_files is not _real_glob_files:
                rep = glob_files(base, ws_res, pattern)
                kept = [rel for rel in rep.paths if _include_file(ws_res / rel)]
                if len(kept) != len(rep.paths):
                    dropped = len(rep.paths) - len(kept)
                    rep = GlobReport(
                        paths=kept,
                        total=max(len(kept), rep.total - dropped),
                        walk_truncated=rep.walk_truncated,
                    )
                return rep

            try:
                norm = normalize_pattern(pattern)
            except GlobError as exc:
                raise SearchError(str(exc)) from None
            start = base
            prefix = literal_prefix(norm)
            if prefix:
                candidate = _safe_glob_start(base, ws_res, prefix, skip_dir=_skip_dir)
                if candidate is None:
                    return GlobReport()
                start = candidate
            report = GlobReport()
            files, report.walk_truncated = _walk_files(
                start,
                limit=GLOB_MAX_FILES,
                deadline_s=SEARCH_DEADLINE_S,
                prune_dir=_skip_dir,
                allow_file=_include_file,
            )
            hits: list[tuple[float, str]] = []
            for fp in files:
                rel_base = _rel(fp, base)
                if not rel_base or not matches_path(rel_base, norm):
                    continue
                rel_root = _rel(fp, ws_res)
                if not rel_root:
                    continue
                try:
                    mtime = fp.stat().st_mtime
                except OSError:
                    mtime = 0.0
                hits.append((mtime, rel_root))
            hits.sort(key=lambda h: (-h[0], h[1]))
            report.total = len(hits)
            report.paths = [h[1] for h in hits[:GLOB_MAX_RESULTS]]
            return report

        try:
            report = await asyncio.to_thread(_run)
        except _WallDenied as exc:
            return ToolResult(ok=False, error=str(exc))
        except SearchError as exc:
            return ToolResult(ok=False, error=str(exc))
        if report is None:
            return ToolResult(ok=False, error=f"no such folder: {args.get('path')}")
        return ToolResult(
            ok=True,
            output=render_glob(report),
            data={
                "count": report.total,
                "shown": len(report.paths),
                "truncated": bool(report.walk_truncated) or report.total > len(report.paths),
            },
        )


# =========================================================================== #
# plan_update
# =========================================================================== #

PLAN_STATUSES = ("pending", "in_progress", "completed")
MAX_PLAN_STEPS = 50
MAX_STEP_CHARS = 500
_MARK = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}


def parse_plan(args: dict[str, Any]) -> tuple[list[dict[str, str]], str]:
    """``(steps, explanation)`` checked, or ValueError in words."""
    raw = args.get("plan")
    if raw is None:
        raw = args.get("todos")  # Claude Code's TodoWrite spelling
    steps_in = _list_arg(raw, "plan")
    if not steps_in:
        raise ValueError("`plan` is empty — send the whole list of steps")
    if len(steps_in) > MAX_PLAN_STEPS:
        raise ValueError(f"`plan` has {len(steps_in)} steps — at most {MAX_PLAN_STEPS}")
    steps: list[dict[str, str]] = []
    for n, item in enumerate(steps_in, 1):
        if not isinstance(item, dict):
            raise ValueError(f"step {n} must be an object with `step` and `status`")
        text = item.get("step", item.get("content"))
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"step {n} has no `step` text")
        status = str(item.get("status", "")).strip().lower()
        if status not in PLAN_STATUSES:
            raise ValueError(
                f"step {n} has status {item.get('status')!r} — use pending, in_progress or completed"
            )
        flat = " ".join(text.split())
        if len(flat) > MAX_STEP_CHARS:
            flat = flat[: MAX_STEP_CHARS - 1] + "…"
        steps.append({"step": flat, "status": status})
    working = sum(1 for s in steps if s["status"] == "in_progress")
    done = sum(1 for s in steps if s["status"] == "completed")
    if done < len(steps) and working != 1:
        raise ValueError(
            f"exactly one step must be in_progress while the plan is not finished "
            f"(this one has {working}) — mark the step you are working on in_progress"
        )
    if done == len(steps) and working:
        raise ValueError("every step is completed, so none can be in_progress")
    explanation = args.get("explanation")
    explanation = " ".join(str(explanation).split())[:1000] if isinstance(explanation, str) else ""
    return steps, explanation


class PlanUpdateTool(Tool):
    name = "plan_update"
    description = (
        "Keep your step list for this task. Send the WHOLE list every time: "
        "`plan` = [{step, status}] with status pending, in_progress or "
        "completed — exactly one in_progress until every step is completed — "
        "and an optional `explanation` of what changed. Writes nothing."
    )
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    input_schema = {
        "type": "object",
        "properties": {
            "plan": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "string"},
                        "status": {"type": "string", "enum": list(PLAN_STATUSES)},
                    },
                    "required": ["step", "status"],
                },
            },
            "explanation": {"type": "string"},
        },
        "required": ["plan"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            steps, explanation = parse_plan(args)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        done = sum(1 for s in steps if s["status"] == "completed")
        lines = [f"Plan updated ({done} of {len(steps)} done):"]
        lines += [f"{_MARK[s['status']]} {s['step']}" for s in steps]
        if explanation:
            lines.append(f"Why: {explanation}")
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            data={"plan": steps, "explanation": explanation, "done": done, "total": len(steps)},
        )


# =========================================================================== #
# notebook_edit
# =========================================================================== #

NOTEBOOK_MODES = ("replace", "insert", "delete")


def _source_lines(text: str) -> list[str]:
    """nbformat stores a cell's source as lines that keep their newline."""
    return text.splitlines(keepends=True)


def _indent_of(text: str) -> int:
    """The JSON indent a notebook file was written with (Jupyter's is 1)."""
    for line in text.split("\n")[1:20]:
        stripped = line.lstrip(" ")
        if stripped.startswith('"'):
            n = len(line) - len(stripped)
            return n if 0 < n <= 8 else 1
    return 1


def _notebook_plan(path: Path, label: str, args: dict[str, Any]) -> tuple[TextFile, str, str]:
    """``(file, new text, what was done)`` or ValueError in words. BLOCKING."""
    tf = load_text(path, label)
    try:
        nb = json.loads(tf.text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} is not a valid notebook (JSON error at line {exc.lineno}: {exc.msg})") from None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise ValueError(f"{label} is not a Jupyter notebook (no `cells` list)")
    cells: list = nb["cells"]
    mode = str(args.get("edit_mode") or "replace").strip().lower()
    if mode not in NOTEBOOK_MODES:
        raise ValueError(f"edit_mode must be replace, insert or delete, got {mode!r}")
    cell_type = args.get("cell_type")
    if cell_type is not None:
        cell_type = str(cell_type).strip().lower()
        if cell_type not in ("code", "markdown", "raw"):
            raise ValueError(f"cell_type must be code, markdown or raw, got {cell_type!r}")
    index: int | None = None
    cell_id = args.get("cell_id")
    if isinstance(cell_id, str) and cell_id.strip():
        found = [i for i, c in enumerate(cells) if isinstance(c, dict) and c.get("id") == cell_id.strip()]
        if not found:
            raise ValueError(f"no cell with id {cell_id!r} in {label}")
        index = found[0]
        if mode == "insert":
            index += 1  # insert AFTER the named cell
    elif args.get("cell_index") is not None:
        index = _int_arg(args["cell_index"], "cell_index", minimum=0)
    else:
        raise ValueError("give `cell_index` (0-based) or `cell_id`")
    limit = len(cells) if mode == "insert" else len(cells) - 1
    if index > limit:
        raise ValueError(
            f"cell_index {index} is out of range — {label} has {len(cells)} cell(s)"
            + (" (insert takes 0 to the count)" if mode == "insert" else "")
        )
    new_source = args.get("new_source")
    if mode != "delete" and not isinstance(new_source, str):
        raise ValueError("`new_source` is required to replace or insert a cell")

    def _blank(kind: str) -> dict[str, Any]:
        cell: dict[str, Any] = {"cell_type": kind, "metadata": {}, "source": []}
        major = nb.get("nbformat") if isinstance(nb.get("nbformat"), int) else 4
        minor = nb.get("nbformat_minor") if isinstance(nb.get("nbformat_minor"), int) else 0
        if major >= 4 and (minor >= 5 or any(isinstance(c, dict) and "id" in c for c in cells)):
            cell["id"] = uuid.uuid4().hex[:8]
        if kind == "code":
            cell["execution_count"] = None
            cell["outputs"] = []
        return cell

    if mode == "delete":
        del cells[index]
        done = f"deleted cell {index}"
    elif mode == "insert":
        cell = _blank(cell_type or "code")
        cell["source"] = _source_lines(new_source)
        cells.insert(index, cell)
        done = f"inserted a {cell['cell_type']} cell at {index}"
    else:
        cell = cells[index]
        if not isinstance(cell, dict):
            raise ValueError(f"cell {index} of {label} is not a cell object")
        if cell_type and cell_type != cell.get("cell_type"):
            cell["cell_type"] = cell_type
            if cell_type == "code":
                cell.setdefault("execution_count", None)
                cell.setdefault("outputs", [])
            else:
                cell.pop("execution_count", None)
                cell.pop("outputs", None)
        cell["source"] = _source_lines(new_source)
        done = f"replaced cell {index}"
        if cell.get("cell_type") == "code" and (cell.get("outputs") or cell.get("execution_count") is not None):
            # Old outputs describe the old code: cleared, and said so.
            cell["outputs"] = []
            cell["execution_count"] = None
            done += " (its old outputs were cleared)"
    new_text = json.dumps(nb, indent=_indent_of(tf.text), ensure_ascii=False) + "\n"
    json.loads(new_text)  # the file written is always valid JSON
    return tf, new_text, done


class NotebookEditTool(Tool):
    name = "notebook_edit"
    description = (
        "Edit one cell of a Jupyter notebook (.ipynb) in the workspace: "
        "edit_mode replace (default), insert or delete; pick the cell by "
        "`cell_index` (0-based) or `cell_id` (insert with a cell_id goes AFTER "
        "that cell); `new_source` is the cell's whole new text; `cell_type` "
        "code / markdown (required to insert, optional to change a cell's "
        "type). Replacing a code cell clears its old outputs. Reversible."
    )
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "edit_mode": {"type": "string", "enum": list(NOTEBOOK_MODES)},
            "cell_index": {"type": "integer"},
            "cell_id": {"type": "string"},
            "new_source": {"type": "string"},
            "cell_type": {"type": "string", "enum": ["code", "markdown", "raw"]},
        },
        "required": ["path"],
    }

    @staticmethod
    def _path_arg(args: dict[str, Any]) -> str:
        return str(args.get("path") or args.get("notebook_path") or "")

    preflight_state_tests = ()

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: ``execute``'s own path check (inside the folder,
        fs_policy, and Client Wall)."""
        label = self._path_arg(args)
        if not label:
            return ""
        try:
            target = safe_path(ctx.workspace, label)
        except (PermissionError, ValueError, OSError) as exc:
            return str(exc)
        ok, err, *_rest = _harness_fs_and_wall(target, ctx, is_dir=False, action="write")
        if not ok:
            return err
        return ""

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        label = self._path_arg(args)
        try:
            target = safe_path(ctx.workspace, label)
        except Exception:  # noqa: BLE001
            return None

        def _capture() -> "dict[str, Any] | None":
            from ..tools.builtins import _builtins_wall_text_ok

            ok, _err, wall_active, turn, cmap, wall_check_text = _harness_fs_and_wall(
                target, ctx, is_dir=False, action="write"
            )
            if not ok:
                return None
            if not target.is_file() or target.suffix.lower() != ".ipynb":
                return None
            try:
                tf = load_text(target, label)
                if wall_active and wall_check_text and not _builtins_wall_text_ok(target, tf.text, turn, cmap):
                    return None
                tf, new_text, _done = _notebook_plan(target, label, args)
            except (TextFileError, ValueError):
                return None
            return make_file_descriptor(
                ctx.config.home,
                kind="file_restore",
                path=label,
                mode="raw",
                prior_bytes=tf.raw,
                pre_sha256=sha256_bytes(tf.raw),
                post_sha256=sha256_bytes(tf.encode(new_text)),
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..tools.builtins import _builtins_wall_text_ok

        label = self._path_arg(args)
        if not label:
            return ToolResult(ok=False, error="`path` is required (the .ipynb file)")
        path = safe_path(ctx.workspace, label)
        ok, err, wall_active, turn, cmap, wall_check_text = await asyncio.to_thread(
            _harness_fs_and_wall, path, ctx, is_dir=False, action="write"
        )
        if not ok:
            return ToolResult(ok=False, error=err)
        reason = await asyncio.to_thread(missing_file_reason, path, label, ctx.workspace)
        if reason is not None:
            return ToolResult(ok=False, error=reason)
        if path.suffix.lower() != ".ipynb":
            return ToolResult(ok=False, error=f"{label} is not a .ipynb notebook — use edit_file for other files")

        def _apply() -> str:
            if wall_active and wall_check_text:
                tf_check = load_text(path, label)
                if not _builtins_wall_text_ok(path, tf_check.text, turn, cmap):
                    raise _WallDenied("That file references client work and cannot be changed here.")
            tf, new_text, done = _notebook_plan(path, label, args)
            atomic_write_bytes(path, tf.encode(new_text))  # v1.504.0 (4.4)
            return done

        try:
            done = await asyncio.to_thread(_apply)
        except _WallDenied as exc:
            return ToolResult(ok=False, error=str(exc))
        except (TextFileError, ValueError) as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        check = await check_line(path)
        data: dict[str, Any] = {"path": label, "abs_path": str(path), "done": done}
        if check:
            data["check"] = check
        return ToolResult(ok=True, output=with_check(f"{done} in {label}", check), data=data)


# =========================================================================== #
# MCP resources
# =========================================================================== #

#: One pack's list request, and one read, are bounded by these.
RESOURCE_LIST_TIMEOUT_S = 5.0
RESOURCE_READ_TIMEOUT_S = 15.0
#: Rows listed, and characters of one resource returned, at most.
MAX_RESOURCE_ROWS = 200
RESOURCE_CHARS = 20_000


def _live_clients() -> dict[str, Any]:
    from ..mcp import tools as _mcp_tools

    try:
        return dict(_mcp_tools.live_clients() or {})
    except Exception:  # noqa: BLE001 — no packs is an answer, never a crash
        return {}


def _resource_text(result: Any) -> str:
    parts: list[str] = []
    contents = result.get("contents") if isinstance(result, dict) else None
    for item in contents or []:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if isinstance(text, str):
            parts.append(text)
        elif "blob" in item:
            mime = str(item.get("mimeType") or "application/octet-stream")
            parts.append(f"[binary {mime} content omitted]")
    return "\n\n".join(parts)


def _prompt_text(result: Any) -> str:
    """A filled-in prompt (``prompts/get``) as plain text: each message as
    ``role: text`` (v1.577.0)."""
    parts: list[str] = []
    messages = result.get("messages") if isinstance(result, dict) else None
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        blocks = content if isinstance(content, list) else [content]
        for b in blocks:
            role = m.get("role") or "user"
            if isinstance(b, dict) and isinstance(b.get("text"), str):
                parts.append(f"{role}: {b['text']}")
            elif isinstance(b, dict) and isinstance(b.get("resource"), dict) \
                    and isinstance(b["resource"].get("text"), str):
                parts.append(f"{role}: {b['resource']['text']}")
    return "\n\n".join(parts)


def _server_config_row(server_name: str, ctx: ToolContext) -> dict[str, Any]:
    """Locate the saved config dict for MCP server *server_name* (from
    ``ctx.config.mcp_servers`` first, falling back to ``mcp.policy._row``)."""
    cfg_rows = getattr(getattr(ctx, "config", None), "mcp_servers", None)
    if isinstance(cfg_rows, list):
        for r in cfg_rows:
            if isinstance(r, dict) and str(r.get("name") or "") == server_name:
                return r
    try:
        from ..mcp import policy as _mcp_policy

        found = _mcp_policy._row(server_name)
        if isinstance(found, dict):
            return found
    except Exception:  # noqa: BLE001
        pass
    return {}


def _check_mcp_resource_access(
    server_name: str,
    args: dict[str, Any],
    ctx: ToolContext,
    *,
    tool_name: str,
) -> tuple[str, bool]:
    """C6-A4 (P0): Enforce locked/local_only app guards, ``kits/scope``,
    ``kits/reach``, and ask-each-use consent for ``mcp_list_resources`` and
    ``mcp_read_resource``. Returns ``(refusal_or_empty, is_local_only)``.
    BLOCKING."""
    from urllib.parse import unquote, urlparse

    from ..mcp import policy as _mcp_policy
    from ..mcp.tools import chat_only_refusal, local_only_refusal
    from ..providers import egress as _egress
    from ..tools.registry import current_call_scope

    row = _server_config_row(server_name, ctx)
    is_locked = bool(row.get("locked"))
    is_local_only = bool(row.get("local_only") or is_locked)
    app_name = str(row.get("display_name") or row.get("app_name") or server_name)

    # 1. Locked / Local-only app guard (Microsoft 365, etc.)
    if is_local_only:
        ref = chat_only_refusal(app_name, ctx) or local_only_refusal(app_name)
        if ref:
            return ref, True

    # 2 & 3. Per-project extension switch (kits/scope) and P6 reach / Local-only
    # boundary (kits/reach), delegated through tools.registry to preserve the
    # harness -> tools -> kits dependency boundary.
    home = getattr(getattr(ctx, "config", None), "home", None)
    if home:
        from ..tools.registry import check_extension_scope_and_reach

        reach_args: dict[str, Any] = dict(args or {})
        raw_uri = str(reach_args.get("uri") or "").strip()
        if raw_uri.lower().startswith("file://"):
            parsed_uri = urlparse(raw_uri)
            uri_path = unquote(parsed_uri.path or "")
            netloc = unquote(parsed_uri.netloc or "").strip()
            if netloc and netloc.lower() != "localhost":
                if len(netloc) == 2 and netloc[0].isalpha() and netloc[1] == ":":
                    uri_path = f"{netloc}{uri_path}"
                else:
                    uri_path = f"//{netloc}{uri_path}"
            elif os.name == "nt" and len(uri_path) >= 3 and uri_path[0] == "/" and uri_path[2] == ":":
                uri_path = uri_path[1:]
            if uri_path:
                reach_args["path"] = uri_path

        local_only_active = bool(getattr(ctx, "local_only", False))
        if not local_only_active:
            try:
                local_only_active = bool(_egress.current_scope().on)
            except Exception:  # noqa: BLE001 — fail closed
                local_only_active = True
        remote_http = bool(
            str(row.get("transport") or "").strip().lower()
            in ("http", "sse", "streamable-http", "streamable_http")
            or str(row.get("url") or "").strip()
            or str(row.get("url_secret") or "").strip()
        )
        policy_deny = check_extension_scope_and_reach(
            home,
            server_name,
            tool_name,
            reach_args,
            project_id=getattr(ctx, "project_id", None),
            workspace=getattr(ctx, "workspace", None),
            local_only=local_only_active,
            remote_http=remote_http,
        )
        if policy_deny:
            return policy_deny, is_local_only

    # 4. Ask-each-use consent policy (locked apps & approval == "ask")
    # C15-A14 (P1): Require a SERVER-SCOPED consent token
    # (`<tool_name>:<server_name>` or `mcp__<server_name>`), NEVER bare
    # `tool_name in card_allow`, so approving a resource read for one pack
    # cannot silently authorize locked apps (e.g. Microsoft 365) or other
    # ask-each-use packs.
    live_pol = _mcp_policy.policy(server_name)
    row_approval = _mcp_policy.normalise_approval(row.get("approval"))
    needs_consent = bool(
        is_locked
        or live_pol.approval == _mcp_policy.APPROVAL_ASK
        or row_approval == _mcp_policy.APPROVAL_ASK
    )
    if needs_consent:
        cs = current_call_scope()
        card_allow = cs.card_allow if cs is not None else None
        consented = bool(
            card_allow is not None
            and (
                f"{tool_name}:{server_name}" in card_allow
                or f"mcp__{server_name}" in card_allow
            )
        )
        if not consented:
            return (
                f"'{app_name}' requires your approval before each use — `{tool_name}` was not run without explicit card consent.",
                is_local_only,
            )

    return "", is_local_only


class McpListResourcesTool(Tool):
    name = "mcp_list_resources"
    description = (
        "List the resources (files, records, documents) your connected apps "
        "offer, each as `app: uri — name`. Optional `server` = one app's name. "
        "Read one with mcp_read_resource."
    )
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: C6-A4 (P0): Resource URIs, titles, and prompt descriptions come from
    #: third-party MCP servers and must be scanned/fenced as untrusted content.
    returns_untrusted_content = True
    input_schema = {
        "type": "object",
        "properties": {"server": {"type": "string", "description": "Only this connected app."}},
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..mcp.tools import _hold_chat_local

        clients = _live_clients()
        want = str(args.get("server") or "").strip()
        if want:
            if want not in clients:
                names = ", ".join(sorted(clients)) or "none"
                return ToolResult(ok=False, error=f"no connected app named {want!r} is running (running: {names})")
            clients = {want: clients[want]}
        if not clients:
            return ToolResult(ok=True, output="No connected apps are running.", data={"count": 0})

        # C6-A4 (P0): Enforce locked/local_only, kits/scope, kits/reach, and
        # ask-each-use consent BEFORE calling list_resources / list_prompts.
        allowed_clients: dict[str, Any] = {}
        local_only_servers: list[str] = []
        refused_notes: list[str] = []
        for srv_name in sorted(clients):
            refusal, is_lo = await asyncio.to_thread(
                _check_mcp_resource_access,
                srv_name,
                args,
                ctx,
                tool_name=self.name,
            )
            if refusal:
                if want:
                    return ToolResult(ok=False, error=refusal)
                refused_notes.append(f"{srv_name} ({refusal})")
                continue
            allowed_clients[srv_name] = clients[srv_name]
            if is_lo:
                local_only_servers.append(srv_name)
        clients = allowed_clients
        if not clients:
            out = "The running apps offer no resources."
            if refused_notes:
                out += "\n\n[not listed: " + "; ".join(refused_notes) + "]"
            return ToolResult(
                ok=True,
                output=out,
                data={"count": 0, "shown": 0, "failed": len(refused_notes)},
            )

        async def _one(name: str, client: Any):
            # v1.577.0: an app's own row may set its resource time limit.
            from ..mcp.policy import resource_limits

            list_s = resource_limits(name, RESOURCE_READ_TIMEOUT_S, RESOURCE_CHARS)[0]
            list_s = max(list_s, RESOURCE_LIST_TIMEOUT_S)
            try:
                rows = await asyncio.wait_for(client.list_resources(), list_s)
                return name, rows, ""
            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, TimeoutError):
                return name, None, f"{name} took too long to answer"
            except Exception as exc:  # noqa: BLE001 — one bad app is named, never fatal
                text = str(exc)
                if "-32601" in text or "method not found" in text.lower():
                    return name, [], ""
                return name, None, f"{name} could not be reached"

        async def _prompts(name: str, client: Any) -> list[str]:
            # v1.577.0: an app's prompts are offered too (filled in through
            # mcp_read_resource's `prompt`). Best effort, never fatal.
            lister = getattr(client, "list_prompts", None)
            if not callable(lister):
                return []
            try:
                rows = await asyncio.wait_for(lister(), RESOURCE_LIST_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                return []
            out = []
            for r in rows or []:
                if isinstance(r, dict) and isinstance(r.get("name"), str):
                    args = ", ".join(
                        str(a.get("name")) for a in (r.get("arguments") or [])
                        if isinstance(a, dict) and a.get("name")
                    )
                    desc = " ".join(str(r.get("description") or "").split())[:200]
                    out.append(
                        f"{name}: prompt {r['name'][:200]}" + (f" ({args})" if args else "")
                        + (f" — {desc}" if desc else "")
                    )
            return out

        results = await asyncio.gather(*(_one(n, clients[n]) for n in sorted(clients)))
        prompt_rows = await asyncio.gather(*(_prompts(n, clients[n]) for n in sorted(clients)))
        for srv_name in local_only_servers:
            await _hold_chat_local(ctx, srv_name)
        lines: list[str] = []
        failed: list[str] = list(refused_notes)
        total = 0
        for name, rows, err in results:
            if rows is None:
                failed.append(err)
                continue
            for r in rows:
                if not isinstance(r, dict) or not isinstance(r.get("uri"), str):
                    continue
                total += 1
                if len(lines) >= MAX_RESOURCE_ROWS:
                    continue
                label = str(r.get("title") or r.get("name") or "")[:200]
                mime = str(r.get("mimeType") or "")[:100]
                line = f"{name}: {r['uri'][:2000]}"
                if label:
                    line += f" — {label}"
                if mime:
                    line += f" ({mime})"
                lines.append(line)
        prompt_lines = [line for rows in prompt_rows for line in rows][:MAX_RESOURCE_ROWS]
        out = "\n".join(lines) if lines else "The running apps offer no resources."
        if prompt_lines:
            out += "\n\n" + "\n".join(prompt_lines)
        if total > len(lines):
            out += f"\n\n[{total - len(lines):,} more not shown — pass `server` to list one app]"
        if failed:
            out += "\n\n[not listed: " + "; ".join(failed) + "]"
        return ToolResult(ok=True, output=out, data={"count": total, "shown": len(lines), "failed": len(failed)})


class McpReadResourceTool(Tool):
    name = "mcp_read_resource"
    description = (
        "Read one resource a connected app offers: `server` (the app's name) "
        "and `uri` (from mcp_list_resources). Or fill in one of its prompts: "
        "`server`, `prompt` (its name) and `arguments`. The text comes back as "
        "data from that app, cut to 20,000 characters (an app may set its own)."
    )
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: An app's resource is third-party content: fenced and scanned.
    returns_untrusted_content = True
    input_schema = {
        "type": "object",
        "properties": {
            "server": {"type": "string"},
            "uri": {"type": "string"},
            "prompt": {"type": "string", "description": "A prompt's name, instead of `uri`."},
            "arguments": {"type": "object", "description": "The prompt's arguments."},
        },
        "required": ["server"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..mcp.tools import _hold_chat_local

        name = str(args.get("server") or "").strip()
        uri = str(args.get("uri") or "").strip()
        prompt = str(args.get("prompt") or "").strip()
        if not uri and not prompt:
            return ToolResult(ok=False, error="`uri` is required (or `prompt`, a prompt's name)")
        clients = _live_clients()
        client = clients.get(name)
        if client is None or not callable(getattr(client, "read_resource", None)):
            names = ", ".join(sorted(clients)) or "none"
            return ToolResult(ok=False, error=f"no connected app named {name!r} is running (running: {names})")
        # C6-A4 (P0): Enforce locked/local_only, kits/scope, kits/reach, and
        # ask-each-use consent BEFORE calling read_resource / get_prompt.
        refusal, is_local_only = await asyncio.to_thread(
            _check_mcp_resource_access,
            name,
            args,
            ctx,
            tool_name=self.name,
        )
        if refusal:
            return ToolResult(ok=False, error=refusal)
        from ..mcp.policy import resource_limits

        _list_s, read_s, cap = resource_limits(name, RESOURCE_READ_TIMEOUT_S, RESOURCE_CHARS)
        what = uri or f"the prompt {prompt}"
        try:
            if prompt and not uri:
                raw_args = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                getter = getattr(client, "get_prompt", None)
                if not callable(getter):
                    return ToolResult(ok=False, error=f"{name} does not offer prompts")
                result = await asyncio.wait_for(
                    getter(prompt, {str(k): str(v) for k, v in raw_args.items()}), read_s
                )
            else:
                result = await asyncio.wait_for(client.read_resource(uri), read_s)
        except asyncio.CancelledError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            return ToolResult(ok=False, error=f"{name} took too long to send {what}")
        except Exception as exc:  # noqa: BLE001 — named, never a traceback
            return ToolResult(ok=False, error=f"{name} could not send {what}: {type(exc).__name__}")
        if is_local_only:
            await _hold_chat_local(ctx, name)
        text = _prompt_text(result) if (prompt and not uri) else _resource_text(result)
        cut = len(text) > cap
        if cut:
            text = text[:cap] + (
                f"\n\n[cut: the first {cap:,} of {len(text):,} characters were shown]"
            )
        return ToolResult(
            ok=True,
            output=text or "(the resource is empty)",
            data={"server": name, "uri": uri, "chars": len(text), "truncated": cut},
        )


# =========================================================================== #
# file_outline (v1.790.0, F5)
# =========================================================================== #

MAX_OUTLINE_BYTES = 2_000_000
DEFAULT_OUTLINE_MAX_SYMBOLS = 200
HARD_OUTLINE_MAX_SYMBOLS = 500

_OUTLINE_PY_SUFFIXES = frozenset({".py", ".pyi", ".pyw"})
_OUTLINE_JS_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
_OUTLINE_RS_SUFFIXES = frozenset({".rs"})
_OUTLINE_GO_SUFFIXES = frozenset({".go"})
_OUTLINE_BRACE_SUFFIXES = frozenset({".java", ".cs", ".kt", ".kts", ".swift", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".php"})
_OUTLINE_RB_SUFFIXES = frozenset({".rb"})

_OUTLINE_JS_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:export[ \t]+(?:default[ \t]+)?)?(?:declare[ \t]+)?(?:abstract[ \t]+)?"
    r"(?:(?:public|private|protected|static|readonly|override)[ \t]+)*"
    r"(?:(?P<async>async)[ \t]+)?"
    r"(?:(?P<kind>function\*?|class|interface|type|enum)[ \t]+(?P<name>[A-Za-z_$][\w$]{0,80})"
    r"|(?:const|let|var)[ \t]+(?P<cname>[A-Za-z_$][\w$]{0,80})[ \t]*(?::[^=\n]{0,80})?=[ \t]*(?:async[ \t]+)?(?:function\b|\([^)\n]{0,160}\)[ \t]*(?::[^=\n]{0,80})?=>|[A-Za-z_$][\w$]*[ \t]*=>)"
    r"|(?P<mname>[A-Za-z_$][\w$]{0,80})[ \t]*\([^)\n]{0,160}\)[ \t]*(?::[^{=\n]{0,80})?\{)",
)
_JS_CONTROL_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "else", "try", "do", "return", "throw", "new"})
_OUTLINE_RS_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:pub(?:\([^)]*\))?[ \t]+)?(?:unsafe[ \t]+)?(?:async[ \t]+)?(?:const[ \t]+)?"
    r"(?P<kind>fn|struct|enum|trait|impl|mod|type)[ \t]+(?P<name>[A-Za-z_][\w:<>, ]{0,80})"
)
_OUTLINE_GO_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:(?P<kind>func)[ \t]+(?:\([^)]*\)[ \t]+)?(?P<name>[A-Za-z_][\w]{0,80})"
    r"|(?P<tkind>type)[ \t]+(?P<tname>[A-Za-z_][\w]{0,80})[ \t]+(?:struct|interface)\b)"
)
_OUTLINE_BRACE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:(?:public|private|protected|internal|static|final|abstract|virtual|override|async|sealed|partial|inline|extern|const|constexpr)[ \t]+)*"
    r"(?:(?P<kind>class|struct|interface|enum|record|namespace|protocol|extension)[ \t]+(?P<name>[A-Za-z_][\w]{0,80})"
    r"|(?:[A-Za-z_][\w<>,\[\]\s*&?:]{0,60}[ \t]+)(?P<fname>[A-Za-z_~][\w]{0,80})[ \t]*\([^;{\n]{0,160}\)[ \t]*(?:const[ \t]*)?(?:throws[ \t]+[\w,\s]+)?\{)"
)
_OUTLINE_RB_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<kind>class|module|def)[ \t]+(?P<name>[A-Za-z_][\w.:!?=]{0,80})")
_OUTLINE_PY_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<kind>async[ \t]+def|def|class)[ \t]+(?P<name>[A-Za-z_]\w{0,80})"
)


def _python_outline(source: str, max_symbols: int) -> list[str] | None:
    """AST-based line-numbered symbol outline for Python (never executes code).
    Returns ``None`` on ``SyntaxError`` (caller falls back to Python regex), and
    ``[]`` for valid Python with zero top-level classes/functions."""
    try:
        tree = ast.parse(source, filename="<ij-file-outline>")
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return None
    out: list[str] = []

    def _sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        args = [a.arg for a in node.args.posonlyargs] + [a.arg for a in node.args.args]
        if node.args.vararg:
            args.append("*" + node.args.vararg.arg)
        args.extend(a.arg for a in node.args.kwonlyargs)
        if node.args.kwarg:
            args.append("**" + node.args.kwarg.arg)
        shown = ", ".join(args[:8]) + (", ..." if len(args) > 8 else "")
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        return f"{prefix} {node.name}({shown})"

    def _visit(body: list[ast.stmt], depth: int) -> None:
        pad = "  " * depth
        for node in body:
            if len(out) >= max_symbols:
                return
            if isinstance(node, ast.ClassDef):
                end = getattr(node, "end_lineno", node.lineno) or node.lineno
                out.append(f"{pad}L{node.lineno}-L{end} class {node.name}")
                if depth < 2:
                    _visit(node.body, depth + 1)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end = getattr(node, "end_lineno", node.lineno) or node.lineno
                out.append(f"{pad}L{node.lineno}-L{end} {_sig(node)}")

    _visit(tree.body, 0)
    return out


def _regex_outline(source: str, suffix: str, max_symbols: int) -> list[str]:
    """Bounded regex line-numbered symbol outline for non-Python source files."""
    out: list[str] = []
    lines = source.split("\n")
    for lineno, line in enumerate(lines, 1):
        if len(out) >= max_symbols:
            break
        if len(line) > 400:
            continue
        if suffix in _OUTLINE_JS_SUFFIXES:
            m = _OUTLINE_JS_RE.match(line)
            if not m:
                continue
            indent = "  " if m.group("indent") else ""
            if m.group("kind") and m.group("name"):
                kind = m.group("kind")
                prefix = "async " if m.group("async") and kind.startswith("function") else ""
                out.append(f"{indent}L{lineno} {prefix}{kind} {m.group('name')}")
            elif m.group("cname"):
                out.append(f"{indent}L{lineno} function {m.group('cname')}")
            elif m.group("mname"):
                mn = m.group("mname")
                if mn not in _JS_CONTROL_KEYWORDS and m.group("indent"):
                    out.append(f"{indent}L{lineno} {mn}()")
        elif suffix in _OUTLINE_RS_SUFFIXES:
            m = _OUTLINE_RS_RE.match(line)
            if m:
                indent = "  " if m.group("indent") else ""
                name = m.group("name").strip().rstrip("{").strip()
                out.append(f"{indent}L{lineno} {m.group('kind')} {name}")
        elif suffix in _OUTLINE_GO_SUFFIXES:
            m = _OUTLINE_GO_RE.match(line)
            if m:
                indent = "  " if m.group("indent") else ""
                kind = m.group("kind") or m.group("tkind")
                name = m.group("name") or m.group("tname")
                out.append(f"{indent}L{lineno} {kind} {name}")
        elif suffix in _OUTLINE_RB_SUFFIXES:
            m = _OUTLINE_RB_RE.match(line)
            if m:
                indent = "  " if m.group("indent") else ""
                out.append(f"{indent}L{lineno} {m.group('kind')} {m.group('name')}")
        else:
            m = _OUTLINE_BRACE_RE.match(line)
            if not m:
                continue
            indent = "  " if m.group("indent") else ""
            if m.group("kind") and m.group("name"):
                out.append(f"{indent}L{lineno} {m.group('kind')} {m.group('name')}")
            elif m.group("fname") and m.group("fname") not in _JS_CONTROL_KEYWORDS:
                out.append(f"{indent}L{lineno} {m.group('fname')}()")
    return out


def _python_regex_outline(source: str, max_symbols: int) -> list[str]:
    """Dedicated Python regex outline used ONLY when AST parsing hits SyntaxError."""
    out: list[str] = []
    for lineno, line in enumerate(source.split("\n"), 1):
        if len(out) >= max_symbols:
            break
        if len(line) > 400:
            continue
        m = _OUTLINE_PY_RE.match(line)
        if not m:
            continue
        indent = "  " if m.group("indent") else ""
        kind = " ".join(m.group("kind").split())
        out.append(f"{indent}L{lineno} {kind} {m.group('name')}")
    return out


def outline_source(source: str, suffix: str, *, max_symbols: int = DEFAULT_OUTLINE_MAX_SYMBOLS) -> list[str]:
    """Return a bounded, line-numbered list of symbols in ``source`` without
    executing any project code. Pure."""
    cap = max(1, min(int(max_symbols or DEFAULT_OUTLINE_MAX_SYMBOLS), HARD_OUTLINE_MAX_SYMBOLS))
    suf = str(suffix or "").lower()
    text = str(source or "").replace("\r\n", "\n")
    if suf in _OUTLINE_PY_SUFFIXES:
        syms = _python_outline(text, cap)
        if syms is not None:
            return syms
        return _python_regex_outline(text, cap)
    return _regex_outline(text, suf, cap)


class FileOutlineTool(Tool):
    name = "file_outline"
    description = (
        "List the classes, functions, methods, interfaces, types, and structs in "
        "a workspace source file with their 1-based line numbers, without reading "
        "the whole file. Useful before calling read_file with offset and limit. "
        "Never runs project code."
    )
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True
    marks_own_source = True
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Source file path relative to the workspace."},
            "max_symbols": {
                "type": "integer",
                "description": "Maximum number of symbols to show (default 200, max 500).",
            },
        },
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..tools.builtins import _as_own_source, _DOC_EXTENSIONS, own_source_path

        where = str(args.get("path") or "").strip()
        if not where:
            return _as_own_source(ToolResult(ok=False, error="`path` is required"))
        try:
            target = safe_path(ctx.workspace, where)
        except Exception as exc:  # noqa: BLE001
            return _as_own_source(ToolResult(ok=False, error=str(exc)))
        max_sym = DEFAULT_OUTLINE_MAX_SYMBOLS
        if args.get("max_symbols") is not None:
            try:
                max_sym = min(
                    HARD_OUTLINE_MAX_SYMBOLS,
                    _int_arg(args.get("max_symbols"), "max_symbols", minimum=1),
                )
            except ValueError as exc:
                return _as_own_source(ToolResult(ok=False, error=str(exc)))

        def _read_and_outline() -> tuple[str | None, list[str], int, bool]:
            from ..tools.builtins import _builtins_wall_text_ok

            ok, err_w, wall_active, turn, cmap, wall_check_text = _harness_fs_and_wall(
                target, ctx, is_dir=False, action="read"
            )
            if not ok:
                return err_w, [], 0, False
            reason = missing_file_reason(target, where, ctx.workspace)
            if reason is not None:
                return reason, [], 0, False
            try:
                size = target.stat().st_size
            except OSError as exc:
                return f"could not stat {where}: {exc}", [], 0, False
            if size > MAX_OUTLINE_BYTES:
                return f"{where} is over {MAX_OUTLINE_BYTES:,} bytes — too large to outline", [], 0, False
            try:
                raw = target.read_bytes()
            except OSError as exc:
                return f"could not read {where}: {exc}", [], 0, False
            if b"\x00" in raw and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
                return f"{where} is a binary file, not source text", [], 0, False
            try:
                text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", errors="replace")
            if wall_active and wall_check_text and not _builtins_wall_text_ok(target, text, turn, cmap):
                return "That file references client work and cannot be shared here.", [], 0, False
            total_lines = text.replace("\r\n", "\n").count("\n") + (1 if text else 0)
            # Ask for max_sym + 1 to detect truncation cleanly.
            syms = outline_source(text, target.suffix, max_symbols=max_sym + 1)
            truncated = len(syms) > max_sym
            return None, syms[:max_sym], total_lines, truncated

        err, syms, total_lines, truncated = await asyncio.to_thread(_read_and_outline)
        if err is not None:
            return _as_own_source(ToolResult(ok=False, error=err))
        if not syms:
            out = f"{where} ({total_lines} lines): no top-level symbols detected."
        else:
            body = "\n".join(syms)
            tail = (
                f"\n[showing first {len(syms)} symbols; pass max_symbols to see more]"
                if truncated
                else ""
            )
            out = f"{where} ({total_lines} lines, {len(syms)} symbol{'s' if len(syms) != 1 else ''}):\n{body}{tail}"
        result = ToolResult(
            ok=True,
            output=out,
            data={"path": where, "lines": total_lines, "symbols": len(syms), "truncated": truncated},
        )
        if target.suffix.lower() not in _DOC_EXTENSIONS:
            from .command_env import is_build_call

            coding_ws = is_build_call(getattr(ctx, "session_id", ""))
            _own_args = (ctx.workspace, target, True) if coding_ws else (ctx.workspace, target)
            if await asyncio.to_thread(own_source_path, *_own_args):
                return _as_own_source(result)
        return result


class SymbolInfoTool(Tool):
    name = "symbol_info"
    description = (
        "Find definitions (signature, line range, docstring) and call-site references "
        "for a symbol (e.g. 'plan_tools' or 'Billing.charge') inside the workspace "
        "using fast AST parsing and ripgrep/bounded scan. Never starts an LSP server "
        "or runs project code."
    )
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True
    marks_own_source = True
    input_schema = {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Symbol name to look up (e.g. 'plan_tools' or 'ClassName.method').",
            },
            "path": {
                "type": "string",
                "description": "Optional workspace file or folder to narrow the search (default: workspace root).",
            },
            "max_refs": {
                "type": "integer",
                "description": "Maximum references/call sites to show (default 20, max 50).",
            },
            "include_refs": {
                "type": "boolean",
                "description": "Whether to include references/call sites (default true).",
            },
        },
        "required": ["symbol"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..tools.builtins import (
            _CODING_OWN_SOURCE_SUFFIXES,
            _DOC_EXTENSIONS,
            _as_own_source,
            own_source_path,
        )
        from .command_env import is_build_call
        from .symbols import DEFAULT_MAX_REFS, HARD_MAX_REFS, lookup_symbol, render_symbol_report

        symbol = str(args.get("symbol") or "").strip()
        if not symbol:
            return _as_own_source(ToolResult(ok=False, error="`symbol` is required"))
        raw_path = args.get("path")
        path_arg = str(raw_path).strip() if raw_path is not None and str(raw_path).strip() else None
        max_refs = DEFAULT_MAX_REFS
        if args.get("max_refs") is not None:
            try:
                max_refs = min(
                    HARD_MAX_REFS,
                    _int_arg(args.get("max_refs"), "max_refs", minimum=0),
                )
            except ValueError as exc:
                return _as_own_source(ToolResult(ok=False, error=str(exc)))
        include_refs = True
        if args.get("include_refs") is not None:
            try:
                include_refs = _bool_arg(args.get("include_refs"), "include_refs")
            except ValueError as exc:
                return _as_own_source(ToolResult(ok=False, error=str(exc)))

        coding_ws = is_build_call(getattr(ctx, "session_id", ""))

        def _run() -> tuple[str | None, Any, bool]:
            from ..tools.builtins import (
                _builtins_fs_read_allowed,
                _builtins_wall_file_text_ok,
                _builtins_wall_path_ok,
                _builtins_wall_text_ok,
            )
            from .symbols import SymbolReport

            try:
                target = safe_path(ctx.workspace, path_arg or ".")
            except (ValueError, PermissionError, OSError) as exc:
                return str(exc), None, False
            ok, err_w, wall_active, turn, cmap, wall_check_text = _harness_fs_and_wall(
                target, ctx, is_dir=target.is_dir(), action="read"
            )
            if not ok:
                return err_w, None, False
            try:
                report = lookup_symbol(
                    ctx.workspace,
                    symbol,
                    path=path_arg,
                    max_refs=max_refs,
                    include_refs=include_refs,
                )
            except (ValueError, FileNotFoundError, PermissionError, OSError) as exc:
                return str(exc), None, False
            ws_res = ctx.workspace.resolve()
            fs_cache: dict[str, bool] = {}
            text_cache: dict[str, bool] = {}
            allowed_cache: dict[str, bool] = {}

            def _rel_ok(rel: str) -> bool:
                if rel in allowed_cache:
                    return allowed_cache[rel]
                fp = ws_res / rel
                if not _builtins_fs_read_allowed(fp, fs_cache)[0]:
                    allowed_cache[rel] = False
                    return False
                if wall_active:
                    if not _builtins_wall_path_ok(fp, turn, cmap, is_dir=False):
                        allowed_cache[rel] = False
                        return False
                    if wall_check_text and not _builtins_wall_file_text_ok(fp, turn, cmap, text_cache):
                        allowed_cache[rel] = False
                        return False
                allowed_cache[rel] = True
                return True

            kept_defs = [d for d in report.definitions if _rel_ok(d.path)]
            kept_refs = [r for r in report.references if _rel_ok(r.path)]
            kept_paths = tuple(p for p in report.matched_paths if _rel_ok(p))
            filtered = (
                len(kept_defs) != len(report.definitions)
                or len(kept_refs) != len(report.references)
                or len(kept_paths) != len(report.matched_paths)
            )
            if filtered:
                report = SymbolReport(
                    symbol=report.symbol,
                    definitions=kept_defs,
                    references=kept_refs,
                    total_refs=len(kept_refs),
                    truncated=False if len(kept_refs) < report.total_refs else report.truncated,
                    reason=report.reason,
                    elapsed_ms=report.elapsed_ms,
                    matched_paths=kept_paths,
                )
            if wall_active and wall_check_text:
                rendered_check = render_symbol_report(report)
                if not _builtins_wall_text_ok(target, rendered_check, turn, cmap):
                    return "That symbol search references client work and cannot be shared here.", None, False
            is_own = False
            if not (target.is_file() and target.suffix.lower() in _DOC_EXTENSIONS):
                all_code = all(
                    Path(rel).suffix.lower() in _CODING_OWN_SOURCE_SUFFIXES
                    and Path(rel).suffix.lower() not in _DOC_EXTENSIONS
                    for rel in report.matched_paths
                )
                if all_code:
                    _own_args = (ctx.workspace, target, True) if coding_ws else (ctx.workspace, target)
                    is_own = bool(own_source_path(*_own_args))
            return None, report, is_own

        err, report, is_own = await asyncio.to_thread(_run)
        if err is not None:
            return _as_own_source(ToolResult(ok=False, error=err))
        out = render_symbol_report(report)
        result = ToolResult(
            ok=True,
            output=out,
            data={
                "symbol": report.symbol,
                "definitions": len(report.definitions),
                "references": len(report.references),
                "total_refs": report.total_refs,
                "truncated": report.truncated,
                "elapsed_ms": report.elapsed_ms,
            },
        )
        return _as_own_source(result) if is_own else result


def harness_tools() -> list[Tool]:
    """Every Phase 1 tool this module defines (the process tools live in
    :mod:`iron_jarvis.harness.process`)."""
    return [
        MultiEditTool(),
        ApplyPatchTool(),
        GlobTool(),
        FileOutlineTool(),
        SymbolInfoTool(),
        PlanUpdateTool(),
        NotebookEditTool(),
        McpListResourcesTool(),
        McpReadResourceTool(),
    ]
