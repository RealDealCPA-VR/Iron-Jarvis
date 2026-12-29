"""Work with what the browser downloaded: list it, rename it, move it, copy it.

v1.444.0 (the user's request: the app "should be aware of where the file was
downloaded and have the capability of working with these files in a safe way
and can rename, modify or move them").

Two tools over :class:`~iron_jarvis.browser.downloads.DownloadLedger`, the
kept list of the browser's verified downloads:

* ``downloads_list`` (allow, READONLY) — what the browser downloaded, where
  each file is now, from which site, how big, when;
* ``download_manage`` (ASK, REVERSIBLE) — rename, move or copy ONE downloaded
  file. The safety rules, each enforced here, not left to the model:

  - it acts only on a file the kept list names (its id or its current path):
    never an arbitrary file on the disk;
  - a network share or device spelling is refused by its text before anything
    touches the disk (a path on a share is an SMB connection — the v1.379.0
    lesson);
  - a destination folder must be one this app may work in
    (``fs_policy.root_problem``: absolute, a folder here, not protected, not
    outside the user's folder limits, writable) or the turn's own work folder;
  - it NEVER overwrites: a rename to a name that exists is refused; a move or
    copy into a folder that has the name gets " (2)", " (3)" … and says so;
  - every change is undoable from the receipt and the history: a rename or
    move is put back (refused if the file was changed or the old place is
    taken again); an undone COPY is moved to Iron Jarvis's trash, never
    deleted;
  - it is ask tier (a card every time) and denied under low trust (a page the
    browser read can say anything).

To CHANGE a downloaded file's contents, ``copy`` it into the work folder (no
``to``): the ordinary file and document tools then edit the copy there, with
their own undo, and the original download stays as it came.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..browser.downloads import DownloadLedger, same_path
from .base import Reversibility, Tool, ToolContext, ToolResult
from .undo import make_file_descriptor, read_envelope

#: Characters Windows refuses in a file name, plus the separators.
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}
#: A copy larger than this is checked by size at undo, not by its hash.
_HASH_LIMIT = 256 * 1024 * 1024
#: The undo journal kind of this tool's changes.
UNDO_KIND = "download_change"


def _size(n: Any) -> str:
    if not isinstance(n, int) or n < 0:
        return "size unknown"
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return "size unknown"


def _ago(at: str) -> str:
    try:
        when = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        secs = int((datetime.now(timezone.utc) - when).total_seconds())
    except Exception:  # noqa: BLE001
        return ""
    if secs < 90:
        return "just now"
    if secs < 5400:
        return f"{secs // 60} min ago"
    if secs < 129600:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} d ago"


def _one_line(value: Any) -> str:
    """A website-chosen value on one line, with no backtick to pose as code."""
    return " ".join(str(value or "").split()).replace("`", "'")


def _said(words: str) -> str:
    """A sentence of ``download_manage`` that names a file (v1.509.0, second
    review B8). The name is the website's choice and this answer is not
    fenced, so a fence marker in it is defanged; the exact path stays in
    ``data`` and the file is still reached by its id."""
    from ..computeruse.safety import defang_fence_markers

    safe = defang_fence_markers(words)
    if safe == words:
        return words
    return safe + " (The file's name is shown changed here; use its id.)"


def _network_or_device(raw: str) -> bool:
    s = str(raw or "").strip()
    if not s:
        return False
    if s.startswith(("\\\\", "//", "\\??\\", "/??/")):
        return True
    if len(s) >= 2 and s[0] in ("\\", "/") and s[1] in ("\\", "/"):
        return True
    try:
        from ..harness.code_editor import _network_or_device as check

        return bool(check(s))
    except Exception:  # noqa: BLE001 — fall back to the plain spelling rule
        return False


def name_problem(name: str) -> str | None:
    """Why ``name`` cannot be a Windows file name, or None."""
    if not name or name in (".", ".."):
        return "the new name is empty"
    if _BAD_NAME_CHARS.search(name):
        return 'a file name cannot hold < > : " / \\ | ? * (give the name only, not a folder)'
    if name.endswith((" ", ".")):
        return "a file name cannot end with a space or a dot"
    if name.split(".")[0].lower() in _RESERVED:
        return f"Windows reserves the name {name.split('.')[0].upper()}"
    if len(name) > 200:
        return "the new name is longer than 200 characters"
    return None


def free_name(folder: Path, name: str) -> Path:
    """``folder/name``, or ``name (2).ext``, ``(3)`` … — the first that is free."""
    target = folder / name
    if not os.path.lexists(target):
        return target
    stem, ext = Path(name).stem, Path(name).suffix
    for n in range(2, 1000):
        candidate = folder / f"{stem} ({n}){ext}"
        if not os.path.lexists(candidate):
            return candidate
    raise FileExistsError(f"too many files named like {name} in {folder}")


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _fingerprint(path: Path) -> dict[str, Any]:
    st = path.stat()
    out: dict[str, Any] = {"size": st.st_size}
    if st.st_size <= _HASH_LIMIT:
        out["sha256"] = _digest(path)
    return out


def _same_file_as(path: Path, print_: dict[str, Any]) -> bool:
    try:
        if not path.is_file() or path.stat().st_size != print_.get("size"):
            return False
        want = print_.get("sha256")
        return want is None or _digest(path) == want
    except OSError:
        return False


def _download_wall_context(ctx: ToolContext) -> tuple[bool, Any, Any, str]:
    """C7-A7 (P0): Client Wall state for browser download tools. Fails closed
    when ``not turn.ok`` or the client map is unreadable. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, None, None, ""
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        return True, turn, client_store.EMPTY_MAP, "The Client Wall could not be verified."
    engine = getattr(ctx, "engine", None)
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            if engine is None and not strict:
                return False, turn, None, ""
            return True, turn, None, "The Client Wall could not be verified."
    except Exception:  # noqa: BLE001 — fail closed
        if engine is None and not strict:
            return False, turn, None, ""
        return True, turn, None, "The Client Wall could not be verified."
    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )
    if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, ""
    return True, turn, cmap, ""


def _download_path_allowed(
    path: Path, turn: Any, cmap: Any, *, name: str = "", site: str = ""
) -> bool:
    """C7-A7 (P0): Verify a download path (written & resolved), filename, and
    origin site against the active Client Wall."""
    from ..workmap.clients import wall

    candidates: list[Path] = [path]
    try:
        resolved = path.resolve()
        if str(resolved) != str(path):
            candidates.append(resolved)
    except OSError:
        return False
    for cand in candidates:
        title = str(name or cand.stem)
        if not wall.may_tell(
            turn,
            cmap,
            folder=str(cand.parent),
            title=title,
            files=[str(cand)],
            snippet=str(site or ""),
        ):
            return False
        if not wall.may_tell(
            turn,
            cmap,
            folder=str(cand),
            title=str(name or cand.name),
            snippet=str(site or ""),
        ):
            return False
    return True


def _download_entry_allowed(entry: dict[str, Any], turn: Any, cmap: Any) -> bool:
    raw_path = str(entry.get("path") or "").strip()
    if not raw_path:
        return False
    return _download_path_allowed(
        Path(raw_path),
        turn,
        cmap,
        name=str(entry.get("name") or ""),
        site=str(entry.get("site") or ""),
    )


class DownloadsListTool(Tool):
    """The browser's downloads, newest first (read-only)."""

    name = "downloads_list"
    description = (
        "List the files YOUR BROWSER downloaded (through the Iron Jarvis browser "
        "add-on), newest first: an id, the file name, where it is now, the site it "
        "came from, its size and when. Use it to find 'the file I just downloaded'. "
        "Give `query` to filter by name or site. To rename, move or copy one of them "
        "use download_manage with its id; to read one, give its path to read_file "
        "or read_document."
    )
    reversibility = Reversibility.READONLY
    #: v1.509.0 (second review B8): a download's file name, and so its path,
    #: is chosen by the website it came from, and the site is a website's
    #: address. The whole list is outside text: every lane fences it and scans
    #: it (``wrap_untrusted`` defangs a fence marker in a name). The path is
    #: printed exactly inside the fence; ``data`` keeps every value as is.
    returns_untrusted_content = True
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "words in the name or site"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
    }

    def __init__(self, ledger: DownloadLedger) -> None:
        self.ledger = ledger

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            limit = max(1, min(50, int(args.get("limit") or 10)))
        except (TypeError, ValueError):
            limit = 10
        words = [w for w in str(args.get("query") or "").lower().split() if w]

        def _load_visible() -> list[dict[str, Any]]:
            all_rows = self.ledger.entries()
            wall_active, turn, cmap, wall_err = _download_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return []
                all_rows = [r for r in all_rows if _download_entry_allowed(r, turn, cmap)]
            return all_rows

        rows = await asyncio.to_thread(_load_visible)
        if words:
            rows = [
                r for r in rows
                if all(w in f"{r.get('name', '')} {r.get('site', '')}".lower() for w in words)
            ]
        if not rows:
            return ToolResult(
                ok=True,
                output=(
                    "No browser downloads match." if words else
                    "Iron Jarvis has not seen the browser download anything yet. "
                    "(Downloads are noticed through the Iron Jarvis browser add-on, "
                    "from the moment it is paired.)"
                ),
                data={"downloads": []},
            )
        shown = rows[:limit]
        lines = []
        for r in shown:
            # The name and the site are the website's words: one line each, so
            # neither can start a line of its own (the path stays exact below).
            bits = [r["id"], _one_line(r.get("name", "")), _size(r.get("bytes"))]
            if r.get("site"):
                bits.append(f"from {_one_line(r['site'])}")
            ago = _ago(r.get("at", ""))
            if ago:
                bits.append(ago)
            line = " · ".join(b for b in bits if b) + f"\n  {r['path']}"
            if not r.get("exists"):
                line += "  (no longer there: moved or deleted outside Iron Jarvis)"
            lines.append(line)
        more = len(rows) - len(shown)
        if more > 0:
            lines.append(f"({more} more not shown; give a larger limit or a query)")
        keep = ("id", "name", "path", "site", "mime", "bytes", "at", "exists")
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            data={"downloads": [{k: r.get(k) for k in keep} for r in shown]},
        )


class DownloadManageTool(Tool):
    """Rename, move or copy ONE file the browser downloaded. Asks first."""

    name = "download_manage"
    description = (
        "Rename, move or copy ONE file your browser downloaded (find it with "
        "downloads_list, or use the path a browser click reported). `download`: its "
        "id (dl_3) or its current path. `action`: rename | move | copy. `to`: for "
        "rename, the new file name only; for move or copy, the folder it should go "
        "to. Copy with no `to` puts a copy in this chat's work folder, where the "
        "file tools can change its contents while the download stays as it came. "
        "Never overwrites: a name already taken gets ' (2)'. Reversible."
    )
    reversibility = Reversibility.REVERSIBLE
    input_schema = {
        "type": "object",
        "properties": {
            "download": {"type": "string"},
            "action": {"type": "string", "enum": ["rename", "move", "copy"]},
            "to": {"type": "string"},
        },
        "required": ["download", "action"],
    }

    def __init__(self, ledger: DownloadLedger) -> None:
        self.ledger = ledger

    # -- planning (BLOCKING; one rule for capture_undo and execute) ----------
    def _plan(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        """``{entry, src, dst, action, numbered}`` or ``{error}``."""
        ref = str(args.get("download") or "").strip()
        action = str(args.get("action") or "").strip().lower()
        to = str(args.get("to") or "").strip().strip('"')
        if action not in ("rename", "move", "copy"):
            return {"error": "action must be rename, move or copy"}
        if _network_or_device(ref) or (to and _network_or_device(to)):
            return {"error": "Iron Jarvis does not work with files on a network share or device path here"}
        entry = self.ledger.find(ref)
        wall_active, turn, cmap, wall_err = _download_wall_context(ctx)
        if entry is None or (wall_active and (wall_err or not _download_entry_allowed(entry, turn, cmap))):
            return {"error": (
                f"{ref!r} is not a file the browser downloaded. download_manage only works "
                "on downloads Iron Jarvis saw (see downloads_list); for files in the work "
                "folder use rename_file."
            )}
        entry_path = str(entry.get("path") or "")
        if _network_or_device(entry_path):
            return {"error": "Iron Jarvis does not work with files on a network share or device path here"}
        src = Path(entry_path)
        # C17-A13: Refuse symlinks, Windows NTFS junctions, and ancestor links
        # on src BEFORE fs_read_ok() touches/resolves the path.
        if _is_link_or_junction(src):
            return {"error": f"{entry.get('name')} is a symbolic link or junction and cannot be managed here"}
        src_link_err = _link_chain_problem(src.parent, leaf_name=src.name)
        if src_link_err:
            return {"error": src_link_err}
        from ..core.fs_policy import fs_read_ok, root_problem

        ok, why = fs_read_ok(src)
        if not ok:
            return {"error": why}
        if not src.is_file():
            return {"error": f"{entry.get('name')} is no longer at {src} (moved or deleted outside Iron Jarvis)"}
        if action == "rename":
            if not to:
                return {"error": "give the new file name in `to`"}
            if os.path.dirname(to):
                return {"error": "for rename give the new NAME only; to change the folder use move"}
            problem = name_problem(to)
            if problem:
                return {"error": problem}
            dst = src.with_name(to)
            if str(dst) == str(src):
                return {"error": f"the new name is the same as the old one: {src.name}"}
            if _is_link_or_junction(dst):
                return {"error": f"{to} is a symbolic link or junction in {src.parent}; pick another name"}
            dst_link_err = _link_chain_problem(src.parent, leaf_name=to)
            if dst_link_err:
                return {"error": dst_link_err}
            if os.path.lexists(dst) and not same_path(str(dst), str(src)):
                return {"error": f"{to} already exists in {src.parent}; pick another name"}
            folder_problem = root_problem(src.parent)
            if folder_problem:
                return {"error": folder_problem}
            if wall_active and not _download_path_allowed(dst, turn, cmap, name=dst.name):
                return {"error": "That destination belongs to a client and cannot be written to here."}
            return {"entry": entry, "src": src, "dst": dst, "action": action, "numbered": False}
        if to:
            folder = Path(to)
            if not folder.is_absolute():
                folder = Path(ctx.workspace) / folder
        elif action == "copy":
            folder = Path(ctx.workspace)
        else:
            return {"error": "give the folder to move it to in `to`"}
        problem = _dest_policy_problem(
            folder, Path(ctx.workspace), require_exists=False, leaf_name=src.name
        )
        if problem:
            return {"error": problem}
        if wall_active and not _download_path_allowed(folder / src.name, turn, cmap, name=src.name):
            return {"error": "That destination belongs to a client and cannot be written to here."}
        if action == "copy" and not to:
            folder.mkdir(parents=True, exist_ok=True)
        if not folder.is_dir():
            return {"error": f"{folder} is not a folder on this PC"}
        problem = _dest_policy_problem(
            folder, Path(ctx.workspace), require_exists=True, leaf_name=src.name
        )
        if problem:
            return {"error": problem}
        if same_path(str(folder), str(src.parent)) and action == "move":
            return {"error": f"{src.name} is already in {folder}"}
        dst = free_name(folder, src.name)
        if _is_link_or_junction(dst):
            return {"error": f"{dst} is a symbolic link or junction and cannot be used here"}
        if wall_active and not _download_path_allowed(dst, turn, cmap, name=dst.name):
            return {"error": "That destination belongs to a client and cannot be written to here."}
        return {"entry": entry, "src": src, "dst": dst, "action": action,
                "numbered": dst.name != src.name}

    @staticmethod
    def _where_problem(args: dict[str, Any], ctx: ToolContext) -> str:
        """Leap 06-b final check: :meth:`_plan`'s tests of WHERE the file
        goes, in its own words, with none that reads the disk's state (the
        download's entry, whether source or destination exist): the action,
        a network or device path, a rename that is a name and a good one,
        and destination folder policy (including protected/disallowed roots
        and symlinks/junctions even inside the work folder). BLOCKING. Never raises."""
        action = str(args.get("action") or "").strip().lower()
        ref = str(args.get("download") or "").strip()
        to = str(args.get("to") or "").strip().strip('"')
        if action not in ("rename", "move", "copy"):
            return "action must be rename, move or copy"
        if _network_or_device(ref) or (to and _network_or_device(to)):
            return "Iron Jarvis does not work with files on a network share or device path here"
        if action == "rename":
            if not to:
                return "give the new file name in `to`"
            if os.path.dirname(to):
                return "for rename give the new NAME only; to change the folder use move"
            return name_problem(to) or ""
        if not to:
            if action != "copy":
                return "give the folder to move it to in `to`"
            folder = Path(ctx.workspace)
            return _dest_policy_problem(folder, Path(ctx.workspace), require_exists=False)
        folder = Path(to)
        if not folder.is_absolute():
            folder = Path(ctx.workspace) / folder
        return _dest_policy_problem(folder, Path(ctx.workspace), require_exists=False)

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        plan = await asyncio.to_thread(self._plan, args, ctx)
        if "error" in plan:
            return None
        src: Path = plan["src"]
        try:
            print_ = await asyncio.to_thread(_fingerprint, src)
        except OSError:
            return None
        descriptor = make_file_descriptor(
            ctx.config.home, kind=UNDO_KIND, path=str(plan["dst"]), mode="raw"
        )
        import json as _json

        meta = _json.loads(descriptor["pre_inline"])
        meta.update({
            "action": plan["action"],
            "from": str(src),
            "to": str(plan["dst"]),
            "entry": plan["entry"]["id"],
            "print": print_,
        })
        descriptor["pre_inline"] = _json.dumps(meta)
        return descriptor

    preflight_state_tests = (
        "the browser downloaded the file and it is still there",
        "the destination folder exists, and the new name is free",
    )

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: the refusal ``execute``'s own plan gives. Before
        a held change, the whole plan (a file the browser did not download, a
        place it cannot go); after one, only what does not depend on the disk
        (the action, a network or device path). BLOCKING."""
        if after_held:
            return self._where_problem(args, ctx)
        plan = self._plan(args, ctx)
        return str(plan.get("error") or "")

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1 review: the file the download now is (renamed, moved) or its
        copy, by its absolute path, for the record of file changes: the call
        names the download by its id and the place by a folder."""
        return str((result.data or {}).get("abs_path") or "")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        plan = await asyncio.to_thread(self._plan, args, ctx)
        if "error" in plan:
            return ToolResult(ok=False, error=plan["error"])
        src: Path = plan["src"]
        dst: Path = plan["dst"]
        action = plan["action"]
        try:
            if action == "copy":
                await asyncio.to_thread(shutil.copy2, src, dst)
            else:
                await asyncio.to_thread(shutil.move, str(src), str(dst))
                await asyncio.to_thread(self.ledger.moved, plan["entry"]["id"], str(dst))
        except OSError as exc:
            return ToolResult(ok=False, error=f"could not {action} {src.name}: {exc}")
        verb = {"rename": "Renamed", "move": "Moved", "copy": "Copied"}[action]
        note = ""
        if plan["numbered"]:
            note = f" ({src.name} was already taken there, so it is named {dst.name})"
        ext_note = ""
        if action == "rename" and src.suffix.lower() != dst.suffix.lower():
            ext_note = (
                f" The extension changed from {src.suffix or '(none)'} to "
                f"{dst.suffix or '(none)'}; the contents were not converted."
            )
        work_note = ""
        if action == "copy" and same_path(str(dst.parent), str(ctx.workspace)):
            work_note = " The copy is in this chat's work folder; edit it there."
        return ToolResult(
            ok=True,
            output=_said(f"{verb} {src.name} to {dst}{note}.{ext_note}{work_note} Reversible from the receipt."),
            data={"action": action, "from": str(src), "abs_path": str(dst),
                  "download": plan["entry"]["id"]},
        )

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        meta = read_envelope(undo)
        action, src, dst = meta.get("action"), meta.get("from"), meta.get("to")
        if action not in ("rename", "move", "copy") or not src or not dst:
            return ToolResult(ok=False, error="undo: this change was not recorded fully")
        src_str, dst_str = str(src), str(dst)
        if _network_or_device(src_str) or _network_or_device(dst_str):
            return ToolResult(
                ok=False,
                error="undo: refused because a network share or device path is not allowed here",
            )
        src_p, dst_p = Path(src_str), Path(dst_str)
        print_ = meta.get("print") or {}

        def _do() -> ToolResult:
            from ..core.fs_policy import fs_path_allowed, is_protected_path

            # C10-C11 + C17-A13: enforce symlink/NTFS-junction chain checks on
            # BOTH endpoints and ALL ancestors BEFORE any .resolve(),
            # protected-root, allowlist, or Client Wall disk touch.
            if _is_link_or_junction(dst_p):
                return ToolResult(ok=False, error="undo: refused because the file is a symbolic link or junction")
            dst_link_err = _link_chain_problem(dst_p.parent, leaf_name=dst_p.name)
            if dst_link_err:
                return ToolResult(ok=False, error=f"undo: refused because {dst_link_err}")
            if is_protected_path(dst_p) or is_protected_path(dst_p.parent):
                return ToolResult(ok=False, error="undo: refused because that path is in a protected folder")
            if not fs_path_allowed(dst_p):
                return ToolResult(ok=False, error="undo: refused because that folder is outside allowed roots")
            if action != "copy":
                if _is_link_or_junction(src_p) or _is_link_or_junction(src_p.parent):
                    return ToolResult(
                        ok=False,
                        error="undo: refused because the restore destination is a symbolic link or junction",
                    )
                src_link_err = _link_chain_problem(src_p.parent, leaf_name=src_p.name)
                if src_link_err:
                    return ToolResult(ok=False, error=f"undo: refused because {src_link_err}")
                if is_protected_path(src_p) or is_protected_path(src_p.parent):
                    return ToolResult(
                        ok=False,
                        error="undo: refused because the restore destination is in a protected folder",
                    )
                if not fs_path_allowed(src_p):
                    return ToolResult(
                        ok=False,
                        error="undo: refused because the restore destination is outside allowed roots",
                    )
                try:
                    resolved_parent = src_p.parent.resolve()
                except OSError:
                    return ToolResult(ok=False, error="undo: could not verify the restore folder")
                if is_protected_path(resolved_parent) or not fs_path_allowed(resolved_parent):
                    return ToolResult(
                        ok=False,
                        error="undo: refused because the restore folder is protected or outside allowed roots",
                    )
            wall_active, turn, cmap, wall_err = _download_wall_context(ctx)
            if wall_active:
                if wall_err or not _download_path_allowed(dst_p, turn, cmap, name=dst_p.name):
                    return ToolResult(
                        ok=False,
                        error="undo: refused because that file belongs to a client outside this turn",
                    )
                if action != "copy" and not _download_path_allowed(src_p, turn, cmap, name=src_p.name):
                    return ToolResult(
                        ok=False,
                        error="undo: refused because the restore destination belongs to a client outside this turn",
                    )
            if not _same_file_as(dst_p, print_):
                return ToolResult(ok=False, error=(
                    f"undo: {dst_p.name} was changed or moved since, so Iron Jarvis "
                    "left it where it is"
                ))
            if action == "copy":
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                trash = Path(ctx.config.home) / "trash" / stamp / "downloads"
                trash.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst_p), str(free_name(trash, dst_p.name)))
                return ToolResult(ok=True, output=_said(f"undo: moved the copy {dst_p.name} to Iron Jarvis's trash"))
            if os.path.lexists(src_p):
                return ToolResult(ok=False, error=(
                    f"undo: {src_p.name} exists again in {src_p.parent}; putting the "
                    "file back would overwrite it"
                ))
            shutil.move(str(dst_p), str(src_p))
            entry = meta.get("entry")
            if entry:
                self.ledger.moved(str(entry), str(src_p))
            return ToolResult(ok=True, output=_said(f"undo: put {src_p.name} back in {src_p.parent}"))

        try:
            return await asyncio.to_thread(_do)
        except OSError as exc:
            return ToolResult(ok=False, error=f"undo: could not put it back: {exc}")


#: Standard POSIX top-level system directories that are OS symlinks on macOS
#: (e.g. /var -> /private/var, /tmp -> /private/tmp). Never skipped on Windows.
_POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})


def _strip_local_win_prefix(text: str) -> str:
    """Strip ``\\?\\`` or ``\\??\\`` when it wraps a local drive path (``X:\\``)."""
    if len(text) >= 6 and text[:4] in ("\\\\?\\", "\\??\\") and text[4].isalpha() and text[5] == ":":
        return text[4:]
    return text


def _is_link_or_junction(path: Path) -> bool:
    """True when ``path`` is a symbolic link or Windows NTFS directory junction."""
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    try:
        return bool(path.is_symlink() or is_junction(path))
    except OSError:
        return True


def _link_reaches_network(path: Path | str, *, _hops: int = 16) -> bool:
    """Walk components top-down and follow up to 16 symlink/junction hops
    without calling ``resolve()``; return True if any target spells a network
    or device path (or if the link chain loops / cannot be read)."""
    raw = str(path or "").strip()
    if not raw:
        return False
    if _network_or_device(raw):
        return True
    p = Path(raw)
    if not p.is_absolute():
        try:
            p = (
                Path(os.path.abspath(raw))
                if ".." not in p.parts
                else (Path(os.getcwd()) / p)
            )
        except OSError:
            return True
    parts = p.parts
    if not parts:
        return False
    cur = Path(parts[0])
    if _network_or_device(str(cur)):
        return True
    for idx in range(1, len(parts)):
        part = parts[idx]
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if _network_or_device(str(cur)):
            return True
        if _is_link_or_junction(cur):
            if _hops <= 0:
                return True
            try:
                raw_target = os.readlink(cur)
            except OSError:
                return True
            clean = _strip_local_win_prefix(raw_target)
            if _network_or_device(clean):
                return True
            nxt = Path(clean)
            if not nxt.is_absolute():
                nxt = cur.parent / nxt
            rest = parts[idx + 1 :]
            next_full = nxt.joinpath(*rest) if rest else nxt
            return _link_reaches_network(next_full, _hops=_hops - 1)
    return False


def _link_chain_problem(folder: Path, *, stop_at: Path | None = None, leaf_name: str = "") -> str:
    """Walk ``folder`` strictly top-down from anchor/root BEFORE any ``resolve()``
    or child ``lstat()`` so an ancestor symlink/junction (whether inside or
    outside ``workspace``) never escapes policy or probes SMB (C14-A3)."""
    del stop_at  # All ancestors (except macOS OS system symlinks on POSIX) are checked top-down.
    raw = str(folder)
    if _network_or_device(raw):
        return "Iron Jarvis does not work with files on a network share or device path here"
    base = folder
    if not base.is_absolute():
        try:
            base = (
                Path(os.path.abspath(raw))
                if ".." not in base.parts
                else (Path(os.getcwd()) / base)
            )
        except OSError:
            return f"{folder} could not be checked"
    parts = base.parts
    if parts:
        cur = Path(parts[0])
        for idx in range(1, len(parts)):
            part = parts[idx]
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
                continue
            cur = cur / part
            if _network_or_device(str(cur)):
                return "Iron Jarvis does not work with files on a network share or device path here"
            if os.name != "nt" and str(cur) in _POSIX_OS_SYMLINK_DIRS:
                continue
            if _is_link_or_junction(cur):
                if _link_reaches_network(cur):
                    return "Iron Jarvis does not work with files on a network share or device path here"
                return f"{cur} is a symbolic link or junction and cannot be used here"
    if leaf_name:
        cand = folder / leaf_name
        if _network_or_device(str(cand)):
            return "Iron Jarvis does not work with files on a network share or device path here"
        if _is_link_or_junction(cand):
            if _link_reaches_network(cand):
                return "Iron Jarvis does not work with files on a network share or device path here"
            return f"{cand} is a symbolic link or junction and cannot be used here"
    return ""


def _dest_policy_problem(
    folder: Path,
    workspace: Path,
    *,
    require_exists: bool,
    leaf_name: str = "",
) -> str:
    """Unconditional policy check for move/copy destinations (C14-A3): enforces
    top-down symlink/junction safety BEFORE any ``resolve()`` or ``_within()``,
    then ``is_protected_path``, ``fs_read_ok``, and ``root_problem`` even when
    ``folder`` lies inside ``workspace``. Fails closed."""
    from ..core.fs_policy import fs_read_ok, is_protected_path, root_problem

    if _network_or_device(str(folder)):
        return "Iron Jarvis does not work with files on a network share or device path here"
    link_err = _link_chain_problem(folder, leaf_name=leaf_name)
    if link_err:
        return link_err
    try:
        resolved = folder.resolve()
    except OSError:
        return f"{folder} could not be checked"
    if _network_or_device(str(resolved)):
        return "Iron Jarvis does not work with files on a network share or device path here"
    in_work = (
        not _network_or_device(str(workspace))
        and not _link_reaches_network(workspace)
        and (same_path(str(folder), str(workspace)) or _within(folder, workspace))
    )
    try:
        if is_protected_path(folder) or is_protected_path(resolved):
            return f"folder is protected and cannot be written to here: {folder}"
        ok, why = fs_read_ok(str(resolved))
        if not ok:
            return why or f"folder is not allowed here: {folder}"
        if require_exists:
            return root_problem(folder) or ""
        if not in_work:
            return root_problem(folder) or ""
        if folder.is_dir():
            return root_problem(folder) or ""
        return root_problem(folder, for_reading=True, _must_exist=False) or ""
    except Exception:  # noqa: BLE001 — fail closed on policy check error
        return f"folder could not be checked against file policy: {folder}"


def _within(target: Path, root: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def download_tools(ledger: DownloadLedger) -> list[Tool]:
    return [DownloadsListTool(ledger), DownloadManageTool(ledger)]
