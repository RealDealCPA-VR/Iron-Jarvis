"""KV-cache prefix stability for local coding turns (v1.790.0, F2).

Local inference servers (Ollama, llama.cpp, vLLM, LM Studio) reuse the KV cache
only when the leading prompt tokens (``system`` + tool schemas + earlier
messages) are **byte-identical** from one turn to the next.  A single changed
date line, Browser preview URL, picked ``/skill``, refreshed project map, or
query-dependent tail inside ``system`` evicts the entire cached prompt prefix
and forces a full prefill on every turn.

This module runs ONLY for **local coding turns** (``harness is not None`` and
``is_local_provider(provider)``), after ``chat_prefix._stable.place(...)``.
Plain chat (``harness is None``), cloud APIs, and ``mock`` are returned
untouched so every existing prompt golden and prefix-cache test stays green.

What stays byte-identical in ``system`` across turns of a local coding session:
  * core persona, environment, coding rules, dialect prompt, skill listing,
    branch line, ``team_section`` (static for the session), tool specs, and the
    session's **initial** project map.

What moves into a trailing context note on the newest user message:
  * ``today`` date line;
  * ``preview.prompt_line`` (active Browser pane URL);
  * ``picked_skill`` section;
  * query-dependent tail (``_prompt.tail``);
  * refreshed ``project_map`` delta (when the workspace changed since turn 1,
    ``system`` keeps the initial map verbatim and only the delta rides at the
    tail of the newest user turn).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import threading
from collections import OrderedDict
from typing import Any

from ..providers.local import is_local_provider

#: Bounded per-session memory of each local coding session's initial project map,
#: keyed by ``(session_key, workspace_hash)`` so rebinding a session's folder
#: never returns a stale turn-1 map.
_MAX_SESSIONS = 128
_LOCK = threading.Lock()
_INITIAL_MAPS: "OrderedDict[tuple[str, str], str]" = OrderedDict()
_INITIAL_TEAMS: "OrderedDict[tuple[str, str], str]" = OrderedDict()

#: Marker separating the user's message from per-turn dynamic context.
TURN_CONTEXT_HEADER = "[Turn context — current state for this turn]"


def clear_session_maps() -> None:
    """Test helper: clear cached initial project maps and team sections."""
    with _LOCK:
        _INITIAL_MAPS.clear()
        _INITIAL_TEAMS.clear()


def _workspace_hash(harness: Any) -> str:
    root = getattr(getattr(harness, "layer", None), "root", None)
    if not root:
        return ""
    norm = os.path.normcase(os.path.abspath(str(root)))
    return hashlib.sha1(norm.encode("utf-8", "replace")).hexdigest()[:16]


def _session_initial_map(session_key: str, current_map: str, *, workspace_hash: str = "") -> str:
    """Return the initial project map recorded for ``(session_key, workspace_hash)``
    (recording ``current_map`` on turn 1). Returns ``current_map`` if no key is given."""
    key = str(session_key or "").strip()
    if not key:
        return current_map
    full_key = (key, workspace_hash)
    with _LOCK:
        if full_key in _INITIAL_MAPS:
            _INITIAL_MAPS.move_to_end(full_key)
            return _INITIAL_MAPS[full_key]
        if current_map:
            _INITIAL_MAPS[full_key] = current_map
            while len(_INITIAL_MAPS) > _MAX_SESSIONS:
                _INITIAL_MAPS.popitem(last=False)
        return current_map


def _session_initial_team(session_key: str, current_team: str, *, workspace_hash: str = "") -> str:
    """Return the initial team section recorded for ``(session_key, workspace_hash)``
    so live ticking usage percentages never evict the static ``system`` KV prefix."""
    key = str(session_key or "").strip()
    if not key:
        return current_team
    full_key = (key, workspace_hash)
    with _LOCK:
        if full_key in _INITIAL_TEAMS:
            _INITIAL_TEAMS.move_to_end(full_key)
            return _INITIAL_TEAMS[full_key]
        if current_team:
            _INITIAL_TEAMS[full_key] = current_team
            while len(_INITIAL_TEAMS) > _MAX_SESSIONS:
                _INITIAL_TEAMS.popitem(last=False)
        return current_team


def compute_map_delta(initial_map: str, current_map: str) -> str:
    """Concise line-level diff between the session's initial project map and
    the current turn's refreshed map. Returns ``""`` when identical."""
    if not current_map or initial_map == current_map:
        return ""
    init_lines = [ln for ln in initial_map.splitlines() if ln.strip()]
    cur_lines = [ln for ln in current_map.splitlines() if ln.strip()]
    init_set = set(init_lines)
    cur_set = set(cur_lines)
    added = [ln for ln in cur_lines if ln not in init_set]
    removed = [ln for ln in init_lines if ln not in cur_set]
    if not added and not removed:
        return ""
    parts = ["Project map updates since session start:"]
    for ln in added[:60]:
        parts.append(f"+ {ln}")
    if len(added) > 60:
        parts.append(f"+ ... ({len(added) - 60} more lines added)")
    for ln in removed[:40]:
        parts.append(f"- {ln}")
    if len(removed) > 40:
        parts.append(f"- ... ({len(removed) - 40} more lines removed)")
    return "\n".join(parts)


def _remove_once(haystack: str, needle: str) -> tuple[str, bool]:
    """Remove the last occurrence of ``needle`` from ``haystack`` if present."""
    if not needle:
        return haystack, False
    idx = haystack.rfind(needle)
    if idx < 0:
        return haystack, False
    return haystack[:idx] + haystack[idx + len(needle) :], True


def _collect_dynamic_fragments(
    system: str,
    harness: Any,
    *,
    session_key: str,
    query_tail: str,
) -> tuple[str, list[str]]:
    """Strip dynamic per-turn fragments out of ``system`` and return
    ``(stable_system, extracted_notes)``. Pure apart from recording the
    session's turn-1 initial project map."""
    out_sys = system
    notes: list[str] = []

    # 1. Query-dependent tail (`_prompt.tail`) appended by `_stable.place`
    # when `_stable.active` is False (always at the very end of `system`).
    tail = str(query_tail or "")
    if tail:
        stripped = tail.strip()
        out_sys, removed = _remove_once(out_sys, tail)
        if not removed and stripped:
            out_sys, removed = _remove_once(out_sys, "\n\n" + stripped)
        if not removed and stripped:
            out_sys, removed = _remove_once(out_sys, stripped)
        if removed and stripped:
            notes.append(stripped)

    # 2. Today's date line (`today_block(harness.today)`).
    today = getattr(harness, "today", "")
    if today:
        try:
            from ..core.today import today_block

            date_blk = today_block(today)
            if date_blk:
                out_sys, removed = _remove_once(out_sys, date_blk)
                if removed and date_blk.strip():
                    notes.append(date_blk.strip())
        except Exception:  # noqa: BLE001
            pass

    # 3. Preview Browser pane line (`preview.prompt_line(harness.plan.gate)`).
    try:
        from .preview import prompt_line as preview_prompt_line

        gate = getattr(getattr(harness, "plan", None), "gate", frozenset())
        p_line = preview_prompt_line(gate)
        if p_line:
            out_sys, removed = _remove_once(out_sys, p_line)
            if removed and p_line.strip():
                notes.append(p_line.strip())
    except Exception:  # noqa: BLE001
        pass

    # 4. Picked `/skill` section (`picked_skill.prompt_section()`).
    try:
        from .picked_skill import prompt_section as picked_skill_section

        sk_sec = picked_skill_section()
        if sk_sec:
            out_sys, removed = _remove_once(out_sys, sk_sec)
            if removed and sk_sec.strip():
                notes.append(sk_sec.strip())
    except Exception:  # noqa: BLE001
        pass

    # 5. Model team section: pin turn-1 `team_section` in `system` so ticking
    # plan-window usage percentages (`42% -> 45%`) never bust the system KV
    # cache; move any refreshed team status to the user-turn tail notes.
    ws_hash = _workspace_hash(harness)
    cur_team = str(getattr(harness, "team_section", "") or "")
    if cur_team:
        initial_team = _session_initial_team(
            session_key, cur_team, workspace_hash=ws_hash
        )
        if initial_team and initial_team != cur_team:
            team_needle = "\n\n" + cur_team
            if team_needle in out_sys:
                out_sys = out_sys.replace(team_needle, "\n\n" + initial_team, 1)
            elif cur_team in out_sys:
                out_sys = out_sys.replace(cur_team, initial_team, 1)
            notes.append("Updated model team status:\n" + cur_team.strip())

    # 6. Project map: keep turn-1 initial map byte-identical in `system`, and
    # move only subsequent refreshes as a delta note on the user turn.
    _pm = getattr(harness, "project_map", None)
    cur_map = _pm if isinstance(_pm, str) else str(getattr(_pm, "text", "") or "")
    if cur_map:
        initial_map = _session_initial_map(
            session_key, cur_map, workspace_hash=ws_hash
        )
        if initial_map and initial_map != cur_map:
            delta = compute_map_delta(initial_map, cur_map)
            needle = "\n\n" + cur_map
            if needle in out_sys:
                out_sys = out_sys.replace(needle, "\n\n" + initial_map, 1)
            elif cur_map in out_sys:
                out_sys = out_sys.replace(cur_map, initial_map, 1)
            if delta:
                notes.append(delta)

    return out_sys, notes


def static_prefix_digest(
    system: str,
    tools: "list[dict[str, Any]] | None" = None,
) -> str:
    """Fast, deterministic SHA-256 hex digest over the static KV-cache prefix
    (canonical ``system`` + ordered ``tools`` specs).

    Used to key local VRAM/KV pre-warm requests so unchanged prefixes skip
    redundant prefill while any change in ``system``, tool definitions, or
    tool ordering produces a distinct digest."""
    h = hashlib.sha256()
    sys_bytes = str(system or "").encode("utf-8", "replace")
    h.update(f"sys:{len(sys_bytes)}\x00".encode("ascii"))
    h.update(sys_bytes)
    h.update(b"\x1e")
    if tools:
        try:
            tools_json = json.dumps(
                list(tools),
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
        except Exception:  # noqa: BLE001
            tools_json = str(tools)
    else:
        tools_json = "[]"
    tools_bytes = tools_json.encode("utf-8", "replace")
    h.update(f"tools:{len(tools_bytes)}\x00".encode("ascii"))
    h.update(tools_bytes)
    return h.hexdigest()


def stabilize_local_coding_prompt(
    *,
    system: str,
    messages: list[Any],
    harness: Any,
    provider: str,
    session_key: str = "",
    query_tail: str = "",
    hydrated_block: str = "",
) -> tuple[str, list[Any], bool]:
    """Stabilize ``(system, messages)`` for a local coding turn so ``system``
    + tool specs + initial project map stay byte-identical across turns.

    Optional ``hydrated_block`` (pre-turn deterministic code context from
    :mod:`iron_jarvis.harness.hydrate`) is appended inside the trailing
    user-message context note — **never** in ``system`` — so the static
    KV-cache prefix remains 100% byte-identical across turns.

    Returns ``(new_system, new_messages, active)``. When ``harness is None``
    or ``provider`` is not local, returns ``(system, messages, False)``
    verbatim (zero changes to plain chat, cloud, or mock turns). Never mutates
    the caller's message list or message objects. Never raises."""
    if harness is None or not is_local_provider(provider):
        return system, messages, False
    try:
        stable_sys, notes = _collect_dynamic_fragments(
            system,
            harness,
            session_key=session_key,
            query_tail=query_tail,
        )
        hydrated_clean = str(hydrated_block or "").strip()
        if hydrated_clean:
            notes.append(hydrated_clean)
        if not notes:
            return stable_sys, messages, True
        context_block = TURN_CONTEXT_HEADER + "\n" + "\n\n".join(notes)
        out_msgs = list(messages or [])
        # Attach to the newest user message to preserve strict role alternation.
        attached = False
        for i in range(len(out_msgs) - 1, -1, -1):
            m = out_msgs[i]
            if getattr(m, "role", "") == "user":
                base_text = str(getattr(m, "content", "") or "")
                combined = f"{base_text}\n\n{context_block}" if base_text else context_block
                try:
                    out_msgs[i] = dataclasses.replace(m, content=combined)
                except Exception:  # noqa: BLE001 — non-dataclass test double
                    from ..providers.adapters.base import LLMMessage

                    out_msgs[i] = LLMMessage(
                        role="user",
                        content=combined,
                        images=list(getattr(m, "images", None) or []),
                    )
                attached = True
                break
        if not attached:
            from ..providers.adapters.base import LLMMessage

            out_msgs.append(LLMMessage(role="user", content=context_block))
        return stable_sys, out_msgs, True
    except Exception:  # noqa: BLE001 — optimization never breaks a turn
        return system, messages, False


__all__ = [
    "TURN_CONTEXT_HEADER",
    "clear_session_maps",
    "compute_map_delta",
    "stabilize_local_coding_prompt",
    "static_prefix_digest",
]
