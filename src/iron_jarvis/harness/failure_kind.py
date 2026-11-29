"""WHOSE failure a refused or failed tool call is, and whether it was put right (v1.508.0).

The ledger of v1.500.2 counted every refused call the same way: an
``edit_file`` whose ``old`` text a model guessed, a probe a model sent on
purpose (``old: "PLACEHOLDER_TO_TRIGGER_ERROR_MESSAGE"``), ``git_read`` in a
folder with no git history, and a real fault in Iron Jarvis's own code. The
"Copy as a fix request" report (``agents/fix_request``) then handed all of
them to the agent that fixes Iron Jarvis as defects. This module tells them
apart, from the call's own words — pure, deterministic, never raises:

* :data:`HARNESS` — Iron Jarvis's own code failed (a Python traceback from
  the app, an internal error). A defect to fix.
* :data:`MODEL` — the model called the tool wrong: text that is not in the
  file, an ambiguous match, an argument the tool does not take, a helper not
  on the team, a command in the wrong shell's words. A defect only when the
  model did NOT put it right (:func:`recovery`).
* :data:`ENVIRONMENT` — the PC or the folder is not what the call assumed: no
  git repository, a file another program holds, a program that is not
  installed. Not the tool's fault and not the model's.
* :data:`PROBE` — an intentional negative test: a placeholder meant to fail,
  or an edit that replaces text with one character to see whether it exists.
* :data:`POLICY` — a person's or a rule's decision (declined, not armed, low
  trust). Never a defect.
* :data:`COMMAND` — a command tool ran the command and the COMMAND said no
  (``exit 1``, the command's own time ran out). The tool worked; whatever
  the command printed (a failing test, a traceback from the program it ran,
  even one from Iron Jarvis's own code when the user works on it) is that
  program's answer, never a fault of the tool (problem reports, Phase 1).
* :data:`MISSING` — the tool does not support what was asked ("is not
  supported", "unsupported … type"): a missing ability, worth knowing about,
  but neither a crash nor the model's mistake (problem reports, Phase 1).
* :data:`UNKNOWN` — none of the above: the report keeps treating it as a
  likely defect (fail closed — a fault is never hidden by a guess).
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

HARNESS = "harness"
MODEL = "model"
ENVIRONMENT = "environment"
PROBE = "probe"
POLICY = "policy"
COMMAND = "command"
MISSING = "missing"
UNKNOWN = "unclassified"
KINDS = (HARNESS, MODEL, ENVIRONMENT, PROBE, POLICY, COMMAND, MISSING, UNKNOWN)
#: The kinds a "Find out why X keeps failing" count holds (problem reports,
#: Phase 1): a real fault, a missing ability, and a model's mistake nobody put
#: right (the caller checks that last part). Never an unclassified failure:
#: a guess is shown as a number, never made into a suggestion.
COUNTED = frozenset({HARNESS, MISSING, MODEL})

#: The tools that edit a file by quoting its text.
EDIT_TOOLS = frozenset({"edit_file", "multi_edit", "apply_patch", "notebook_edit"})
#: The tools that run a command line.
COMMAND_TOOLS = frozenset({"shell", "process_start", "bash", "run_command"})
#: The helper doors.
HELPER_TOOLS = frozenset({"delegate", "spawn_agent"})

_PROBE_WORDS = re.compile(
    r"(?:PLACEHOLDER|DOES_?NOT_?EXIST|NONEXISTENT|NON_EXISTENT|TRIGGER_?(?:THE_?)?ERROR|SHOULD_?FAIL"
    r"|INTENTIONAL(?:LY)?_?(?:FAIL|ERROR|MISSING)|NO_?SUCH_?TEXT|NOT_?IN_?(?:THE_?)?FILE)",
    re.IGNORECASE,
)
_POLICY = re.compile(
    r"permission denied by|denied by policy|rejected by user|you declined|declined this call"
    r"|\bnot armed\b|low trust|needs your ok|stopped by (?:you|the user)|emergency stop is on"
    r"|the approval request timed out|suspected embedded imperative"
    r"|the run was cancelled while the tool was running",
    re.IGNORECASE,
)
_ENVIRONMENT = re.compile(
    r"not in a git repository|not a git repository"
    r"|device or resource busy|being used by another process|resource temporarily unavailable"
    r"|is not recognized as an internal or external command|command not found"
    r"|no space left on device|docker (?:is )?unavailable|network is unreachable"
    r"|could not resolve host|connection refused"
    r"|ReadTimeout|ConnectTimeout|the read operation timed out|the connection to your own endpoint drop",
    re.IGNORECASE,
)
#: A model's mistakes, ONE ROW PER SHAPE: ``(shape id, pattern)``. The id is
#: what a problem report carries (problem reports, Phase 2b): a name written
#: here, never the error's own text, so nothing a user, a page or an
#: extension wrote can reach a report. An id is never renamed without an
#: alias (``docs/report-aliases.json``; ``tests/fixtures/shape_ids.json``
#: holds the shipped ids). Order matters only for which id a text gets.
MODEL_SHAPES: tuple[tuple[str, str], ...] = (
    ("old_not_found", r"`old` text was not found"),
    ("old_ambiguous", r"`old` text occurs \d+ times"),
    ("old_empty", r"`old` is empty"),
    ("old_same_as_new", r"`old` and `new` are the same"),
    ("edits_not_run", r"^NOT RUN: the last \d+ edits"),
    ("helper_off_team", r"is not on this session's team"),
    ("unknown_agent", r"^unknown agent"),
    ("wrong_shell_bash", r"This shell is Git for Windows' bash"),
    ("wrong_shell_cmd", r"This shell is Windows cmd\.exe"),
    ("outside_workspace", r"escapes the session workspace|is outside the"),
    ("cwd_not_in_workspace", r"is not a folder in the session's workspace"),
    ("argument_missing", r"is required|missing required"),
    ("argument_unexpected", r"unexpected keyword"),
    ("argument_invalid", r"not a valid|invalid (?:argument|value|json)|^`\w+` (?:is|must be) "),
    ("repeated_failure", r"has already failed \d+ times|repeated-failure breaker"),
    ("syntax_error", r"SyntaxError"),
    ("no_such_file", r"no such file or directory|does not exist|\bno such file: |\bno such file or folder: "),
    ("no_such_folder", r"^not a folder: |^no such directory"),
    ("folder_not_file", r"is a DIRECTORY, not a file"),
    ("patch_did_not_apply", r"^apply_patch verification failed"),
    ("stale_snapshot", r"^STALE_SNAPSHOT:"),
    ("plan_step_state", r"exactly one step must be in_progress"),
    ("bad_regex", r"^bad regex: "),
)
_MODEL = re.compile("|".join(p for _i, p in MODEL_SHAPES), re.IGNORECASE | re.MULTILINE)
_MODEL_EACH = tuple((i, re.compile(p, re.IGNORECASE | re.MULTILINE)) for i, p in MODEL_SHAPES)
#: A Python traceback FROM IRON JARVIS (a frame in its own package). A
#: traceback whose frames are the model's own script (``<repl>``) is the
#: model's code failing.
_APP_TRACE = re.compile(r'File "[^"\n]*iron_jarvis[\\/][^"\n]*", line \d+', re.IGNORECASE)
_REPL_FRAME = re.compile(r'File "<repl>', re.IGNORECASE)
#: A command tool's own result line: the command RAN and ended with a
#: non-zero code, or its own time ran out (``sandbox`` / ``tools/shell``).
_COMMAND_RESULT = re.compile(
    r"\Aexit -?[1-9]\d*\b|\Acommand timed out\b|\Ashell did not finish within \d+",
    re.IGNORECASE,
)
#: Missing abilities, one row per shape, as :data:`MODEL_SHAPES`.
MISSING_SHAPES: tuple[tuple[str, str], ...] = (
    ("excel_function", r"\bfunction \w+ is not supported by the checker\b"),
    ("file_type", r"\bunsupported (?:binary file |image |target )?(?:type|format)\b"),
    ("option", r"\bis not supported\b|\bnot supported (?:by|here)\b"),
)
_MISSING = re.compile("|".join(p for _i, p in MISSING_SHAPES), re.IGNORECASE)
_MISSING_EACH = tuple((i, re.compile(p, re.IGNORECASE)) for i, p in MISSING_SHAPES)
#: The innermost Iron Jarvis frame of a traceback, and its last line's error
#: type (a class name: written in code, never the message after it).
_APP_FRAME = re.compile(r'File "[^"\n]*iron_jarvis[\\/]([^"\n]+?)\.py", line \d+', re.IGNORECASE)
_ERROR_TYPE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Exit|Interrupt|Warning))\b", re.MULTILINE)
_INTERNAL = re.compile(r"internal error|unexpected error in iron jarvis|this is a bug", re.IGNORECASE)


def _args(args: Any) -> dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str) and args.strip():
        try:
            got = json.loads(args)
        except (TypeError, ValueError):
            return {}
        return got if isinstance(got, dict) else {}
    return {}


def _edits(tool: str, a: dict[str, Any]) -> list[tuple[str, str]]:
    """``(old, new)`` of an edit call (one, or each of ``multi_edit``'s)."""
    if tool == "multi_edit" and isinstance(a.get("edits"), list):
        return [(str(e.get("old", e.get("old_string", ""))), str(e.get("new", e.get("new_string", ""))))
                for e in a["edits"] if isinstance(e, dict)]
    if "old" in a or "old_string" in a:
        return [(str(a.get("old", a.get("old_string", ""))), str(a.get("new", a.get("new_string", ""))))]
    return []


def is_probe(tool: str, args: Any) -> bool:
    """An intentional negative test: placeholder words in the text or path a
    call names, or an edit that swaps text for a single character (a model
    checking whether the text is there). Pure."""
    tool = str(tool or "")
    a = _args(args)
    if tool in EDIT_TOOLS:
        for old, new in _edits(tool, a):
            if _PROBE_WORDS.search(old):
                return True
            # The ledger's probes swapped real-looking text for "x" / "  x"
            # (and restored it after). An edit that DELETES text (new "")
            # is ordinary work, never a probe.
            if len(old.strip()) > 1 and new.strip().lower() == "x":
                return True
    for key in ("path", "file_path", "pattern"):
        if isinstance(a.get(key), str) and _PROBE_WORDS.search(a[key]):
            return True
    return False


def classify(tool: str, args: Any, error: Any, data: Any = None) -> str:
    """The :data:`KINDS` word for ONE failed call. Pure, never raises."""
    try:
        tool = str(tool or "")
        text = str(error or "")
        d = data if isinstance(data, dict) else {}
        if _POLICY.search(text):
            return POLICY
        if is_probe(tool, args):
            return PROBE
        if d.get("not_a_repo"):
            return ENVIRONMENT
        # Before the traceback test: a command's output is that program's
        # answer, even a traceback from Iron Jarvis's own code (the owner
        # running its tests is the command saying no, never the tool).
        if tool in COMMAND_TOOLS and _COMMAND_RESULT.search(text.lstrip()):
            return COMMAND
        if _APP_TRACE.search(text) and not _REPL_FRAME.search(text):
            return HARNESS
        if _INTERNAL.search(text):
            return HARNESS
        if _ENVIRONMENT.search(text):
            return ENVIRONMENT
        if _MISSING.search(text):
            return MISSING
        if d.get("gated") or _MODEL.search(text) or _REPL_FRAME.search(text):
            return MODEL
    except Exception:  # noqa: BLE001
        return UNKNOWN
    return UNKNOWN


def shape_id(tool: str, args: Any, error: Any) -> str:
    """WHICH problem a failed call is, in words written in this file only
    (problem reports, Phase 2b), or "" when it is no reportable kind.

    * ``model.<id>`` / ``missing.<id>`` — the row of :data:`MODEL_SHAPES` /
      :data:`MISSING_SHAPES` that matched;
    * ``harness.<ErrorType>@<module>`` — a traceback's error CLASS and the
      innermost Iron Jarvis module it was raised in (``tools.web``); never
      the function, a line number or the message, which change or carry
      data; ``harness.internal`` for a named internal error with no trace.

    Pure, never raises. Nothing of the error's own text is returned."""
    try:
        kind = classify(tool, args, error)
        text = str(error or "")
        if kind == MODEL:
            for sid, rx in _MODEL_EACH:
                if rx.search(text):
                    return f"model.{sid}"
            return "model.other"  # matched only through ``gated`` or a <repl> frame
        if kind == MISSING:
            for sid, rx in _MISSING_EACH:
                if rx.search(text):
                    return f"missing.{sid}"
            return "missing.other"
        if kind == HARNESS:
            frames = _APP_FRAME.findall(text)
            types = _ERROR_TYPE.findall(text)
            if frames:
                module = re.sub(r"[\\/]+", ".", frames[-1]).strip(".")
                module = re.sub(r"[^A-Za-z0-9_.]", "", module)[:80] or "unknown"
                etype = types[-1][:60] if types else "Error"
                return f"harness.{etype}@{module}"
            return "harness.internal"
    except Exception:  # noqa: BLE001
        return ""
    return ""


def target_of(tool: str, args: Any) -> str:
    """What a call acts ON, for "the same thing again": the file for a file
    tool, the program for a command, the helper for a hand-off, "git" for
    git_read. "" when nothing names it. Pure."""
    tool = str(tool or "")
    a = _args(args)
    for key in ("path", "file_path", "notebook_path"):
        if isinstance(a.get(key), str) and a[key].strip():
            return a[key].strip().replace("\\", "/").lower()
    if tool in COMMAND_TOOLS and isinstance(a.get("command"), str):
        # The first program of the line that is not a `cd` or a VAR=value.
        for segment in re.split(r"&&|\|\||;|\|", a["command"]):
            words = [w for w in segment.strip().split() if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]
            if words and words[0] != "cd":
                return re.split(r"[\\/]", words[0].strip("\"'"))[-1].lower()
        return ""
    if tool in HELPER_TOOLS:
        for key in ("agent_type", "agent", "role"):
            if isinstance(a.get(key), str) and a[key].strip():
                return "helper"
    if tool == "git_read":
        return "git"
    return ""


def recovery(calls: Iterable[tuple[str, Any, bool, Any]]) -> dict[str, Any]:
    """Recovery over ONE session's calls in order — ``(tool, args, ok,
    error)`` each: how many failed, by kind, and how many of the MODEL's
    mistakes were put right by a later successful call of the same tool on
    the same target. Pure."""
    rows = list(calls)
    by_kind: dict[str, int] = {k: 0 for k in KINDS}
    mistakes = recovered = 0
    for i, (tool, args, ok, error) in enumerate(rows):
        if ok:
            continue
        kind = classify(tool, args, error)
        by_kind[kind] += 1
        if kind != MODEL:
            continue
        mistakes += 1
        target = target_of(tool, args)
        if any(t == tool and k and target_of(t, a) == target for t, a, k, _e in rows[i + 1:]):
            recovered += 1
    return {"failed": sum(by_kind.values()), "by_kind": by_kind, "model_mistakes": mistakes,
            "recovered": recovered, "unrecovered": mistakes - recovered}


__all__ = [
    "COMMAND", "COUNTED", "ENVIRONMENT", "HARNESS", "KINDS", "MISSING", "MISSING_SHAPES", "MODEL", "MODEL_SHAPES",
    "POLICY", "PROBE", "UNKNOWN", "shape_id",
    "classify", "is_probe", "recovery", "target_of",
]
