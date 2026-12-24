"""Read-only view of a Build › Code session's Swarm / Hive (v1.799.0).

Unifies two swarm sources behind one read-only snapshot schema so the Build ›
Code dashboard renders live and completed Antigravity ``/swarm`` runs today and
Iron Jarvis's upcoming Milestone 3 Multi-Harness Teams with zero frontend
changes:

1. Iron Jarvis's own session swarm directory: ``<home>/hosted/<sid>/swarm/``
   (``source="team"``).
2. Antigravity's native swarm directory:
   ``<agy_home>/brain/<tool_session_id>/.system_generated/swarm/``
   (``source="antigravity"``), resolved from ``row.harness_session_id`` when
   ``row.harness == "antigravity"`` or from a parked Antigravity entry in
   ``tool_sessions.json`` (under :data:`tool_switch._LOCK`).

Every disk read here is BLOCKING and MUST be called off the asyncio event loop
(``asyncio.to_thread``). All free-text fields are masked with
:func:`iron_jarvis.detections.redact.mask` BEFORE clipping. Corrupt or partial
mid-write JSON/JSONL files degrade gracefully and never raise HTTP 500.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..detections.redact import mask
from . import antigravity as AG
from . import tool_switch as TS
from .events import sessions_dir

#: Strict safe identifier for Antigravity conversation / tool session ids:
#: never allows path separators, dots, spaces or traversal segments.
SAFE_TOOL_SESSION_ID_RX = re.compile(r"^[A-Za-z0-9_-]{4,128}$")

#: Recognized files inside a swarm directory.
SWARM_FILES: tuple[str, ...] = ("board.jsonl", "members.json", "plan.json", "swarm.json")

#: Known harness identifiers (Milestone 3 multi-harness teams + Antigravity).
KNOWN_HARNESSES: frozenset[str] = frozenset({
    "antigravity",
    "claude-code",
    "codex",
    "pi",
    "opencode",
    "grok",
})

#: Valid member state values in the public API contract.
VALID_STATES: frozenset[str] = frozenset({"working", "waiting", "stopped", "killed", "done"})

#: Bounded read caps for ``board.jsonl`` and JSON metadata files.
MAX_BOARD_BYTES = 512 * 1024
MAX_MESSAGES = 500
MAX_META_BYTES = 1024 * 1024
MAX_MESSAGE_CHARS = 16_000
MAX_TITLE_CHARS = 300
MAX_LINE_CHARS = 600
MAX_TASK_CHARS = 500
MAX_MODEL_CHARS = 120
MAX_THREADS = 100
MAX_THREAD_TASKS = 100

#: Recent mtime window (seconds) for marking an unclosed swarm as ``live``.
LIVE_RECENT_S = 600.0

#: Mention syntax in swarm board messages (avoids email local-parts like ``a@b``,
#: scoped packages ``npm:@scope/pkg``, and URLs ``https://example.com/@handle``
#: while still matching Markdown bold ``**@worker**`` or ``(@worker)``).
_MENTION_RX = re.compile(r"(?<![A-Za-z0-9_.+:/-])@([a-z0-9][a-z0-9_-]{0,23})", re.IGNORECASE)
#: ``[done]`` marker in board messages.
_DONE_RX = re.compile(r"\[done\]", re.IGNORECASE)

#: Bounded retries on transient Windows atomic-replace ``PermissionError``
#: collisions (cf. ``docs/rules/ci.md``). ``FileNotFoundError`` returns at once.
_READ_RETRIES = 3
_READ_RETRY_PAUSE_S = 0.015


def empty_snapshot() -> dict[str, Any]:
    """Inactive swarm response when a session has no swarm directory."""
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
    }


def is_safe_tool_session_id(value: Any) -> bool:
    """True only when *value* matches :data:`SAFE_TOOL_SESSION_ID_RX`."""
    if not isinstance(value, str):
        return False
    return SAFE_TOOL_SESSION_ID_RX.fullmatch(value) is not None


def _clean_text(value: Any, limit: int, *, strip: bool = True) -> str:
    """Mask secrets BEFORE clipping (so a cut never splits a secret shape)."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if strip:
        text = text.strip()
    if not text:
        return ""
    masked = mask(text)
    if len(masked) > limit:
        return masked[:limit]
    return masked


def _nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n >= 0 else default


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


def antigravity_homes(environ: Any = None) -> list[Path]:
    """Antigravity roots to inspect, strictly honoring :data:`antigravity.HOME_ENV`.

    When ``IRONJARVIS_ANTIGRAVITY_HOME`` is set (non-blank), ONLY that folder is
    returned so tests never read the developer's real ``~/.gemini/``. When unset,
    returns ``~/.gemini/antigravity-cli`` followed by ``~/.gemini/antigravity``.
    """
    env = os.environ if environ is None else environ
    override = str(env.get(AG.HOME_ENV) or "").strip()
    if override:
        return [Path(override)]
    base = Path.home() / ".gemini"
    return [base / "antigravity-cli", base / "antigravity"]


def _has_swarm_files(directory: Path) -> bool:
    try:
        if not directory.is_dir():
            return False
        return any((directory / name).is_file() for name in SWARM_FILES)
    except OSError:
        return False


def _safe_session_swarm_dir(home: Any, sid: str) -> Path | None:
    if not sid or sid in (".", "..") or "/" in sid or "\\" in sid or ".." in sid or "\x00" in sid:
        return None
    try:
        root = sessions_dir(home).resolve()
        cand = (root / sid / "swarm").resolve()
        if not cand.is_relative_to(root):
            return None
        return cand if _has_swarm_files(cand) else None
    except OSError:
        return None


def _antigravity_tool_ids(home: Any, row: Any) -> list[str]:
    """Candidate validated Antigravity conversation ids for *row*, in priority order."""
    raw_ids: list[str] = []
    harness = str(getattr(row, "harness", "") or "")
    sid = str(getattr(row, "id", "") or "")
    if harness == AG.HARNESS:
        direct = str(
            getattr(row, "harness_session_id", "")
            or getattr(row, "tool_session_id", "")
            or ""
        ).strip()
        if direct:
            raw_ids.append(direct)
    # Parked Antigravity entry in tool_sessions.json (read safely under TS._LOCK).
    if sid and TS._there(home, sid):
        parked = TS.read(home, sid).get("parked") or {}
        agy_rec = parked.get(AG.HARNESS) if isinstance(parked, dict) else None
        if isinstance(agy_rec, dict):
            phid = str(agy_rec.get("hid") or "").strip()
            if phid and phid not in raw_ids:
                raw_ids.append(phid)
    return [cid for cid in raw_ids if is_safe_tool_session_id(cid)]


def _resolve_antigravity_swarm_dir(home: Any, row: Any, *, environ: Any = None) -> Path | None:
    cids = _antigravity_tool_ids(home, row)
    if not cids:
        return None
    homes = antigravity_homes(environ=environ)
    for cid in cids:
        for agy_home in homes:
            try:
                brain = (agy_home / "brain").resolve()
                cand = (brain / cid / ".system_generated" / "swarm").resolve()
                if not cand.is_relative_to(brain):
                    continue
                if _has_swarm_files(cand):
                    return cand
            except OSError:
                continue
    return None


def resolve_swarm_dir(
    home: Any,
    row: Any,
    *,
    environ: Any = None,
) -> tuple[Path, str] | None:
    """BLOCKING: locate the active swarm directory for *row* in priority order.

    1. ``<home>/hosted/<sid>/swarm/`` -> ``(path, "team")``
    2. ``<agy_home>/brain/<tool_session_id>/.system_generated/swarm/`` ->
       ``(path, "antigravity")``

    Returns ``None`` when no swarm exists for the session.
    """
    if row is None:
        return None
    sid = str(getattr(row, "id", "") or "")
    team_dir = _safe_session_swarm_dir(home, sid)
    if team_dir is not None:
        return team_dir, "team"
    agy_dir = _resolve_antigravity_swarm_dir(home, row, environ=environ)
    if agy_dir is not None:
        return agy_dir, "antigravity"
    return None


def has_swarm(home: Any, row: Any, *, environ: Any = None) -> bool:
    """BLOCKING-light: True when *row* has a readable swarm directory on disk."""
    return resolve_swarm_dir(home, row, environ=environ) is not None


def _read_json_dict(path: Path) -> dict[str, Any]:
    """Read a bounded JSON object defensively; retries briefly on transient
    Windows atomic-replace ``PermissionError``, returns ``{}`` on any error."""
    raw: bytes | None = None
    for attempt in range(_READ_RETRIES):
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_META_BYTES + 1)
            break
        except FileNotFoundError:
            return {}
        except PermissionError:
            if attempt + 1 >= _READ_RETRIES:
                return {}
            time.sleep(_READ_RETRY_PAUSE_S)
        except OSError:
            return {}
    if raw is None or len(raw) > MAX_META_BYTES:
        return {}
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _read_board(
    path: Path,
    *,
    max_bytes: int = MAX_BOARD_BYTES,
    max_messages: int = MAX_MESSAGES,
) -> tuple[list[dict[str, Any]], int, bool]:
    """Read bounded tail of ``board.jsonl`` defensively.

    Returns ``(messages, head, truncated)``. Retries briefly on transient
    Windows ``PermissionError``, bounds memory even under concurrent appends,
    skips partial/corrupt JSON lines cleanly, and deduplicates duplicate
    ``seq`` entries (latest wins).
    """
    truncated = False
    chunk: bytes | None = None
    for attempt in range(_READ_RETRIES):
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
            if attempt + 1 >= _READ_RETRIES:
                return [], 0, False
            time.sleep(_READ_RETRY_PAUSE_S)
        except OSError:
            return [], 0, False

    if chunk is None:
        return [], 0, False
    if truncated:
        # Discard partial leading line after seeking mid-file.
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
        masked_text = _clean_text(obj.get("text"), MAX_MESSAGE_CHARS, strip=False)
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


def _parse_goal(plan_data: dict[str, Any]) -> dict[str, str] | None:
    raw = plan_data.get("goal")
    if not isinstance(raw, dict):
        return None
    title = _clean_text(raw.get("title"), MAX_TITLE_CHARS)
    line = _clean_text(raw.get("line"), MAX_LINE_CHARS)
    if not title and not line:
        return None
    return {"title": title, "line": line}


def _parse_plan_tasks(plan_data: dict[str, Any]) -> dict[str, str]:
    raw = plan_data.get("tasks")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        name = str(k or "").strip()[:64]
        if not name:
            continue
        out[name] = _clean_text(v, MAX_TASK_CHARS)
    return out


def _parse_threads(plan_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = plan_data.get("threads")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw[:MAX_THREADS]):
        if not isinstance(item, dict):
            continue
        tid = str(item.get("id") or f"thread-{idx + 1}").strip()[:120]
        title = _clean_text(item.get("title"), MAX_TITLE_CHARS)
        goal = _clean_text(item.get("goal"), MAX_LINE_CHARS)
        raw_tasks = item.get("tasks")
        tasks: list[str] = []
        if isinstance(raw_tasks, list):
            seen_t: set[str] = set()
            for t in raw_tasks[:MAX_THREAD_TASKS]:
                if isinstance(t, str):
                    tn = t.strip()[:64]
                    if tn and tn not in seen_t:
                        seen_t.add(tn)
                        tasks.append(tn)
        out.append({
            "id": tid or f"thread-{idx + 1}",
            "title": title,
            "goal": goal,
            "tasks": tasks,
        })
    return out


def _normalize_harness(raw_harness: Any, *, default_harness: str) -> str:
    h = str(raw_harness or "").strip().lower()
    if h in KNOWN_HARNESSES:
        return h
    return default_harness


def _derive_member_state(
    raw: dict[str, Any],
    *,
    killed: bool,
    last_post_done: bool,
) -> str:
    if killed:
        return "killed"
    explicit = str(raw.get("state") or "").strip().lower()
    if explicit in VALID_STATES:
        return explicit
    phase = str(raw.get("phase") or "").strip().upper()
    desired = str(raw.get("desired_state") or "").strip().upper()
    wake = str(raw.get("wake_mode") or "").strip().lower()
    if phase == "STOPPED" or desired == "STOPPED":
        return "stopped"
    if wake == "working":
        return "working"
    if last_post_done:
        return "done"
    if phase == "RUNNING" or wake in ("mentions", "anything"):
        return "waiting"
    return "stopped"


def _parse_members(
    members_data: dict[str, Any],
    plan_tasks: dict[str, str],
    all_messages: list[dict[str, Any]],
    *,
    source: str,
) -> list[dict[str, Any]]:
    default_harness = "antigravity" if source == "antigravity" else ""

    # Last board post per agent + last explicit non-@all mention by another
    # agent (from the full bounded tail, BEFORE ?after=). A worker re-mentioned
    # after an earlier [done] post returns to "waiting"/"working" until they
    # post a newer [done].
    last_post: dict[str, tuple[int, str, bool]] = {}
    last_mentioned_seq: dict[str, int] = {}
    for msg in all_messages:
        ag = msg["agent"]
        if ag:
            last_post[ag] = (msg["seq"], msg["time"], bool(msg["done"]))
        for target in msg["mentions"]:
            if target != "all" and target != ag and msg["seq"] > last_mentioned_seq.get(target, 0):
                last_mentioned_seq[target] = msg["seq"]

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

    # Synthesize any member referenced in plan.tasks or board.jsonl when absent
    # from members.json (e.g. mid-write corruption or minimal team files).
    for name in plan_tasks:
        entries.setdefault(name, {})
    for ag in last_post:
        entries.setdefault(ag, {})

    def _sort_key(name: str) -> tuple[int, str]:
        return (0 if name == "coordinator" else 1, name)

    out: list[dict[str, Any]] = []
    for name in sorted(entries, key=_sort_key):
        raw = entries[name]
        raw_role = str(raw.get("role") or "").strip().lower()
        role = "coordinator" if (raw_role == "coordinator" or name == "coordinator") else "worker"
        phase = str(raw.get("phase") or "").strip().upper()
        desired = str(raw.get("desired_state") or "").strip().upper()
        explicit_state = str(raw.get("state") or "").strip().lower()
        killed = bool(
            raw.get("killed")
            or phase == "KILLED"
            or desired == "KILLED"
            or explicit_state == "killed"
        )
        post_seq, post_time, post_done = last_post.get(name, (0, "", False))
        if post_seq == 0:
            post_seq = _nonneg_int(raw.get("last_post_seq"), 0)
        if not post_time:
            post_time = str(raw.get("last_post_time") or "").strip()[:64]
        effective_done = post_done and post_seq > last_mentioned_seq.get(name, 0)
        state = _derive_member_state(raw, killed=killed, last_post_done=effective_done)
        model_raw = raw.get("applied_model") or raw.get("model") or raw.get("desired_model") or ""
        task_raw = raw.get("task") if raw.get("task") else plan_tasks.get(name, "")
        out.append({
            "name": name,
            "role": role,
            "harness": _normalize_harness(raw.get("harness"), default_harness=default_harness),
            "model": _clean_text(model_raw, MAX_MODEL_CHARS),
            "state": state,
            "killed": killed,
            "task": _clean_text(task_raw, MAX_TASK_CHARS),
            "last_read_seq": _nonneg_int(raw.get("last_read_seq"), 0),
            "last_post_seq": post_seq,
            "last_post_time": post_time,
        })
    return out


def _max_mtime(swarm_dir: Path) -> float:
    latest = 0.0
    for name in SWARM_FILES:
        p = swarm_dir / name
        try:
            st = p.stat()
            if st.st_mtime > latest:
                latest = float(st.st_mtime)
        except OSError:
            continue
    return latest


def _compute_live(
    members: list[dict[str, Any]],
    all_messages: list[dict[str, Any]],
    *,
    updated_at: float,
    now: float,
) -> bool:
    """Determine whether the swarm is currently live.

    True if:
    - Any non-killed member other than ``monitor`` has state ``"working"``, OR
    - The swarm has no ``[done]`` closeout post from ``coordinator`` (as its
      latest post) AND has recent file activity (``now - updated_at < 600 s``).
    """
    for m in members:
        if not m["killed"] and m["name"] != "monitor" and m["state"] == "working":
            return True
    coord_done = False
    for msg in reversed(all_messages):
        if msg["agent"] == "coordinator":
            coord_done = bool(msg["done"])
            break
    if coord_done:
        return False
    return updated_at > 0 and (now - updated_at) < LIVE_RECENT_S


def read_swarm_dir(
    swarm_dir: Path,
    *,
    source: str,
    after: int = 0,
    clock: Callable[[], float] | None = None,
    max_bytes: int = MAX_BOARD_BYTES,
    max_messages: int = MAX_MESSAGES,
) -> dict[str, Any]:
    """BLOCKING: parse a located swarm directory into the public API snapshot."""
    if not _has_swarm_files(swarm_dir):
        return empty_snapshot()

    swarm_data = _read_json_dict(swarm_dir / "swarm.json")
    plan_data = _read_json_dict(swarm_dir / "plan.json")
    members_data = _read_json_dict(swarm_dir / "members.json")
    all_messages, head, truncated = _read_board(
        swarm_dir / "board.jsonl",
        max_bytes=max_bytes,
        max_messages=max_messages,
    )

    goal = _parse_goal(plan_data)
    plan_tasks = _parse_plan_tasks(plan_data)
    threads = _parse_threads(plan_data)
    members = _parse_members(members_data, plan_tasks, all_messages, source=source)

    raw_title = (
        members_data.get("title")
        or swarm_data.get("title")
        or (goal["title"] if goal else "")
    )
    title = _clean_text(raw_title, MAX_TITLE_CHARS)

    updated_at = _max_mtime(swarm_dir)
    now = float(clock()) if clock is not None else time.time()
    live = _compute_live(members, all_messages, updated_at=updated_at, now=now)

    after_seq = max(0, int(after or 0))
    messages = [m for m in all_messages if m["seq"] > after_seq] if after_seq > 0 else all_messages

    return {
        "active": True,
        "source": source if source in ("antigravity", "team") else "",
        "title": title,
        "live": live,
        "goal": goal,
        "threads": threads,
        "members": members,
        "messages": messages,
        "head": head,
        "truncated": truncated,
        "updated_at": updated_at,
    }


def read_swarm(
    home: Any,
    row: Any,
    *,
    after: int = 0,
    clock: Callable[[], float] | None = None,
    environ: Any = None,
    max_bytes: int = MAX_BOARD_BYTES,
    max_messages: int = MAX_MESSAGES,
) -> dict[str, Any]:
    """BLOCKING: resolve and read the swarm snapshot for Build › Code *row*."""
    found = resolve_swarm_dir(home, row, environ=environ)
    if found is None:
        return empty_snapshot()
    swarm_dir, source = found
    return read_swarm_dir(
        swarm_dir,
        source=source,
        after=after,
        clock=clock,
        max_bytes=max_bytes,
        max_messages=max_messages,
    )
