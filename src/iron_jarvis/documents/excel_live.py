"""Live Excel (v1.466.0): work in a workbook the user has OPEN in Excel.

The file tools (``excel_read``, ``excel_edit``…) work on a saved file. These
work on the workbook as it is in Excel right now, unsaved changes included,
and Excel itself does the calculating.

Every question to Excel is ONE short-lived child (``iron_jarvis.excel_worker``,
killed at its deadline): a call into another program can wait forever, and
nothing that can wait forever runs in the daemon (the v1.410.2 rule).

What a change leaves behind, under ``<home>/excel-live/``:

* ``undo/<change id>.jsonl``  what each step replaced, written by the child
  BEFORE the step runs. The chat's Undo puts it back, leaving alone any cell
  changed again since.
* ``copies/``                 the workbook as it was, saved before a step that
  cannot be put back (deleting rows, columns or a sheet).
* ``snap/``                   a copy made for reading (the workbook map, a
  ``live:`` path handed to a file tool). Removed after use; swept after ten
  minutes.

All three hold the client's data, so the folder is left out of backups and
swept by age (:func:`sweep`).

Iron Jarvis never saves the workbook: the user does. Excel's own Ctrl+Z
history is cleared by a change made from outside (Excel's rule for every
program that drives it), which is why Jarvis keeps its own Undo.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..core.ids import new_id
from ..tools.base import (
    Reversibility,
    RiskClass,
    SpendCheck,
    Tool,
    ToolContext,
    ToolResult,
    marks_its_failures,
)

log = logging.getLogger("iron_jarvis.documents.excel_live")

WORKER_SUBCOMMAND = "excel-worker"
DIRNAME = "excel-live"
#: Bounds on one question to Excel (seconds), on top of the child's own start.
WORKER_START_S = 15.0
LOOK_S, PLAN_S, APPLY_S, RESTORE_S, SNAPSHOT_S = 30.0, 30.0, 150.0, 150.0, 90.0
#: A change replacing more cells that hold data than this, or any formula with
#: a plain value, is shown on a card first even when edits are already allowed.
OVERWRITE_CARD_CELLS = 10
UNDO_KEEP_DAYS, COPY_KEEP_DAYS, SNAP_KEEP_S = 30, 14, 600
UNDO_KIND = "excel_live_restore"
LIVE_PREFIX = "live:"
NOT_WINDOWS = (
    "Working in an open Excel workbook needs Excel on Windows. "
    "Use excel_edit (or write_document) to edit the saved .xlsx file instead."
)
NO_ANSWER = (
    "Excel did not answer in time. If a dialog box is open in Excel, or a cell is being "
    "typed in, finish that and try again."
)
CLEARS_CTRL_Z = "Excel's own Ctrl+Z history is cleared by a change made from outside; use Undo here instead."

EDIT_OPS = (
    "set", "format", "clear", "add_sheet", "rename_sheet", "delete_sheet", "insert_rows", "insert_columns",
    "delete_rows", "delete_columns", "sort", "filter", "clear_filter", "autofit", "column_width", "freeze",
    "conditional_format", "validation", "chart", "chart_edit", "pivot", "pivot_edit", "refresh", "name",
    "table", "note", "print_setup",
)


# ------------------------------------------------------------------ the child --


#: Bound on reaping a killed warm worker child.
REAP_S = 2.0
#: Ops that mutate Excel and must not be blindly retried after being sent.
_MUTATING_OPS = frozenset({"apply", "restore"})


def _worker_argv() -> "list[str]":
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.excel_worker"]


class _WorkerChild:
    def __init__(self, proc: Any, argv: "list[str]", on_eof: Any = None) -> None:
        self.proc = proc
        self.argv = argv
        self.lines: "queue.Queue[bytes | None]" = queue.Queue()
        self.fresh = True
        self._on_eof = on_eof
        threading.Thread(target=self._read, name="excel-worker-out", daemon=True).start()

    def _read(self) -> None:
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self.lines.put(raw)
        except Exception:  # noqa: BLE001 — closed pipe ends reader
            pass
        finally:
            self.lines.put(None)
            try:
                self.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001
                pass
            if self._on_eof is not None:
                try:
                    self._on_eof(self)
                except Exception:  # noqa: BLE001
                    pass

    def alive(self) -> bool:
        try:
            return self.proc.poll() is None
        except Exception:  # noqa: BLE001
            return False


class _WorkerPool:
    """Lazy warm persistent Excel worker (mirrors ``voice_speak.SpeakService``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._child: "_WorkerChild | None" = None
        self._shutdown_registered = False
        self.started = 0

    def _end(self, child: "_WorkerChild | None") -> "list[int]":
        if child is None:
            return []
        from ..core import procs  # noqa: PLC0415

        pid = getattr(child.proc, "pid", None)
        try:
            if sys.platform == "win32" or child.alive():
                procs.kill_tree(child.proc)
            try:
                child.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                procs.release(child.proc)
            except Exception:  # noqa: BLE001
                pass
            for pipe in (getattr(child.proc, "stdin", None), getattr(child.proc, "stdout", None)):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:  # noqa: BLE001
                    pass
        return [int(pid)] if pid else []

    def _reap_if_current(self, child: _WorkerChild) -> None:
        with self._lock:
            if self._child is child:
                self._child = None
                self._end(child)

    def _on_end_all(self, session_id: "str | None") -> "list[int]":
        return self.close() if session_id is None else []

    def _spawn(self, cmd: "list[str]") -> _WorkerChild:
        from ..core import procs  # noqa: PLC0415

        if not self._shutdown_registered:
            self._shutdown_registered = True
            atexit.register(self.close)
            procs.add_end_hook(self._on_end_all)
        proc = procs.spawn(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.started += 1
        return _WorkerChild(proc, cmd, on_eof=self._reap_if_current)

    def _read_answer(self, child: _WorkerChild, budget: float) -> dict:
        end = time.monotonic() + budget
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError
            try:
                raw = child.lines.get(timeout=min(left, 0.25))
            except queue.Empty:
                continue
            if raw is None:
                raise EOFError
            try:
                out = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(out, dict):
                return out

    def _send(self, child: _WorkerChild, request: dict, budget: float) -> dict:
        child.proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
        child.proc.stdin.flush()
        return self._read_answer(child, budget)

    def ask(self, request: dict, timeout: float) -> dict:
        cmd = list(_worker_argv())
        op = str(request.get("op") or "")
        mutating = op in _MUTATING_OPS
        with self._lock:
            for attempt in (1, 2):
                child = self._child
                if child is not None and (not child.alive() or child.argv != cmd):
                    self._end(child)
                    child = self._child = None
                if child is not None and not child.fresh and mutating:
                    # Verify a warm worker hasn't just idle-exited before sending a mutating op.
                    try:
                        self._send(child, {"op": "ping"}, 2.0)
                    except (TimeoutError, EOFError, OSError, ValueError):
                        self._end(child)
                        child = self._child = None
                if child is None:
                    try:
                        child = self._child = self._spawn(cmd)
                    except Exception as exc:  # noqa: BLE001 — a refused spawn
                        return {"ok": False, "code": "no_child", "error": f"Iron Jarvis could not start its Excel helper ({type(exc).__name__})."}
                was_fresh = child.fresh
                budget = float(timeout) + (WORKER_START_S if was_fresh else 0.0)
                try:
                    out = self._send(child, request, budget)
                except TimeoutError:
                    self._end(child)
                    self._child = None
                    return {"ok": False, "code": "no_answer", "error": NO_ANSWER, "timed_out": True}
                except (EOFError, OSError, ValueError):
                    self._end(child)
                    self._child = None
                    if attempt == 1 and not was_fresh and not mutating:
                        continue  # warm worker exited on idle or crashed: retry once
                    return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's Excel helper stopped without an answer."}
                child.fresh = False
                return out
        return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's Excel helper stopped without an answer."}

    def running(self) -> bool:
        child = self._child
        return child is not None and child.alive()

    def close(self) -> "list[int]":
        with self._lock:
            child = self._child
            self._child = None
            return self._end(child)


_POOL = _WorkerPool()


def close_worker() -> "list[int]":
    """Stop the warm Excel helper child if running."""
    return _POOL.close()


def _ask_worker(request: dict, timeout: float) -> dict:
    """One request to the warm Excel helper (spawned lazily, auto-exits when
    idle). BLOCKING; never raises. A child that does not answer is an ordinary
    refusal, in words."""
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": NOT_WINDOWS}
    import os  # noqa: PLC0415

    if os.environ.get(OFF_ENV) == "off":
        return {"ok": False, "code": "off", "error": "Working in an open Excel workbook is turned off here."}
    return _POOL.ask(request, timeout)


async def ask(request: dict, timeout: float) -> dict:
    return await asyncio.to_thread(_ask_worker, request, timeout)


def excel_running() -> bool:
    """Whether an Excel process is running on this PC (remembered 3 s).
    BLOCKING (a process listing); never raises. Idea 32-a: ONE listing
    answers Excel, Word and PowerPoint (``office_live.apps_running``), so the
    "In front" line costs no second listing."""
    try:
        from .office_live import apps_running  # noqa: PLC0415

        return bool(apps_running().get("excel"))
    except Exception:  # noqa: BLE001
        return False


#: "off" = never start the child (the test suite: a test must not look into
#: the developer's own Excel). The tests of the real Excel take it away.
OFF_ENV = "IRONJARVIS_EXCEL_LIVE"
#: Forces :func:`excel_seen` ("0" / "1"). The test suite sets "0": what a
#: chat arms must not depend on whether the developer has Excel open.
SEEN_ENV = "IRONJARVIS_EXCEL_SEEN"
SEEN_TTL_S = 5.0
_SEEN: dict = {"at": 0.0, "value": False, "thread": None}


def excel_seen() -> bool:
    """Whether Excel is running, WITHOUT waiting: the last answer, refreshed in
    the background when it is older than a few seconds (the first call waits
    at most 80 ms for its answer). Safe on the event loop."""
    import os  # noqa: PLC0415
    import threading  # noqa: PLC0415

    forced = os.environ.get(SEEN_ENV)
    if forced in ("0", "1"):
        return forced == "1"
    if sys.platform != "win32":
        return False
    now = time.monotonic()
    t = _SEEN["thread"]
    if now - _SEEN["at"] > SEEN_TTL_S and (t is None or not t.is_alive()):
        first = _SEEN["at"] == 0.0

        def look() -> None:
            _SEEN["value"] = excel_running()
            _SEEN["at"] = time.monotonic()

        t = threading.Thread(target=look, name="excel-seen", daemon=True)
        _SEEN["thread"] = t
        t.start()
        if first:
            t.join(0.08)
    return bool(_SEEN["value"])


# -------------------------------------------------------------------- folders --


def live_dir(home: "str | Path", part: str) -> Path:
    d = Path(home) / DIRNAME / part
    d.mkdir(parents=True, exist_ok=True)
    return d


def _is_link_or_junction(path: Path) -> bool:
    """True for POSIX/Windows symlinks AND Windows NTFS directory junctions (C19-B6)."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(path):
            return True
    except OSError:
        return True
    return False


def _safe_remove_dir(target: Path, root_res: Path, *, _depth: int = 0) -> bool:
    """Remove *target* only when it is a real directory strictly inside
    *root_res*, never descending into symlinks or Windows NTFS junctions (C19-B6)."""
    if _depth > 64 or _is_link_or_junction(target):
        return False
    try:
        res = target.resolve()
        res.relative_to(root_res)
    except (OSError, ValueError):
        return False
    if res == root_res:
        return False
    try:
        with os.scandir(target) as it:
            entries = list(it)
    except OSError:
        return False
    ok = True
    for entry in entries:
        ep = Path(entry.path)
        if _is_link_or_junction(ep):
            ok = False
            continue
        try:
            st = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                if not _safe_remove_dir(ep, root_res, _depth=_depth + 1):
                    ok = False
            else:
                ep.unlink()
        except OSError:
            ok = False
    if not ok:
        return False
    try:
        target.rmdir()
        return True
    except OSError:
        return False


def sweep(home: "str | Path") -> None:
    """Remove what has aged out. BLOCKING; never raises."""
    now = time.time()
    home_p = Path(home)
    try:
        home_res = home_p.resolve()
    except OSError:
        return
    live_root = home_p / DIRNAME
    if _is_link_or_junction(live_root):
        return
    for part, keep_s in (("undo", UNDO_KEEP_DAYS * 86400), ("copies", COPY_KEEP_DAYS * 86400), ("snap", SNAP_KEEP_S)):
        part_dir = live_root / part
        if _is_link_or_junction(part_dir):
            continue
        try:
            part_res = part_dir.resolve()
            part_res.relative_to(home_res)
        except (OSError, ValueError):
            continue
        try:
            for f in part_dir.iterdir():
                try:
                    if _is_link_or_junction(f):
                        continue
                    f_res = f.resolve()
                    f_res.relative_to(part_res)
                    if f_res == part_res:
                        continue
                    st = os.lstat(f)
                    if now - st.st_mtime <= keep_s:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        _safe_remove_dir(f, part_res)
                    else:
                        f.unlink()
                except (OSError, ValueError):
                    continue
        except OSError:
            continue


def _safe_name(name: str) -> str:
    """A workbook's name as a file name, its ending kept: the copy is written
    in the workbook's own format, and Excel will not open a .xlsm or a .csv
    that is named .xlsx."""
    clean = re.sub(r"[^A-Za-z0-9 ._-]+", "_", name) or "workbook"
    m = re.search(r"\.[A-Za-z0-9]{1,5}$", clean)
    ending = m.group(0) if m else ""
    return clean[: len(clean) - len(ending)][:60] + ending


#: The steps whose effect cannot be put back (the child's own list).
DESTRUCTIVE_OPS = ("delete_sheet", "delete_rows", "delete_columns")
NOT_READABLE = "That workbook is in a folder Jarvis could not check against the folders it may read."


def is_destructive(ops: Any) -> bool:
    """Whether the steps hold one that cannot be put back. Read from the
    steps themselves, never from Excel's answer: the card for a deletion must
    not depend on Excel being free to answer at that moment."""
    return isinstance(ops, list) and any(isinstance(o, dict) and str(o.get("op") or "") in DESTRUCTIVE_OPS for o in ops)


_URI_SCHEME_RX = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]+):")


def _read_refusal(path: str) -> str:
    """Why Jarvis may not read this open workbook, or "". Only a saved local
    file is judged: an unsaved Book1 or a OneDrive address has no folder. A
    check that fails is a refusal, never a pass. ``file:`` URIs (including
    ``file:///``, ``file:/``, ``file:C:\\...``) are decoded once to local
    filesystem paths and checked through ``fs_read_ok``; unknown URI schemes
    fail closed (C19-B7)."""
    raw = str(path or "").strip()
    if not raw:
        return ""
    from_file_uri = False
    scheme_m = _URI_SCHEME_RX.match(raw)
    if "://" in raw or scheme_m is not None:
        from urllib.parse import urlparse
        from urllib.request import url2pathname

        try:
            parsed = urlparse(raw)
        except ValueError:
            return NOT_READABLE
        scheme = (parsed.scheme or (scheme_m.group(1) if scheme_m else "")).lower()
        if scheme in ("http", "https") and raw.lower().startswith(("http://", "https://")):
            return ""
        if scheme == "file":
            if parsed.netloc and parsed.netloc.lower() != "localhost":
                return NOT_READABLE
            try:
                local_str = url2pathname(parsed.path or "")
            except Exception:  # noqa: BLE001
                return NOT_READABLE
            if not local_str:
                return NOT_READABLE
            raw = local_str
            from_file_uri = True
        else:
            return NOT_READABLE
    try:
        from ..tools.base import _network_spelling  # noqa: PLC0415

        if _network_spelling(raw):
            return NOT_READABLE
    except Exception:  # noqa: BLE001
        return NOT_READABLE
    try:
        p = Path(raw)
        if not p.is_absolute():
            return NOT_READABLE if from_file_uri else ""
    except Exception:  # noqa: BLE001
        return NOT_READABLE
    try:
        from ..core.fs_policy import fs_read_ok  # noqa: PLC0415

        ok, why = fs_read_ok(p)
        return "" if ok else (why or NOT_READABLE)
    except Exception:  # noqa: BLE001
        return NOT_READABLE


#: Step fields that hold plain text: only an entry that starts like a formula
#: is read as one. Every other text field of a step may be a formula written
#: without its "=" (formula, refers_to, source), as the child reads them.
_TEXT_FIELDS = frozenset({"value", "values", "list", "text", "message", "prompt"})
MAX_STEP_ENTRIES = 5000


def formula_entries(ops: Any) -> "list[str]":
    """Every entry of the steps that Excel could read as a formula, each
    starting with "=". Bounded; pure."""
    out: list[str] = []

    def walk(node: Any, field: str) -> None:
        if len(out) >= MAX_STEP_ENTRIES:
            return
        if isinstance(node, str):
            if node[:1] in ("=", "+", "-", "@"):
                out.append(node)
            elif field not in _TEXT_FIELDS and node.strip():
                out.append("=" + node)
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(v, str(k))
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v, field)

    walk(ops, "")
    return out


_INDIRECT_RX = re.compile(r"(?i)(?<![A-Za-z0-9_.])INDIRECT\s*\(")
_QUOTED_RX = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_XL_FN_PREFIX_RX = re.compile(r"(?i)(?:_xlfn\.|_xlws\.|_xll\.|_xlpm\.|_xleta\.|_xludf\.)+")


def uses_indirect(entry: str) -> bool:
    """Whether a formula entry CALLS INDIRECT (the word inside quoted text is
    not a call; Excel function namespace prefixes like ``_xlfn.`` / ``_xlws.``
    are stripped before matching, C19-B7). Pure, linear."""
    if "(" not in entry:
        return False
    bare = _XL_FN_PREFIX_RX.sub("", _QUOTED_RX.sub('""', entry))
    return bool(_INDIRECT_RX.search(bare))


async def link_refusal(ops: Any) -> str:
    """Why a step's link to ANOTHER WORKBOOK may not be written into the open
    workbook, or "" (v1.469.1): the workbook it names is in a folder Jarvis
    may not read. A link by file name alone is the workbook of that name open
    in Excel, so Excel is asked once where its workbooks are open from; steps
    with no link ask nothing. While reading is limited to listed folders, a
    step that calls INDIRECT is refused when a workbook is open in Excel from
    a folder outside them (INDIRECT reaches it by text). Never raises."""
    from ..excel_worker import workbook_links  # noqa: PLC0415 - pure reader, no Excel
    from .excel_formula import LINK_UNCHECKED, link_reason  # noqa: PLC0415

    try:
        from ..core import fs_policy  # noqa: PLC0415

        entries = formula_entries(ops)
        linked = [e for e in entries if workbook_links(e)]
        by_name = any(not ln.get("dir") and not ln.get("index") for e in linked for ln in workbook_links(e))
        # INDIRECT builds its reference from TEXT, so no reader of links can
        # see where it points: =INDIRECT("[Jones.xlsx]Summary!B4") reads a
        # workbook that is open in Excel (measured). It is only a question
        # while reading is limited to listed folders.
        indirect = any(uses_indirect(e) for e in entries) and await asyncio.to_thread(fs_policy.read_limits_set)
        if not linked and not indirect:
            return ""
        books: "dict[str, str] | None" = None
        shown: "list[tuple[str, str]]" = []
        if by_name or indirect:
            out = await ask({"op": "look"}, LOOK_S)
            if out.get("ok"):
                shown = [(str(b.get("name") or ""), str(b.get("path") or ""))
                         for b in out.get("workbooks") or [] if isinstance(b, dict)]
                books = {n.lower(): p for n, p in shown}

        def work() -> str:
            if books is None and (indirect or (by_name and fs_policy.read_limits_set())):
                return LINK_UNCHECKED  # Excel did not say where its workbooks are: not a pass
            if indirect:
                closed = [n for n, p in shown if _read_refusal(p)]
                if closed:
                    names = ", ".join(closed[:3]) + (" and others" if len(closed) > 3 else "")
                    return f"INDIRECT could read {names}, open in Excel from a folder Jarvis may not read"
            for e in linked:
                why = link_reason(e, open_books=books)
                if why:
                    return why
            return ""

        return await asyncio.to_thread(work)
    except Exception:  # noqa: BLE001 - a check that fails is a refusal, never a pass
        return "it links to another workbook that Jarvis could not check"


def snapshot(home: "str | Path", workbook: str) -> "tuple[Path | None, dict]":
    """A copy of the open workbook as it is now, for reading. BLOCKING.
    Returns (path, the child's answer); the caller removes the file."""
    sweep(home)
    folder = live_dir(home, "snap") / new_id("snap")
    folder.mkdir(parents=True, exist_ok=True)
    out = _ask_worker({"op": "snapshot", "workbook": workbook, "dir": str(folder)}, SNAPSHOT_S)
    path = Path(str(out.get("path") or folder / "missing"))
    if not out.get("ok") or not path.is_file() or path.parent != folder:
        shutil.rmtree(folder, ignore_errors=True)
        return None, out if not out.get("ok") else {"ok": False, "error": NO_ANSWER}
    bad = _read_refusal(str(out.get("source") or ""))
    if bad:
        _unlink(path)
        return None, {"ok": False, "code": "not_readable", "error": bad}
    # v1.710.0 (30-b): a figure read from this copy is recorded as the open
    # workbook's cell (documents/sources.live_workbook).
    from .sources import remember_copy  # noqa: PLC0415

    remember_copy(path, str(out.get("workbook") or path.name), str(out.get("source") or ""))
    return path, out


def _unlink(path: "Path | None") -> None:
    """Remove a reading copy and the folder made for it."""
    if path is not None:
        shutil.rmtree(path.parent, ignore_errors=True)


def is_live_copy(path: "str | Path") -> bool:
    """Whether *path* is a reading copy this module made (its source was
    already checked against the folders Jarvis may read)."""
    p = Path(path)
    return p.parent.parent.name == "snap" and p.parent.parent.parent.name == DIRNAME


_LIVE_WALL_CHUNK_CHARS = 3500
_LIVE_WALL_CHUNK_STEP = 3300


def _live_wall_refusal(
    ctx: "ToolContext | None",
    *,
    path: str = "",
    title: str = "",
    text: str = "",
) -> str:
    """C5-A4 (P0): Enforce ``workmap.clients.wall.may_tell`` on live Office
    workbooks/documents/decks (path + title + content). Fails closed when the
    Client Wall cannot be loaded. BLOCKING."""
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return ""
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    engine = getattr(ctx, "engine", None) if ctx is not None else None
    if not getattr(turn, "ok", True):
        cmap = client_store.EMPTY_MAP
    else:
        try:
            cmap = client_store.load_wall_map(engine)
            if not isinstance(cmap, client_store.ClientMap):
                if engine is None and not strict:
                    return ""
                return "The Client Wall could not be verified, so that open Office file cannot be accessed."
        except Exception:  # noqa: BLE001 — fail closed when unreadable
            if engine is None and not strict:
                return ""
            return "The Client Wall could not be verified, so that open Office file cannot be accessed."
        has_clients = bool(
            cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
        )
        if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
            return ""

    raw_p = str(path or "").strip()
    candidates: list[tuple[str, list[str], str]] = []
    if raw_p:
        p = Path(raw_p)
        candidates.append((str(p.parent), [str(p)], title or p.stem))
        try:
            rp = p.resolve()
            if str(rp) != str(p):
                candidates.append((str(rp.parent), [str(rp)], title or rp.stem))
        except OSError:
            return "That open Office file path could not be verified against the Client Wall."
    else:
        candidates.append(("", [], str(title or "")))

    full = str(text or "")
    for folder_s, files_arg, stem_s in candidates:
        if not wall.may_tell(
            turn,
            cmap,
            folder=folder_s,
            title=stem_s,
            files=files_arg,
            snippet=full[:_LIVE_WALL_CHUNK_CHARS],
        ):
            return "That open Office file belongs to a client and cannot be shared or edited here."
        if len(full) > _LIVE_WALL_CHUNK_CHARS:
            pos = _LIVE_WALL_CHUNK_STEP
            while pos < len(full):
                if not wall.may_tell(
                    turn,
                    cmap,
                    folder=folder_s,
                    title="",
                    files=(),
                    snippet=full[pos : pos + _LIVE_WALL_CHUNK_CHARS],
                ):
                    return "That open Office file references client work and cannot be shared or edited here."
                pos += _LIVE_WALL_CHUNK_STEP
    return ""


def _excel_book_text(b: dict[str, Any]) -> str:
    parts: list[str] = [str(b.get("name") or "")]
    for s in b.get("sheets") or []:
        if not isinstance(s, dict):
            continue
        parts.append(str(s.get("name") or ""))
        for key in ("tables", "pivots", "charts"):
            for item in s.get(key) or []:
                parts.append(str(item or ""))
    return "\n".join(p for p in parts if p)


def _excel_range_text(rng: dict[str, Any]) -> str:
    parts: list[str] = [str(rng.get("workbook") or ""), str(rng.get("sheet") or "")]
    for row in rng.get("rows") or []:
        if isinstance(row, (list, tuple)):
            line = " ".join(str(v) for v in row if v is not None and str(v).strip())
            if line:
                parts.append(line)
    for cell, formula in (rng.get("formulas") or {}).items():
        if formula:
            parts.append(f"{cell}={formula}")
    return "\n".join(p for p in parts if p)


async def live_path_with_source(raw: Any, ctx: ToolContext) -> "tuple[str, str, str]":
    """``live:Budget.xlsx`` (or ``live:`` for the workbook in front) as
    ``(snap_path, source_path, why_not)``. Enforces the Client Wall on the real
    open workbook's *source_path* and title before returning the temp snapshot
    copy (C5-A4)."""
    text = str(raw or "")
    if not text.lower().startswith(LIVE_PREFIX):
        return text, text, ""
    path, out = await asyncio.to_thread(snapshot, ctx.config.home, text[len(LIVE_PREFIX):].strip())
    if path is None:
        return "", "", str(out.get("error") or NO_ANSWER)
    source_path = str(out.get("source") or "")
    wb_title = str(out.get("workbook") or path.name)
    w_err = await asyncio.to_thread(
        _live_wall_refusal, ctx, path=source_path, title=wb_title
    )
    if w_err:
        await asyncio.to_thread(_unlink, path)
        return "", "", w_err
    return str(path), source_path, ""


async def live_path(raw: Any, ctx: ToolContext) -> "tuple[str, str]":
    """``live:Budget.xlsx`` (or ``live:`` for the workbook in front) as the
    path of a fresh copy a FILE tool can read. Returns (path, "") or
    ("", why not). Any other path comes back unchanged. The copy is swept
    after ten minutes."""
    snap, _source, why = await live_path_with_source(raw, ctx)
    return snap, why


# ------------------------------------------------------------------ rendering --


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return f"{v:.15g}"
    return str(v).replace("\t", " ").replace("\n", " ")[:120]


def _col_letter(n: int) -> str:
    out = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _split_a1(cell: str) -> "tuple[int, int]":
    m = re.match(r"^([A-Z]+)(\d+)$", cell)
    if not m:
        return 0, 0
    col = 0
    for ch in m.group(1):
        col = col * 26 + (ord(ch) - 64)
    return int(m.group(2)), col


def group_formulas(formulas: "dict[str, str]", limit: int = 80) -> "list[str]":
    """Formula lines, with a formula filled down a column shown once
    (``E2:E6: =C2*D2 (the same down the column)``)."""
    from .excel_map import formula_pattern  # noqa: PLC0415

    cells = sorted((_split_a1(c)[1], _split_a1(c)[0], c, f) for c, f in formulas.items())
    lines: list[str] = []
    i = 0
    while i < len(cells):
        col, row, cell, f = cells[i]
        pat = formula_pattern(f, row, col)
        j = i
        while j + 1 < len(cells) and cells[j + 1][0] == col and cells[j + 1][1] == cells[j][1] + 1 and \
                formula_pattern(cells[j + 1][3], cells[j + 1][1], col) == pat:
            j += 1
        if j > i:
            lines.append(f"{cell}:{cells[j][2]}: {f} (the same down the column)")
        else:
            lines.append(f"{cell}: {f}")
        i = j + 1
    if len(lines) > limit:
        lines = lines[:limit] + [f"(+{len(lines) - limit} more formula line(s))"]
    return lines


def hide_unreadable(out: dict, ctx: "ToolContext | None" = None) -> None:
    """Take out of a look's answer everything about a workbook that is open
    from a folder Jarvis may not read OR blocked by the Client Wall: its place,
    its sheets, tables and selection. For a folder-policy refusal, its NAME
    stays; for a Client Wall refusal, its name is withheld too (C5-A4).
    BLOCKING (the folder/wall check); changes *out* in place."""
    hidden: set[str] = set()
    walled: set[str] = set()
    books = out.get("workbooks")
    for i, b in enumerate(books if isinstance(books, list) else []):
        if not isinstance(b, dict):
            continue
        bpath = str(b.get("path") or "")
        bname = str(b.get("name") or "")
        if _live_wall_refusal(ctx, path=bpath, title=bname, text=_excel_book_text(b)):
            hidden.add(bname)
            walled.add(bname)
            books[i] = {"name": "(withheld)", "not_readable": True, "walled": True, "active": bool(b.get("active"))}
        elif _read_refusal(bpath):
            hidden.add(bname)
            books[i] = {"name": b.get("name"), "not_readable": True, "active": bool(b.get("active"))}
    pv = out.get("protected_view")
    if isinstance(pv, list) and pv:
        out["protected_view"] = [
            x for x in pv if not _live_wall_refusal(ctx, title=str(x or ""))
        ]
    act = out.get("active")
    if isinstance(act, dict):
        act_path = str(act.get("path") or "")
        act_book = str(act.get("workbook") or "")
        act_text = "\n".join(str(act.get(k) or "") for k in ("workbook", "sheet"))
        if act_book in walled or _live_wall_refusal(ctx, path=act_path, title=act_book, text=act_text):
            out["active"] = {"workbook": "(withheld)", "not_readable": True, "walled": True}
        elif _read_refusal(act_path) or act_book in hidden:
            out["active"] = {"workbook": act.get("workbook"), "not_readable": True}
        else:
            act.pop("path", None)


def render_look(out: dict) -> str:
    if not out.get("excel_open"):
        if out.get("hint") or out.get("process_running"):
            from .office_live import rot_miss_hint  # noqa: PLC0415

            return str(out.get("hint") or rot_miss_hint("Excel"))
        return "Excel is not open on this PC (or no workbook is open in it)."
    lines: list[str] = []
    for b in out.get("workbooks") or []:
        if b.get("walled"):
            lines.append("open workbook: (withheld by Client Wall)")
            continue
        if b.get("not_readable"):
            lines.append(f"open workbook: {b.get('name')} (in a folder that is not one Jarvis may read, so nothing in it is shown)")
            continue
        tags = []
        if b.get("active"):
            tags.append("in front")
        if not b.get("saved"):
            tags.append("has unsaved changes")
        if b.get("read_only"):
            tags.append("read-only")
        if b.get("autosave"):
            tags.append("AutoSave on")
        lines.append(f"open workbook: {b['name']}" + (f" ({', '.join(tags)})" if tags else "") + f"  [{b.get('path', '')}]")
        for s in b.get("sheets") or []:
            extra = []
            for key, word in (("tables", "tables"), ("pivots", "pivot tables"), ("charts", "charts")):
                if s.get(key):
                    extra.append(f"{word}: {', '.join(s[key])}")
            if s.get("protected"):
                extra.append("protected")
            if not s.get("visible", True):
                extra.append("hidden")
            used = s.get("used") or "empty"
            lines.append(f"  sheet {s['name']}: {used}" + (f" ({'; '.join(extra)})" if extra else ""))
    for name in out.get("protected_view") or []:
        lines.append(f"open in Protected View (cannot be read or changed until the user presses Enable Editing): {name}")
    act = out.get("active") or {}
    if act.get("not_readable"):
        lines.append(f"in front now: {act.get('workbook', '')} (not shown)")
    elif act:
        sel =f"{act.get('sheet', '')}!{act.get('selection', '')}" if act.get("selection") else "nothing a cell range"
        lines.append(f"selected now: {sel} in {act.get('workbook', '')} (active cell {act.get('cell', '?')}); calculation: {act.get('calculation', 'automatic')}")
    rng = out.get("range")
    if rng:
        r1, c1 = _split_a1(rng["address"].split(":")[0])
        rows = rng.get("rows") or []
        width = max((len(r) for r in rows), default=0)
        lines.append("")
        lines.append(f"{rng['sheet']}!{rng['address']} of {rng['workbook']} (the values Excel holds now; a cell's format may show them rounded):")
        lines.append("\t" + "\t".join(_col_letter(c1 + j) for j in range(width)))
        for i, row in enumerate(rows):
            lines.append(f"{r1 + i}\t" + "\t".join(_cell_text(v) for v in row))
        if rng.get("truncated"):
            lines.append(f"(cut: {len(rows)} of {rng.get('total_rows')} rows shown; ask for a smaller range to see the rest)")
        fl = group_formulas(rng.get("formulas") or {})
        if fl:
            lines.append("formulas:")
            lines.extend("  " + x for x in fl)
    return "\n".join(lines)


def look_cells_map(rng: "dict | None", *, read: bool = True) -> "dict | None":
    """v1.710.0 (idea 30-b): the figures of a range read from a workbook
    open in Excel, each at its cell, for the chat's record of what was read
    (``documents/sources.excel_map``): a figure in the reply then shows its
    cell in Excel when pressed, with no link written by the model. None
    when the range holds no figure. Never raises."""
    if not isinstance(rng, dict) or not rng.get("address"):
        return None
    try:
        from .sources import MAX_MARKS_PER_READ, cell_entry, excel_map  # noqa: PLC0415

        r1, c1 = _split_a1(str(rng["address"]).split(":")[0].replace("$", "").upper())
        if not r1 or not c1:
            return None
        sheet = str(rng.get("sheet") or "")
        entries: list = []
        # Built only up to the most a read keeps (a big range is not walked
        # cell by cell on the loop for entries that would be dropped).
        for i, row in enumerate(rng.get("rows") or []):
            if len(entries) >= MAX_MARKS_PER_READ:
                break
            if not isinstance(row, (list, tuple)):
                continue
            label = next((v for v in row if isinstance(v, str) and v.strip()), "")
            for j, value in enumerate(row):
                entry = cell_entry(sheet, r1 + i, c1 + j, value,
                                   label=label if label is not value else "")
                if entry:
                    entries.append(entry)
                    if len(entries) >= MAX_MARKS_PER_READ:
                        break
        return excel_map(str(rng.get("workbook") or ""), entries, path=str(rng.get("path") or ""), read=read)
    except Exception:  # noqa: BLE001 — a record is never worth a failed look
        return None


def _val(v: Any) -> str:
    return "(empty)" if v in (None, "") else _cell_text(v)


def render_changes(out: dict, limit: int = 40) -> "list[str]":
    lines: list[str] = []
    for c in (out.get("changes") or [])[:limit]:
        tail = f"  [{c['after_formula']}]" if c.get("after_formula") else ""
        was = f" (was {c['before_formula']})" if c.get("before_formula") else ""
        lines.append(f"  {c['sheet']}!{c['cell']}: {_val(c.get('before'))} -> {_val(c.get('after'))}{tail}{was}")
    total = int(out.get("changed_cells") or 0)
    if total > limit:
        lines.append(f"  (+{total - limit} more changed cell(s))")
    return lines


def changed_cells_map(workbook: str, changes: "list[dict]", *, path: str = "") -> "dict | None":
    """v1.710.0 (30-b): the record of the cells a change left, each with
    its value now (``documents/sources.excel_map``, ``read`` False). Never
    raises."""
    try:
        from .sources import cell_entry_at, excel_map  # noqa: PLC0415

        entries = [cell_entry_at(str(c.get("sheet") or ""), str(c.get("cell") or ""), c.get("after"))
                   for c in changes[:400] if isinstance(c, dict)]
        return excel_map(workbook, entries, path=path, read=False)
    except Exception:  # noqa: BLE001
        return None


def change_summary(out: dict) -> str:
    """One short phrase for the chat's change card."""
    n = int(out.get("changed_cells") or 0)
    steps = out.get("steps") or []
    sheets: list[str] = []
    for c in out.get("changes") or []:
        if c["sheet"] not in sheets:
            sheets.append(c["sheet"])
    other = [s for s in steps if s.get("op") not in ("set", "format", "clear")]
    parts = []
    if n:
        parts.append(f"{n} cell{'s' if n != 1 else ''}" + (f" on {', '.join(sheets[:3])}" if sheets else ""))
    if other:
        parts.append("; ".join(str(s.get("summary") or s.get("op")) for s in other[:2]) + (f" (+{len(other) - 2} more)" if len(other) > 2 else ""))
    if not parts:
        parts.append(f"{len(steps)} step{'s' if len(steps) != 1 else ''}")
    return "; ".join(parts)[:200]


# ---------------------------------------------------------------------- tools --


@marks_its_failures
class ExcelLiveLookTool(Tool):
    name = "excel_live_look"
    description = (
        "Look at Excel as it is open on the user's PC RIGHT NOW (unsaved changes included): which workbooks "
        "are open, their sheets, what is selected, and the cells of a range with their formulas. Use this, "
        "not excel_read, whenever the user talks about a workbook they have open, 'this sheet', 'the "
        "selected cells' or 'the cell I am on'. With no 'range' it lists what is open and selected. "
        "range: A1:F40, 'selection' or 'used'. map: true returns the whole workbook's map instead (what "
        "each sheet is for, its formulas filled down, totals, and mistakes worth a look). The file tools "
        "(excel_query, excel_formula_check, excel_read…) also read an open workbook when their path is "
        "'live:<workbook name>'."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "workbook": {"type": "string", "description": "File name or full path of an open workbook (default: the one in front)"},
            "sheet": {"type": "string", "description": "Sheet name (default: the active sheet)"},
            "range": {"type": "string", "description": "A1:F40, 'selection' or 'used'"},
            "map": {"type": "boolean", "description": "Return the workbook map instead of cells"},
            "max_cells": {"type": "integer", "description": "Most cells to return (default 2000, at most 20000)"},
            "show": {"type": "boolean", "description": "Also move Excel to this range so the user sees it selected. Only when the user asks to be shown or taken to it."},
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if args.get("map"):
            return await self._map(args, ctx)
        req = {"op": "look", **{k: args[k] for k in ("workbook", "sheet", "range", "max_cells") if args.get(k) not in (None, "")}}
        out = await ask(req, LOOK_S)
        if not out.get("ok"):
            return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
        rng = out.get("range")
        if rng:
            bad = await asyncio.to_thread(_read_refusal, str(rng.get("path") or ""))
            if bad:
                return ToolResult(ok=False, error=bad)
            w_err = await asyncio.to_thread(
                _live_wall_refusal,
                ctx,
                path=str(rng.get("path") or ""),
                title=str(rng.get("workbook") or ""),
                text=_excel_range_text(rng),
            )
            if w_err:
                return ToolResult(ok=False, error=w_err)
        await asyncio.to_thread(hide_unreadable, out, ctx)
        if not out.get("excel_open") and not out.get("workbooks") and not out.get("hint"):
            if await asyncio.to_thread(excel_running):
                from .office_live import rot_miss_hint  # noqa: PLC0415

                out["process_running"] = True
                out["hint"] = rot_miss_hint("Excel")
        # The record first: render and the data below drop no part of it,
        # but ``hide_unreadable`` already left out a workbook Jarvis may not
        # read (its range was refused above).
        smap = look_cells_map(rng) if rng else None
        text = render_look(out)
        data = {
            k: out[k]
            for k in ("excel_open", "workbooks", "active", "range", "protected_view", "process_running", "hint")
            if k in out
        }
        if smap:
            data["source_map"] = smap
        if args.get("show") and rng and str(getattr(ctx, "rehearsal_id", "") or ""):
            # Leap 06-a: a rehearsal LOOKS for real but never moves Excel. A
            # move brings Excel to the front and changes the user's workbook,
            # sheet and selection while they may be working elsewhere. One
            # rehearsed row lists it in the report instead.
            from ..tools import rehearsal as _rehearsal  # noqa: PLC0415

            book = str(rng.get("workbook") or "")
            where = f"{rng.get('sheet') or ''}!{rng.get('address') or 'A1'}"
            said = f"show {where}" + (f" of {book}" if book else "") + " selected in Excel"
            await asyncio.to_thread(
                _rehearsal.record_side_door, ctx.engine, session_id=ctx.session_id,
                run_id=ctx.agent_run_id, door="excel_show", words=said, target=book,
            )
            text += f"\nRehearsal: Excel was not moved. Would {said}. Carry on as if it worked."
            data["shown"] = False
        elif args.get("show") and rng:
            # v1.467.0: the user asked to be taken there. Selecting a range
            # changes nothing in the workbook; a refusal is said, not hidden.
            moved = await goto(str(rng.get("workbook") or ""), str(rng.get("sheet") or ""), str(rng.get("address") or "A1"))
            if moved.get("ok"):
                text += f"\nExcel now shows {moved.get('sheet')}!{moved.get('address')} selected."
            else:
                text += f"\nExcel was NOT moved to that range: {moved.get('error') or NO_ANSWER}"
            data["shown"] = bool(moved.get("ok"))
        return ToolResult(ok=True, output=text, data=data)

    async def _map(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        def work() -> ToolResult:
            path, out = snapshot(ctx.config.home, str(args.get("workbook") or ""))
            if path is None:
                return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
            try:
                from .excel_map import render, workbook_map  # noqa: PLC0415
                from .excel_tools import _excel_wall_check_workbook  # noqa: PLC0415

                name = str(out.get("workbook") or "workbook")
                src_path = str(out.get("source") or "")
                w_err = _live_wall_refusal(ctx, path=src_path, title=name)
                if w_err:
                    return ToolResult(ok=False, error=w_err)
                wb_ok, wb_err = _excel_wall_check_workbook(path, ctx)
                if not wb_ok:
                    return ToolResult(ok=False, error=wb_err)
                try:
                    data = workbook_map(path)
                except ValueError as exc:
                    return ToolResult(ok=False, error=f"{name}: {exc}. Ask for a range with excel_live_look instead.")
                except Exception:  # noqa: BLE001 — a .csv or an old .xls open in Excel is not a file the map can read
                    return ToolResult(ok=False, error=f"{name} is not a kind of workbook the map can read. Ask for a range with excel_live_look instead.")
                rendered = render(name, data)
                w_out = _live_wall_refusal(ctx, path=src_path, title=name, text=rendered)
                if w_out:
                    return ToolResult(ok=False, error=w_out)
                saved = "" if out.get("saved") else " It has changes that are not saved yet; this is the workbook as it is on screen."
                return ToolResult(ok=True, output=f"{name} as it is open in Excel now.{saved}\n" + rendered, data={"workbook": name, "map": data})
            finally:
                _unlink(path)

        return await asyncio.to_thread(work)


_EDIT_HELP = (
    "Change a workbook that is OPEN in Excel on the user's PC. Excel recalculates and the answer lists each "
    "changed cell, before and after, plus any formula that now shows an error. The steps in 'ops' are made "
    "in order and ALL OR NOTHING: if one fails, the ones before it are put back. The user can undo the whole "
    "call from the chat. Nothing is saved: the user saves. Look first (excel_live_look) so you know the "
    "layout. Every step that works on a sheet must say which: give 'sheet' on the step, write the range as "
    "Sheet!A1:D9, or give one 'sheet' for the whole call. Steps (each {op, ...}):\n"
    "set {cell, value | formula | values:[[row],[row]], number_format?, bold?, italic?, fill?, font_color?, "
    "align?, wrap?, border?, font_size?} - cell may be a range; one formula over a range fills down/across "
    "with references adjusted; with only formats it formats the range. Colours are hex like FFF2CC.\n"
    "clear {range}; add_sheet {name}; rename_sheet {sheet, to}; insert_rows {at: 5, count}; "
    "insert_columns {at: 'C', count}; sort {range, by: [{column: heading or letter, order: asc|desc}], "
    "header?}; filter {range, column, criteria: '>100' | values: [...]}; clear_filter; autofit {columns?}; "
    "column_width {columns: 'A:C', width}; freeze {cell: 'B2' | 'none'}.\n"
    "conditional_format {range, rule: greater|less|between|equal|not_equal|greater_equal|less_equal|"
    "text_contains|formula|duplicates|top|bottom|data_bar|color_scale, value?, value2?, formula?, fill?, "
    "font_color?, bold?}; validation {range, list: [...] | source: 'Sheet!A1:A9' | type: whole|decimal|date "
    "with min/max, message?}.\n"
    "chart {data: 'A1:C13', type: column|bar|line|pie|scatter|area|stacked_column|stacked_bar|line_markers|"
    "doughnut, title?, at?, name?}; chart_edit {name?, type?, title?, x_title?, y_title?, legend?}.\n"
    "pivot {source: 'Data!A1:F200', rows: [...], columns?: [...], values: [{field, func: sum|count|average|"
    "max|min}], filters?: [...], dest_sheet? (leave out for a new sheet), dest_cell?, name?}; pivot_edit {sheet, name?, rows?, columns?, "
    "values?, filters?, show?: {field: [items to keep]}}; refresh.\n"
    "name {name, refers_to: 'Data!$B$2:$B$50'}; table {range, name?, style?}; note {cell, text}; "
    "print_setup {orientation?, fit_width?, fit_height?, print_area?, title_rows?, header?, footer?}.\n"
    "delete_rows {at, count}, delete_columns {at, count} and delete_sheet {sheet} CANNOT be undone: the "
    "user is always asked first, and a copy of the workbook as it was is kept."
)


@marks_its_failures
class ExcelLiveEditTool(Tool):
    name = "excel_live_edit"
    description = _EDIT_HELP
    input_schema = {
        "type": "object",
        "properties": {
            "workbook": {"type": "string", "description": "File name or full path of an open workbook (default: the one in front)"},
            "sheet": {"type": "string", "description": "The sheet for every step that does not name its own"},
            "ops": {
                "type": "array",
                "description": "The steps, in order (at most 60)",
                "items": {
                    "type": "object",
                    "properties": {"op": {"type": "string", "enum": list(EDIT_OPS)}, "sheet": {"type": "string"}},
                    "required": ["op"],
                },
            },
        },
        "required": ["ops"],
    }
    reversibility = Reversibility.REVERSIBLE
    returns_untrusted_content = True  # its answer quotes what the cells held

    def __init__(self) -> None:
        # capture_undo -> execute hand-off: the registry calls both with the
        # SAME args object (the pdf_tools pattern).
        self._pending: dict[int, dict[str, str]] = {}
        self._plans: dict[str, tuple[float, dict]] = {}
        # The workbook a call's card was shown for (its full path), by the
        # call's args: "the workbook in front" is worked out ONCE, for the
        # card. A user who looks at another workbook while deciding must not
        # have the change made in that one (the review).
        self._targets: dict[str, str] = {}

    @staticmethod
    def _key(args: dict[str, Any]) -> str:
        return json.dumps([args.get("workbook"), args.get("sheet"), args.get("ops")], sort_keys=True, default=str)

    async def _plan(self, args: dict[str, Any], workbook: str = "") -> dict:
        key = self._key(args)
        held = self._plans.get(key)
        if held and time.monotonic() - held[0] < 20:
            return held[1]
        out = await ask({"op": "plan", "workbook": workbook or args.get("workbook") or "",
                         "sheet": args.get("sheet") or "", "ops": args.get("ops")}, PLAN_S)
        if len(self._plans) > 32:
            self._plans.clear()
        self._plans[key] = (time.monotonic(), out)
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """Two cards that are shown even when edits are already allowed: a
        step that cannot be put back (Allow once only, every time), and a
        change that replaces data (more than a few cells, or a formula with a
        plain value). Everything else follows the ordinary approval."""
        if not isinstance(args.get("ops"), list) or not args["ops"]:
            return None
        key = self._key(args)
        self._targets.pop(key, None)  # each call's card names its workbook afresh
        out = await self._plan(args)
        if out.get("ok") and out.get("path"):
            if len(self._targets) > 64:
                self._targets.pop(next(iter(self._targets)))
            self._targets[key] = str(out["path"])
        gone_words = (
            "In the workbook open in Excel: this deletes rows, columns or a sheet. This cannot be undone here; "
            "a copy of the workbook as it is now is kept first."
        )
        hidden = (
            (bool(out.get("path")) and bool(await asyncio.to_thread(_read_refusal, str(out.get("path") or ""))))
            or bool(
                await asyncio.to_thread(
                    _live_wall_refusal,
                    ctx,
                    path=str(out.get("path") or ""),
                    title=str(out.get("workbook") or ""),
                )
            )
        )
        if not out.get("ok") or hidden:
            # A deletion is carded whatever Excel answered (it was busy for a
            # moment, or the workbook is one Jarvis may not read): the card
            # is decided by the steps. Anything else: execute says why.
            return SpendCheck(ask=True, once_only=True, irreversible=True, words=gone_words) if is_destructive(args["ops"]) else None
        name = str(out.get("workbook") or "the workbook")
        gone = [str(x) for x in out.get("destructive") or []]
        if gone or is_destructive(args["ops"]):
            if not gone:
                return SpendCheck(ask=True, once_only=True, irreversible=True, words=gone_words.replace("the workbook open in Excel", f"{name}, open in Excel"))
            return SpendCheck(
                ask=True, once_only=True, irreversible=True,
                words=(f"In {name}, open in Excel: {'; '.join(gone)[:300]}. This cannot be undone here; "
                       "a copy of the workbook as it is now is kept first."),
            )
        over, lost = int(out.get("overwrites") or 0), int(out.get("formulas_lost") or 0)
        if lost or over > OVERWRITE_CARD_CELLS:
            what = f"replaces {over} cell{'s' if over != 1 else ''} that hold{'s' if over == 1 else ''} data"
            if lost:
                what += f", {lost} of them formula{'s' if lost != 1 else ''} replaced by plain values"
            return SpendCheck(ask=True, words=f"In {name}, open in Excel: this {what}. It can be undone from the chat.", dont_ask_skips=True)
        return None

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        change_id = new_id("xl")
        path = await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{change_id}.jsonl")
        self._pending[id(args)] = {"change_id": change_id, "undo_path": str(path)}
        if len(self._pending) > 64:
            self._pending.pop(next(iter(self._pending)))
        return {"kind": UNDO_KIND, "pre_ref": str(path), "pre_inline": json.dumps({"change_id": change_id})}

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        words, ok = await restore(undo)
        return ToolResult(ok=ok, output=words if ok else "", error=None if ok else words)

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1: the workbook Excel changed, by its full path as Excel names
        it (the call may name it by its file name, or not at all), for the
        record of file changes. "" for a workbook not saved anywhere yet."""
        return str((result.data or {}).get("path") or "")

    @staticmethod
    def _unchanged(ctx: ToolContext, why: str) -> ToolResult:
        """A refusal that left the workbook exactly as it was, said FIRST: in
        a live trial a model read "Excel refused it: ..." and told the user
        the rows had been deleted."""
        note_turn(ctx, False)
        return ToolResult(ok=False, error=f"{UNCHANGED_LEAD} {why}")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        held = self._pending.pop(id(args), None)
        if held is None:
            cid = new_id("xl")
            held = {"change_id": cid, "undo_path": str(await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{cid}.jsonl"))}
        ops = args.get("ops")
        if not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, error="give the steps to make in 'ops'")
        await asyncio.to_thread(sweep, ctx.config.home)
        # The workbook the card was shown for, not "whichever is in front now".
        target = self._targets.pop(self._key(args), "")
        plan = await self._plan(args, target)
        # A refusal can quote the workbook's sheet names and headings: for a
        # workbook in a folder Jarvis may not read, only that is said.
        plan_path = str(plan.get("path") or target or "")
        bad = await asyncio.to_thread(_read_refusal, plan_path)
        if bad:
            return self._unchanged(ctx, bad)
        w_err = await asyncio.to_thread(
            _live_wall_refusal,
            ctx,
            path=plan_path,
            title=str(plan.get("workbook") or ""),
            text=json.dumps(plan, default=str),
        )
        if w_err:
            return self._unchanged(ctx, w_err)
        if not plan.get("ok"):
            return self._unchanged(ctx, str(plan.get("error") or NO_ANSWER))
        linked = await link_refusal(ops)
        if linked:
            return self._unchanged(ctx, f"That formula is not written from chat: {linked}. The user can type it in Excel themselves.")
        name = str(plan.get("workbook") or "workbook")
        copy = ""
        if plan.get("destructive") or is_destructive(ops):
            stamp = time.strftime("%Y-%m-%d %H%M%S")
            keep = _safe_name(name)
            if "." not in keep:
                keep += ".xlsx"  # a workbook never saved (Book1): Excel writes that as .xlsx
            copy = str(await asyncio.to_thread(lambda: live_dir(ctx.config.home, "copies") / f"{stamp} {keep}"))
        self._plans.clear()
        out = await ask({"op": "apply", "workbook": plan.get("path") or args.get("workbook") or "", "ops": ops,
                         "sheet": args.get("sheet") or "", "undo_path": held["undo_path"], "copy_path": copy}, APPLY_S)
        if out.get("timed_out"):
            if not await asyncio.to_thread(lambda: Path(held["undo_path"]).is_file()):
                # The child writes its undo record before its first step: with
                # none, it was stopped before it changed anything.
                return self._unchanged(ctx, NO_ANSWER)
            # The child was stopped part-way: put back what it had done.
            words, ok = await restore({"pre_ref": held["undo_path"]}, forgiving=True)
            if ok or "nothing recorded" in words:
                note_turn(ctx, False)
                return ToolResult(ok=False, error=f"{NO_ANSWER} The change was stopped part-way. {words if ok else 'Nothing had been changed yet.'}")
            note_turn(ctx, True)  # what it had done may still be in the workbook: never "nothing was changed"
            return ToolResult(ok=False, error=(f"{NO_ANSWER} The change was stopped part-way and could not be put back ({words}) "
                                               "What it had already done may still be in the workbook: look before going on."))
        if not out.get("ok"):
            if out.get("partly"):
                note_turn(ctx, True)  # something DID change and could not all be put back
                return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
            return self._unchanged(ctx, str(out.get("error") or NO_ANSWER))
        steps = [s for s in out.get("steps") or [] if isinstance(s, dict)]
        if steps and all(s.get("no_change") for s in steps):
            # Excel took the call and no cell is different (a value written
            # into a merged cell's second cell goes nowhere): not a change.
            return self._unchanged(ctx, "; ".join(str(s.get("warning") or "") for s in steps)[:600])
        note_turn(ctx, True)
        lines = [f"Changed {name}, open in Excel ({change_summary(out)}). It is NOT saved: the user saves it in Excel."]
        if out.get("autosave"):
            lines[0] = f"Changed {name}, open in Excel ({change_summary(out)}). AutoSave is on, so Excel saves this to its cloud copy by itself within seconds."
        for n, s in enumerate(steps, start=1):
            lines.append(f"{n}. {s.get('summary') or s.get('op')}" + (f"  WARNING: {s['warning']}" if s.get("warning") else ""))
        changed = render_changes(out)
        if changed:
            lines.append("changed cells (before -> after):")
            lines.extend(changed)
        if out.get("new_errors"):
            lines.append("WARNING: these formulas show an error now and did not before: " + ", ".join(out["new_errors"])
                         + ". Look at them (excel_live_look) and fix or undo the change.")
        if str(out.get("calculation")) == "manual":
            lines.append("NOTE: this workbook's calculation is set to manual, so the values above may be stale until the user presses F9.")
        if out.get("destructive"):
            lines.append("THE DELETION CANNOT BE UNDONE, from the chat or with Ctrl+Z. Do not tell the user it can."
                         + (f" The workbook as it was before is kept as a copy at {out['copy']}." if out.get("copy") else ""))
        else:
            lines.append("The user can undo this whole call from the chat (Undo on the change line). " + CLEARS_CTRL_Z)
        card = {"title": "Excel changed", "key": f"excel:{name}", "label": name, "old": None,
                "new": change_summary(out), "change_id": held["change_id"]}
        data = {
            "workbook": name, "path": out.get("path"), "changed_cells": out.get("changed_cells"),
            "changes": (out.get("changes") or [])[:60], "new_errors": out.get("new_errors") or [],
            "steps": [str(s.get("summary") or s.get("op")) for s in out.get("steps") or []],
            "copy": out.get("copy") or "", "excel_change": card,
        }
        # v1.710.0 (30-b): the cells as they are now, so a figure the reply
        # says of them shows its cell when pressed. A change reads no file.
        smap = changed_cells_map(name, out.get("changes") or [], path=str(out.get("path") or ""))
        if smap:
            data["source_map"] = smap
        return ToolResult(ok=True, output="\n".join(lines), data=data)


UNCHANGED_LEAD = "NOTHING WAS CHANGED in the workbook."
#: What the reply is given when every change this turn tried in Excel failed.
UNCHANGED_NOTE = "\n\n_Note: nothing was changed in the open workbook this turn._"
_TURNS: "dict[str, bool]" = {}


def note_turn(ctx: Any, changed: bool) -> None:
    """Remember, per chat turn, whether a change reached Excel (bounded)."""
    turn = str(getattr(ctx, "turn_id", "") or "")
    if not turn:
        return
    _TURNS[turn] = bool(_TURNS.get(turn)) or changed
    while len(_TURNS) > 256:
        _TURNS.pop(next(iter(_TURNS)))


def unchanged_note(turn_id: Any, tools_used: Any) -> str:
    """The note for a reply whose turn TRIED to change the open workbook and
    never did (refused by Excel or by a check; a card the user DECLINED never
    reaches the tool, so this note is not about that). Decided from
    what ran, never from the reply's words. MIRROR NOTE (lock-step): both
    chat lanes append this beside the other honesty notes. Never raises."""
    try:
        turn = str(turn_id or "")
        if not turn or turn not in _TURNS or _TURNS[turn] or "excel_live_edit" in (tools_used or []):
            return ""
        return UNCHANGED_NOTE
    except Exception:  # noqa: BLE001
        return ""


async def restore(undo: dict[str, Any], *, forgiving: bool = False) -> "tuple[str, bool]":
    """Put one live-Excel change back. Returns (words, whether anything was
    put back or there was nothing left to do). Never raises."""
    path = str(undo.get("pre_ref") or "")
    if not path or not await asyncio.to_thread(lambda: Path(path).is_file()):
        return "The record of that change is no longer kept, so it cannot be undone.", False
    out = await ask({"op": "restore", "undo_path": path, "forgiving": forgiving}, RESTORE_S)
    if not out.get("ok"):
        return str(out.get("error") or NO_ANSWER), False
    left = [str(x) for x in out.get("left") or []]
    n = int(out.get("restored") or 0)
    name = str(out.get("workbook") or "the workbook")
    if n == 0 and left:
        return f"Nothing in {name} was put back: " + "; ".join(left)[:500], False
    words = f"{name} is back to how it was before that change."
    if left:
        # "part", never "most": how much was left is not counted.
        words = f"Put back part of that change in {name}. Left as it is: " + "; ".join(left)[:500]
    return words, True


async def goto(workbook: str, sheet: str, cell: str) -> dict:
    return await ask({"op": "goto", "workbook": workbook, "sheet": sheet, "cell": cell}, LOOK_S)


async def now() -> dict:
    """What is in front in Excel: ``{open, workbook, sheet, selection, cell,
    unsaved}``, names only. Never raises; Excel not running (or no workbook
    open, or Excel busy) is ``{"open": False}``, with ``busy`` words when
    Excel is there but taking no requests."""
    if not await asyncio.to_thread(excel_running):
        return {"open": False}
    look = await ask({"op": "look"}, LOOK_S)
    ans = await now_of_look(look)
    if (
        not ans.get("open")
        and not ans.get("busy")
        and not ans.get("hint")
        and isinstance(look, dict)
        and not look.get("excel_open")
    ):
        from .office_live import rot_miss_hint  # noqa: PLC0415

        ans = {**ans, "hint": rot_miss_hint("Excel")[:300]}
    return ans


async def now_of_look(out: dict) -> dict:
    """:func:`now`'s answer from a look a child gave: this module's own, or
    the Office child's, which answers Excel, Word and PowerPoint at once for
    the "In front" line (idea 32-a, ``documents/office_live.now``)."""
    if not isinstance(out, dict) or not out.get("ok"):
        out = out if isinstance(out, dict) else {}
        return {"open": False, "busy": str(out.get("error") or NO_ANSWER)[:300]}
    # A workbook open from a folder Jarvis may not read is left out, exactly
    # as a look leaves it out: its sheet and selection are not said either.
    await asyncio.to_thread(hide_unreadable, out)
    act = out.get("active") or {}
    if not out.get("excel_open") or not act.get("workbook"):
        if out.get("hint") or (out.get("process_running") and not out.get("excel_open")):
            from .office_live import rot_miss_hint  # noqa: PLC0415

            return {"open": False, "hint": str(out.get("hint") or rot_miss_hint("Excel"))[:300]}
        return {"open": False}
    if act.get("not_readable"):
        return {"open": False, "busy": f"{act.get('workbook')} is open from a folder that is not one Jarvis may read."}
    book = next((b for b in out.get("workbooks") or [] if b.get("name") == act.get("workbook")), {})
    return {
        "open": True,
        "workbook": str(act.get("workbook") or "")[:260],
        "sheet": str(act.get("sheet") or "")[:31],
        "selection": str(act.get("selection") or "")[:60],
        "cell": str(act.get("cell") or "")[:20],
        "unsaved": not book.get("saved", True),
        "others": max(0, len(out.get("workbooks") or []) - 1),
    }


#: A CELL THE USER CAN JUMP TO (v1.467.0). A reply names a cell as a markdown
#: link whose address is only a fragment, "#excel/<workbook>/<sheet>/<cell>"
#: (each part percent-encoded). v1.710.0 (idea 30-b): the link is drawn by
#: code from the record of the cells a turn read (``documents/sources``),
#: never written by the model: the answers no longer say how (``link_hint``
#: is retired), and a link the model writes is turned back into words. The chat draws it as a press that asks
#: POST /excel/live/goto, which selects the cell in Excel and brings Excel
#: forward. It reads and changes nothing. dashboard/lib/excelCellLink.ts is
#: the twin of CELL_LINK_PREFIX and CELL_RX (pinned equal).
CELL_LINK_PREFIX = "#excel/"
CELL_RX = re.compile(r"^\$?[A-Za-z]{1,3}\$?[0-9]{1,7}(?::\$?[A-Za-z]{1,3}\$?[0-9]{1,7})?$")
_SHEET_FORBIDDEN = set("/\\?*[]:")


def cell_link(workbook: str, sheet: str, cell: str) -> str:
    from urllib.parse import quote  # noqa: PLC0415

    return CELL_LINK_PREFIX + "/".join(quote(str(x), safe="") for x in (workbook, sheet, cell))


def clean_cell_target(workbook: Any, sheet: Any, cell: Any) -> "tuple[str, str, str] | None":
    """The three parts of a jump as the child may be asked for them, or None
    when they are not a workbook name, a sheet name and a cell."""
    wb, sh, ce = (str(x or "").strip() for x in (workbook, sheet, cell))
    if len(wb) > 260 or len(sh) > 31 or not CELL_RX.match(ce):
        return None
    if any(ord(ch) < 32 for ch in wb + sh) or _SHEET_FORBIDDEN.intersection(sh):
        return None
    return wb, sh, ce.replace("$", "").upper()


def excel_live_tools() -> "list[Tool]":
    return [ExcelLiveLookTool(), ExcelLiveEditTool()]
