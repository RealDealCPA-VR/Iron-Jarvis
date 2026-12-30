"""Stateful high-water-mark checkpoint compactor for local coding turns (v1.790.0 / v1.804.0).

Stateless per-round trimming (``context/agent_window.plan_agent_transcript``
with ``STALE_TOOL_BLOCKS = 2``) rewrites older tool outputs on every round,
invalidating a local server's KV cache on every single step.

:class:`CheckpointCompactor` preserves KV-cache prefix stability for local
coding turns:
  * Leaves earlier messages **byte-identical** while total prompt demand
    (``system`` + tool schemas + messages) stays at or below **78%** of the
    available budget (or optional ``soft_ceiling_tokens`` for ordinary
    tool-loop rounds on huge 256K-1M local models);
  * When demand exceeds **78%**, compacts **once** down to **~45%** by
    replacing older complete tool-round blocks with a deterministic,
    machine-generated conversation checkpoint containing:
      - ``Active Plan`` (latest ``plan_update`` state),
      - ``Modified Files`` (files created/edited/patched so far),
      - ``Last Checker/Test Error`` (most recent failing check/test/tool error),
      - ``Read Symbols & Files`` (file paths, read line ranges, and top-level
        ``def``/``class``/``function``/``interface`` headers extracted from
        compacted ``read_file``/``file_outline``/``symbol_info`` results);
  * Scales checkpoint and error budgets cleanly with ``window_tokens`` while
    staying byte-identical (``3_200`` / ``900``) for ``<= 65_536`` windows;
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

from ..context.budget import IMAGE_TOKENS, estimate_tokens
from ..providers.adapters.base import LLMMessage

#: Compact when total demand exceeds this fraction of available budget.
HIGH_WATER_RATIO = 0.78
#: Target demand after a compaction pass (leaves wide headroom for KV reuse).
TARGET_RATIO = 0.45
#: Maximum character size of the deterministic checkpoint summary (<= 65,536 windows).
MAX_CHECKPOINT_CHARS = 3_200
#: Maximum character excerpt for the last checker/test error (<= 65,536 windows).
MAX_ERROR_CHARS = 900
#: Window-scaled checkpoint and error limits for 128K-256K and >= 512K windows.
MAX_CHECKPOINT_CHARS_MEDIUM = 10_000
MAX_ERROR_CHARS_MEDIUM = 2_000
MAX_CHECKPOINT_CHARS_LARGE = 18_000
MAX_ERROR_CHARS_LARGE = 3_000
COMPACT_SMALL_WINDOW_MAX = 65_536
COMPACT_LARGE_WINDOW_MIN = 512_000
#: Recommended attention-speed soft ceiling for marathon loops on >= 256K local models.
SOFT_CEILING_DEFAULT_LARGE = 160_000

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
#: Read / symbol-inspection tools eligible for deterministic Read Symbols & Files pinning.
_READ_SYMBOL_TOOLS = frozenset({
    "read_file",
    "Read",
    "read",
    "read_files",
    "file_outline",
    "symbol_info",
})
_CHECK_FAIL_RE = re.compile(
    r"(?:Check[^\n]*failed|SyntaxError|FAILED|Traceback \(most recent call last\)|error:|error\[E\d+\])",
    re.IGNORECASE,
)
#: Numbered code line prefix emitted by read_file (`  42: code`, `42 | code`,
#: `42\tcode`, and hashline `    42:a3\tcode`).
_NUMBERED_LINE_RE = re.compile(
    r"^[ \t]*(\d{1,7})(?::[0-9a-fA-F]{2,4}\t|[ \t]*[:|][ \t]?|\t)(.*)$"
)
#: File-outline line (`L10-L45 class Cart`, `L12 def total(self)`, `L5 async function fetchData`).
_OUTLINE_LINE_RE = re.compile(
    r"^([ \t]*)L(\d+)(?:-L\d+)?[ \t]+"
    r"((?:async[ \t]+)?(?:def|class|function\*?|interface|type|enum|struct|trait|fn|func|impl)\b.{0,140})$"
)
#: Multi-file read_file section divider (`==> path/to/file.py <==`, `=== path ===`, `--- path ---`).
_MULTI_FILE_HEADER_RE = re.compile(
    r"^(?:===|---|==>)[ \t]+([^\n=<]+?)[ \t]+(?:===|---|<==)$"
)
#: File-outline header line (`src/cart.py (80 lines, 3 symbols):`).
_OUTLINE_HEADER_RE = re.compile(r"^([^\s()<>:]+?\.[A-Za-z0-9]{1,8})[ \t]+\(\d+[ \t]+lines\b")
#: `symbol_info` location line supporting real `render_symbol_report`
#: (`path.py:L42-L88 [function] def foo(...)`) as well as `path.py:42: def foo(...)`.
_SYMBOL_LOC_RE = re.compile(
    r"^(?:(?:[-*•]|\[[A-Za-z]+\])[ \t]+)?"
    r"([A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,8}):"
    r"(?:L(\d+)(?:-L(\d+))?|(\d+)(?:-(\d+))?)"
    r"(?::?[ \t]*(?:\[[A-Za-z_ ]+\][ \t]*)?(.*))?$"
)
#: Top-level code declarations (column 0 after optional line-number prefix).
_TOP_DECL_PATTERNS = (
    # Python: def / async def / class (trailing `:` optional for outline/symbol_info lines)
    re.compile(
        r"^((?:async[ \t]+)?def[ \t]+[A-Za-z_]\w*[ \t]*\([^)\n]{0,140}\)(?:[ \t]*->[ \t]*[^:\n]{1,60})?)(?:\s*:|\s*$)"
    ),
    re.compile(r"^(class[ \t]+[A-Za-z_]\w*(?:\([^)\n]{0,100}\))?)(?:\s*:|\s*$)"),
    # JS / TS: function / class / interface / type / enum / arrow const
    re.compile(
        r"^((?:export[ \t]+(?:default[ \t]+)?)?(?:declare[ \t]+)?(?:abstract[ \t]+)?(?:async[ \t]+)?"
        r"(?:function\*?|class|interface|type|enum)[ \t]+[A-Za-z_$][\w$]*(?:<[^>\n]{0,60}>)?"
        r"(?:[ \t]*\([^)\n]{0,120}\))?)"
    ),
    re.compile(
        r"^((?:export[ \t]+)?const[ \t]+[A-Za-z_$][\w$]*[ \t]*=[ \t]*(?:async[ \t]+)?\([^)\n]{0,100}\)[ \t]*=>)"
    ),
    # Rust: fn / struct / enum / trait / impl
    re.compile(
        r"^((?:pub(?:\([^)\n]{0,20}\))?[ \t]+)?(?:async[ \t]+)?(?:fn|struct|enum|trait|impl)[ \t]+"
        r"[A-Za-z_][\w:<>, \t]{0,80}(?:\([^)\n]{0,120}\))?)"
    ),
    # Go: func / type ... struct|interface
    re.compile(
        r"^(func[ \t]+(?:\([^)\n]{1,40}\)[ \t]+)?[A-Za-z_]\w*[ \t]*\([^)\n]{0,120}\))"
    ),
    re.compile(r"^(type[ \t]+[A-Za-z_]\w*[ \t]+(?:struct|interface))\b"),
)
_MAX_SYMBOL_HEADER_CHARS = 120


def checkpoint_limits(window_tokens: "int | None" = None) -> tuple[int, int]:
    """Return ``(max_checkpoint_chars, max_error_chars)`` scaled by window size.

    * ``None`` or ``<= 65_536``: ``(3_200, 900)`` — exact backwards compatibility.
    * ``65_536 < window < 512_000`` (128K-256K): ``(10_000, 2_000)``.
    * ``window >= 512_000`` (512K-1M): ``(18_000, 3_000)``.
    """
    if window_tokens is None:
        return MAX_CHECKPOINT_CHARS, MAX_ERROR_CHARS
    try:
        win = int(window_tokens)
    except (TypeError, ValueError):
        return MAX_CHECKPOINT_CHARS, MAX_ERROR_CHARS
    if win <= COMPACT_SMALL_WINDOW_MAX:
        return MAX_CHECKPOINT_CHARS, MAX_ERROR_CHARS
    if win >= COMPACT_LARGE_WINDOW_MIN:
        return MAX_CHECKPOINT_CHARS_LARGE, MAX_ERROR_CHARS_LARGE
    return MAX_CHECKPOINT_CHARS_MEDIUM, MAX_ERROR_CHARS_MEDIUM


def _symbol_caps_for_budget(max_checkpoint_chars: int) -> tuple[int, int]:
    """Return ``(max_files, max_symbols_per_file)`` for Read Symbols & Files."""
    if max_checkpoint_chars <= MAX_CHECKPOINT_CHARS:
        return 20, 8
    if max_checkpoint_chars <= MAX_CHECKPOINT_CHARS_MEDIUM:
        return 50, 16
    return 100, 24


def _msg_tokens(msg: Any, ratio: float | None = None) -> int:
    """Rough token estimate for one LLMMessage (content + images + tool_calls)."""
    is_dict = isinstance(msg, dict)
    content = msg.get("content") if is_dict else getattr(msg, "content", "")
    images = msg.get("images") if is_dict else getattr(msg, "images", None)
    calls = (msg.get("tool_calls") if is_dict else getattr(msg, "tool_calls", None)) or []

    total = 6
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                btype = block.get("type")
                if btype in ("image", "image_url", "input_image"):
                    total += IMAGE_TOKENS
                else:
                    text = block.get("text")
                    if text:
                        total += estimate_tokens(str(text), ratio)
            elif isinstance(block, str) and block:
                total += estimate_tokens(block, ratio)
    else:
        total += estimate_tokens(str(content or ""), ratio)

    if images:
        try:
            total += len(images) * IMAGE_TOKENS
        except TypeError:
            pass

    for tc in calls:
        tc_name = tc.get("name", "") if isinstance(tc, dict) else getattr(tc, "name", "")
        tc_args = tc.get("arguments", {}) if isinstance(tc, dict) else getattr(tc, "arguments", {})
        total += estimate_tokens(str(tc_name or ""), ratio)
        try:
            args_str = json.dumps(tc_args or {}, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            args_str = str(tc_args)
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


def _is_tool_loop_block(block: list[Any]) -> bool:
    """True when ``block`` is an ordinary tool-loop round (an assistant turn
    requesting tools and/or its ``role='tool'`` results — never a standalone
    user message or massive user attachment)."""
    if not block:
        return False
    first = block[0]
    if getattr(first, "role", "") != "assistant":
        return False
    if getattr(first, "tool_calls", None):
        return True
    return any(getattr(m, "role", "") == "tool" for m in block[1:])


def _extract_error_excerpt(content: str, max_chars: int = MAX_ERROR_CHARS) -> str:
    text = str(content or "").strip()
    if not text:
        return ""
    cap = max(200, int(max_chars or MAX_ERROR_CHARS))
    if len(text) <= cap:
        return text
    # Prefer the tail where pytest/compiler summaries land, plus leading line.
    head_len = 220 if cap == MAX_ERROR_CHARS else min(600, max(200, cap // 4))
    tail_len = max(100, cap - head_len - 30)
    head = text[:head_len].rstrip()
    tail = text[-tail_len:].lstrip()
    return f"{head}\n...\n{tail}"


def _clean_symbol_header(raw: str) -> str:
    s = " ".join(str(raw or "").split()).strip()
    if not s:
        return ""
    # Neutralize any embedded untrusted-fence delimiters without hiding text.
    s = s.replace("[UNTRUSTED", "(UNTRUSTED").replace("[END UNTRUSTED", "(END UNTRUSTED")
    if len(s) > _MAX_SYMBOL_HEADER_CHARS:
        s = s[: _MAX_SYMBOL_HEADER_CHARS - 1].rstrip() + "…"
    return s


def _match_symbol_header(code_line: str) -> str:
    """Extract a single top-level declaration header from ``code_line`` (or ``""``)."""
    if not code_line or len(code_line) > 400:
        return ""
    # Outline lines (may carry optional indent for class methods in file_outline)
    m_out = _OUTLINE_LINE_RE.match(code_line)
    if m_out:
        # Prefer top-level symbols; keep indented class methods only if compact.
        return _clean_symbol_header(m_out.group(3))
    # Only top-level declarations (column 0) from raw/numbered source lines so
    # inner helper closures and deeply nested lines don't pollute the checkpoint.
    if code_line[0] in (" ", "\t"):
        return ""
    for pat in _TOP_DECL_PATTERNS:
        m = pat.match(code_line)
        if m:
            return _clean_symbol_header(m.group(1))
    return ""


def _range_from_args(args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return ""
    start = args.get("offset")
    if start is None:
        start = args.get("start_line")
    end = args.get("end_line")
    limit = args.get("limit")
    try:
        s_i = int(start) if start is not None else None
    except (TypeError, ValueError):
        s_i = None
    try:
        e_i = int(end) if end is not None else None
    except (TypeError, ValueError):
        e_i = None
    try:
        l_i = int(limit) if limit is not None else None
    except (TypeError, ValueError):
        l_i = None
    if s_i is not None and s_i > 0:
        if e_i is not None and e_i >= s_i:
            return f"L{s_i}-L{e_i}"
        if l_i is not None and l_i > 0:
            return f"L{s_i}-L{s_i + l_i - 1}"
        return f"L{s_i}+"
    if l_i is not None and l_i > 0:
        return f"L1-L{l_i}"
    return ""


def _is_failed_read_result(stripped: str) -> bool:
    if not stripped:
        return True
    if stripped.startswith(("ERROR:", "Error:", "not armed:", "Refused:")):
        return True
    if stripped.startswith("[not read:") and "==>" not in stripped and "===" not in stripped:
        return True
    return False


def _extract_read_entries(
    tool_name: str,
    args: dict[str, Any],
    content: str,
) -> list[tuple[str, str, list[str]]]:
    """Deterministically parse ``(path, line_range, symbol_headers)`` entries
    from one ``read_file`` / ``file_outline`` / ``symbol_info`` tool result."""
    text = str(content or "")
    stripped = text.strip()
    if _is_failed_read_result(stripped):
        return []

    default_path = ""
    if isinstance(args, dict):
        p = args.get("path") or args.get("file_path")
        if isinstance(p, str) and p.strip():
            default_path = p.strip()
    arg_range = _range_from_args(args)
    if tool_name == "file_outline" and not arg_range:
        arg_range = "outline"

    # Accumulate per-file (min_line, max_line, symbols)
    order: list[str] = []
    per_file: dict[str, dict[str, Any]] = {}

    def _slot(path: str) -> dict[str, Any]:
        key = path.strip()
        if key not in per_file:
            order.append(key)
            per_file[key] = {"min_ln": None, "max_ln": None, "range": "", "syms": [], "seen": set()}
        return per_file[key]

    cur_path = default_path
    if cur_path:
        slot = _slot(cur_path)
        if arg_range:
            slot["range"] = arg_range

    for raw_line in text.splitlines():
        s_line = raw_line.strip()
        m_hdr = _MULTI_FILE_HEADER_RE.match(s_line)
        if m_hdr:
            cand = m_hdr.group(1).strip()
            if cand:
                # Defer `_slot(cur_path)` until a real body line is seen so a
                # subsequent `[not read: ...]` marker never leaves a ghost file.
                cur_path = cand
            continue
        if s_line.startswith("[not read:"):
            if cur_path and cur_path in per_file:
                info = per_file[cur_path]
                if not info["syms"] and info["min_ln"] is None:
                    per_file.pop(cur_path, None)
                    if cur_path in order:
                        order.remove(cur_path)
            cur_path = ""
            continue
        if not s_line:
            continue

        if tool_name == "file_outline" and not cur_path:
            m_oh = _OUTLINE_HEADER_RE.match(s_line)
            if m_oh:
                cur_path = m_oh.group(1).strip()
                slot = _slot(cur_path)
                if arg_range and not slot["range"]:
                    slot["range"] = arg_range
                continue

        # `symbol_info` lines:
        #   `src/iron_jarvis/harness/mode.py:L42-L88 [function] def plan_tools(...)`
        #   `src/calc.py:42: def divide(a, b)`
        if tool_name == "symbol_info":
            m_loc = _SYMBOL_LOC_RE.match(s_line)
            if m_loc:
                loc_path = m_loc.group(1).strip()
                ln_start = int(m_loc.group(2) or m_loc.group(4))
                ln_end_s = m_loc.group(3) or m_loc.group(5)
                ln_end = int(ln_end_s) if ln_end_s else ln_start
                rest = (m_loc.group(6) or "").strip()
                slot = _slot(loc_path)
                slot["min_ln"] = ln_start if slot["min_ln"] is None else min(slot["min_ln"], ln_start)
                slot["max_ln"] = ln_end if slot["max_ln"] is None else max(slot["max_ln"], ln_end)
                sig = _match_symbol_header(rest)
                if sig and sig not in slot["seen"]:
                    slot["seen"].add(sig)
                    slot["syms"].append(sig)
                cur_path = loc_path
                continue
            # Never emit a bare symbol query as a fake filename in symbol_info.
            if not cur_path:
                continue

        # Numbered lines from read_file (`  42: def foo():`, `    42:a3\tdef foo():`)
        code_line = raw_line
        line_no: int | None = None
        m_num = _NUMBERED_LINE_RE.match(raw_line)
        if m_num:
            line_no = int(m_num.group(1))
            code_line = m_num.group(2)

        if not cur_path:
            continue
        slot = _slot(cur_path)
        if line_no is not None:
            slot["min_ln"] = line_no if slot["min_ln"] is None else min(slot["min_ln"], line_no)
            slot["max_ln"] = line_no if slot["max_ln"] is None else max(slot["max_ln"], line_no)
        sig = _match_symbol_header(code_line)
        if sig and sig not in slot["seen"]:
            slot["seen"].add(sig)
            slot["syms"].append(sig)

    out: list[tuple[str, str, list[str]]] = []
    for path in order:
        info = per_file[path]
        rng = info["range"]
        if not rng and info["min_ln"] is not None and info["max_ln"] is not None:
            rng = f"L{info['min_ln']}" if info["min_ln"] == info["max_ln"] else f"L{info['min_ln']}-L{info['max_ln']}"
        out.append((path, rng, info["syms"]))
    return out


def _seed_prior_reads(
    prior_text: str,
    read_order: list[str],
    read_records: dict[str, dict[str, Any]],
) -> None:
    """Absorb ``### Read Symbols & Files`` from a prior checkpoint without losing
    earlier inspected files, ranges, or signatures across re-compactions."""
    if not prior_text:
        return
    m_sec = re.search(
        r"### Read Symbols & Files\n(.*?)(?=\n### |\Z)", prior_text, re.DOTALL
    )
    if not m_sec:
        return
    for raw_ln in m_sec.group(1).splitlines():
        ln = raw_ln.strip()
        if not ln or ln == "(none)" or ln.startswith("- ..."):
            continue
        if ln.startswith("- "):
            ln = ln[2:].strip()
        # Parse `<path> [(<ranges>)][: <sym1>; <sym2>]`
        syms: list[str] = []
        if ": " in ln:
            head_part, sym_part = ln.split(": ", 1)
            syms = [s.strip() for s in sym_part.split(";") if s.strip()]
        else:
            head_part = ln
        ranges: list[str] = []
        m_rng = re.match(r"^(.+?)\s+\(([^()]+)\)$", head_part.strip())
        if m_rng:
            path = m_rng.group(1).strip()
            ranges = [r.strip() for r in m_rng.group(2).split(",") if r.strip()]
        else:
            path = head_part.strip()
        if not path:
            continue
        rec = read_records.get(path)
        if rec is None:
            read_order.append(path)
            rec = {"ranges": [], "syms": [], "seen_syms": set()}
            read_records[path] = rec
        for r in ranges:
            if r and r not in rec["ranges"]:
                rec["ranges"].append(r)
        for s in syms:
            if s and s not in rec["seen_syms"]:
                rec["seen_syms"].add(s)
                rec["syms"].append(s)


def _format_read_symbols_section(
    read_order: list[str],
    read_records: dict[str, dict[str, Any]],
    *,
    max_files: int,
    max_syms_per_file: int,
    char_budget: int,
) -> str:
    """Format the 4th deterministic section ``### Read Symbols & Files`` strictly
    within ``char_budget`` characters (``<= 0`` returns ``""``; never clips
    Active Plan / Modified Files / Last Error)."""
    if char_budget <= 0:
        return ""
    heading = "### Read Symbols & Files"
    if not read_order:
        empty_sec = f"{heading}\n(none)"
        return empty_sec if len(empty_sec) <= char_budget else ""
    if len(heading) >= char_budget:
        return ""
    lines = [heading]
    used = len(heading)
    shown_files = 0
    total_files = len(read_order)
    for path in read_order[:max_files]:
        rec = read_records[path]
        rng_txt = f" ({', '.join(rec['ranges'][:4])})" if rec["ranges"] else ""
        syms = rec["syms"][:max_syms_per_file]
        sym_txt = f": {'; '.join(syms)}" if syms else ""
        entry = f"- {path}{rng_txt}{sym_txt}"
        if used + 1 + len(entry) > char_budget:
            # Try file+range alone if symbols pushed it over budget.
            short_entry = f"- {path}{rng_txt}"
            if used + 1 + len(short_entry) <= char_budget:
                entry = short_entry
            else:
                break
        lines.append(entry)
        used += 1 + len(entry)
        shown_files += 1
    omitted = total_files - shown_files
    if omitted > 0:
        more_line = f"- ... (+{omitted} more file{'s' if omitted != 1 else ''})"
        if used + 1 + len(more_line) <= char_budget:
            lines.append(more_line)
    # Never emit a dangling heading with zero content if nothing fit.
    if len(lines) <= 1:
        return ""
    return "\n".join(lines)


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


def build_checkpoint_text(
    covered_messages: list[Any],
    *,
    prior_text: str = "",
    window_tokens: "int | None" = None,
    max_checkpoint_chars: "int | None" = None,
    max_error_chars: "int | None" = None,
) -> str:
    """Build a deterministic, machine-generated checkpoint summarizing
    ``covered_messages``: Active Plan, Modified Files, Last Checker/Test
    Error, and Read Symbols & Files. Pure; never calls a model; never raises."""
    scaled_cp, scaled_err = checkpoint_limits(window_tokens)
    cp_cap = int(scaled_cp if max_checkpoint_chars is None else max_checkpoint_chars)
    err_cap = int(scaled_err if max_error_chars is None else max_error_chars)
    max_read_files, max_syms_per_file = _symbol_caps_for_budget(cp_cap)

    active_plan = ""
    modified_files: list[str] = []
    seen_files: set[str] = set()
    read_order: list[str] = []
    read_records: dict[str, dict[str, Any]] = {}
    last_error = ""
    saw_error_update = False
    tool_rounds = 0

    def _merge_read(path: str, rng: str = "", syms: "list[str] | None" = None) -> None:
        key = str(path or "").strip()
        if not key:
            return
        rec = read_records.get(key)
        if rec is None:
            read_order.append(key)
            rec = {"ranges": [], "syms": [], "seen_syms": set()}
            read_records[key] = rec
        if rng and rng not in rec["ranges"]:
            rec["ranges"].append(rng)
        for s in syms or ():
            if s and s not in rec["seen_syms"]:
                rec["seen_syms"].add(s)
                rec["syms"].append(s)

    # Seed prior modified files and read symbols in original chronological
    # order first so subsequent compactions never lose earlier history.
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
        _seed_prior_reads(prior_text, read_order, read_records)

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
        elif role == "tool":
            content = str(getattr(m, "content", "") or "")
            cid = str(getattr(m, "tool_call_id", "") or "")
            name, args_d = call_info.get(cid, (str(getattr(m, "name", "") or ""), {}))
            if name in _EXEC_ERROR_TOOLS:
                low = content.lower()
                is_err = (
                    content.startswith(("ERROR:", "Error:"))
                    or ("exit code " in low and "exit code 0" not in low)
                    or bool(_CHECK_FAIL_RE.search(content))
                )
                if is_err:
                    last_error = f"[{name or 'tool'}]\n{_extract_error_excerpt(content, err_cap)}"
                    saw_error_update = True
                elif "exit code 0" in low:
                    # A later clean shell/test run clears an older failure note.
                    last_error = ""
                    saw_error_update = True
            elif name in _MUTATING_FILE_TOOLS and _is_edit_check_failure(content):
                last_error = f"[{name}]\n{_extract_error_excerpt(content, err_cap)}"
                saw_error_update = True
            elif name in _READ_SYMBOL_TOOLS:
                for r_path, r_rng, r_syms in _extract_read_entries(name, args_d, content):
                    _merge_read(r_path, r_rng, r_syms)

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

    mod_limit = 40 if cp_cap <= MAX_CHECKPOINT_CHARS else (80 if cp_cap <= MAX_CHECKPOINT_CHARS_MEDIUM else 120)
    core_sections = [
        f"[Compacted Checkpoint — summarized {len(covered_messages)} earlier message(s) "
        f"across {tool_rounds} tool round(s)]",
        "### Active Plan\n" + (active_plan or "(none recorded)"),
        "### Modified Files\n"
        + ("\n".join(f"- {p}" for p in modified_files[:mod_limit]) if modified_files else "(none)"),
        "### Last Checker/Test Error\n" + (last_error or "(none)"),
    ]
    core = "\n\n".join(core_sections)
    remaining_for_reads = cp_cap - len(core) - 2
    read_section = (
        _format_read_symbols_section(
            read_order,
            read_records,
            max_files=max_read_files,
            max_syms_per_file=max_syms_per_file,
            char_budget=remaining_for_reads,
        )
        if remaining_for_reads > 0
        else ""
    )
    if read_section and len(core) + 2 + len(read_section) <= cp_cap:
        out = core + "\n\n" + read_section
    else:
        out = core
    if len(out) > cp_cap:
        out = out[: max(20, cp_cap - 20)].rstrip() + "\n...(truncated)"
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
        window_tokens: "int | None" = None,
        soft_ceiling_tokens: "int | None" = None,
    ) -> None:
        self.high_water = float(high_water)
        self.target_ratio = float(target_ratio)
        self.window_tokens: "int | None" = (
            int(window_tokens) if window_tokens is not None else None
        )
        self.soft_ceiling_tokens: "int | None" = (
            int(soft_ceiling_tokens) if soft_ceiling_tokens is not None else None
        )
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
        window_tokens: "int | None" = None,
        soft_ceiling_tokens: "int | None" = None,
    ) -> tuple[list[Any], bool]:
        """Return ``(messages_to_send, compacted_this_round)``.

        * ``budget_tokens`` is the available prompt token budget
          (``window - output_reserve``).
        * ``fixed_tokens`` is tool-schema overhead (counted against
          ``budget_tokens`` alongside ``system`` and ``messages``).
        * ``window_tokens`` scales the checkpoint summary and error excerpt
          budgets (defaults to ``self.window_tokens``, falling back to
          ``budget_tokens`` so ``<= 65_536`` stays byte-identical).
        * ``soft_ceiling_tokens`` (default ``None``): optional attention-speed
          soft cap for marathon local tool loops on huge (256K-1M) models.
          Computes the high-water trigger against
          ``min(budget_tokens, soft_ceiling_tokens)`` ONLY when the covered
          blocks are ordinary tool-loop rounds — never truncating or thrashing
          over a single massive user message/attachment.
        * Never mutates ``system`` or ``msgs``.
        """
        if head <= 0 or head >= len(msgs) or budget_tokens <= 0:
            return list(msgs), False

        fixed = max(0, int(fixed_tokens))
        sys_tokens = estimate_tokens(system or "", ratio)
        active = self._assemble(msgs, head)
        active_tokens = sys_tokens + sum(_msg_tokens(m, ratio) for m in active)
        prefix = list(msgs[:head])
        prefix_tokens = sys_tokens + sum(_msg_tokens(m, ratio) for m in prefix)

        hard_high = max(256, int(budget_tokens * self.high_water) - fixed)
        eff_soft = (
            soft_ceiling_tokens
            if soft_ceiling_tokens is not None
            else self.soft_ceiling_tokens
        )

        use_soft = False
        if active_tokens > hard_high:
            target_active = max(128, int(budget_tokens * self.target_ratio) - fixed)
        elif eff_soft is not None and eff_soft > 0 and eff_soft < budget_tokens:
            soft_high = max(256, int(eff_soft * self.high_water) - fixed)
            soft_target = max(128, int(eff_soft * self.target_ratio) - fixed)
            turn_tokens = max(0, active_tokens - prefix_tokens)
            # Only use absolute `active_tokens > soft_high -> soft_target` when
            # `prefix_tokens < soft_target` (so compaction actually restores
            # headroom below `soft_high` and never thrash-loops). When a large
            # user message / attachment pushes `prefix_tokens >= soft_target`,
            # key the soft ceiling off `turn_tokens > soft_high` with target
            # `prefix_tokens + soft_target` so the user input stays intact and
            # compaction still yields full KV-reuse headroom.
            if prefix_tokens < soft_target:
                if active_tokens > soft_high:
                    use_soft = True
                    target_active = soft_target
                else:
                    return active, False
            elif turn_tokens > soft_high:
                use_soft = True
                target_active = prefix_tokens + soft_target
            else:
                return active, False
        else:
            return active, False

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
        if use_soft:
            # Soft-ceiling compaction applies ONLY to ordinary tool-loop rounds
            # (never summarizing a massive user message/attachment block) and
            # only when covering them yields real token savings.
            if not all(_is_tool_loop_block(b) for b in cover_blocks):
                return active, False
            covered_cost = sum(block_costs[: len(cover_blocks)])
            if covered_cost <= checkpoint_est:
                return active, False

        delta_count = sum(len(blk) for blk in cover_blocks)
        if delta_count <= 0:
            return active, False
        new_covered = self.covered_count + delta_count

        eff_window = (
            window_tokens
            if window_tokens is not None
            else (self.window_tokens if self.window_tokens is not None else budget_tokens)
        )
        # Summarize newly covered slice (combined with prior checkpoint if any).
        delta_slice = turn_msgs[self.covered_count : new_covered]
        self.checkpoint_text = build_checkpoint_text(
            delta_slice,
            prior_text=self.checkpoint_text,
            window_tokens=eff_window,
        )
        self.covered_count = new_covered
        self.compactions += 1
        return self._assemble(msgs, head), True


__all__ = [
    "COMPACT_LARGE_WINDOW_MIN",
    "COMPACT_SMALL_WINDOW_MAX",
    "CheckpointCompactor",
    "HIGH_WATER_RATIO",
    "MAX_CHECKPOINT_CHARS",
    "MAX_CHECKPOINT_CHARS_LARGE",
    "MAX_CHECKPOINT_CHARS_MEDIUM",
    "MAX_ERROR_CHARS",
    "MAX_ERROR_CHARS_LARGE",
    "MAX_ERROR_CHARS_MEDIUM",
    "SOFT_CEILING_DEFAULT_LARGE",
    "TARGET_RATIO",
    "build_checkpoint_text",
    "checkpoint_limits",
]
