"""Stateful high-water-mark checkpoint compactor for local coding turns (v1.790.0, F2).

Stateless per-round trimming (``context/agent_window.plan_agent_transcript``
with ``STALE_TOOL_BLOCKS = 2``) rewrites older tool outputs on every round,
invalidating a local server's KV cache on every single step.

:class:`CheckpointCompactor` preserves KV-cache prefix stability for local
coding turns:
  * Leaves earlier messages **byte-identical** while total prompt demand
    (``system`` + tool schemas + messages) stays at or below **78%** of the
    available budget;
  * When demand exceeds **78%**, compacts **once** down to **~45%** by
    replacing older complete tool-round blocks with a deterministic,
    machine-generated conversation checkpoint containing:
      - ``Active Plan`` (latest ``plan_update`` state),
      - ``Modified Files`` (files created/edited/patched so far),
      - ``Last Checker/Test Error`` (most recent failing check/test/tool error);
  * Keeps the checkpoint as conversation message(s) — **never mutating
    ``system``** — and preserves strict role alternation and assistant/tool
    pairing;
  * Leaves the newly compacted prefix untouched on subsequent rounds until
    total demand reaches 78% again.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..context.budget import estimate_tokens
from ..providers.adapters.base import LLMMessage

#: Compact when total demand exceeds this fraction of available budget.
HIGH_WATER_RATIO = 0.78
#: Target demand after a compaction pass (leaves wide headroom for KV reuse).
TARGET_RATIO = 0.45
#: Maximum character size of the deterministic checkpoint summary.
MAX_CHECKPOINT_CHARS = 3_200
#: Maximum character excerpt for the last checker/test error.
MAX_ERROR_CHARS = 900

_MUTATING_FILE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "multi_edit",
        "apply_patch",
        "notebook_edit",
        "rename_file",
        # Dialect aliases
        "Write",
        "Edit",
        "MultiEdit",
        "edit",
        "write",
    }
)
_PLAN_TOOLS = frozenset({"plan_update", "TodoWrite", "update_plan"})
#: Tools whose output represents command / checker execution (eligible for
#: Last Checker/Test Error extraction — never read_file/grep/file_outline).
_EXEC_ERROR_TOOLS = frozenset({
    "shell",
    "Bash",
    "exec_command",
    "run_shell_command",
    "process_start",
    "process_read",
    "run_code",
    "code_run",
    "repl",
})
_CHECK_FAIL_RE = re.compile(
    r"(?:Check[^\n]*failed|SyntaxError|FAILED|Traceback \(most recent call last\)|error:|error\[E\d+\])",
    re.IGNORECASE,
)


def _msg_tokens(msg: Any, ratio: float | None = None) -> int:
    """Rough token estimate for one LLMMessage (content + tool_calls)."""
    total = estimate_tokens(str(getattr(msg, "content", "") or ""), ratio) + 6
    calls = getattr(msg, "tool_calls", None) or []
    for tc in calls:
        total += estimate_tokens(str(getattr(tc, "name", "") or ""), ratio)
        try:
            args_str = json.dumps(getattr(tc, "arguments", {}) or {}, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            args_str = str(getattr(tc, "arguments", ""))
        total += estimate_tokens(args_str, ratio) + 8
    return total


def _group_blocks(messages: list[Any]) -> list[list[Any]]:
    """Group messages into atomic blocks so an assistant tool_use turn is
    NEVER separated from its matching ``role='tool'`` results."""
    blocks: list[list[Any]] = []
    i = 0
    n = len(messages)
    while i < n:
        m = messages[i]
        role = getattr(m, "role", "")
        if role == "assistant":
            blk = [m]
            i += 1
            while i < n and getattr(messages[i], "role", "") == "tool":
                blk.append(messages[i])
                i += 1
            blocks.append(blk)
        else:
            blocks.append([m])
            i += 1
    return blocks


def _extract_paths_from_call(name: str, args: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    if not isinstance(args, dict):
        return paths
    for key in ("path", "file_path", "target", "new_path", "notebook_path"):
        v = args.get(key)
        if isinstance(v, str) and v.strip():
            paths.append(v.strip())
    if name == "apply_patch":
        patch_text = str(args.get("patch") or args.get("input") or "")
        for m in re.finditer(r"^\*\*\* (?:Add|Update|Delete) File:\s*(.+?)\s*$", patch_text, re.M):
            p = m.group(1).strip()
            if p:
                paths.append(p)
    return paths


def _format_plan(args: dict[str, Any]) -> str:
    raw = args.get("plan")
    if raw is None:
        raw = args.get("todos")
    if not isinstance(raw, list) or not raw:
        return ""
    marks = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}
    lines: list[str] = []
    for item in raw[:20]:
        if not isinstance(item, dict):
            continue
        step = str(item.get("step") or item.get("content") or "").strip()
        if not step:
            continue
        st = str(item.get("status") or "pending").strip().lower()
        lines.append(f"- {marks.get(st, '[ ]')} {step}")
    return "\n".join(lines)


def _extract_error_excerpt(content: str) -> str:
    text = str(content or "").strip()
    if not text:
        return ""
    if len(text) <= MAX_ERROR_CHARS:
        return text
    # Prefer the tail where pytest/compiler summaries land, plus leading line.
    head = text[:220].rstrip()
    tail = text[-(MAX_ERROR_CHARS - 250) :].lstrip()
    return f"{head}\n...\n{tail}"


def _is_edit_check_failure(content: str) -> bool:
    """True when an edit tool's result carries an explicit error or failed
    post-edit ``Check:`` line (never a normal ``Check: the file parses.``)."""
    text = str(content or "").strip()
    if not text:
        return False
    if text.startswith(("ERROR:", "Error:")):
        return True
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("Check:") and s != "Check: the file parses.":
            return True
    return False


def build_checkpoint_text(covered_messages: list[Any], *, prior_text: str = "") -> str:
    """Build a deterministic, machine-generated checkpoint summarizing
    ``covered_messages``: Active Plan, Modified Files, and Last Checker/Test
    Error. Pure; never calls a model; never raises."""
    active_plan = ""
    modified_files: list[str] = []
    seen_files: set[str] = set()
    read_files: list[str] = []
    seen_reads: set[str] = set()
    last_error = ""
    saw_error_update = False
    tool_rounds = 0

    # Seed prior modified files in original chronological order first so
    # subsequent compactions never reverse earlier edit history.
    if prior_text:
        m_mod = re.search(
            r"### Modified Files\n(.*?)(?=\n### |\Z)", prior_text, re.DOTALL
        )
        if m_mod:
            for ln in m_mod.group(1).splitlines():
                p = ln.strip().lstrip("- ").strip()
                if p and p != "(none)" and p not in seen_files:
                    seen_files.add(p)
                    modified_files.append(p)

    # Map tool_call_id -> (name, args) to pair tool results with their calls.
    call_info: dict[str, tuple[str, dict[str, Any]]] = {}

    for m in covered_messages:
        role = getattr(m, "role", "")
        if role == "assistant":
            calls = getattr(m, "tool_calls", None) or []
            if calls:
                tool_rounds += 1
            for tc in calls:
                cid = str(getattr(tc, "id", "") or "")
                name = str(getattr(tc, "name", "") or "")
                args = getattr(tc, "arguments", None)
                args_d = args if isinstance(args, dict) else {}
                if cid:
                    call_info[cid] = (name, args_d)
                if name in _PLAN_TOOLS:
                    plan_txt = _format_plan(args_d)
                    if plan_txt:
                        active_plan = plan_txt
                elif name in _MUTATING_FILE_TOOLS:
                    for p in _extract_paths_from_call(name, args_d):
                        if p not in seen_files:
                            seen_files.add(p)
                            modified_files.append(p)
                elif name in ("read_file", "Read", "file_outline"):
                    p = args_d.get("path") or args_d.get("file_path")
                    if isinstance(p, str) and p.strip() and p.strip() not in seen_reads:
                        seen_reads.add(p.strip())
                        read_files.append(p.strip())
        elif role == "tool":
            content = str(getattr(m, "content", "") or "")
            cid = str(getattr(m, "tool_call_id", "") or "")
            name, _args = call_info.get(cid, (str(getattr(m, "name", "") or ""), {}))
            if name in _EXEC_ERROR_TOOLS:
                low = content.lower()
                is_err = (
                    content.startswith(("ERROR:", "Error:"))
                    or ("exit code " in low and "exit code 0" not in low)
                    or bool(_CHECK_FAIL_RE.search(content))
                )
                if is_err:
                    last_error = f"[{name or 'tool'}]\n{_extract_error_excerpt(content)}"
                    saw_error_update = True
                elif "exit code 0" in low:
                    # A later clean shell/test run clears an older failure note.
                    last_error = ""
                    saw_error_update = True
            elif name in _MUTATING_FILE_TOOLS and _is_edit_check_failure(content):
                last_error = f"[{name}]\n{_extract_error_excerpt(content)}"
                saw_error_update = True

    # Preserve prior active plan and last checker/test error across compactions
    # unless superseded or cleared in the newly covered window.
    if prior_text and not active_plan:
        m_plan = re.search(
            r"### Active Plan\n(.*?)(?=\n### |\Z)", prior_text, re.DOTALL
        )
        if m_plan and m_plan.group(1).strip() != "(none recorded)":
            active_plan = m_plan.group(1).strip()
    if prior_text and not saw_error_update:
        m_err = re.search(
            r"### Last Checker/Test Error\n(.*?)(?=\n### |\Z)", prior_text, re.DOTALL
        )
        if m_err and m_err.group(1).strip() != "(none)":
            last_error = m_err.group(1).strip()

    sections = [
        f"[Compacted Checkpoint — summarized {len(covered_messages)} earlier message(s) "
        f"across {tool_rounds} tool round(s)]",
        "### Active Plan\n" + (active_plan or "(none recorded)"),
        "### Modified Files\n"
        + ("\n".join(f"- {p}" for p in modified_files[:40]) if modified_files else "(none)"),
        "### Last Checker/Test Error\n" + (last_error or "(none)"),
    ]
    if read_files:
        shown = ", ".join(read_files[:20])
        extra = f" (+{len(read_files) - 20} more)" if len(read_files) > 20 else ""
        sections.append(f"### Files Already Inspected\n{shown}{extra}")
    out = "\n\n".join(sections)
    if len(out) > MAX_CHECKPOINT_CHARS:
        out = out[: MAX_CHECKPOINT_CHARS - 20].rstrip() + "\n...(truncated)"
    return out


class CheckpointCompactor:
    """Stateful high-water-mark checkpoint compactor for one local coding turn.

    Holds the current compaction watermark (``covered_count`` + ``checkpoint_text``)
    across rounds of a single turn so earlier messages stay byte-identical for
    KV-cache reuse until total prompt demand crosses :data:`HIGH_WATER_RATIO`.
    """

    def __init__(
        self,
        *,
        high_water: float = HIGH_WATER_RATIO,
        target_ratio: float = TARGET_RATIO,
    ) -> None:
        self.high_water = float(high_water)
        self.target_ratio = float(target_ratio)
        self.covered_count: int = 0
        self.checkpoint_text: str = ""
        self.compactions: int = 0

    def _assemble(self, msgs: list[Any], head: int) -> list[Any]:
        """Build the current message view without mutating ``msgs`` or ``system``."""
        if not self.checkpoint_text or self.covered_count <= 0 or head <= 0:
            return list(msgs)
        prefix = list(msgs[:head])
        tail = list(msgs[head + self.covered_count :])
        # Preserve strict role alternation after `prefix` (which ends on `user`):
        # - if `tail` starts with `assistant`, place (assistant checkpoint, user continue)
        # - if `tail` starts with `user` or is empty, place (assistant checkpoint,)
        checkpoint_msgs: list[Any] = [
            LLMMessage(role="assistant", content=self.checkpoint_text)
        ]
        if tail and getattr(tail[0], "role", "") == "assistant":
            checkpoint_msgs.append(
                LLMMessage(
                    role="user",
                    content="Continue from the checkpoint above.",
                )
            )
        return [*prefix, *checkpoint_msgs, *tail]

    def fit(
        self,
        msgs: list[Any],
        system: str,
        *,
        head: int,
        budget_tokens: int,
        fixed_tokens: int = 0,
        ratio: float | None = None,
    ) -> tuple[list[Any], bool]:
        """Return ``(messages_to_send, compacted_this_round)``.

        * ``budget_tokens`` is the available prompt token budget
          (``window - output_reserve``).
        * ``fixed_tokens`` is tool-schema overhead (counted against
          ``budget_tokens`` alongside ``system`` and ``messages``).
        * Never mutates ``system`` or ``msgs``.
        """
        if head <= 0 or head >= len(msgs) or budget_tokens <= 0:
            return list(msgs), False

        fixed = max(0, int(fixed_tokens))
        sys_tokens = estimate_tokens(system or "", ratio)
        active = self._assemble(msgs, head)
        active_tokens = sys_tokens + sum(_msg_tokens(m, ratio) for m in active)

        # Trigger when TOTAL demand (`fixed_tokens + active_tokens`) crosses 78%
        # of `budget_tokens`, and compact down to ~45% of `budget_tokens`.
        high_limit = max(256, int(budget_tokens * self.high_water) - fixed)
        if active_tokens <= high_limit:
            return active, False

        target_active = max(128, int(budget_tokens * self.target_ratio) - fixed)
        prefix = list(msgs[:head])
        prefix_tokens = sys_tokens + sum(_msg_tokens(m, ratio) for m in prefix)
        turn_msgs = list(msgs[head:])
        uncovered = turn_msgs[self.covered_count :]
        blocks = _group_blocks(uncovered)
        if len(blocks) <= 1:
            # Only 1 atomic uncovered block exists — cannot compact further without
            # losing the active round; leave as-is for hard-overflow fallback.
            return active, False

        # Walk backward from newest uncovered block, keeping recent blocks while
        # staying under target_active (always keeping at least the newest block
        # and covering at least 1 newly uncovered block so split > covered_count).
        block_costs = [sum(_msg_tokens(m, ratio) for m in blk) for blk in blocks]
        checkpoint_est = max(200, estimate_tokens(self.checkpoint_text or "", ratio) + 120)
        kept_blocks_count = 1
        kept_tokens = block_costs[-1]
        for idx in range(len(blocks) - 2, 0, -1):
            if prefix_tokens + checkpoint_est + kept_tokens + block_costs[idx] <= target_active:
                kept_tokens += block_costs[idx]
                kept_blocks_count += 1
            else:
                break

        cover_blocks = blocks[: len(blocks) - kept_blocks_count]
        delta_count = sum(len(blk) for blk in cover_blocks)
        if delta_count <= 0:
            return active, False
        new_covered = self.covered_count + delta_count

        # Summarize newly covered slice (combined with prior checkpoint if any).
        delta_slice = turn_msgs[self.covered_count : new_covered]
        self.checkpoint_text = build_checkpoint_text(
            delta_slice, prior_text=self.checkpoint_text
        )
        self.covered_count = new_covered
        self.compactions += 1
        return self._assemble(msgs, head), True


__all__ = [
    "CheckpointCompactor",
    "HIGH_WATER_RATIO",
    "MAX_CHECKPOINT_CHARS",
    "TARGET_RATIO",
    "build_checkpoint_text",
]
