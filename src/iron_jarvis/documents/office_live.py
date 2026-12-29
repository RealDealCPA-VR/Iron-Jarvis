"""Live Word (idea 32, phase 32-a): change what the user SELECTED in a document
that is open in Word, in place, with Undo.

The file tools (``docx_edit``) work on a saved .docx and write a copy. These work
on the document as it is in Word right now, unsaved changes included, and change
it where it is.

Every question to Word is ONE short-lived child (``iron_jarvis.office_worker``,
killed at its deadline): a call into another program can wait forever, and
nothing that can wait inside Windows runs in the daemon (the v1.410.2 rule). The
same child answers the "In front" line for Excel, Word and PowerPoint at once
(:func:`now`), names only, at Excel's pace: read when the chat view gains focus
and on a press, never on a timer, and only while one of the three is running.

What a change leaves behind, under ``<home>/office-live/undo/<change id>.jsonl``:
what each step replaced (the range's ``WordOpenXML``, so its look comes back
too), written by the child BEFORE the step runs. The chat's Undo puts it back,
a step only while its place still holds exactly what the change left. It holds
the client's words, so the folder is left out of backups and swept after 30 days.

Iron Jarvis never saves the document (the user does), never starts Word and
never switches Track Changes: with it on, the change shows as tracked changes
(D-32.1). The whole change is one entry in Word's own undo list, so Ctrl+Z in
Word takes it back too.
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

log = logging.getLogger("iron_jarvis.documents.office_live")

WORKER_SUBCOMMAND = "office-worker"
DIRNAME = "office-live"
#: Bounds on one question to Word (seconds), on top of the child's own start.
WORKER_START_S = 15.0
LOOK_S, PLAN_S, APPLY_S, RESTORE_S, NOW_S = 30.0, 30.0, 120.0, 120.0, 20.0
#: A change replacing more paragraphs than this is shown on a card first, even
#: when edits are already allowed in this chat.
PARAGRAPHS_CARD = 3
UNDO_KEEP_DAYS = 30
#: Idea 32-b: the copy of a deck saved before a slide is removed.
COPY_KEEP_DAYS = 14
UNDO_KIND = "office_live_restore"
APPS = ("excel", "word", "powerpoint")
_PROCESS = {"excel.exe": "excel", "winword.exe": "word", "powerpnt.exe": "powerpoint"}
NOT_WINDOWS = (
    "Working in an open Word document needs Word on Windows. "
    "Use docx_edit (or write_document) to edit the saved .docx file instead."
)
NO_ANSWER = (
    "Word did not answer in time. If a dialog box is open in Word, close it and try again."
)
#: Idea 32-b: the same for the deck open in PowerPoint.
PPT_NOT_WINDOWS = (
    "Working in a deck open in PowerPoint needs PowerPoint on Windows. "
    "Use pptx_edit (or write_document) to edit the saved .pptx file instead."
)
PPT_NO_ANSWER = (
    "PowerPoint did not answer in time. If a dialog box is open in PowerPoint, close it and try again."
)


def rot_miss_hint(program: str) -> str:
    """Targeted Windows hint when an Office executable is running but COM ROT
    could not attach (typically a UAC elevation mismatch or modal dialog)."""
    return (
        f"{program} is running on this PC, but Iron Jarvis could not attach to it. "
        f"Close any open modal dialog box in {program}, and check that {program} "
        "and Iron Jarvis run at the same Windows privilege level (neither started "
        "as Administrator while the other is not), then try again."
    )
EDIT_OPS = ("replace_range", "insert_after", "set_style", "set_cell")
#: "off" = never start the child (the test suite: a test must not look into the
#: developer's own Word). The tests of the real Word take it away.
OFF_ENV = "IRONJARVIS_OFFICE_LIVE"
#: Forces what :func:`apps_seen` says: "0" (nothing runs), "1" (all three), or
#: names ("word,powerpoint"). The test suite sets "0".
SEEN_ENV = "IRONJARVIS_OFFICE_SEEN"
SEEN_TTL_S = 5.0


# ------------------------------------------------------------------ the child --


#: Bound on reaping a killed warm worker child.
REAP_S = 2.0
#: Ops that mutate Word/PowerPoint and must not be blindly retried after being sent.
_MUTATING_OPS = frozenset({"apply", "restore"})


def _worker_argv() -> "list[str]":
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.office_worker"]


class _WorkerChild:
    def __init__(self, proc: Any, argv: "list[str]", on_eof: Any = None) -> None:
        self.proc = proc
        self.argv = argv
        self.lines: "queue.Queue[bytes | None]" = queue.Queue()
        self.fresh = True
        self._on_eof = on_eof
        threading.Thread(target=self._read, name="office-helper-out", daemon=True).start()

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
    """Lazy warm persistent Office helper (mirrors ``voice_speak.SpeakService``)."""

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

    def ask(self, request: dict, timeout: float, *, deck: bool) -> dict:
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
                    try:
                        self._send(child, {"op": "ping"}, 2.0)
                    except (TimeoutError, EOFError, OSError, ValueError):
                        self._end(child)
                        child = self._child = None
                if child is None:
                    try:
                        child = self._child = self._spawn(cmd)
                    except Exception as exc:  # noqa: BLE001 — a refused spawn
                        return {"ok": False, "code": "no_child", "error": f"Iron Jarvis could not start its Office helper ({type(exc).__name__})."}
                was_fresh = child.fresh
                budget = float(timeout) + (WORKER_START_S if was_fresh else 0.0)
                try:
                    out = self._send(child, request, budget)
                except TimeoutError:
                    self._end(child)
                    self._child = None
                    return {"ok": False, "code": "no_answer", "error": PPT_NO_ANSWER if deck else NO_ANSWER, "timed_out": True}
                except (EOFError, OSError, ValueError):
                    self._end(child)
                    self._child = None
                    if attempt == 1 and not was_fresh and not mutating:
                        continue  # warm worker exited on idle or crashed: retry once
                    return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's Office helper stopped without an answer."}
                child.fresh = False
                return out
        return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's Office helper stopped without an answer."}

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
    """Stop the warm Office helper child if running."""
    return _POOL.close()


def _ask_worker(request: dict, timeout: float) -> dict:
    """One request to the warm Office helper (spawned lazily, auto-exits when
    idle). BLOCKING; never raises. A child that does not answer is an ordinary
    refusal, in words (PowerPoint's words for a request about a deck, 32-b)."""
    deck = request.get("app") == "powerpoint"
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": PPT_NOT_WINDOWS if deck else NOT_WINDOWS}
    if os.environ.get(OFF_ENV) == "off":
        return {"ok": False, "code": "off", "error": "Working in an open " + ("PowerPoint deck" if deck else "Word document")
                + " is turned off here."}
    return _POOL.ask(request, timeout, deck=deck)


async def ask(request: dict, timeout: float) -> dict:
    return await asyncio.to_thread(_ask_worker, request, timeout)


_RUNNING: "tuple[float, dict]" = (0.0, {})


def apps_running() -> "dict[str, bool]":
    """Which of Excel, Word and PowerPoint run on this PC (one process listing
    for all three, remembered 3 s). BLOCKING; never raises."""
    global _RUNNING
    now = time.monotonic()
    if now - _RUNNING[0] < 3.0 and _RUNNING[1]:
        return dict(_RUNNING[1])
    found = {a: False for a in APPS}
    if sys.platform == "win32":
        try:
            import psutil  # noqa: PLC0415

            for p in psutil.process_iter(["name"]):
                app = _PROCESS.get(str(p.info.get("name") or "").lower())
                if app:
                    found[app] = True
        except Exception:  # noqa: BLE001
            pass
    _RUNNING = (now, found)
    return dict(found)


_SEEN: dict = {"at": 0.0, "value": {}, "thread": None}


def apps_seen() -> "dict[str, bool]":
    """Which of the three run, WITHOUT waiting: the last answer, refreshed in
    the background when older than a few seconds (the first call waits at most
    80 ms). Safe on the event loop."""
    import threading  # noqa: PLC0415

    forced = os.environ.get(SEEN_ENV)
    if forced is not None and forced.strip() != "":
        f = forced.strip().lower()
        return {a: (f == "1" or a in {x.strip() for x in f.split(",")}) for a in APPS}
    if sys.platform != "win32":
        return {a: False for a in APPS}
    now = time.monotonic()
    t = _SEEN["thread"]
    if now - _SEEN["at"] > SEEN_TTL_S and (t is None or not t.is_alive()):
        first = _SEEN["at"] == 0.0

        def look() -> None:
            _SEEN["value"] = apps_running()
            _SEEN["at"] = time.monotonic()

        t = threading.Thread(target=look, name="office-seen", daemon=True)
        _SEEN["thread"] = t
        t.start()
        if first:
            t.join(0.08)
    return {a: bool((_SEEN["value"] or {}).get(a)) for a in APPS}


def word_seen() -> bool:
    return apps_seen()["word"]


def slides_seen() -> bool:
    """Whether PowerPoint runs, without waiting (idea 32-b)."""
    return apps_seen()["powerpoint"]


#: The files Word opens that the canvas also opens (34-b).
WORD_SUFFIXES = (".docx", ".docm", ".doc")


def word_owner_files(path: "str | Path") -> "list[Path]":
    """Where Word keeps the owner file (``~$…``) of *path* while it has it
    open: ``~$`` and the name, with its first one or two letters dropped for a
    longer name. All three spellings are looked for (Word picks by the name's
    length), so another open document whose name differs only in those first
    letters can read as this one: a false "open in Word" refuses a write,
    never loses one."""
    p = Path(str(path))
    name = p.name
    seen: list[str] = []
    for cut in (0, 1, 2):
        if len(name) > cut + 1:
            cand = "~$" + name[cut:]
            if cand not in seen:
                seen.append(cand)
    return [p.with_name(c) for c in seen]


def word_has_open(path: "str | Path") -> bool:
    """Idea 34-b: whether Word has the document *path* open now, so the canvas
    says "Open in Word: change it there" and nothing writes it here. Its owner
    file is beside the document AND Word runs: an owner file a crashed Word
    left behind does not count while Word is closed.

    Word is looked for NOW (:func:`apps_running`, one process listing,
    remembered 3 s), and only when an owner file is there: the background
    answer :func:`word_seen` gives can be seconds old, and a Word started since
    would read as closed. ``IRONJARVIS_OFFICE_SEEN`` still decides when set
    (tests). BLOCKING (a few file checks, at most one process listing): every
    caller is off the loop. Never raises."""
    try:
        if Path(str(path)).suffix.lower() not in WORD_SUFFIXES:
            return False
        if not any(c.is_file() for c in word_owner_files(path)):
            return False
        if (os.environ.get(SEEN_ENV) or "").strip():
            return word_seen()
        return bool(apps_running().get("word"))
    except Exception:  # noqa: BLE001 — a check that cannot answer says no
        return False


#: The workbooks the sheet canvas opens (34-c).
WORKBOOK_SUFFIXES = (".xlsx", ".xlsm")


def workbook_has_open(path: "str | Path") -> bool:
    """Idea 34-c: whether Excel has the workbook *path* open now, so the sheet
    canvas says "Open in Excel: change it there" and nothing writes it here.
    The same rule as :func:`word_has_open`: Excel's owner file (``~$`` and the
    name) beside the workbook AND Excel running now; ``IRONJARVIS_OFFICE_SEEN``
    decides when set (tests). A false "open" refuses a write, never loses one.
    BLOCKING; never raises."""
    try:
        if Path(str(path)).suffix.lower() not in WORKBOOK_SUFFIXES:
            return False
        if not any(c.is_file() for c in word_owner_files(path)):
            return False
        if (os.environ.get(SEEN_ENV) or "").strip():
            return apps_seen()["excel"]
        return bool(apps_running().get("excel"))
    except Exception:  # noqa: BLE001 — a check that cannot answer says no
        return False


#: The files PowerPoint opens that ``pptx_edit`` may be asked to write (32-c).
DECK_SUFFIXES = (".pptx", ".pptm", ".ppt", ".potx", ".ppsx")


def deck_has_open(path: "str | Path") -> bool:
    """Idea 32-c: whether PowerPoint has the deck *path* open now, so a saved
    deck is never written under it (``pptx_edit`` says "change it there").
    The same rule as :func:`word_has_open`: PowerPoint's owner file (``~$``
    and the name, every spelling Word uses too) beside the deck AND PowerPoint
    running now; ``IRONJARVIS_OFFICE_SEEN`` decides when set (tests). A false
    "open" refuses a write, never loses one. BLOCKING; never raises."""
    try:
        if Path(str(path)).suffix.lower() not in DECK_SUFFIXES:
            return False
        if not any(c.is_file() for c in word_owner_files(path)):
            return False
        if (os.environ.get(SEEN_ENV) or "").strip():
            return slides_seen()
        return bool(apps_running().get("powerpoint"))
    except Exception:  # noqa: BLE001 — a check that cannot answer says no
        return False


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
    """Remove undo records older than 30 days and the copies of decks kept
    before a removal older than 14 days (32-b). BLOCKING; never raises."""
    now = time.time()
    home_p = Path(home)
    try:
        home_res = home_p.resolve()
    except OSError:
        return
    live_root = home_p / DIRNAME
    if _is_link_or_junction(live_root):
        return
    for part, keep_s in (("undo", UNDO_KEEP_DAYS * 86400), ("copies", COPY_KEEP_DAYS * 86400)):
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


def _read_refusal(path: str) -> str:
    """Why Jarvis may not read the document open from *path*, or "" (the same
    judge as an open workbook's: only a saved local file has a folder; a check
    that fails is a refusal)."""
    from .excel_live import _read_refusal as judge  # noqa: PLC0415

    return judge(path)


def _live_wall_refusal(
    ctx: "ToolContext | None",
    *,
    path: str = "",
    title: str = "",
    text: str = "",
) -> str:
    from .excel_live import _live_wall_refusal as judge  # noqa: PLC0415

    return judge(ctx, path=path, title=title, text=text)


def _word_selection_text(sel: dict[str, Any]) -> str:
    parts: list[str] = [str(sel.get("document") or ""), str(sel.get("text") or "")]
    for p in sel.get("paragraphs") or []:
        if isinstance(p, dict) and p.get("text"):
            parts.append(str(p["text"]))
    tbl = sel.get("table")
    if isinstance(tbl, dict):
        for c in tbl.get("cells") or []:
            if isinstance(c, dict) and c.get("text"):
                parts.append(str(c["text"]))
    return "\n".join(p for p in parts if p)


def _deck_text(deck: dict[str, Any]) -> str:
    parts: list[str] = [str(deck.get("presentation") or "")]
    sel = deck.get("selection")
    if isinstance(sel, dict) and sel.get("text"):
        parts.append(str(sel["text"]))
    for s in deck.get("slides") or []:
        if not isinstance(s, dict):
            continue
        if s.get("title"):
            parts.append(str(s["title"]))
        if s.get("notes"):
            parts.append(str(s["notes"]))
        for sh in s.get("shapes") or []:
            if isinstance(sh, dict) and sh.get("text"):
                parts.append(str(sh["text"]))
    return "\n".join(p for p in parts if p)


def hide_unreadable(out: dict, ctx: "ToolContext | None" = None) -> None:
    """Take out of a look's answer everything about a document open from a
    folder Jarvis may not read OR blocked by the Client Wall: its place, its
    selection and its words. For a folder-policy refusal, its NAME stays; for a
    Client Wall refusal, its name is withheld too (C5-A4). BLOCKING; changes *out*."""
    hidden: set[str] = set()
    walled: set[str] = set()
    docs = out.get("documents")
    for i, d in enumerate(docs if isinstance(docs, list) else []):
        if not isinstance(d, dict):
            continue
        dpath = str(d.get("path") or "")
        dname = str(d.get("name") or "")
        if _live_wall_refusal(ctx, path=dpath, title=dname):
            hidden.add(dname)
            walled.add(dname)
            docs[i] = {"name": "(withheld)", "not_readable": True, "walled": True, "active": bool(d.get("active"))}
        elif _read_refusal(dpath):
            hidden.add(dname)
            docs[i] = {"name": d.get("name"), "not_readable": True, "active": bool(d.get("active"))}
    pv = out.get("protected_view")
    if isinstance(pv, list) and pv:
        out["protected_view"] = [
            x for x in pv if not _live_wall_refusal(ctx, title=str(x or ""))
        ]
    sel = out.get("selection")
    if isinstance(sel, dict):
        spath = str(sel.get("path") or "")
        sdoc = str(sel.get("document") or "")
        if sdoc in walled or _live_wall_refusal(ctx, path=spath, title=sdoc, text=_word_selection_text(sel)):
            out["selection"] = {"document": "(withheld)", "not_readable": True, "walled": True}
        elif _read_refusal(spath) or sdoc in hidden:
            out["selection"] = {"document": sel.get("document"), "not_readable": True}


# ------------------------------------------------------------------ rendering --


def _clip(text: Any, cap: int) -> str:
    t = str(text or "")
    return t if len(t) <= cap else t[:cap] + "..."


def render_look(out: dict) -> str:
    lines: list[str] = []
    docs = [d for d in out.get("documents") or [] if isinstance(d, dict)]
    for name in out.get("protected_view") or []:
        lines.append(f"open in Protected View (cannot be read or changed until the user presses Enable Editing): {name}")
    if not docs:
        if out.get("hint") or out.get("process_running"):
            lines.insert(0, str(out.get("hint") or rot_miss_hint("Word")))
        else:
            lines.insert(0, "Word is not open on this PC (or no document is open in it)." if not out.get("word_open")
                         else "Word is open, but no document is open in it that Jarvis can work in.")
        return "\n".join(lines)
    for d in docs:
        if d.get("walled"):
            lines.append("open document: (withheld by Client Wall)")
            continue
        if d.get("not_readable"):
            lines.append(f"open document: {d.get('name')} (in a folder that is not one Jarvis may read, so nothing in it is shown)")
            continue
        tags = []
        if d.get("active"):
            tags.append("in front")
        if not d.get("saved", True):
            tags.append("has unsaved changes")
        if d.get("track_changes"):
            tags.append("Track Changes on")
        if d.get("read_only"):
            tags.append("read-only")
        if d.get("protected"):
            tags.append("protected: cannot be changed")
        lines.append(f"open document: {d.get('name')}" + (f" ({', '.join(tags)})" if tags else ""))
    sel = out.get("selection") or {}
    if sel.get("not_readable"):
        lines.append(f"selected now: in {sel.get('document')} (not shown)")
        return "\n".join(lines)
    if not sel:
        return "\n".join(lines)
    lines.append("")
    if sel.get("empty"):
        lines.append(f"In {sel.get('document')} nothing is selected; the cursor is at place {sel.get('start')}.")
    else:
        lines.append(f"Selected now in {sel.get('document')}: places {sel.get('start')}-{sel.get('end')}"
                     + (" (cut: ask for less)" if sel.get("cut") else "") + ". The selected text:")
        lines.append("<<<")
        lines.append(str(sel.get("text") or ""))
        lines.append(">>>")
    holds = [f"{sel[k]} {w}" for k, w in (("fields", "field(s)"), ("content_controls", "content control(s)"),
                                          ("comments", "comment(s)"), ("pictures", "picture(s)"),
                                          ("tracked_changes", "tracked change(s)")) if sel.get(k)]
    if holds:
        lines.append("The selection holds " + ", ".join(holds) + ": Jarvis does not change those parts.")
    paras = [p for p in sel.get("paragraphs") or [] if isinstance(p, dict)]
    if paras:
        lines.append("Paragraphs around it ([start-end] style; the text without its paragraph mark; * = selected):")
        for p in paras:
            star = "* " if p.get("selected") else "  "
            lines.append(f"{star}[{p.get('start')}-{p.get('end')}] ({p.get('style') or 'no style'}) "
                         + _clip(p.get("text"), 1500).replace("\n", " / ") + (" (cut)" if p.get("cut") else ""))
    table = sel.get("table")
    if isinstance(table, dict):
        lines.append(f"The selection is in table {table.get('table')}, row {table.get('row')}, column {table.get('column')} "
                     f"({table.get('rows')} rows, {table.get('columns')} columns). Its cells:")
        for c in table.get("cells") or []:
            lines.append(f"  row {c.get('row')}, column {c.get('column')}: {_clip(c.get('text'), 300)}")
    lines.append("This document tracks changes: a change shows as tracked changes." if sel.get("track_changes")
                 else "Track Changes is off in this document.")
    lines.append("To change it, word_live_edit with these places; 'expect' is the exact text there now.")
    return "\n".join(lines)


_OP_WORDS = {
    "replace_range": ("text changed in {n} place", "text changed in {n} places"),
    "insert_after": ("{n} paragraph added", "{n} paragraphs added"),
    "set_style": ("{n} style changed", "{n} styles changed"),
    "set_cell": ("{n} table cell", "{n} table cells"),
}


def change_summary(out: dict) -> str:
    """One short phrase for the chat's change card, from the steps made."""
    counts: dict[str, int] = {}
    for s in out.get("steps") or []:
        if isinstance(s, dict) and s.get("op") in _OP_WORDS:
            counts[s["op"]] = counts.get(s["op"], 0) + 1
    parts = [(_OP_WORDS[op][0] if n == 1 else _OP_WORDS[op][1]).format(n=n) for op, n in counts.items()]
    return "; ".join(parts)[:200] or "1 change"


# ------------------------------------------------- the document the look read --

#: H-23: per conversation, the documents a look READ in Word (and, apart from
#: them, the decks a look read in PowerPoint), the last one last. A change
#: names one of them to the child (``looked``) and lands only there: the child
#: refuses, changing nothing, when that document is gone or, for a look of
#: "the one in front", when another one is in front now. In memory and bounded:
#: after a restart a change asks for a look first.
_LOOKS: "dict[tuple[str, str, str], dict[str, dict[str, Any]]]" = {}
_DECK_LOOKS: "dict[tuple[str, str, str], dict[str, dict[str, Any]]]" = {}
_LOOKS_KEPT = 256
_LOOKED_PER_CHAT = 8
_DOC_ENDINGS = re.compile(r"\.(?:docx|docm|doc|dotx|dotm|dot|rtf|odt|txt)$", re.I)
NO_LOOK_WORDS = {
    "document": ("No look has read a document open in Word in this chat yet. Look first (word_live_look): a change "
                 "lands only on the document a look read."),
    "deck": ("No look has read a deck open in PowerPoint in this chat yet. Look first (slides_live_look): a change "
             "lands only on the deck a look read."),
}
NOT_LOOKED_WORDS = "'{name}' is not a {thing} a look read in this chat. Look at it first, then change it."
TWO_LOOKED_WORDS = "More than one {thing} a look read in this chat is called '{name}'. Give its full path."
OTHER_DOC_WORDS = ("{program} answered for '{got}', not '{name}', the {thing} the look read, so nothing was asked of it. "
                   "Look again.")


def _chat_key(ctx: Any) -> "tuple[str, str, str]":
    """One conversation: the app's home, the session and the chat thread."""
    cfg = getattr(ctx, "config", None)
    return (str(getattr(cfg, "home", "") or ""), str(getattr(ctx, "session_id", "") or ""),
            str(getattr(ctx, "thread_id", "") or ""))


def _same_doc(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _ident(looked: "dict[str, Any]") -> str:
    """One looked document's identity: its full path, or (only from a
    stand-in with no path) its name."""
    path = str(looked.get("path") or "")
    return os.path.normcase(os.path.normpath(path)) if path else "name:" + str(looked.get("name") or "").lower()


def note_look(ctx: Any, book: "dict", *, path: str, name: str, front: bool) -> None:
    """Remember the document a look just read in this conversation: its full
    path (Word's and PowerPoint's own name for it; "" only from a stand-in),
    its name, and ``front``: the look named no document, so it read the one in
    front. Bounded; never raises."""
    try:
        path, name = str(path or "").strip(), str(name or "").strip() or os.path.basename(str(path or ""))
        if not (path or name):
            return
        key = _chat_key(ctx)
        seen = book.pop(key, {})
        ident = _ident({"path": path, "name": name})
        seen.pop(ident, None)
        seen[ident] = {"path": path, "name": name, "front": bool(front)}
        while len(seen) > _LOOKED_PER_CHAT:
            seen.pop(next(iter(seen)))
        book[key] = seen
        while len(book) > _LOOKS_KEPT:
            book.pop(next(iter(book)))
    except Exception:  # noqa: BLE001 — a change then asks for a look
        log.debug("a look was not remembered", exc_info=True)


def looked_for(ctx: Any, book: "dict", named: Any, *, thing: str) -> "tuple[dict[str, Any] | None, str]":
    """(the document a change in this conversation lands on, "") or (None,
    why not). With no name: the one the last look read. With a name (a full
    path, a file name or a name without its ending): the looked document it
    names, and only one. Pure."""
    seen = list((book.get(_chat_key(ctx)) or {}).values())
    if not seen:
        return None, NO_LOOK_WORDS[thing]
    want = str(named or "").strip()
    if not want:
        return dict(seen[-1]), ""
    endings = _DECK_ENDINGS if thing == "deck" else _DOC_ENDINGS
    base = os.path.basename(want.replace("\\", "/")).lower()
    hits = [v for v in seen if v["path"] and _same_doc(v["path"], want)]
    if not hits:
        hits = [v for v in seen if v["name"].lower() in (want.lower(), base)]
    if not hits:
        hits = [v for v in seen if endings.sub("", v["name"].lower()) == endings.sub("", base)]
    if len(hits) > 1:
        return None, TWO_LOOKED_WORDS.format(name=want, thing=thing)
    if not hits:
        return None, NOT_LOOKED_WORDS.format(name=want, thing=thing)
    return dict(hits[0]), ""


#: H-23 review 1: the lanes work out every card of a round BEFORE the round
#: runs, then run its calls in the model's order, so a round [look, change]
#: checked the change against no look. Such a change is refused, whatever is
#: looked at before it runs: it is asked again, checked against that look.
LOOKED_AFTER_WORDS = ("This change was checked before a look in this chat had read the {thing}, so it was not made: "
                      "a change lands only on a {thing} a look had read when the change was checked. Ask for it again.")
#: H-23 review 2: the same for a change checked against one look whose round
#: then looked at ANOTHER document before it ran (the model put a look right
#: before the change): it lands on neither, never on the older look's.
LOOKED_OTHER_WORDS = ("This change was checked for '{was}', and a look made after that read '{now}', so it was not "
                      "made: a change lands only on the {thing} a look had read when the change was checked, and "
                      "only while it is still the one the looks name. Ask for it again.")
#: A change its plan says asks on a card runs only when ITS check gave that
#: card (none shown: the deck was behind another then, the program did not
#: answer the plan, or no check saw the call at all).
UNASKED_WORDS = {
    "removal": ("Removing a slide is asked on a card of its own every time, and no card was shown for this call, "
                "so nothing was removed. Ask for the removal again."),
    "paragraphs": ("A change of more than {n} paragraphs is asked on a card first, and no card was shown for this "
                   "call, so it was not made. Ask for it again."),
    "texts": ("A change of the words of more than {n} shapes is asked on a card first, and no card was shown for "
              "this call, so it was not made. Ask for it again."),
}


def _keep_check(store: "dict[int, tuple[dict[str, Any], dict[str, Any]]]", args: dict[str, Any],
                looked: "dict[str, Any] | None", *, carded: bool = False) -> None:
    """Keep what THIS call's check decided, for its ``execute``: the document
    the look had read when the call was checked (None: no look had), and
    whether the check gave a card. Every lane hands the SAME args object to
    the check and to the run (the H-16 rule: ``tools/base.spend_checks_for``
    takes ``tc.arguments`` and the lanes invoke with it), so two calls of one
    round each keep their own. The args object is kept beside it, so its id
    cannot be given to another call's args while it waits; at most 64 wait."""
    store.pop(id(args), None)
    store[id(args)] = (args, {"looked": looked, "carded": bool(carded)})
    while len(store) > 64:
        store.pop(next(iter(store)))


def _take_check(store: "dict[int, tuple[dict[str, Any], dict[str, Any]]]",
                args: dict[str, Any]) -> "dict[str, Any] | None":
    """What the check decided for THIS args object, taken; None when no check
    saw it."""
    held = store.pop(id(args), None)
    return held[1] if held is not None and held[0] is args else None


def _looked_as_checked(ctx: Any, book: "dict", store: "dict[int, tuple[dict[str, Any], dict[str, Any]]]",
                       args: dict[str, Any], named: Any, *,
                       thing: str) -> "tuple[dict[str, Any] | None, dict[str, Any] | None, str]":
    """(the document THIS call lands on, what its check decided, "") or (None,
    the check, why not). A call its check saw lands on the document the look
    had read THEN, and only while the looks still name that one for the call:
    when a look made after the check read another (review 2: the lanes check
    a round's cards before it runs, so a look the model put before the change
    in its round), it lands nowhere, never on either; checked before any
    look, it lands nowhere. A call no check saw lands on the one the last
    look read (``execute`` refuses it if it would have needed a card)."""
    check = _take_check(store, args)
    if check is None:
        looked, why = looked_for(ctx, book, named, thing=thing)
        return looked, None, why
    was = check["looked"]
    now, why = looked_for(ctx, book, named, thing=thing)
    if was is None:
        return None, check, LOOKED_AFTER_WORDS.format(thing=thing) if now is not None else why
    if now is None:
        return None, check, why
    if _ident(now) != _ident(was):
        return None, check, LOOKED_OTHER_WORDS.format(was=_shown(was), now=_shown(now), thing=thing)
    return was, check, ""


def _shown(looked: "dict[str, Any]") -> str:
    """A looked document's name as the user knows it."""
    return str(looked.get("name") or os.path.basename(str(looked.get("path") or "").replace("\\", "/")))


def other_document(answer: dict, looked: dict, *, program: str, thing: str) -> str:
    """The words when the child answered for a document other than the one
    the look read (a belt: the child itself finds only that one), else ""."""
    got, want = str(answer.get("path") or ""), str(looked.get("path") or "")
    if got and want and not _same_doc(got, want):
        name = str(looked.get("name") or os.path.basename(want))
        return OTHER_DOC_WORDS.format(program=program, got=os.path.basename(got.replace("\\", "/")), name=name, thing=thing)
    return ""


# ---------------------------------------------------------------------- tools --


@marks_its_failures
class WordLiveLookTool(Tool):
    name = "word_live_look"
    description = (
        "Look at Word as it is open on the user's PC RIGHT NOW (unsaved changes included): which documents are "
        "open, what is SELECTED (its text and its places), the paragraphs around it with their styles, the table "
        "it is in, and whether Track Changes is on. Use this, not read_document, whenever the user talks about a "
        "document they have open in Word, 'this paragraph', 'the selected text' or 'what I highlighted'. Look "
        "first, then change it with word_live_edit using the places this gives."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "document": {"type": "string", "description": "File name or full path of an open document (default: the one in front)"},
            "around": {"type": "integer", "description": "Paragraphs to show before and after the selection (default 2, at most 12)"},
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        req = {"op": "look", **{k: args[k] for k in ("document", "around") if args.get(k) not in (None, "")}}
        out = await ask(req, LOOK_S)
        if not out.get("ok"):
            return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
        sel = out.get("selection")
        if isinstance(sel, dict):
            w_err = await asyncio.to_thread(
                _live_wall_refusal,
                ctx,
                path=str(sel.get("path") or ""),
                title=str(sel.get("document") or ""),
                text=_word_selection_text(sel),
            )
            if w_err:
                return ToolResult(ok=False, error=w_err)
            # H-23: the document this look read is the one a change lands on.
            note_look(ctx, _LOOKS, path=str(sel.get("path") or ""), name=str(sel.get("document") or ""),
                      front=args.get("document") in (None, ""))
        await asyncio.to_thread(hide_unreadable, out, ctx)
        if not out.get("documents") and not out.get("word_open") and not out.get("hint"):
            running = await asyncio.to_thread(apps_running)
            if running.get("word"):
                out["process_running"] = True
                out["hint"] = rot_miss_hint("Word")
        data = {k: out[k] for k in ("word_open", "documents", "selection", "protected_view", "process_running", "hint") if k in out}
        return ToolResult(ok=True, output=render_look(out), data=data)


_EDIT_HELP = (
    "Change a document that is OPEN in Word on the user's PC, in place. Look first (word_live_look): every step "
    "names its place by the 'start' and 'end' the look gave and 'expect', the exact text there now; a step whose "
    "place no longer holds 'expect' is refused, so look again. The steps are made ALL OR NOTHING. The user can "
    "undo the whole call from the chat, and one Ctrl+Z in Word takes it back too. Nothing is saved: the user "
    "saves. Track Changes is never switched: when the document tracks changes, the change shows as tracked "
    "changes. Steps (each {op, ...}):\n"
    "replace_range {start, end, expect, text} - rewrite that text (a new line in 'text' starts a new paragraph; "
    "an empty text removes it). To rewrite a whole paragraph, use its start and end from the look (its mark and "
    "its look are kept).\n"
    "insert_after {start, end, expect, text} - add new paragraph(s) after the paragraph that ends at 'end', in "
    "its style.\n"
    "set_style {start, end, expect, style} - a paragraph style (such as 'Heading 2') on those paragraphs.\n"
    "set_cell {table, row, column, expect, text} - one cell of a table (numbers from the look).\n"
    "Fields (page numbers, dates, links), content controls, comments, footnotes, pictures and text that already "
    "holds tracked changes are refused: choose the text around them."
)


@marks_its_failures
class WordLiveEditTool(Tool):
    name = "word_live_edit"
    description = _EDIT_HELP
    input_schema = {
        "type": "object",
        "properties": {
            "document": {"type": "string", "description": "File name or full path of a document a look read (default: the one the last look read; a change lands only there)"},
            "ops": {
                "type": "array",
                "description": "The steps (at most 30)",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": list(EDIT_OPS)},
                        "start": {"type": "integer"}, "end": {"type": "integer"},
                        "expect": {"type": "string"}, "text": {"type": "string"}, "style": {"type": "string"},
                        "table": {"type": "integer"}, "row": {"type": "integer"}, "column": {"type": "integer"},
                    },
                    "required": ["op"],
                },
            },
        },
        "required": ["ops"],
    }
    reversibility = Reversibility.REVERSIBLE
    returns_untrusted_content = True  # its answer quotes what the text was

    def __init__(self) -> None:
        # capture_undo -> execute hand-off: the registry calls both with the
        # SAME args object (the excel_live_edit pattern).
        self._pending: dict[int, dict[str, str]] = {}
        self._plans: dict[str, tuple[float, dict]] = {}
        # H-23: what each call's check decided (the document the look had
        # read, and whether it gave a card), spend_check -> execute by the
        # same args object: a look made after the check never moves the
        # change, and a change that asks on a card never runs without it.
        self._looked: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}

    @staticmethod
    def _key(args: dict[str, Any]) -> str:
        return json.dumps([args.get("document"), args.get("ops")], sort_keys=True, default=str)

    async def _plan(self, args: dict[str, Any], looked: dict[str, Any]) -> dict:
        key = self._key(args) + json.dumps(looked, sort_keys=True)
        held = self._plans.get(key)
        if held and time.monotonic() - held[0] < 20:
            return held[1]
        out = await ask({"op": "plan", "document": looked.get("path") or looked.get("name") or "", "looked": looked,
                         "ops": args.get("ops")}, PLAN_S)
        if len(self._plans) > 32:
            self._plans.clear()
        self._plans[key] = (time.monotonic(), out)
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """A change that replaces more than three paragraphs is shown on a
        card even when edits are already allowed in this chat. Everything else
        follows the ordinary approval. H-23: worked out for the document the
        look read; with none read, no card, and the call is refused when it
        runs (review 1: even after a look made in its own round). What it
        decides is kept for THIS call's run (:func:`_keep_check`)."""
        if not isinstance(args.get("ops"), list) or not args["ops"]:
            return None
        looked, _why = looked_for(ctx, _LOOKS, args.get("document"), thing="document")
        _keep_check(self._looked, args, looked)
        if looked is None:
            return None  # execute refuses it, whatever is looked at meanwhile
        check = await self._card(args, looked, ctx)
        if check is not None and check.ask:
            _keep_check(self._looked, args, looked, carded=True)
        return check

    async def _card(self, args: dict[str, Any], looked: dict[str, Any], ctx: "ToolContext | None" = None) -> "SpendCheck | None":
        """The card for a change to ``looked``, or None."""
        out = await self._plan(args, looked)
        if not out.get("ok") or other_document(out, looked, program="Word", thing="document"):
            return None  # execute says why
        if await asyncio.to_thread(_read_refusal, str(out.get("path") or "")):
            return None
        if await asyncio.to_thread(
            _live_wall_refusal,
            ctx,
            path=str(out.get("path") or looked.get("path") or ""),
            title=str(out.get("document") or looked.get("name") or ""),
        ):
            return None
        n = int(out.get("paragraphs") or 0)
        if n > PARAGRAPHS_CARD:
            name = str(out.get("document") or "the document")
            tracked = " It shows as tracked changes." if out.get("track_changes") else ""
            return SpendCheck(ask=True, words=f"In {name}, open in Word: this replaces {n} paragraphs.{tracked} It can be undone from the chat.",
                              dont_ask_skips=True)
        return None

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        change_id = new_id("wd")
        path = await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{change_id}.jsonl")
        self._pending[id(args)] = {"change_id": change_id, "undo_path": str(path)}
        if len(self._pending) > 64:
            self._pending.pop(next(iter(self._pending)))
        return {"kind": UNDO_KIND, "pre_ref": str(path), "pre_inline": json.dumps({"change_id": change_id})}

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        words, ok = await restore(undo)
        return ToolResult(ok=ok, output=words if ok else "", error=None if ok else words)

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1: the document Word changed, by its full path as Word names it
        (the call may name it by its file name, or not at all: "the one in
        front"), for the record of file changes. "" for a document Word has
        not saved anywhere yet."""
        return str((result.data or {}).get("path") or "")

    @staticmethod
    def _unchanged(ctx: ToolContext, why: str) -> ToolResult:
        """A refusal that left the document exactly as it was, said FIRST."""
        note_turn(ctx, False)
        return ToolResult(ok=False, error=f"{UNCHANGED_LEAD} {why}")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        held = self._pending.pop(id(args), None)
        if held is None:
            cid = new_id("wd")
            held = {"change_id": cid, "undo_path": str(await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{cid}.jsonl"))}
        ops = args.get("ops")
        if not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, error="give the steps to make in 'ops'")
        await asyncio.to_thread(sweep, ctx.config.home)
        # H-23: the document the look had read when this call was checked (as
        # its card was shown for it), never "whichever is in front now"; with
        # none read then, or another read by a look made after the check
        # (review 2), nothing is asked.
        looked, check, why = _looked_as_checked(ctx, _LOOKS, self._looked, args, args.get("document"), thing="document")
        if looked is None:
            return self._unchanged(ctx, why)
        plan = await self._plan(args, looked)
        # A refusal can quote the document's words: for a document in a folder
        # Jarvis may not read, only that is said.
        bad = await asyncio.to_thread(_read_refusal, str(plan.get("path") or ""))
        if bad:
            return self._unchanged(ctx, bad)
        w_err = await asyncio.to_thread(
            _live_wall_refusal,
            ctx,
            path=str(plan.get("path") or looked.get("path") or ""),
            title=str(plan.get("document") or looked.get("name") or ""),
            text=json.dumps(plan, default=str),
        )
        if w_err:
            return self._unchanged(ctx, w_err)
        if not plan.get("ok"):
            return self._unchanged(ctx, str(plan.get("error") or NO_ANSWER))
        other = other_document(plan, looked, program="Word", thing="document")
        if other:
            return self._unchanged(ctx, other)
        if int(plan.get("paragraphs") or 0) > PARAGRAPHS_CARD and not (check and check["carded"]):
            # H-23 review 1: this change asks on a card, and its check gave
            # none (Word did not answer that plan, or no check saw the call).
            return self._unchanged(ctx, UNASKED_WORDS["paragraphs"].format(n=PARAGRAPHS_CARD))
        name = str(plan.get("document") or "document")
        self._plans.clear()
        # The child changes ONLY the document the look read, and refuses when
        # it is gone or (a look of the one in front) no longer in front.
        out = await ask({"op": "apply", "document": looked.get("path") or looked.get("name") or "", "looked": looked,
                         "ops": ops, "undo_path": held["undo_path"]}, APPLY_S)
        if out.get("timed_out"):
            if not await asyncio.to_thread(lambda: Path(held["undo_path"]).is_file()):
                # The child writes its undo record before its first step: with
                # none, it was stopped before it changed anything.
                return self._unchanged(ctx, NO_ANSWER)
            words, ok = await restore({"pre_ref": held["undo_path"]}, forgiving=True)
            if ok or "nothing recorded" in words:
                note_turn(ctx, False)
                return ToolResult(ok=False, error=f"{NO_ANSWER} The change was stopped part-way. {words if ok else 'Nothing had been changed yet.'}")
            note_turn(ctx, True)  # what it had done may still be in the document: never "nothing was changed"
            return ToolResult(ok=False, error=(f"{NO_ANSWER} The change was stopped part-way and could not be put back ({words}) "
                                               "What it had already done may still be in the document: look before going on."))
        if not out.get("ok"):
            if out.get("partly"):
                note_turn(ctx, True)  # something DID change and could not all be put back
                return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
            return self._unchanged(ctx, str(out.get("error") or NO_ANSWER))
        note_turn(ctx, True)
        summary = change_summary(out)
        lines = [f"Changed {name}, open in Word ({summary}). It is NOT saved: the user saves it in Word."]
        if out.get("track_changes"):
            lines.append("This document tracks changes, so the change shows as tracked changes (Jarvis never switches that).")
        for s in sorted((s for s in out.get("steps") or [] if isinstance(s, dict)), key=lambda s: int(s.get("n") or 0)):
            lines.append(f"{s.get('n')}. {s.get('summary') or s.get('op')}")
        changes = [c for c in out.get("changes") or [] if isinstance(c, dict)]
        if changes:
            lines.append("what changed (before -> after):")
            for c in changes[:20]:
                lines.append(f"  {c.get('where')}: {_clip(c.get('before'), 300) or '(nothing)'} -> {_clip(c.get('after'), 300) or '(nothing)'}")
        lines.append("The user can undo this whole call from the chat (Undo on the change line)."
                     + (" In Word, one Ctrl+Z also takes the whole change back." if out.get("word_undo") else ""))
        card = {"title": "Word changed", "key": f"word:{name}", "label": name, "old": None, "new": summary,
                "change_id": held["change_id"]}
        data = {"document": name, "path": out.get("path"), "steps": [str(s.get("summary") or s.get("op")) for s in out.get("steps") or []],
                "changes": changes[:40], "track_changes": bool(out.get("track_changes")), "word_change": card}
        return ToolResult(ok=True, output="\n".join(lines), data=data)


UNCHANGED_LEAD = "NOTHING WAS CHANGED in the document."
#: What the reply is given when every change this turn tried in Word failed.
UNCHANGED_NOTE = "\n\n_Note: nothing was changed in the open document this turn._"
#: Idea 32-b: the same for the deck open in PowerPoint.
SLIDES_UNCHANGED_LEAD = "NOTHING WAS CHANGED in the deck."
SLIDES_UNCHANGED_NOTE = "\n\n_Note: nothing was changed in the open deck this turn._"
_TURNS: "dict[str, bool]" = {}
_SLIDE_TURNS: "dict[str, bool]" = {}


def note_turn(ctx: Any, changed: bool, *, turns: "dict[str, bool] | None" = None) -> None:
    """Remember, per chat turn, whether a change reached Word (or, with
    ``turns=_SLIDE_TURNS``, PowerPoint). Bounded."""
    book = _TURNS if turns is None else turns
    turn = str(getattr(ctx, "turn_id", "") or "")
    if not turn:
        return
    book[turn] = bool(book.get(turn)) or changed
    while len(book) > 256:
        book.pop(next(iter(book)))


def unchanged_note(turn_id: Any, tools_used: Any) -> str:
    """The note for a reply whose turn TRIED to change the open document (or,
    32-b, the open deck) and never did: one note per program. Decided from
    what ran, never from the reply's words. MIRROR NOTE (lock-step): both chat
    lanes append this beside Excel's. Never raises."""
    try:
        turn = str(turn_id or "")
        used = tools_used or []
        out = ""
        if turn and turn in _TURNS and not _TURNS[turn] and "word_live_edit" not in used:
            out += UNCHANGED_NOTE
        if turn and turn in _SLIDE_TURNS and not _SLIDE_TURNS[turn] and "slides_live_edit" not in used:
            out += SLIDES_UNCHANGED_NOTE
        return out
    except Exception:  # noqa: BLE001
        return ""


def _record_head(path: str) -> dict:
    """An undo record's first line (its head), or {}. BLOCKING; never raises."""
    try:
        with open(path, encoding="utf-8") as fh:
            head = json.loads(fh.readline() or "{}").get("head") or {}
        return head if isinstance(head, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _record_app(path: str) -> str:
    """The program an undo record is for, read from its first line ("word" for
    a record from before PowerPoint was worked in). BLOCKING; never raises."""
    return "powerpoint" if _record_head(path).get("app") == "powerpoint" else "word"


def _undo_copy_path(path: str) -> str:
    """32-b: the place for the copy of a deck kept before Undo takes a slide
    away: ``<home>/office-live/copies/`` beside the record's own
    ``office-live/undo/`` folder, held until the Undo answers. BLOCKING."""
    rec = Path(path)
    name = str(_record_head(path).get("document") or "presentation")
    folder = rec.parent.parent / "copies"
    folder.mkdir(parents=True, exist_ok=True)
    return _free_copy_path(folder, time.strftime("%Y-%m-%d %H%M%S"), name)


async def restore(undo: dict[str, Any], *, forgiving: bool = False) -> "tuple[str, bool]":
    """Put one live-Word or live-PowerPoint change back (the child reads which
    from the record itself). Returns (words, whether anything was put back).
    A PowerPoint Undo is given a place for a copy of the deck, saved before it
    takes a slide away. Never raises."""
    path = str(undo.get("pre_ref") or "")
    if not path or not await asyncio.to_thread(lambda: Path(path).is_file()):
        return "The record of that change is no longer kept, so it cannot be undone.", False
    app = await asyncio.to_thread(_record_app, path)
    req: dict[str, Any] = {"op": "restore", "app": app, "undo_path": path, "forgiving": forgiving}
    if app == "powerpoint":
        try:
            req["copy_path"] = await asyncio.to_thread(_undo_copy_path, path)
        except OSError:
            req["copy_path"] = ""  # no place: the child takes no slide away, and says so
    try:
        out = await ask(req, RESTORE_S)
    finally:
        if req.get("copy_path"):
            _release_copy_path(req["copy_path"])  # written by now, or never will be (the child is gone)
    if not out.get("ok"):
        return str(out.get("error") or (PPT_NO_ANSWER if app == "powerpoint" else NO_ANSWER)), False
    left = [str(x) for x in out.get("left") or []]
    n = int(out.get("restored") or 0)
    name = str(out.get("document") or "the document")
    kept = f" A copy of the deck from before this Undo is kept at {out['copy']}." if out.get("copy") else ""
    if n == 0 and left:
        return f"Nothing in {name} was put back: " + "; ".join(left)[:500] + kept, False
    if n == 0:
        return f"Nothing in {name} needed putting back.{kept}", True
    if left:
        return f"Put back part of that change in {name}. Left as it is: " + "; ".join(left)[:500] + kept, True
    return f"{name} is back to how it was before that change.{kept}", True


# ------------------------------------------------------------------- in front --


def _word_now_of(part: Any) -> dict:
    """Word's "In front" answer from the child's names, the folder checked
    (a document Jarvis may not read is not named as workable). BLOCKING."""
    if not isinstance(part, dict):
        return {"open": False}
    if not part.get("ok"):
        return {"open": False, "busy": str(part.get("error") or NO_ANSWER)[:300]}
    if not part.get("open"):
        pv = [str(x) for x in part.get("protected_view") or []]
        if pv:
            return {"open": False, "busy": f"{pv[0]} is open in Protected View in Word."[:300]}
        if part.get("hint") or (part.get("process_running") and not part.get("running")):
            return {"open": False, "hint": str(part.get("hint") or rot_miss_hint("Word"))[:300]}
        return {"open": False}
    name = str(part.get("document") or "")[:260]
    if _read_refusal(str(part.get("path") or "")):
        return {"open": False, "busy": f"{name} is open from a folder that is not one Jarvis may read."}
    return {"open": True, "document": name, "words": max(0, int(part.get("words") or 0)),
            "unsaved": bool(part.get("unsaved")), "others": max(0, int(part.get("others") or 0))}


def _powerpoint_now_of(part: Any) -> dict:
    """PowerPoint's "In front" answer (idea 32-c puts it on the line): the
    deck's name and the slide shown, the folder checked. BLOCKING."""
    if not isinstance(part, dict):
        return {"open": False}
    if not part.get("ok"):
        return {"open": False, "busy": str(part.get("error") or NO_ANSWER)[:300]}
    if not part.get("open"):
        if part.get("hint") or (part.get("process_running") and not part.get("running")):
            return {"open": False, "hint": str(part.get("hint") or rot_miss_hint("PowerPoint"))[:300]}
        return {"open": False}
    name = str(part.get("presentation") or "")[:260]
    if _read_refusal(str(part.get("path") or "")):
        return {"open": False, "busy": f"{name} is open from a folder that is not one Jarvis may read."}
    return {"open": True, "presentation": name, "slide": max(0, int(part.get("slide") or 0)),
            "unsaved": bool(part.get("unsaved")), "others": max(0, int(part.get("others") or 0))}


async def now() -> dict:
    """What is in front in Excel, Word and PowerPoint: names only, one child
    for all three, and none at all while none of them runs. Never raises."""
    from . import excel_live  # noqa: PLC0415

    closed = {a: {"open": False} for a in APPS}
    running = await asyncio.to_thread(apps_running)
    want = [a for a in APPS if running.get(a)]
    if not want:
        return closed
    out = await ask({"op": "now", "apps": want}, NOW_S)
    if not out.get("ok"):
        busy = str(out.get("error") or NO_ANSWER)[:300]
        return {a: ({"open": False, "busy": busy} if a in want else {"open": False}) for a in APPS}
    answer = dict(closed)
    if "excel" in want:
        excel_part = out.get("excel") if isinstance(out.get("excel"), dict) else {}
        excel_ans = await excel_live.now_of_look(excel_part)
        if not excel_ans.get("open") and not excel_ans.get("busy") and not excel_part.get("excel_open"):
            excel_ans = {**excel_ans, "hint": str(excel_part.get("hint") or rot_miss_hint("Excel"))[:300]}
        answer["excel"] = excel_ans
    if "word" in want:
        word_part = out.get("word")
        word_ans = await asyncio.to_thread(_word_now_of, word_part)
        if (
            not word_ans.get("open")
            and not word_ans.get("busy")
            and not word_ans.get("hint")
            and isinstance(word_part, dict)
            and not word_part.get("running")
        ):
            word_ans = {**word_ans, "hint": rot_miss_hint("Word")[:300]}
        answer["word"] = word_ans
    if "powerpoint" in want:
        ppt_part = out.get("powerpoint")
        ppt_ans = await asyncio.to_thread(_powerpoint_now_of, ppt_part)
        if (
            not ppt_ans.get("open")
            and not ppt_ans.get("busy")
            and not ppt_ans.get("hint")
            and isinstance(ppt_part, dict)
            and not ppt_part.get("running")
        ):
            ppt_ans = {**ppt_ans, "hint": rot_miss_hint("PowerPoint")[:300]}
        answer["powerpoint"] = ppt_ans
    return answer


# ================================================== PowerPoint (idea 32-b) ==
#
# The deck open in PowerPoint, slide by slide, through the same child and on
# the same contract as Word: a look (allow, READONLY, untrusted), a change
# (ask, REVERSIBLE, all or nothing, listed, never saved) whose Undo is the
# same kind (``office_live_restore``: the child reads the program from the
# record). Removing a slide is the one step Undo cannot put back: it is a
# call of its own, its card says so every time (Allow once only), the deck is
# saved first as a copy into ``<home>/office-live/copies/`` (14 days, out of
# backups), and it gets no Undo at all (``capture_undo`` returns None).

SLIDE_EDIT_OPS = ("set_text", "set_notes", "duplicate_slide", "add_slide", "move_slide", "delete_slide")
REMOVE_OPS = ("delete_slide",)
#: A change of the words of more than this many shapes (notes count as one)
#: is shown on a card first, even when edits are already allowed in this chat.
TEXTS_CARD = 3
REMOVE_CARD = (
    "In the deck open in PowerPoint: this removes {what}. This cannot be undone; "
    "a copy of the deck as it is now is kept first."
)
#: The child's refusals that no card can change: a removal refused for one of
#: these gets no card. H-23: the deck the look read gone, or no longer in front.
_NO_REMOVAL_CARD = frozenset({"bad_step", "looked_gone", "looked_moved"})


def is_removal(ops: Any) -> bool:
    """Whether the steps remove a slide. Read from the steps themselves, never
    from PowerPoint's answer: the card for a removal must not depend on
    PowerPoint being free to answer at that moment."""
    return isinstance(ops, list) and any(isinstance(o, dict) and str(o.get("op") or "") in REMOVE_OPS for o in ops)


def _removed_words(ops: Any) -> str:
    nums = [str(o.get("slide")) for o in ops if isinstance(o, dict) and o.get("op") in REMOVE_OPS]
    if not nums:
        return "a slide"
    if len(nums) == 1:
        return f"slide {nums[0]}"
    return "slides " + ", ".join(nums[:-1]) + f" and {nums[-1]}"


def hide_unreadable_deck(out: dict, ctx: "ToolContext | None" = None) -> None:
    """Take out of a look's answer everything about a deck open from a folder
    Jarvis may not read OR blocked by the Client Wall: its place, its slides
    and its words. For a folder-policy refusal, its NAME stays; for a Client
    Wall refusal, its name is withheld too (C5-A4). BLOCKING; changes *out*."""
    hidden: set[str] = set()
    walled: set[str] = set()
    decks = out.get("presentations")
    for i, d in enumerate(decks if isinstance(decks, list) else []):
        if not isinstance(d, dict):
            continue
        dpath = str(d.get("path") or "")
        dname = str(d.get("name") or "")
        if _live_wall_refusal(ctx, path=dpath, title=dname):
            hidden.add(dname)
            walled.add(dname)
            decks[i] = {"name": "(withheld)", "not_readable": True, "walled": True, "active": bool(d.get("active"))}
        elif _read_refusal(dpath):
            hidden.add(dname)
            decks[i] = {"name": d.get("name"), "not_readable": True, "active": bool(d.get("active"))}
    pv = out.get("protected_view")
    if isinstance(pv, list) and pv:
        out["protected_view"] = [
            x for x in pv if not _live_wall_refusal(ctx, title=str(x or ""))
        ]
    deck = out.get("deck")
    if isinstance(deck, dict):
        dk_path = str(deck.get("path") or "")
        dk_name = str(deck.get("presentation") or "")
        if dk_name in walled or _live_wall_refusal(ctx, path=dk_path, title=dk_name, text=_deck_text(deck)):
            out["deck"] = {"presentation": "(withheld)", "not_readable": True, "walled": True}
        elif _read_refusal(dk_path) or dk_name in hidden:
            out["deck"] = {"presentation": deck.get("presentation"), "not_readable": True}


def _block(text: Any) -> "list[str]":
    return ["<<<", str(text or ""), ">>>"]


def render_slides_look(out: dict) -> str:
    lines: list[str] = []
    decks = [d for d in out.get("presentations") or [] if isinstance(d, dict)]
    for name in out.get("protected_view") or []:
        lines.append(f"open in Protected View (cannot be read or changed until the user presses Enable Editing): {name}")
    if not decks:
        if out.get("hint") or out.get("process_running"):
            lines.insert(0, str(out.get("hint") or rot_miss_hint("PowerPoint")))
        else:
            lines.insert(0, "PowerPoint is not open on this PC." if not out.get("powerpoint_open")
                         else "PowerPoint is open, but no presentation is open in it that Jarvis can work in.")
        return "\n".join(lines)
    for d in decks:
        if d.get("walled"):
            lines.append("open presentation: (withheld by Client Wall)")
            continue
        if d.get("not_readable"):
            lines.append(f"open presentation: {d.get('name')} (in a folder that is not one Jarvis may read, so nothing in it is shown)")
            continue
        tags = []
        if d.get("active"):
            tags.append("in front")
        if not d.get("saved", True):
            tags.append("has unsaved changes")
        if d.get("autosave"):
            tags.append("AutoSave on")
        if d.get("read_only"):
            tags.append("read-only: cannot be changed")
        if d.get("final"):
            tags.append("marked as final: cannot be changed")
        lines.append(f"open presentation: {d.get('name')}, {d.get('slides', 0)} slide(s)" + (f" ({', '.join(tags)})" if tags else ""))
    deck = out.get("deck") or {}
    if deck.get("not_readable"):
        lines.append(f"looked at: {deck.get('presentation')} (not shown)")
        return "\n".join(lines)
    if not deck:
        return "\n".join(lines)
    sel = deck.get("selection") or {}
    lines.append("")
    front = f"Slide {sel.get('slide')} is in front" if sel.get("slide") else "No slide is in front (the deck has no window)"
    kind = sel.get("kind")
    if kind == "text":
        front += f"; selected text in {', '.join(sel.get('shapes') or [])}:"
    elif kind == "shapes":
        front += f"; selected shape(s): {', '.join(sel.get('shapes') or [])}."
    elif kind == "slides" and sel.get("slides"):
        front += f"; selected slide(s): {', '.join(str(x) for x in sel.get('slides') or [])}."
    else:
        front += "."
    lines.append(f"In {deck.get('presentation')} ({deck.get('slides_count')} slide(s)): {front}")
    if kind == "text":
        lines.extend(_block(sel.get("text")))
    slides = [s for s in deck.get("slides") or [] if isinstance(s, dict)]
    if slides:
        lines.append("Slides ([number] title (layout; id); * = shown below):")
        for s in slides:
            star = "* " if s.get("shapes") is not None else "  "
            hidden = ", hidden in the show" if s.get("hidden") else ""
            sid = f"; id {s.get('id')}" if s.get("id") is not None else ""
            lines.append(f"{star}[{s.get('slide')}] {_clip(s.get('title'), 200) or '(no title)'} "
                         f"({s.get('layout') or 'no layout'}{hidden}{sid})")
        if int(deck.get("slides_count") or 0) > len(slides):
            lines.append(f"  ... and {int(deck['slides_count']) - len(slides)} more slide(s) not listed: ask for one by its "
                         "number to see it with its id")
    for s in slides:
        if s.get("shapes") is None:
            continue
        lines.append(f"Slide {s.get('slide')}, its shapes ([number] name (kind)):")
        for sh in s.get("shapes") or []:
            what = str(sh.get("kind") or "shape")
            if int(sh.get("looks") or 0) > 1:
                what += f", {sh['looks']} looks: set_text gives the new words the look of its first run"
            if not sh.get("has_text"):
                lines.append(f"  [{sh.get('shape')}] {sh.get('name')} ({what}): no words Jarvis can change")
                continue
            lines.append(f"  [{sh.get('shape')}] {sh.get('name')} ({what})" + (" (cut: ask for less)" if sh.get("cut") else "") + ":")
            lines.extend("    " + x for x in _block(sh.get("text")))
        if s.get("more_shapes"):
            lines.append("  ... and more shapes not listed")
        if s.get("notes") is None:
            lines.append(f"Slide {s.get('slide')} has no speaker-notes box.")
        else:
            lines.append(f"Speaker notes of slide {s.get('slide')}:")
            lines.extend("    " + x for x in _block(s.get("notes")))
    if deck.get("layouts"):
        lines.append("Layouts for a new slide: " + ", ".join(str(x) for x in deck["layouts"]))
    lines.append("To change it, slides_live_edit with these numbers; 'expect' is the exact text there now (a shape's words, "
                 "the notes, or for a slide step the slide's title, '' when it has none); 'id' is the slide's id from this "
                 "list (delete_slide needs it; give it on every step).")
    return "\n".join(lines)


_SLIDE_OP_WORDS = {
    "set_text": ("words changed in {n} shape", "words changed in {n} shapes"),
    "set_notes": ("speaker notes changed on {n} slide", "speaker notes changed on {n} slides"),
    "duplicate_slide": ("{n} slide copied", "{n} slides copied"),
    "add_slide": ("{n} slide added", "{n} slides added"),
    "move_slide": ("{n} slide moved", "{n} slides moved"),
    "delete_slide": ("{n} slide removed", "{n} slides removed"),
}


def slides_summary(out: dict) -> str:
    """One short phrase for the chat's change card, from the steps made."""
    counts: dict[str, int] = {}
    for s in out.get("steps") or []:
        if isinstance(s, dict) and s.get("op") in _SLIDE_OP_WORDS:
            counts[s["op"]] = counts.get(s["op"], 0) + 1
    parts = [(_SLIDE_OP_WORDS[op][0] if n == 1 else _SLIDE_OP_WORDS[op][1]).format(n=n) for op, n in counts.items()]
    return "; ".join(parts)[:200] or "1 change"


_DECK_ENDINGS = re.compile(r"\.(?:pptx|pptm|ppt|potx|potm|pot|ppsx|ppsm|pps|odp)$", re.I)


#: The copy places handed to a removal that is still running: checked and
#: added under ONE lock, so two removals from the same deck in the same second
#: (two chats) never get the same place, though neither child has written its
#: copy yet. Held until that removal's answer (``_release_copy_path``).
_COPY_LOCK = threading.Lock()
_COPIES_HELD: "set[str]" = set()


def _free_copy_path(folder: Path, stamp: str, name: str) -> str:
    """A place for the copy that holds no earlier copy and that no running
    removal holds (two removals in the same second never write over the first
    one's copy), reserved until ``_release_copy_path``. BLOCKING."""
    base = _deck_copy_name(name)
    stem, dot, ext = base.rpartition(".")
    with _COPY_LOCK:
        path = folder / f"{stamp} {base}"
        k = 2
        while path.exists() or str(path) in _COPIES_HELD:
            path = folder / f"{stamp} {stem} ({k}){dot}{ext}"
            k += 1
        _COPIES_HELD.add(str(path))
    return str(path)


def _release_copy_path(path: str) -> None:
    with _COPY_LOCK:
        _COPIES_HELD.discard(path)


def _deck_copy_name(name: str) -> str:
    """The copy's file name: the deck's own name and ending (a deck never
    saved, "Presentation1", is written as .pptx)."""
    from .excel_live import _safe_name  # noqa: PLC0415 - the same rule as a workbook's copy

    keep = _safe_name(name or "presentation")
    return keep if _DECK_ENDINGS.search(keep) else keep + ".pptx"


@marks_its_failures
class SlidesLiveLookTool(Tool):
    name = "slides_live_look"
    description = (
        "Look at PowerPoint as it is open on the user's PC RIGHT NOW (unsaved changes included): which decks are "
        "open, every slide's number, title and layout, the slide in front (or the one asked for) with each shape's "
        "words and its speaker notes, what is selected, and the layouts a new slide can have. Use this, not "
        "read_document, whenever the user talks about a deck or presentation they have open in PowerPoint, 'this "
        "slide', 'the slide I'm on' or its notes. Look first, then change it with slides_live_edit using the "
        "numbers this gives."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "presentation": {"type": "string", "description": "File name or full path of an open deck (default: the one in front)"},
            "slide": {"type": "integer", "description": "The slide to show with its shapes and notes (default: the one in front)"},
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        req: dict[str, Any] = {"op": "look", "app": "powerpoint"}
        if args.get("presentation") not in (None, ""):
            req["presentation"] = args["presentation"]
        if isinstance(args.get("slide"), int) and not isinstance(args.get("slide"), bool):
            req["slide"] = args["slide"]
        out = await ask(req, LOOK_S)
        if not out.get("ok"):
            return ToolResult(ok=False, error=str(out.get("error") or PPT_NO_ANSWER))
        deck = out.get("deck")
        if isinstance(deck, dict):
            w_err = await asyncio.to_thread(
                _live_wall_refusal,
                ctx,
                path=str(deck.get("path") or ""),
                title=str(deck.get("presentation") or ""),
                text=_deck_text(deck),
            )
            if w_err:
                return ToolResult(ok=False, error=w_err)
            # H-23: the deck this look read is the one a change lands on.
            note_look(ctx, _DECK_LOOKS, path=str(deck.get("path") or ""), name=str(deck.get("presentation") or ""),
                      front=args.get("presentation") in (None, ""))
        await asyncio.to_thread(hide_unreadable_deck, out, ctx)
        if not out.get("presentations") and not out.get("powerpoint_open") and not out.get("hint"):
            running = await asyncio.to_thread(apps_running)
            if running.get("powerpoint"):
                out["process_running"] = True
                out["hint"] = rot_miss_hint("PowerPoint")
        data = {k: out[k] for k in ("powerpoint_open", "presentations", "deck", "protected_view", "process_running", "hint") if k in out}
        return ToolResult(ok=True, output=render_slides_look(out), data=data)


_SLIDES_EDIT_HELP = (
    "Change a deck that is OPEN in PowerPoint on the user's PC, in place. Look first (slides_live_look): every "
    "step names its slide by the number the look gave and 'expect', the exact text there now (a shape's words "
    "for set_text, the notes for set_notes, the slide's title for a slide step: '' when it has none) and 'id', "
    "the slide's id the look gave (delete_slide needs it; give it on every step); a step whose place no longer "
    "holds 'expect', or whose slide has another id, is refused, so look again. Slide numbers are the deck as you looked "
    "at it, for every step of the call. The steps are made ALL OR NOTHING. The user can undo the whole call "
    "from the chat. Nothing is saved: the user saves. Steps (each {op, ...}):\n"
    "set_text {slide, shape, expect, text} - a shape's words ('shape' is its number or name from the look; a "
    "new line in 'text' starts a new paragraph); the new words take the look of its first run.\n"
    "set_notes {slide, expect, text} - the slide's speaker notes.\n"
    "duplicate_slide {slide, expect} - a copy right after it (to add a slide like this one with other words, "
    "duplicate it, look again, then set_text on the copy).\n"
    "add_slide {slide, expect, layout} - a new slide after slide 'slide' (0 = at the start), with a layout "
    "the look lists.\n"
    "move_slide {slide, expect, to} - move it to place 'to'.\n"
    "delete_slide {slide, id, expect} - REMOVE it. This CANNOT be undone (a copy of the deck is kept first), so "
    "removals go in a call of their own; never tell the user it can be undone.\n"
    "Tables, charts, SmartArt, pictures, groups, words that hold a link, and the slide number, date and "
    "footer PowerPoint fills in are refused: they are changed in PowerPoint."
)


@marks_its_failures
class SlidesLiveEditTool(Tool):
    name = "slides_live_edit"
    description = _SLIDES_EDIT_HELP
    input_schema = {
        "type": "object",
        "properties": {
            "presentation": {"type": "string", "description": "File name or full path of a deck a look read (default: the one the last look read; a change lands only there)"},
            "ops": {
                "type": "array",
                "description": "The steps (at most 30)",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": list(SLIDE_EDIT_OPS)},
                        "slide": {"type": "integer"},
                        "id": {"type": "integer", "description": "The slide's id from the look (delete_slide needs it)"},
                        "shape": {"type": ["integer", "string"]},
                        "expect": {"type": "string"}, "text": {"type": "string"}, "layout": {"type": "string"},
                        "to": {"type": "integer"},
                    },
                    "required": ["op"],
                },
            },
        },
        "required": ["ops"],
    }
    reversibility = Reversibility.REVERSIBLE
    returns_untrusted_content = True  # its answer quotes what the words were

    def __init__(self) -> None:
        # capture_undo -> execute hand-off (the word_live_edit pattern).
        self._pending: dict[int, dict[str, str]] = {}
        self._plans: dict[str, tuple[float, dict]] = {}
        # H-23: what each call's check decided (the deck the look had read,
        # and whether it gave a card), spend_check -> execute by the same args
        # object (the word_live_edit pattern).
        self._looked: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}

    @staticmethod
    def _key(args: dict[str, Any]) -> str:
        return json.dumps([args.get("presentation"), args.get("ops")], sort_keys=True, default=str)

    async def _plan(self, args: dict[str, Any], looked: dict[str, Any]) -> dict:
        key = self._key(args) + json.dumps(looked, sort_keys=True)
        held = self._plans.get(key)
        if held and time.monotonic() - held[0] < 20:
            return held[1]
        out = await ask({"op": "plan", "app": "powerpoint", "presentation": looked.get("path") or looked.get("name") or "",
                         "looked": looked, "ops": args.get("ops")}, PLAN_S)
        if len(self._plans) > 32:
            self._plans.clear()
        self._plans[key] = (time.monotonic(), out)
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """Two cards shown even when edits are already allowed: a removal
        (Allow once only, every time, decided by the steps), and a change of
        the words of more than three shapes. Everything else follows the
        ordinary approval. H-23: worked out for the deck the look read; with
        none read, or that deck gone or no longer in front, no card (nothing
        will be changed; execute says why). What it decides is kept for THIS
        call's run (:func:`_keep_check`): a call checked before any look is
        refused when it runs (review 1: even after a look made in its own
        round), and a removal, or a change of more than three shapes, runs
        only when this check gave its card."""
        if not isinstance(args.get("ops"), list) or not args["ops"]:
            return None
        looked, _why = looked_for(ctx, _DECK_LOOKS, args.get("presentation"), thing="deck")
        _keep_check(self._looked, args, looked)
        if looked is None:
            return None  # execute refuses it, whatever is looked at meanwhile
        check = await self._card(args, looked, ctx)
        if check is not None and check.ask:
            _keep_check(self._looked, args, looked, carded=True)
        return check

    async def _card(self, args: dict[str, Any], looked: dict[str, Any], ctx: "ToolContext | None" = None) -> "SpendCheck | None":
        """The card for a change to ``looked``, or None."""
        out = await self._plan(args, looked)
        if other_document(out, looked, program="PowerPoint", thing="deck"):
            return None
        hidden = (
            (bool(out.get("path")) and bool(await asyncio.to_thread(_read_refusal, str(out.get("path") or ""))))
            or bool(
                await asyncio.to_thread(
                    _live_wall_refusal,
                    ctx,
                    path=str(out.get("path") or looked.get("path") or ""),
                    title=str(out.get("presentation") or looked.get("name") or ""),
                )
            )
        )
        if is_removal(args["ops"]) and ((not out.get("ok") and out.get("code") in _NO_REMOVAL_CARD) or (out.get("ok") and hidden)):
            # Refused for the steps themselves (a removal mixed with other
            # steps, one without its slide's id, two on one slide), for the
            # deck the look read being gone or no longer in front (H-23), or
            # a deck open from a folder Jarvis may not read: refused again
            # however long the card waits, so no card promises a removal
            # that will never happen; execute says why.
            return None
        if is_removal(args["ops"]):
            words = REMOVE_CARD.format(what=_removed_words(args["ops"]))
            if out.get("ok") and not hidden:
                words = words.replace("the deck open in PowerPoint", f"{out.get('presentation') or 'the deck'}, open in PowerPoint")
            return SpendCheck(ask=True, once_only=True, irreversible=True, words=words)
        if not out.get("ok") or hidden:
            return None  # execute says why
        n = int(out.get("texts") or 0)
        if n > TEXTS_CARD:
            name = str(out.get("presentation") or "the deck")
            return SpendCheck(ask=True, words=f"In {name}, open in PowerPoint: this changes the words of {n} shapes or notes. "
                                              "It can be undone from the chat.", dont_ask_skips=True)
        return None

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        if is_removal(args.get("ops")):
            # A removal has no Undo (a copy of the deck is kept instead): no
            # record, so no Undo button anywhere promises one.
            return None
        change_id = new_id("pp")
        path = await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{change_id}.jsonl")
        self._pending[id(args)] = {"change_id": change_id, "undo_path": str(path)}
        if len(self._pending) > 64:
            self._pending.pop(next(iter(self._pending)))
        return {"kind": UNDO_KIND, "pre_ref": str(path), "pre_inline": json.dumps({"change_id": change_id})}

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        words, ok = await restore(undo)
        return ToolResult(ok=ok, output=words if ok else "", error=None if ok else words)

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1: the deck PowerPoint changed, by its full path, for the record
        of file changes ("" for a deck never saved anywhere)."""
        return str((result.data or {}).get("path") or "")

    @staticmethod
    def _unchanged(ctx: ToolContext, why: str) -> ToolResult:
        note_turn(ctx, False, turns=_SLIDE_TURNS)
        return ToolResult(ok=False, error=f"{SLIDES_UNCHANGED_LEAD} {why}")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        held = self._pending.pop(id(args), None)
        if held is None:
            cid = new_id("pp")
            held = {"change_id": cid, "undo_path": str(await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{cid}.jsonl"))}
        ops = args.get("ops")
        if not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, error="give the steps to make in 'ops'")
        await asyncio.to_thread(sweep, ctx.config.home)
        # H-23: the deck the look had read when this call was checked (as its
        # card was shown for it), never "whichever is in front now"; with none
        # read then, or another read by a look made after the check (review
        # 2), nothing is asked.
        looked, check, why = _looked_as_checked(ctx, _DECK_LOOKS, self._looked, args, args.get("presentation"),
                                                thing="deck")
        if looked is None:
            return self._unchanged(ctx, why)
        plan = await self._plan(args, looked)
        bad = await asyncio.to_thread(_read_refusal, str(plan.get("path") or ""))
        if bad:
            return self._unchanged(ctx, bad)
        w_err = await asyncio.to_thread(
            _live_wall_refusal,
            ctx,
            path=str(plan.get("path") or looked.get("path") or ""),
            title=str(plan.get("presentation") or looked.get("name") or ""),
            text=json.dumps(plan, default=str),
        )
        if w_err:
            return self._unchanged(ctx, w_err)
        if not plan.get("ok"):
            return self._unchanged(ctx, str(plan.get("error") or PPT_NO_ANSWER))
        other = other_document(plan, looked, program="PowerPoint", thing="deck")
        if other:
            return self._unchanged(ctx, other)
        removal = is_removal(ops)
        if not (check and check["carded"]):
            # H-23 review 1: a change that asks on a card runs only when ITS
            # check gave that card (none: the deck was behind another then,
            # PowerPoint did not answer that plan, or no check saw the call).
            if removal:
                return self._unchanged(ctx, UNASKED_WORDS["removal"])
            if int(plan.get("texts") or 0) > TEXTS_CARD:
                return self._unchanged(ctx, UNASKED_WORDS["texts"].format(n=TEXTS_CARD))
        name = str(plan.get("presentation") or "presentation")
        copy = ""
        if removal:
            stamp = time.strftime("%Y-%m-%d %H%M%S")
            copy = await asyncio.to_thread(lambda: _free_copy_path(live_dir(ctx.config.home, "copies"), stamp, name))
        self._plans.clear()
        try:
            # The child changes ONLY the deck the look read, and refuses when
            # it is gone or (a look of the one in front) no longer in front.
            out = await ask({"op": "apply", "app": "powerpoint", "presentation": looked.get("path") or looked.get("name") or "",
                             "looked": looked, "ops": ops, "undo_path": held["undo_path"], "copy_path": copy}, APPLY_S)
        finally:
            if copy:
                _release_copy_path(copy)  # written by now, or never will be (the child is gone)
        if out.get("timed_out"):
            if not await asyncio.to_thread(lambda: Path(held["undo_path"]).is_file()):
                # The child writes its undo record before its first step: with
                # none, it was stopped before it changed anything.
                return self._unchanged(ctx, PPT_NO_ANSWER)
            words, ok = await restore({"pre_ref": held["undo_path"]}, forgiving=True)
            if ok or "nothing recorded" in words:
                note_turn(ctx, False, turns=_SLIDE_TURNS)
                return ToolResult(ok=False, error=f"{PPT_NO_ANSWER} The change was stopped part-way. {words if ok else 'Nothing had been changed yet.'}")
            note_turn(ctx, True, turns=_SLIDE_TURNS)  # never "nothing was changed" over what may have landed
            return ToolResult(ok=False, error=(f"{PPT_NO_ANSWER} The change was stopped part-way and could not be put back ({words}) "
                                               "What it had already done may still be in the deck: look before going on."))
        if not out.get("ok"):
            if out.get("partly"):
                note_turn(ctx, True, turns=_SLIDE_TURNS)
                return ToolResult(ok=False, error=str(out.get("error") or PPT_NO_ANSWER))
            return self._unchanged(ctx, str(out.get("error") or PPT_NO_ANSWER))
        note_turn(ctx, True, turns=_SLIDE_TURNS)
        summary = slides_summary(out)
        if out.get("autosave"):
            lines = [f"Changed {name}, open in PowerPoint ({summary}). AutoSave is on, so PowerPoint saves this to its "
                     "cloud copy by itself within seconds."]
        else:
            lines = [f"Changed {name}, open in PowerPoint ({summary}). It is NOT saved: the user saves it in PowerPoint."]
        for s in sorted((s for s in out.get("steps") or [] if isinstance(s, dict)), key=lambda s: int(s.get("n") or 0)):
            lines.append(f"{s.get('n')}. {s.get('summary') or s.get('op')}")
        changes = [c for c in out.get("changes") or [] if isinstance(c, dict)]
        if changes:
            lines.append("what changed (before -> after):")
            for c in changes[:20]:
                lines.append(f"  {c.get('where')}: {_clip(c.get('before'), 300) or '(nothing)'} -> {_clip(c.get('after'), 300) or '(nothing)'}")
        data: dict[str, Any] = {"presentation": name, "path": out.get("path"),
                                "steps": [str(s.get("summary") or s.get("op")) for s in out.get("steps") or []],
                                "changes": changes[:40], "removed": out.get("removed") or [], "copy": out.get("copy") or ""}
        if removal:
            lines.append("THE REMOVAL CANNOT BE UNDONE, from the chat or with Ctrl+Z. Do not tell the user it can."
                         + (f" The deck as it was before is kept as a copy at {out['copy']}." if out.get("copy") else ""))
        else:
            lines.append("The user can undo this whole call from the chat (Undo on the change line).")
            data["slides_change"] = {"title": "PowerPoint changed", "key": f"powerpoint:{name}", "label": name, "old": None,
                                     "new": summary, "change_id": held["change_id"]}
        return ToolResult(ok=True, output="\n".join(lines), data=data)


def office_live_tools() -> "list[Tool]":
    return [WordLiveLookTool(), WordLiveEditTool(), SlidesLiveLookTool(), SlidesLiveEditTool()]
