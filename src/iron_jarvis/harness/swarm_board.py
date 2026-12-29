"""Atomic disk-backed Native Swarm Board for Chat › Code (v1.805.0).

Stores one Swarm turn's shared state under:

    <home>/build-swarms/<safe_thread_id>/<safe_turn_id>/
        swarm.json      # title, live, thread_id, turn_id, created_at, updated_at, streams
        plan.json       # goal, threads, tasks
        members.json    # members dict with hosted/swarm_view.py + additive Iron Jarvis fields
        board.jsonl     # append-only message log (seq, agent, text, time)

Design invariants:

* **Schema parity with :mod:`iron_jarvis.hosted.swarm_view`.** Every top-level
  key (``active``, ``source="team"``, ``title``, ``live``, ``goal``, ``threads``,
  ``members``, ``messages``, ``head``, ``truncated``, ``updated_at``) and every
  member/message field matches ``hosted/swarm_view.py`` exactly, PLUS clean
  additive Iron Jarvis fields (``swarm_role``, ``provider``, ``tokens_in``,
  ``tokens_out``, ``cache_pct``, ``steps``, ``worktree_branch``,
  ``stream_state``, ``stream_note``, ``child_session_id`` on each member, and
  top-level ``streams``).
* **Secret masking BEFORE clipping.** Every free-text value passes through
  :func:`iron_jarvis.detections.redact.mask` BEFORE clipping so a cut never
  splits a secret shape.
* **Atomic durability with Windows retry.** Metadata JSON files are written via
  sibling temp file + ``flush`` + ``os.fsync`` + ``os.replace`` with bounded
  retry on transient Windows ``PermissionError``. ``board.jsonl`` tolerates
  corrupt/partial trailing lines cleanly on read.
* **Event-driven async wakeup bus (ZERO bare sleeps).** Waiters subscribe to
  :meth:`SwarmBoard.wait_for_mention` and :meth:`SwarmBoard.wait_for_activity`,
  which wake immediately via :class:`asyncio.Event` whenever a matching post
  arrives or the board closes.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..detections.redact import mask

#: Strict safe identifier for thread_id and turn_id folder segments.
SAFE_ID_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
#: Windows reserved device names (rejected case-insensitively on all OSes).
_WIN_RESERVED_NAMES: frozenset[str] = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

#: Subdirectory under ``<home>`` holding persisted Native Swarm runs.
SWARMS_DIRNAME = "build-swarms"

#: Recognized files inside one swarm directory (matches hosted/swarm_view.py).
SWARM_FILES: tuple[str, ...] = ("board.jsonl", "members.json", "plan.json", "swarm.json")

#: Valid member states (exact hosted/swarm_view.py contract).
VALID_STATES: frozenset[str] = frozenset({"working", "waiting", "stopped", "killed", "done"})
#: Valid additive Iron Jarvis swarm roles.
VALID_SWARM_ROLES: frozenset[str] = frozenset({"lead", "doer", "reviewer", "researcher", "integrator"})
#: Valid additive stream scheduler states.
VALID_STREAM_STATES: frozenset[str] = frozenset({"active", "queued", "idle"})

#: Bounds (aligned with hosted/swarm_view.py).
MAX_BOARD_BYTES = 512 * 1024
MAX_MESSAGES = 500
MAX_META_BYTES = 1024 * 1024
MAX_MESSAGE_CHARS = 16_000
MAX_TITLE_CHARS = 300
MAX_LINE_CHARS = 600
MAX_TASK_CHARS = 500
MAX_MODEL_CHARS = 120
MAX_PROVIDER_CHARS = 80
MAX_NOTE_CHARS = 300
MAX_BRANCH_CHARS = 160
MAX_SESSION_ID_CHARS = 128
MAX_THREADS = 100
MAX_THREAD_TASKS = 100
LIVE_RECENT_S = 600.0

#: Mention regex (same rules as hosted/swarm_view.py: skips emails, scoped npm
#: packages, and URLs while matching Markdown bold ``**@worker**`` or ``(@worker)``).
_MENTION_RX = re.compile(r"(?<![A-Za-z0-9_.+:/-])@([a-z0-9][a-z0-9_-]{0,23})", re.IGNORECASE)
_DONE_RX = re.compile(r"\[done\]", re.IGNORECASE)
_GROUP_SUFFIX_RX = re.compile(r"^([a-z0-9][a-z0-9_-]*?)-(\d+)$", re.IGNORECASE)

_IO_RETRIES = 4
_IO_RETRY_PAUSE_S = 0.015


def is_safe_id(value: Any) -> bool:
    """True only when *value* is a strict safe folder segment (:data:`SAFE_ID_RX`)
    and not a Windows reserved device name."""
    if not isinstance(value, str):
        return False
    if value.lower() in _WIN_RESERVED_NAMES:
        return False
    return SAFE_ID_RX.fullmatch(value) is not None


def swarms_root(home: Any) -> Path:
    """``<home>/build-swarms``."""
    return Path(home) / SWARMS_DIRNAME


def swarm_dir_for(home: Any, thread_id: str, turn_id: str) -> Path:
    """Validate *thread_id* and *turn_id* and return
    ``<home>/build-swarms/<thread_id>/<turn_id>``. Raises ``ValueError`` on
    unsafe identifiers or path escape."""
    if not is_safe_id(thread_id):
        raise ValueError(f"Unsafe thread_id: {thread_id!r}")
    if not is_safe_id(turn_id):
        raise ValueError(f"Unsafe turn_id: {turn_id!r}")
    root = swarms_root(home).resolve()
    target = (root / thread_id / turn_id).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Swarm directory escapes build-swarms root")
    return target


def empty_snapshot() -> dict[str, Any]:
    """Inactive swarm snapshot matching ``hosted/swarm_view.empty_snapshot()``
    plus additive ``streams: []``."""
    return {
        "active": False,
        "source": "",
        "title": "",
        "live": False,
        "goal": None,
        "threads": [],
        "members": [],
        "messages": [],
        "head": 0,
        "truncated": False,
        "updated_at": 0,
        "streams": [],
    }


def clean_text(value: Any, limit: int, *, strip: bool = True) -> str:
    """Mask secrets BEFORE clipping so a cut never splits a secret shape."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if strip:
        text = text.strip()
    if not text:
        return ""
    masked = str(mask(text))
    return masked[:limit] if len(masked) > limit else masked


def _nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n >= 0 else default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _opt_pct(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f < 0.0:
        return 0.0
    if f > 100.0:
        return 100.0
    return round(f, 2)


def extract_mentions(text: str) -> list[str]:
    """Extract deduplicated lowercase ``@mentions`` preserving first-seen order."""
    if not text:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for m in _MENTION_RX.finditer(text):
        name = m.group(1).lower()
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def has_done_marker(text: str) -> bool:
    """True when ``[done]`` (case-insensitive) appears in *text*."""
    return bool(text and _DONE_RX.search(text))


def group_prefix(member_name: str) -> str:
    """Return the numbered group prefix of ``<base>-<k>`` (e.g. ``doer-1`` ->
    ``doer``), or ``""`` if *member_name* is not numbered."""
    m = _GROUP_SUFFIX_RX.match(str(member_name or "").strip().lower())
    return m.group(1) if m else ""


def matches_mention(msg: dict[str, Any], member_name: str, *, mentions_only: bool = True) -> bool:
    """True when *msg* should wake *member_name*.

    * Never wakes an agent on its own message.
    * When ``mentions_only=False``, wakes on any message by another agent.
    * When ``mentions_only=True``, wakes on ``@<member_name>``, ``@<group-prefix>``
      (for numbered members like ``doer-1``), or ``@all``.
    """
    who = str(member_name or "").strip().lower()
    if not who:
        return False
    sender = str(msg.get("agent") or "").strip().lower()
    if sender == who:
        return False
    if not mentions_only:
        return True
    mentions = [str(m).lower() for m in (msg.get("mentions") or ())]
    if "all" in mentions or who in mentions:
        return True
    prefix = group_prefix(who)
    return bool(prefix and prefix in mentions)


def _utc_stamp(ts: float | None = None) -> str:
    moment = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(moment, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# Atomic disk I/O with Windows retry
# --------------------------------------------------------------------------- #


def _replace_with_retry(src: Path, dst: Path) -> None:
    for attempt in range(_IO_RETRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= _IO_RETRIES:
                raise
            time.sleep(_IO_RETRY_PAUSE_S)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _append_jsonl_line(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    for attempt in range(_IO_RETRIES):
        try:
            with open(path, "ab") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            return
        except PermissionError:
            if attempt + 1 >= _IO_RETRIES:
                raise
            time.sleep(_IO_RETRY_PAUSE_S)


def _read_json_dict(path: Path) -> dict[str, Any]:
    raw: bytes | None = None
    for attempt in range(_IO_RETRIES):
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_META_BYTES + 1)
            break
        except FileNotFoundError:
            return {}
        except PermissionError:
            if attempt + 1 >= _IO_RETRIES:
                return {}
            time.sleep(_IO_RETRY_PAUSE_S)
        except OSError:
            return {}
    if raw is None or len(raw) > MAX_META_BYTES:
        return {}
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _read_board_file(
    path: Path,
    *,
    max_bytes: int = MAX_BOARD_BYTES,
    max_messages: int = MAX_MESSAGES,
) -> tuple[list[dict[str, Any]], int, bool]:
    """Read bounded tail of ``board.jsonl`` tolerating corrupt/partial lines."""
    truncated = False
    chunk: bytes | None = None
    for attempt in range(_IO_RETRIES):
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                if size > max_bytes:
                    truncated = True
                    fh.seek(size - max_bytes)
                    chunk = fh.read(max_bytes + 1)
                else:
                    fh.seek(0)
                    chunk = fh.read(max_bytes + 1)
                if len(chunk) > max_bytes:
                    truncated = True
                    fh.seek(0, os.SEEK_END)
                    end = fh.tell()
                    fh.seek(max(0, end - max_bytes))
                    chunk = fh.read(max_bytes)
            break
        except FileNotFoundError:
            return [], 0, False
        except PermissionError:
            if attempt + 1 >= _IO_RETRIES:
                return [], 0, False
            time.sleep(_IO_RETRY_PAUSE_S)
        except OSError:
            return [], 0, False

    if chunk is None:
        return [], 0, False
    if truncated:
        nl = chunk.find(b"\n")
        chunk = chunk[nl + 1:] if nl >= 0 else b""

    by_seq: dict[int, dict[str, Any]] = {}
    for raw_line in chunk.decode("utf-8", "replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        raw_seq = obj.get("seq")
        if isinstance(raw_seq, bool) or raw_seq is None:
            continue
        try:
            seq = int(raw_seq)
        except (TypeError, ValueError):
            continue
        if seq <= 0:
            continue
        agent = str(obj.get("agent") or "").strip()[:64]
        masked_text = clean_text(obj.get("text"), MAX_MESSAGE_CHARS, strip=False)
        stamp = str(obj.get("time") or "").strip()[:64]
        by_seq[seq] = {
            "seq": seq,
            "agent": agent,
            "text": masked_text,
            "mentions": extract_mentions(masked_text),
            "time": stamp,
            "done": has_done_marker(masked_text),
        }

    if not by_seq:
        return [], 0, truncated

    parsed = [by_seq[s] for s in sorted(by_seq)]
    head = parsed[-1]["seq"]
    if len(parsed) > max_messages:
        truncated = True
        parsed = parsed[-max_messages:]
    return parsed, head, truncated


# --------------------------------------------------------------------------- #
# Normalization helpers (shared by live board and persisted reader)
# --------------------------------------------------------------------------- #


def _normalize_swarm_role(raw: Any, *, is_coordinator: bool) -> str:
    if is_coordinator:
        return "lead"
    val = str(raw or "").strip().lower()
    return val if val in VALID_SWARM_ROLES else "doer"


def _normalize_stream_state(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    return val if val in VALID_STREAM_STATES else "idle"


def _normalize_streams(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:64]:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        for k, v in item.items():
            key = str(k or "").strip()[:64]
            if not key:
                continue
            if isinstance(v, (bool, int, float)) or v is None:
                entry[key] = v
            else:
                entry[key] = clean_text(v, MAX_NOTE_CHARS)
        if entry:
            out.append(entry)
    return out


def _normalize_goal(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    title = clean_text(raw.get("title"), MAX_TITLE_CHARS)
    line = clean_text(raw.get("line"), MAX_LINE_CHARS)
    if not title and not line:
        return None
    return {"title": title, "line": line}


def _normalize_threads(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw[:MAX_THREADS]):
        if not isinstance(item, dict):
            continue
        tid = str(item.get("id") or f"thread-{idx + 1}").strip()[:120]
        title = clean_text(item.get("title"), MAX_TITLE_CHARS)
        goal = clean_text(item.get("goal"), MAX_LINE_CHARS)
        tasks: list[str] = []
        raw_tasks = item.get("tasks")
        if isinstance(raw_tasks, list):
            seen: set[str] = set()
            for t in raw_tasks[:MAX_THREAD_TASKS]:
                if isinstance(t, str):
                    tn = t.strip()[:64]
                    if tn and tn not in seen:
                        seen.add(tn)
                        tasks.append(tn)
        out.append({"id": tid or f"thread-{idx + 1}", "title": title, "goal": goal, "tasks": tasks})
    return out


def _normalize_tasks_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        name = str(k or "").strip()[:64]
        if name:
            out[name] = clean_text(v, MAX_TASK_CHARS)
    return out


def _normalize_member(
    name: str,
    raw: dict[str, Any],
    plan_tasks: dict[str, str],
    last_post: dict[str, tuple[int, str, bool]],
    last_mentioned: dict[str, int],
) -> dict[str, Any]:
    raw_role = str(raw.get("role") or "").strip().lower()
    is_coord = raw_role == "coordinator" or name == "coordinator"
    role = "coordinator" if is_coord else "worker"
    explicit_state = str(raw.get("state") or "").strip().lower()
    killed = bool(raw.get("killed") or explicit_state == "killed")
    post_seq, post_time, post_done = last_post.get(name, (0, "", False))
    if post_seq == 0:
        post_seq = _nonneg_int(raw.get("last_post_seq"), 0)
    if not post_time:
        post_time = str(raw.get("last_post_time") or "").strip()[:64]
    effective_done = post_done and post_seq > last_mentioned.get(name, 0)
    if killed:
        state = "killed"
    elif explicit_state in VALID_STATES:
        state = explicit_state
    elif effective_done:
        state = "done"
    else:
        state = "waiting"
    model_raw = raw.get("applied_model") or raw.get("model") or raw.get("desired_model") or ""
    task_raw = raw.get("task") if raw.get("task") else plan_tasks.get(name, "")
    return {
        # hosted/swarm_view.py core fields
        "name": name,
        "role": role,
        "harness": str(raw.get("harness") or "").strip().lower()[:40],
        "model": clean_text(model_raw, MAX_MODEL_CHARS),
        "state": state,
        "killed": killed,
        "task": clean_text(task_raw, MAX_TASK_CHARS),
        "last_read_seq": _nonneg_int(raw.get("last_read_seq"), 0),
        "last_post_seq": post_seq,
        "last_post_time": post_time,
        # Additive Iron Jarvis Native Swarm fields
        "swarm_role": _normalize_swarm_role(raw.get("swarm_role"), is_coordinator=is_coord),
        "provider": clean_text(raw.get("provider"), MAX_PROVIDER_CHARS),
        "tokens_in": _nonneg_int(raw.get("tokens_in"), 0),
        "tokens_out": _nonneg_int(raw.get("tokens_out"), 0),
        "cache_pct": _opt_pct(raw.get("cache_pct")),
        "steps": _nonneg_int(raw.get("steps"), 0),
        "worktree_branch": clean_text(raw.get("worktree_branch"), MAX_BRANCH_CHARS),
        "stream_state": _normalize_stream_state(raw.get("stream_state")),
        "stream_note": clean_text(raw.get("stream_note"), MAX_NOTE_CHARS),
        "child_session_id": clean_text(raw.get("child_session_id"), MAX_SESSION_ID_CHARS),
    }


def _has_swarm_files(directory: Path) -> bool:
    try:
        return directory.is_dir() and any((directory / name).is_file() for name in SWARM_FILES)
    except OSError:
        return False


def _max_mtime(directory: Path) -> float:
    latest = 0.0
    for name in SWARM_FILES:
        try:
            st = (directory / name).stat()
            if st.st_mtime > latest:
                latest = float(st.st_mtime)
        except OSError:
            continue
    return latest


def _compute_live(
    swarm_data: dict[str, Any],
    members: list[dict[str, Any]],
    all_messages: list[dict[str, Any]],
    *,
    updated_at: float,
    now: float,
) -> bool:
    # Explicit closed flag stored by SwarmBoard.close() takes precedence so a
    # completed swarm immediately reads live=False after restart.
    if swarm_data.get("live") is False:
        return False
    for m in members:
        if not m["killed"] and m["name"] != "monitor" and m["state"] == "working":
            return True
    for msg in reversed(all_messages):
        if msg["agent"] == "coordinator":
            if msg["done"]:
                return False
            break
    return updated_at > 0 and (now - updated_at) < LIVE_RECENT_S


# --------------------------------------------------------------------------- #
# Live SwarmBoard (atomic disk store + event-driven async wakeup bus)
# --------------------------------------------------------------------------- #


class SwarmBoard:
    """Atomic disk-backed Swarm Board with zero-sleep asyncio wakeup bus.

    Directory: ``<home>/build-swarms/<safe_thread_id>/<safe_turn_id>/``.
    Thread-safe for state/disk writes and safe across async tasks on one loop.
    """

    def __init__(
        self,
        home: Path | str,
        thread_id: str,
        turn_id: str,
        *,
        title: str = "",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.home = Path(home)
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.dir = swarm_dir_for(self.home, thread_id, turn_id)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._activity_event: asyncio.Event | None = None
        self._activity_loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

        now = float(self._clock())
        self._title: str = clean_text(title, MAX_TITLE_CHARS)
        self._live: bool = True
        self._created_at: float = now
        self._updated_at: float = now
        self._goal: dict[str, str] | None = None
        self._threads: list[dict[str, Any]] = []
        self._plan_tasks: dict[str, str] = {}
        self._members: dict[str, dict[str, Any]] = {}
        self._messages: list[dict[str, Any]] = []
        self._head: int = 0
        self._truncated: bool = False
        self._streams: list[dict[str, Any]] = []

        self._flush_swarm_meta()
        self._flush_plan()
        self._flush_members()

    @property
    def activity_event(self) -> asyncio.Event:
        """Lazily bound activity event for callers that observe board updates."""
        with self._lock:
            if self._activity_event is None:
                self._activity_event = asyncio.Event()
                try:
                    self._activity_loop = asyncio.get_running_loop()
                except RuntimeError:
                    self._activity_loop = None
            return self._activity_event

    @property
    def head(self) -> int:
        with self._lock:
            return self._head

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def _notify_all(self) -> None:
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        with self._lock:
            act_ev = self._activity_event
            act_loop = self._activity_loop
            waiters = list(self._waiters)
        if act_ev is not None:
            if act_loop is None or act_loop is cur_loop:
                act_ev.set()
            elif not act_loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    act_loop.call_soon_threadsafe(act_ev.set)
        for wloop, ev in waiters:
            if wloop is cur_loop:
                ev.set()
            elif not wloop.is_closed():
                with contextlib.suppress(RuntimeError):
                    wloop.call_soon_threadsafe(ev.set)

    def _flush_swarm_meta(self) -> None:
        payload = {
            "source": "team",
            "thread_id": self.thread_id,
            "turn_id": self.turn_id,
            "title": self._title,
            "live": self._live,
            "created_at": self._created_at,
            "updated_at": self._updated_at,
            "streams": self._streams,
        }
        _write_json_atomic(self.dir / "swarm.json", payload)

    def _flush_plan(self) -> None:
        payload = {
            "goal": self._goal,
            "threads": self._threads,
            "tasks": self._plan_tasks,
        }
        _write_json_atomic(self.dir / "plan.json", payload)

    def _flush_members(self) -> None:
        payload = {
            "title": self._title,
            "members": self._members,
        }
        _write_json_atomic(self.dir / "members.json", payload)

    def set_title(self, title: str) -> None:
        with self._lock:
            self._title = clean_text(title, MAX_TITLE_CHARS)
            self._updated_at = float(self._clock())
            self._flush_swarm_meta()
            self._flush_members()

    def set_plan(
        self,
        *,
        goal: dict[str, Any] | None = None,
        threads: list[dict[str, Any]] | None = None,
        tasks: dict[str, str] | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if goal is not None:
                self._goal = _normalize_goal(goal)
            if threads is not None:
                self._threads = _normalize_threads(threads)
            if tasks is not None:
                self._plan_tasks = _normalize_tasks_map(tasks)
            if title is not None:
                self._title = clean_text(title, MAX_TITLE_CHARS)
            elif not self._title and self._goal and self._goal.get("title"):
                self._title = self._goal["title"]
            self._updated_at = float(self._clock())
            self._flush_plan()
            self._flush_swarm_meta()
            self._flush_members()
            plan_copy = {
                "title": self._title,
                "goal": copy.deepcopy(self._goal),
                "threads": copy.deepcopy(self._threads),
                "tasks": dict(self._plan_tasks),
            }
        self._notify_all()
        return plan_copy

    def set_streams(self, streams: list[dict[str, Any]]) -> None:
        with self._lock:
            self._streams = _normalize_streams(streams)
            self._updated_at = float(self._clock())
            self._flush_swarm_meta()

    def upsert_member(
        self,
        name: str,
        *,
        role: str | None = None,
        swarm_role: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        state: str | None = None,
        killed: bool | None = None,
        task: str | None = None,
        last_read_seq: int | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        cache_pct: float | None = None,
        steps: int | None = None,
        worktree_branch: str | None = None,
        stream_state: str | None = None,
        stream_note: str | None = None,
        child_session_id: str | None = None,
        harness: str | None = None,
    ) -> dict[str, Any]:
        key = str(name or "").strip()[:64]
        if not key:
            raise ValueError("Member name must not be empty")
        with self._lock:
            cur = dict(self._members.get(key) or {})
            is_coord = (role == "coordinator") or key == "coordinator" or cur.get("role") == "coordinator"
            cur["name"] = key
            cur["role"] = "coordinator" if is_coord else "worker"
            if harness is not None:
                cur["harness"] = str(harness).strip().lower()[:40]
            else:
                cur.setdefault("harness", "")
            if swarm_role is not None:
                cur["swarm_role"] = _normalize_swarm_role(swarm_role, is_coordinator=is_coord)
            else:
                cur.setdefault("swarm_role", "lead" if is_coord else "doer")
            if provider is not None:
                cur["provider"] = clean_text(provider, MAX_PROVIDER_CHARS)
            else:
                cur.setdefault("provider", "")
            if model is not None:
                cur["model"] = clean_text(model, MAX_MODEL_CHARS)
            else:
                cur.setdefault("model", "")
            if killed is not None:
                cur["killed"] = bool(killed)
            else:
                cur.setdefault("killed", False)
            if state is not None:
                st = str(state).strip().lower()
                if st in VALID_STATES:
                    cur["state"] = st
                    if st == "killed":
                        cur["killed"] = True
            else:
                cur.setdefault("state", "killed" if cur["killed"] else "waiting")
            if task is not None:
                cur["task"] = clean_text(task, MAX_TASK_CHARS)
            else:
                cur.setdefault("task", self._plan_tasks.get(key, ""))
            if last_read_seq is not None:
                cur["last_read_seq"] = max(_nonneg_int(cur.get("last_read_seq"), 0), _nonneg_int(last_read_seq, 0))
            else:
                cur.setdefault("last_read_seq", 0)
            cur.setdefault("last_post_seq", 0)
            cur.setdefault("last_post_time", "")
            if tokens_in is not None:
                cur["tokens_in"] = _nonneg_int(tokens_in, 0)
            else:
                cur.setdefault("tokens_in", 0)
            if tokens_out is not None:
                cur["tokens_out"] = _nonneg_int(tokens_out, 0)
            else:
                cur.setdefault("tokens_out", 0)
            if cache_pct is not None:
                cur["cache_pct"] = _opt_pct(cache_pct)
            else:
                cur.setdefault("cache_pct", None)
            if steps is not None:
                cur["steps"] = _nonneg_int(steps, 0)
            else:
                cur.setdefault("steps", 0)
            if worktree_branch is not None:
                cur["worktree_branch"] = clean_text(worktree_branch, MAX_BRANCH_CHARS)
            else:
                cur.setdefault("worktree_branch", "")
            if stream_state is not None:
                cur["stream_state"] = _normalize_stream_state(stream_state)
            else:
                cur.setdefault("stream_state", "idle")
            if stream_note is not None:
                cur["stream_note"] = clean_text(stream_note, MAX_NOTE_CHARS)
            else:
                cur.setdefault("stream_note", "")
            if child_session_id is not None:
                cur["child_session_id"] = clean_text(child_session_id, MAX_SESSION_ID_CHARS)
            else:
                cur.setdefault("child_session_id", "")

            self._members[key] = cur
            self._updated_at = float(self._clock())
            self._flush_members()
            return copy.deepcopy(cur)

    def mark_read(self, member_name: str, seq: int) -> None:
        key = str(member_name or "").strip()[:64]
        if not key:
            return
        with self._lock:
            cur = self._members.get(key)
            if cur is None:
                return
            new_seq = max(_nonneg_int(cur.get("last_read_seq"), 0), _nonneg_int(seq, 0))
            if new_seq != cur.get("last_read_seq"):
                cur["last_read_seq"] = new_seq
                self._flush_members()

    def post(self, agent: str, text: str) -> dict[str, Any]:
        """Append one masked message to ``board.jsonl`` and wake matching waiters."""
        who = str(agent or "").strip()[:64]
        if not who:
            raise ValueError("Agent name must not be empty")
        masked_text = clean_text(text, MAX_MESSAGE_CHARS, strip=False)
        if not masked_text.strip():
            raise ValueError("Board message text must not be empty")
        with self._lock:
            now = float(self._clock())
            stamp = _utc_stamp(now)
            self._head += 1
            seq = self._head
            raw_line = {"seq": seq, "agent": who, "text": masked_text, "time": stamp}
            _append_jsonl_line(self.dir / "board.jsonl", raw_line)
            msg = {
                "seq": seq,
                "agent": who,
                "text": masked_text,
                "mentions": extract_mentions(masked_text),
                "time": stamp,
                "done": has_done_marker(masked_text),
            }
            self._messages.append(msg)
            if len(self._messages) > MAX_MESSAGES * 2:
                self._messages = self._messages[-MAX_MESSAGES:]
                self._truncated = True
            self._updated_at = now
            if who in self._members:
                self._members[who]["last_post_seq"] = seq
                self._members[who]["last_post_time"] = stamp
                self._members[who]["last_read_seq"] = max(_nonneg_int(self._members[who].get("last_read_seq"), 0), seq)
                self._flush_members()
            msg_copy = copy.deepcopy(msg)
        self._notify_all()
        return msg_copy

    def read_messages(
        self,
        *,
        since: int = 0,
        limit: int = 20,
        seqs: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Read messages oldest-first by *seqs* or *since* + *limit*."""
        with self._lock:
            if seqs:
                wanted = {int(s) for s in seqs if isinstance(s, int) and not isinstance(s, bool) and s > 0}
                return [copy.deepcopy(m) for m in self._messages if m["seq"] in wanted]
            cap = max(1, min(int(limit or 20), MAX_MESSAGES))
            after = max(0, int(since or 0))
            if after > 0:
                matched = [m for m in self._messages if m["seq"] > after][:cap]
            else:
                matched = self._messages[-cap:]
            return [copy.deepcopy(m) for m in matched]

    def unread_since(
        self,
        member_name: str,
        since: int,
        *,
        mentions_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Return all messages after *since* when at least one matches
        :func:`matches_mention` for *member_name*, else ``[]``."""
        after = max(0, int(since or 0))
        with self._lock:
            newer = [m for m in self._messages if m["seq"] > after]
            if not newer:
                return []
            if any(matches_mention(m, member_name, mentions_only=mentions_only) for m in newer):
                return [copy.deepcopy(m) for m in newer]
            return []

    async def wait_for_mention(
        self,
        member_name: str,
        since: int,
        *,
        mentions_only: bool = True,
        timeout_s: float | None = None,
    ) -> list[dict[str, Any]]:
        """Event-driven async wait (ZERO sleeps) until a matching message
        arrives after *since*, the board closes, or *timeout_s* elapses."""
        import math

        loop = asyncio.get_running_loop()
        if timeout_s is not None:
            if isinstance(timeout_s, bool):
                raise ValueError("timeout_s must be a non-negative finite number of seconds.")
            val = float(timeout_s)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError("timeout_s must be a non-negative finite number of seconds.")
            deadline: float | None = loop.time() + val
        else:
            deadline = None
        while True:
            ev = asyncio.Event()
            entry = (loop, ev)
            with self._lock:
                self._waiters.add(entry)
            try:
                msgs = self.unread_since(member_name, since, mentions_only=mentions_only)
                if msgs:
                    await asyncio.to_thread(self.mark_read, member_name, msgs[-1]["seq"])
                    return msgs
                if self.is_closed:
                    return []
                if deadline is not None:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return []
                    try:
                        await asyncio.wait_for(ev.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        # Final check in case a post raced right at timeout expiry.
                        final_msgs = self.unread_since(member_name, since, mentions_only=mentions_only)
                        if final_msgs:
                            await asyncio.to_thread(
                                self.mark_read, member_name, final_msgs[-1]["seq"]
                            )
                            return final_msgs
                        return []
                else:
                    await ev.wait()
            finally:
                with self._lock:
                    self._waiters.discard(entry)

    async def wait_for_activity(self, *, timeout_s: float | None = None) -> bool:
        """Wait for the next board activity or close (ZERO sleeps).

        Returns ``True`` when woken by an event or close, ``False`` on timeout.
        """
        if self.is_closed:
            return True
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        entry = (loop, ev)
        with self._lock:
            self._waiters.add(entry)
        try:
            if self.is_closed:
                return True
            if timeout_s is None:
                await ev.wait()
                return True
            try:
                await asyncio.wait_for(ev.wait(), timeout=max(0.0, float(timeout_s)))
                return True
            except asyncio.TimeoutError:
                return False
        finally:
            with self._lock:
                self._waiters.discard(entry)

    def close(self) -> dict[str, Any]:
        """Mark the board closed (``live=False``), flush final state, and wake all waiters."""
        with self._lock:
            self._closed = True
            self._live = False
            self._updated_at = float(self._clock())
            for m in self._members.values():
                m["stream_state"] = "idle"
                m["stream_note"] = ""
            self._flush_members()
            self._flush_swarm_meta()
            snap = self.read_snapshot(after=0)
        self._notify_all()
        return snap

    def read_snapshot(self, *, after: int = 0) -> dict[str, Any]:
        """Build the public API snapshot matching ``hosted/swarm_view.py``
        plus additive Iron Jarvis fields."""
        with self._lock:
            all_messages = self._messages[-MAX_MESSAGES:]
            truncated = self._truncated or (len(self._messages) > MAX_MESSAGES)
            last_post: dict[str, tuple[int, str, bool]] = {}
            last_mentioned: dict[str, int] = {}
            for msg in all_messages:
                ag = msg["agent"]
                if ag:
                    last_post[ag] = (msg["seq"], msg["time"], bool(msg["done"]))
                for target in msg["mentions"]:
                    if target != "all" and target != ag and msg["seq"] > last_mentioned.get(target, 0):
                        last_mentioned[target] = msg["seq"]
            entries: dict[str, dict[str, Any]] = {k: dict(v) for k, v in self._members.items()}
            for name in self._plan_tasks:
                entries.setdefault(name, {})
            for ag in last_post:
                entries.setdefault(ag, {})

            members = [
                _normalize_member(name, entries[name], self._plan_tasks, last_post, last_mentioned)
                for name in sorted(entries, key=lambda n: (0 if n == "coordinator" else 1, n))
            ]
            after_seq = max(0, int(after or 0))
            messages = [copy.deepcopy(m) for m in all_messages if m["seq"] > after_seq] if after_seq > 0 else [
                copy.deepcopy(m) for m in all_messages
            ]
            return {
                "active": True,
                "source": "team",
                "title": self._title,
                "live": self._live,
                "goal": copy.deepcopy(self._goal),
                "threads": copy.deepcopy(self._threads),
                "members": members,
                "messages": messages,
                "head": self._head,
                "truncated": truncated,
                "updated_at": self._updated_at,
                "streams": copy.deepcopy(self._streams),
            }


# --------------------------------------------------------------------------- #
# Disk reader for live & historical completed swarms (survives restart)
# --------------------------------------------------------------------------- #


def read_swarm_snapshot_dir(
    swarm_dir: Path,
    *,
    after: int = 0,
    clock: Callable[[], float] | None = None,
    max_bytes: int = MAX_BOARD_BYTES,
    max_messages: int = MAX_MESSAGES,
) -> dict[str, Any]:
    """BLOCKING: read one persisted Native Swarm directory into the full public
    snapshot schema (exact ``hosted/swarm_view.py`` keys + additive Iron Jarvis
    fields). Corrupt or partial files degrade cleanly and never raise."""
    if not _has_swarm_files(swarm_dir):
        return empty_snapshot()

    swarm_data = _read_json_dict(swarm_dir / "swarm.json")
    plan_data = _read_json_dict(swarm_dir / "plan.json")
    members_data = _read_json_dict(swarm_dir / "members.json")
    all_messages, head, truncated = _read_board_file(
        swarm_dir / "board.jsonl",
        max_bytes=max_bytes,
        max_messages=max_messages,
    )

    goal = _normalize_goal(plan_data.get("goal"))
    plan_tasks = _normalize_tasks_map(plan_data.get("tasks"))
    threads = _normalize_threads(plan_data.get("threads"))

    last_post: dict[str, tuple[int, str, bool]] = {}
    last_mentioned: dict[str, int] = {}
    for msg in all_messages:
        ag = msg["agent"]
        if ag:
            last_post[ag] = (msg["seq"], msg["time"], bool(msg["done"]))
        for target in msg["mentions"]:
            if target != "all" and target != ag and msg["seq"] > last_mentioned.get(target, 0):
                last_mentioned[target] = msg["seq"]

    raw_members = members_data.get("members")
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(raw_members, dict):
        for k, v in raw_members.items():
            name = str(k or "").strip()[:64]
            if name and isinstance(v, dict):
                entries[name] = v
    elif isinstance(raw_members, list):
        for item in raw_members:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()[:64]
                if name:
                    entries[name] = item
    for name in plan_tasks:
        entries.setdefault(name, {})
    for ag in last_post:
        entries.setdefault(ag, {})

    members = [
        _normalize_member(name, entries[name], plan_tasks, last_post, last_mentioned)
        for name in sorted(entries, key=lambda n: (0 if n == "coordinator" else 1, n))
    ]

    raw_title = (
        members_data.get("title")
        or swarm_data.get("title")
        or (goal["title"] if goal else "")
    )
    title = clean_text(raw_title, MAX_TITLE_CHARS)
    updated_at = _safe_float(swarm_data.get("updated_at"), 0.0) or _max_mtime(swarm_dir)
    now = float(clock()) if clock is not None else time.time()
    live = _compute_live(swarm_data, members, all_messages, updated_at=updated_at, now=now)

    after_seq = max(0, int(after or 0))
    messages = [m for m in all_messages if m["seq"] > after_seq] if after_seq > 0 else all_messages

    return {
        "active": True,
        "source": "team",
        "title": title,
        "live": live,
        "goal": goal,
        "threads": threads,
        "members": members,
        "messages": messages,
        "head": head,
        "truncated": truncated,
        "updated_at": updated_at,
        "streams": _normalize_streams(swarm_data.get("streams")),
    }


def _latest_turn_dir(thread_dir: Path) -> Path | None:
    if not thread_dir.is_dir():
        return None
    best: tuple[float, str, Path] | None = None
    try:
        children = list(thread_dir.iterdir())
    except OSError:
        return None
    for child in children:
        if not is_safe_id(child.name) or not _has_swarm_files(child):
            continue
        meta = _read_json_dict(child / "swarm.json")
        ts = _safe_float(meta.get("updated_at"), 0.0) or _safe_float(meta.get("created_at"), 0.0) or _max_mtime(child)
        cand = (ts, child.name, child)
        if best is None or (cand[0], cand[1]) > (best[0], best[1]):
            best = cand
    return best[2] if best is not None else None


def read_persisted_swarm(
    home: Path | str,
    thread_id: str,
    *,
    turn_id: str = "",
    after: int = 0,
    clock: Callable[[], float] | None = None,
    max_bytes: int = MAX_BOARD_BYTES,
    max_messages: int = MAX_MESSAGES,
) -> dict[str, Any]:
    """BLOCKING: read a live or historical completed Native Swarm snapshot from
    ``<home>/build-swarms/<safe_thread_id>/<safe_turn_id>/``.

    When *turn_id* is omitted, reads the newest persisted turn for *thread_id*.
    Invalid or missing IDs return :func:`empty_snapshot` without raising.
    """
    if not is_safe_id(thread_id):
        return empty_snapshot()
    try:
        root = swarms_root(home).resolve()
        thread_dir = (root / thread_id).resolve()
        if not thread_dir.is_relative_to(root):
            return empty_snapshot()
        if turn_id:
            if not is_safe_id(turn_id):
                return empty_snapshot()
            target = (thread_dir / turn_id).resolve()
            if not target.is_relative_to(thread_dir):
                return empty_snapshot()
        else:
            found = _latest_turn_dir(thread_dir)
            if found is None:
                return empty_snapshot()
            target = found
    except OSError:
        return empty_snapshot()
    return read_swarm_snapshot_dir(
        target,
        after=after,
        clock=clock,
        max_bytes=max_bytes,
        max_messages=max_messages,
    )


__all__ = [
    "LIVE_RECENT_S",
    "MAX_BOARD_BYTES",
    "MAX_MESSAGES",
    "MAX_MESSAGE_CHARS",
    "SAFE_ID_RX",
    "SWARMS_DIRNAME",
    "SWARM_FILES",
    "SwarmBoard",
    "VALID_STATES",
    "VALID_STREAM_STATES",
    "VALID_SWARM_ROLES",
    "clean_text",
    "empty_snapshot",
    "extract_mentions",
    "group_prefix",
    "has_done_marker",
    "is_safe_id",
    "matches_mention",
    "read_persisted_swarm",
    "read_swarm_snapshot_dir",
    "swarm_dir_for",
    "swarms_root",
]
