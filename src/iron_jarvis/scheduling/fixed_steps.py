"""A JOB YOU REPEAT CAN RUN WITH NO MODEL (the intelligence plan, release 11,
on top of next leaps 19-b).

19-b offers a schedule that asks a model to do a repeated task again each
time. When the record shows the three times were done in the SAME STEPS,
this module turns them into FIXED STEPS instead: a workflow of tool steps
(no model), with the one value that changed each time as a named input.

HOW "THE SAME STEPS" IS DECIDED (:func:`plan`, each rule pinned in
``tests/test_intel_11_fixed_steps.py``): the ledger rows of each time (the
calls that RAN and were not refused, in order; a rehearsal's rows are never
read) are the steps. They are the same when every time made the same number
of calls, to the same tools, in the same order, with the same argument
names. A time with an Undo in it is not the same (what it did was taken
back). Every tool must be in :data:`FIXED_TOOLS`: tools that never ask a
model and never reach the network (a file it reads must be a plain-text
kind, :data:`TEXT_KINDS`, so no scanned page can be sent to a model to be
read).

HOW THE INPUT IS FOUND: every argument that had the same value each time is
kept as it was. Arguments whose value DIFFERED must all be file paths that,
within one time, held one and the same file: that file is the ONE input,
``file``, asked in the owner's words as "Which file?". It is filled at each
run by code, never by a model: the NEWEST file of that kind in that folder
(:func:`resolve_inputs`), and only when each of the three times used the
file that was newest when it was asked for (:func:`newest_each_time`, read
from the disk). More than one thing that changed, a value that is not a
file, or files that were not the newest each time: no fixed steps, and
19-b's offer is made as before.

THE LEAK RULE (:func:`leak_problem`): the saved steps carry no value from
any one time's work that the others did not share (that value is the input,
and only its folder and kind are kept); a value the three times shared is
kept only when ALL of these hold:

* the three times were no client's work (the client wall's owner of each is
  "no client"): a client's job is never saved as fixed steps, so no client's
  folder, file name or figure reaches the Workflows page;
* release 10's checks pass on the steps' whole text: nothing the mask would
  change and no contact detail (``draft_check.secret_shaped``), nothing read
  as an instruction, and no client's name in ANY case
  (``draft_check.client_named_any_case``; a client list that cannot be read
  counts as naming one);
* every path is inside the chats' one folder and is kept RELATIVE to it.

THE SENTENCES the offer says are true by construction: "uses no model" only
because every step is a :data:`FIXED_TOOLS` tool (and a step that asks a
model is never one); "works offline" only when the folder is on this PC
(:func:`folder_is_local`: never a network share or a mapped network drive),
since no fixed tool reaches the network; "Nothing was changed" only from
06-b's rehearsal of these very steps.

Every function that reads the disk or the database is BLOCKING.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

#: The one input a set of fixed steps may have, and its question.
INPUT_NAME = "file"
QUESTION = "Which file?"
#: The kind of an input rule: the newest file of a kind in a folder.
NEWEST = "newest"

#: File kinds a fixed step may READ with a tool that would otherwise send an
#: unreadable scan to a model (``read_file``, ``convert_document``): plain
#: text only. Never a PDF, a picture or an Office file (a scan named .xlsx is
#: found by its content and read by a model, ``documents/ocr.is_pdf_file``).
TEXT_KINDS = frozenset({"csv", "tsv", "txt", "md", "json", "xml", "yaml", "yml", "log", "ini", "toml", "html",
                        "htm"})


@dataclass(frozen=True)
class ToolRule:
    """What a fixed step of one tool may hold: the argument names that are
    paths, which of them it READS (and must then be :data:`TEXT_KINDS` when
    ``text_only``), and the one it WRITES (checked after the step:
    ``expect.files``, when its result names the file it wrote)."""

    paths: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    text_only: bool = False
    writes: str = ""


#: The tools a fixed step may use: each runs on this PC, asks no model and
#: reaches no network. A tool not listed here (a web page, an app, mail, a
#: program, a model, a reader that could send a scan to a model) makes the
#: steps not fixed.
FIXED_TOOLS: dict[str, ToolRule] = {
    "read_file": ToolRule(paths=("path",), reads=("path",), text_only=True),
    "list_folder": ToolRule(paths=("path",)),
    "excel_read": ToolRule(paths=("path",), reads=("path",)),
    "write_file": ToolRule(paths=("path",), writes="path"),
    "write_document": ToolRule(paths=("path",), writes="path"),
    "convert_document": ToolRule(paths=("source", "target"), reads=("source",), text_only=True, writes="target"),
    "calculate": ToolRule(),
}

#: The app's own control keys a ledger row may carry (``core/grants``): never
#: part of a step.
_CONTROL = frozenset({"_store_as", "_isolate"})
#: Files a folder is looked through for, at most (the newest-file rule).
LIST_MAX = 5000
#: A file used at a time may have been written up to this long after the
#: request (a download that finished as the chat began).
SLACK_S = 120.0
#: A file changed less than this long ago may still be being written: a run
#: never uses it (the review of release 11).
SETTLE_S = 60.0


def _now() -> float:
    import time

    return time.time()


#: The clock the input rule reads (tests set it; never a sleep).
CLOCK = _now


class NotFixed(Exception):
    """Why these times cannot be fixed steps, in words for the record."""


class InputMissing(Exception):
    """An input that cannot be filled now, in words for a person."""


@dataclass
class Plan:
    """Fixed steps: the workflow's steps (``step_to_dict`` shape), its
    inputs' rules (``{"file": {"newest": {"in": "exports", "kind": "csv"}}}``
    or ``{}``), the folder they work in, and whether they work offline."""

    steps: list[dict[str, Any]]
    inputs: dict[str, Any] = field(default_factory=dict)
    folder: str = ""
    offline: bool = False


# --------------------------------------------------------------------------- #
# paths (pure)
# --------------------------------------------------------------------------- #
def _kind(path: str) -> str:
    name = PurePosixPath(str(path or "")).name
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def relative(folder: str, value: Any) -> str:
    """``value`` (a path as the call gave it: absolute, or relative to the
    chat's folder) as a POSIX path relative to ``folder``. RAISES
    :class:`NotFixed` for one outside the folder, or not a path. Pure (no
    disk)."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise NotFixed("a step's path was not a path")
    root = os.path.normpath(os.path.abspath(folder))
    raw = value.strip()
    full = os.path.normpath(raw if os.path.isabs(raw) else os.path.join(root, raw))
    try:
        rel = os.path.relpath(full, root)
    except ValueError:  # another drive
        raise NotFixed("a step used a file outside the chats' folder") from None
    if rel == os.curdir:
        return "."
    if rel.startswith(os.pardir + os.sep) or rel == os.pardir or os.path.isabs(rel):
        raise NotFixed("a step used a file outside the chats' folder")
    return PurePosixPath(*Path(rel).parts).as_posix()


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


# --------------------------------------------------------------------------- #
# the calls of one time (pure)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Call:
    tool: str
    args: dict[str, Any]


def calls_of(rows: Iterable[Any]) -> list[Call]:
    """The calls one time made, in order: every ledger row that ran and was
    not refused (``ok``). RAISES :class:`NotFixed` when one of them was
    undone or is an Undo (what it did was taken back), uses a tool that is
    not a :data:`FIXED_TOOLS` tool, or carries an argument of the app's own
    that is not a step's. Pure."""
    out: list[Call] = []
    for row in rows or ():
        if getattr(row, "rehearsed", False):
            continue
        if getattr(row, "undo_of", None) or getattr(row, "undone_at", None):
            raise NotFixed("one of the times was undone")
        if not bool(getattr(row, "ok", False)):
            continue
        tool = str(getattr(row, "tool", "") or "")
        if tool not in FIXED_TOOLS:
            raise NotFixed(f"a step used {tool or 'a tool'}, which is not one Iron Jarvis can repeat with no model")
        try:
            args = json.loads(getattr(row, "args_json", "") or "{}")
        except (TypeError, ValueError):
            raise NotFixed("a step's record could not be read") from None
        if not isinstance(args, dict):
            raise NotFixed("a step's record could not be read")
        kept: dict[str, Any] = {}
        for k, v in args.items():
            key = str(k)
            if key in _CONTROL:
                continue
            if key.startswith("_"):
                raise NotFixed("a step carried a value kept by a script")
            kept[key] = v
        out.append(Call(tool, kept))
    if not out:
        raise NotFixed("no step was recorded")
    return out


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


# --------------------------------------------------------------------------- #
# the plan
# --------------------------------------------------------------------------- #
def plan(platform: Any, times: list[tuple[float, list[Any]]], folder: str, *, owners: Iterable[str] = ()) -> Plan:
    """The fixed steps three (or more) times make, or :class:`NotFixed` in
    words (module docstring). ``times``: ``(when it was asked for, its ledger
    rows)``, any order; ``folder``: the one folder the chats worked in;
    ``owners``: the client wall's owner of each time ("" = no client).
    BLOCKING (the disk, the client list, the permissions)."""
    if any(str(o or "") for o in owners):
        raise NotFixed("it was a client's work")
    root = str(folder or "").strip()
    if not root or not os.path.isdir(root):
        raise NotFixed("the chats did not all work in one folder")
    if len(times) < 2:
        raise NotFixed("there were not enough times")
    ordered = sorted(times, key=lambda t: t[0])
    each = [calls_of(rows) for _start, rows in ordered]
    shape = [(c.tool, tuple(sorted(c.args))) for c in each[0]]
    for calls in each[1:]:
        if [(c.tool, tuple(sorted(c.args))) for c in calls] != shape:
            raise NotFixed("the steps were not the same each time")
    # Paths relative to the folder (so "C:/Work/a.csv" and "a.csv" agree).
    norm: list[list[dict[str, Any]]] = []
    for calls in each:
        mine = []
        for c in calls:
            rule = FIXED_TOOLS[c.tool]
            args = dict(c.args)
            for key in rule.paths:
                if key in args:
                    args[key] = relative(root, args[key])
            mine.append(args)
        norm.append(mine)
    # What stayed the same, and what changed.
    steps_args: list[dict[str, Any]] = []
    varying: list[tuple[int, str]] = []
    for i, (tool, _keys) in enumerate(shape):
        kept: dict[str, Any] = {}
        for key in sorted(norm[0][i]):
            values = [n[i][key] for n in norm]
            if key in FIXED_TOOLS[tool].paths:
                same = all(_same_path(v, values[0]) for v in values)
            else:
                same = all(_canon(v) == _canon(values[0]) for v in values)
            if same:
                kept[key] = values[0]
            else:
                if key not in FIXED_TOOLS[tool].paths:
                    raise NotFixed("something that changed each time was not a file")
                varying.append((i, key))
                kept[key] = "{{" + INPUT_NAME + "}}"
        steps_args.append(kept)
    inputs: dict[str, Any] = {}
    if varying:
        per_time: list[str] = []
        for n in norm:
            vals = [n[i][k] for i, k in varying]
            if any(not _same_path(v, vals[0]) for v in vals):
                raise NotFixed("more than one thing changed each time")
            per_time.append(vals[0])
        parents = {os.path.normcase(str(PurePosixPath(v).parent)) for v in per_time}
        kinds = {_kind(v) for v in per_time}
        if len(parents) != 1 or len(kinds) != 1 or not next(iter(kinds)):
            raise NotFixed("the file that changed was not the same kind of file in one folder")
        kind = next(iter(kinds))
        sub = str(PurePosixPath(per_time[0]).parent)
        if not newest_each_time(root, sub, kind, [(start, v) for (start, _rows), v in zip(ordered, per_time)]):
            raise NotFixed("the file that changed was not the newest of its kind each time")
        inputs = {INPUT_NAME: {NEWEST: {"in": sub, "kind": kind}}}
    # Read only plain text where a scan could reach a model.
    for i, (tool, _keys) in enumerate(shape):
        rule = FIXED_TOOLS[tool]
        if not rule.text_only:
            continue
        for key in rule.reads:
            if key not in steps_args[i]:
                continue
            value = steps_args[i][key]
            kind = inputs[INPUT_NAME][NEWEST]["kind"] if value == "{{" + INPUT_NAME + "}}" else _kind(value)
            if kind not in TEXT_KINDS:
                raise NotFixed("a step read a kind of file that may need a model to read")
    steps: list[dict[str, Any]] = []
    for i, (tool, _keys) in enumerate(shape):
        step: dict[str, Any] = {
            "name": f"Step {i + 1}", "kind": "tool", "tool": tool, "args": steps_args[i],
            "on_failure": "halt",
        }
        target = FIXED_TOOLS[tool].writes
        wrote = steps_args[i].get(target) if target else None
        if isinstance(wrote, str) and "{{" not in wrote:
            # The step's own check (contract 8): the file it writes is there.
            step["expect"] = {"files": [wrote]}
        steps.append(step)
    problem = leak_problem(getattr(platform, "engine", None), steps, inputs)
    if problem:
        raise NotFixed(problem)
    asks = asks_first(platform, steps)
    if asks:
        raise NotFixed(asks)
    return Plan(steps=steps, inputs=inputs, folder=root, offline=folder_is_local(root))


def leak_problem(engine: Any, steps: list[dict[str, Any]], inputs: Any = None) -> str:
    """Why these steps may not be saved (the leak rule), or "". Release 10's
    checks on the whole text of the steps AND the inputs' rules (a folder's
    name lives only there): a secret-shaped value or a contact detail, a
    line read as an instruction, a client's name in any case. BLOCKING (the
    client list)."""
    from ..skills import draft_check as C
    from ..skills.learning import names_a_client

    kept = [steps, inputs or {}]
    text = json.dumps(kept, ensure_ascii=False, sort_keys=True)
    for value in _strings(kept):
        if C.secret_shaped(value):
            return "a step held something that looks like a secret or a contact detail"
    if C.read_as_instruction(text):
        return "a step held words that read as an instruction"
    if names_a_client(engine, text) or C.client_named_any_case(engine, text):
        return "a step named a client"
    return ""


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


#: Said of a saved workflow only while :func:`uses_no_model` holds (worked
#: out when it is shown, never stored).
SAME_WAY_WORDS = "It runs the same way each time and uses no model."


_REF = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def _text_read_inputs(steps: Any) -> set[str]:
    """The inputs (``{{name}}``) a step reads with a reader that could send
    a scan to a model (``ToolRule.text_only``). Pure."""
    out: set[str] = set()
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        rule = FIXED_TOOLS.get(str(step.get("tool") or ""))
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        if rule is None or not rule.text_only:
            continue
        for key in rule.reads:
            value = args.get(key)
            if isinstance(value, str):
                out.update(m.group(1).strip() for m in _REF.finditer(value))
    return out


def _rule_kind(rule: Any) -> str:
    newest = rule.get(NEWEST) if isinstance(rule, dict) else None
    return str(newest.get("kind") or "").lower() if isinstance(newest, dict) else ""


def uses_no_model(steps: Any, inputs: "Iterable[Any] | None" = None) -> bool:
    """Do these steps, as they are NOW, ask no model? Every step a tool step
    of a :data:`FIXED_TOOLS` tool, every file it reads where a scan could
    reach a model a plain-text kind, and (re-check of release 11) every
    input such a reader reads filled, by EVERY one of ``inputs`` (the inputs
    rules of the schedules that run it), with a plain-text kind: nothing
    that fills it said = not said. No steps: False. Pure."""
    if not isinstance(steps, list) or not steps:
        return False
    read = _text_read_inputs(steps)
    if read:
        rules = [r for r in (inputs or []) if isinstance(r, dict)]
        if not rules:
            return False
        for rule_set in rules:
            for name in read:
                if _rule_kind(rule_set.get(name)) not in TEXT_KINDS:
                    return False
    for step in steps:
        if not isinstance(step, dict) or str(step.get("kind") or "agent") != "tool":
            return False
        rule = FIXED_TOOLS.get(str(step.get("tool") or ""))
        if rule is None:
            return False
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        if rule.text_only:
            for key in rule.reads:
                value = args.get(key)
                if isinstance(value, str) and "{{" not in value and _kind(value) not in TEXT_KINDS:
                    return False
    return True


def asks_first(platform: Any, steps: list[dict[str, Any]]) -> str:
    """Would any step's tool ask the owner first (its permission is not
    Allow)? A workflow's tool step cannot ask, so such steps are not saved
    to run by themselves (each run would be refused). "" when none would.
    BLOCKING."""
    reg = getattr(platform, "registry", None)
    perms = getattr(platform, "permissions", None)
    if reg is None or perms is None:
        return "the tools could not be checked"
    for step in steps:
        tool = reg.get(step["tool"])
        if tool is None:
            return f"the tool {step['tool']} is not on this install"
        try:
            ok = bool(perms.authorize(tool.perm_key(), dict(step.get("args") or {}), None).allowed)
        except Exception:  # noqa: BLE001 — unsure: it would ask
            ok = False
        if not ok:
            return "a step asks you before it runs each time, so it cannot run by itself"
    return ""


# --------------------------------------------------------------------------- #
# the input: the newest file of a kind in a folder (BLOCKING)
# --------------------------------------------------------------------------- #
def _inside(root: str, sub: str) -> "Path | None":
    """``root/sub`` resolved, only when it is ``root`` or inside it (a link
    or a spelling that leads out answers None)."""
    try:
        base = Path(root).resolve()
        where = (base / sub).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return where if where == base or where.is_relative_to(base) else None


def _files_of(root: str, sub: str, kind: str) -> list[tuple[float, str]]:
    """``(modified, path relative to root)`` of the files of ``kind`` in
    ``root/sub`` (not in folders inside it), at most :data:`LIST_MAX`. None
    from a folder that is not inside ``root``."""
    where = _inside(root, sub)
    if where is None:
        return []
    base = Path(root).resolve()
    out: list[tuple[float, str]] = []
    try:
        with os.scandir(where) as it:
            for n, entry in enumerate(it):
                if n >= LIST_MAX:
                    break
                if not entry.is_file() or _kind(entry.name) != kind:
                    continue
                try:
                    if not Path(entry.path).resolve().is_relative_to(base):
                        continue  # a link that leads out of the folder
                except (OSError, RuntimeError, ValueError):
                    continue
                rel = entry.name if sub in ("", ".") else f"{sub}/{entry.name}"
                out.append((entry.stat().st_mtime, rel))
    except OSError:
        return []
    return out


def newest_each_time(root: str, sub: str, kind: str, used: list[tuple[float, str]]) -> bool:
    """Was each file used the NEWEST file of its kind in that folder when it
    was asked for? Read from the disk now: each file is still there, was
    there by then (written no later than :data:`SLACK_S` after the request),
    and no other file of that kind was written between it and the request.
    A file that is gone, or was changed since, cannot be shown: False."""
    files = _files_of(root, sub, kind)
    by_name = {os.path.normcase(rel): mtime for mtime, rel in files}
    for start, rel in used:
        mtime = by_name.get(os.path.normcase(rel))
        if mtime is None or mtime > start + SLACK_S:
            return False
        if any(mtime < other <= start + SLACK_S and not _same_path(name, rel) for other, name in files):
            return False
    return True


def folder_inside(sub: str) -> bool:
    """Is ``sub`` a folder INSIDE the workflow's own, however it is spelt?
    Both slashes read as one; never a drive ("C:sub"), a root, a share or a
    ".." part. Pure."""
    text = str(sub or "").replace("\\", "/")
    if "\x00" in text or ":" in text or text.startswith("/"):
        return False
    if os.path.splitdrive(text)[0] or os.path.isabs(text):
        return False
    return ".." not in [p for p in text.split("/")]


def check_inputs(inputs: Any, steps: Any = None) -> str:
    """Why an inputs rule may not be saved on a schedule, or "" (the add-time
    rule, ``scheduling/checks.check_payload``). ``steps``: the workflow's
    steps, when known; an input one of them reads with a reader that could
    send a scan to a model must be a plain-text kind (re-check of release
    11: the schedule cannot be edited into reading scans). Pure."""
    if inputs in (None, {}):
        return ""
    if not isinstance(inputs, dict):
        return "inputs must name each input and how it is filled"
    for name, rule in inputs.items():
        if not isinstance(name, str) or not name.strip():
            return "an input needs a name"
        if isinstance(rule, str):
            # Final check: a plain value a text-only reader reads is held to
            # the same rule as a newest-file rule (its own file's kind).
            if name in _text_read_inputs(steps) and _kind(rule) not in TEXT_KINDS:
                return not_text_words(name, _kind(rule))
            continue
        newest = rule.get(NEWEST) if isinstance(rule, dict) else None
        if not isinstance(newest, dict):
            return f"the input “{name}” says neither a value nor which file to use"
        sub, kind = newest.get("in"), newest.get("kind")
        if not isinstance(sub, str) or not isinstance(kind, str) or not kind.isalnum():
            return f"the input “{name}” does not say which folder and which kind of file"
        if not folder_inside(sub):
            return f"the input “{name}” names a folder outside the workflow's own"
        if name in _text_read_inputs(steps) and kind.lower() not in TEXT_KINDS:
            return not_text_words(name, kind.lower())
    return ""


def not_text_words(name: str, kind: str) -> str:
    """The ONE sentence for an input of a kind a text-only reader must not
    read (the schedule door and the run door say it alike)."""
    what = f".{kind}" if kind else "a file with no kind"
    return (f"the input “{name}” is read by a step that reads plain text only, so it must be a "
            f"plain-text kind of file (such as .csv or .txt), never {what}")


def is_fixed(engine: Any, workflow: str) -> bool:
    """Was the workflow named ``workflow`` saved from fixed steps (an
    accepted release-11 offer names it)? Unreadable = True (the stricter
    rule). BLOCKING."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from .offers import ACCEPTED, KIND_STEPS, ScheduleOfferRecord as O

        with session_scope(engine) as db:
            return db.exec(select(O.id).where(
                O.workflow_name == str(workflow or ""), O.status == ACCEPTED, O.kind == KIND_STEPS,
            )).first() is not None
    except Exception:  # noqa: BLE001
        return True


def run_problem(platform: Any, workflow: Any, inputs: Any) -> str:
    """Why a person's Run of ``workflow`` (a ``WorkflowDef``) with these
    ``inputs`` (``{name: value}``) may not start, or "": a workflow saved
    from fixed steps reads plain text only, so a value a text-only reader
    reads must be a plain-text kind (the run door says the schedule door's
    sentence). Any other workflow: "". BLOCKING."""
    if not isinstance(inputs, dict) or not inputs:
        return ""
    from ..workflows.engine import step_to_dict

    steps = [step_to_dict(x) for x in getattr(workflow, "steps", []) or []]
    read = _text_read_inputs(steps)
    if not read & {str(k) for k in inputs}:
        return ""
    if not is_fixed(platform.engine, str(getattr(workflow, "name", "") or "")):
        return ""
    for name, value in inputs.items():
        if str(name) in read and _kind(str(value or "")) not in TEXT_KINDS:
            return not_text_words(str(name), _kind(str(value or "")))
    return ""


def resolve_inputs(inputs: Any, root: "str | None") -> dict[str, str]:
    """The values of a schedule's inputs NOW, filled by code (no model):
    a plain value as it is; ``{"newest": {"in", "kind"}}`` the newest file
    of that kind in that folder of the workflow's folder ``root``. RAISES
    :class:`InputMissing` in words when one cannot be filled. BLOCKING."""
    return resolve_inputs_with(inputs, root)[0]


def resolve_inputs_with(inputs: Any, root: "str | None") -> "tuple[dict[str, str], dict[str, float]]":
    """:func:`resolve_inputs`, with the modified time of each file chosen
    (``{name: mtime}``) for the run's record. The newest file is the one
    changed last, leaving out one changed less than :data:`SETTLE_S` ago
    (it may still be being written); two changed at the same moment: the
    later name. Only a folder inside ``root`` is read. BLOCKING."""
    out: dict[str, str] = {}
    when: dict[str, float] = {}
    if not isinstance(inputs, dict):
        return out, when
    problem = check_inputs(inputs)
    if problem:
        raise InputMissing(problem)
    for name, rule in inputs.items():
        if isinstance(rule, str):
            out[name] = rule
            continue
        newest = rule[NEWEST]
        sub, kind = str(newest["in"]), str(newest["kind"]).lower()
        if not root or not os.path.isdir(root):
            raise InputMissing("the folder it works in is not there, so it did not run")
        if _inside(root, sub) is None:
            raise InputMissing(f"the input “{name}” names a folder outside the workflow's own, so it did not run")
        settled = CLOCK() - SETTLE_S
        found = _files_of(root, sub, kind)
        files = [f for f in found if f[0] <= settled]
        if found and not files:
            where = "its folder" if sub in ("", ".") else f"“{sub}”"
            raise InputMissing(f"a .{kind} file in {where} was changed less than a minute ago, so it was not "
                               "used this time")
        if not files:
            where = "its folder" if sub in ("", ".") else f"“{sub}”"
            raise InputMissing(f"no .{kind} file is in {where}, so it did not run")
        files.sort(key=lambda t: (t[0], t[1]))
        out[name] = files[-1][1]
        when[name] = files[-1][0]
    return out, when


_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December")


def _when_words(mtime: float) -> str:
    from datetime import datetime

    d = datetime.fromtimestamp(mtime)
    return f"{d.day} {_MONTH_NAMES[d.month - 1]} {d.year}, {d.hour:02d}:{d.minute:02d}"


def _epoch(at: Any) -> "float | None":
    """A stored time (naive = UTC) as epoch seconds; None when there is none."""
    from datetime import datetime, timezone

    if not isinstance(at, datetime):
        return None
    return (at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)).timestamp()


def note_inputs(engine: Any, workflow: str, run_id: str, values: dict[str, str], when: dict[str, float]) -> None:
    """Write ONE line per file input in the run's record (its notes): the
    file it used and when that file last changed; and, when it is the same
    file the workflow's previous run used, unchanged since that run began,
    it says so plainly ("the same file as last time"): never a silent
    success over old data. BLOCKING. Never raises."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..workflows.models import WorkflowRunRecord, real_runs

        with session_scope(engine) as db:
            row = db.get(WorkflowRunRecord, run_id)
            if row is None:
                return
            prev = db.exec(
                select(WorkflowRunRecord)
                .where(WorkflowRunRecord.workflow_name == workflow, WorkflowRunRecord.id != run_id,
                       WorkflowRunRecord.started_at < row.started_at, real_runs())
                .order_by(WorkflowRunRecord.started_at.desc()).limit(1)  # type: ignore[attr-defined]
            ).first()
            try:
                before = json.loads(prev.outputs_json or "{}") if prev is not None else {}
            except (TypeError, ValueError):
                before = {}
            lines: list[str] = []
            for name, value in values.items():
                if name not in when:
                    continue
                changed = _when_words(when[name])
                last = before.get(name) if isinstance(before, dict) else None
                last_value = str(last.get("summary") or "") if isinstance(last, dict) else ""
                began = _epoch(prev.started_at) if prev is not None else None
                if last_value and _same_path(last_value, value) and began is not None and when[name] <= began:
                    lines.append(f"It used the same file as last time, {value}, unchanged since then "
                                 f"(last changed {changed}).")
                else:
                    lines.append(f"It used {value}, last changed {changed}.")
            if not lines:
                return
            try:
                notes = json.loads(row.notes_json or "[]")
            except (TypeError, ValueError):
                notes = []
            row.notes_json = json.dumps([*(notes if isinstance(notes, list) else []), *lines])
            db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001 - the run stands; its line is best effort
        import logging

        logging.getLogger(__name__).warning("fixed steps: the file a run used was not noted", exc_info=True)


def input_words(inputs: Any) -> str:
    """"Which file? Each time: the newest .csv file in “exports”." "" when
    there is no input. Pure."""
    if not isinstance(inputs, dict) or INPUT_NAME not in inputs:
        return ""
    rule = inputs[INPUT_NAME]
    newest = rule.get(NEWEST) if isinstance(rule, dict) else None
    if not isinstance(newest, dict):
        return ""
    sub = str(newest.get("in") or "")
    where = "its folder" if sub in ("", ".") else f"“{sub}” in its folder"
    return f"{QUESTION} Each time: the newest .{newest.get('kind')} file in {where}."


# --------------------------------------------------------------------------- #
# the folder: on this PC?
# --------------------------------------------------------------------------- #
def folder_is_local(folder: str) -> bool:
    """Is ``folder`` on this PC (so the steps need no network)? Never a
    share (``\\\\host\\share``) or, on Windows, a mapped network drive.
    Unsure = False (the offer then does not say "works offline")."""
    text = str(folder or "")
    if not text or text.startswith(("\\\\", "//")):
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes

        drive = os.path.splitdrive(os.path.abspath(text))[0]
        if not drive:
            return False
        kind = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")  # type: ignore[attr-defined]
        # 2 removable, 3 fixed, 6 RAM disk; 4 = remote, 0/1 = unknown.
        return kind in (2, 3, 6)
    except Exception:  # noqa: BLE001 — unsure: not said
        return False


def step_lines(steps: list[dict[str, Any]], inputs: Any) -> str:
    """The steps in plain words, one per line ("1. read file: the file you
    pick each time", "2. write document: summary.xlsx"). Pure."""
    try:
        from ..agents.mission import tool_own_name
    except Exception:  # noqa: BLE001 — wording only
        def tool_own_name(t: str) -> str:  # type: ignore[misc]
            return " ".join(str(t).replace("_", " ").split())
    tag = "{{" + INPUT_NAME + "}}"
    lines = []
    for n, step in enumerate(steps, 1):
        rule = FIXED_TOOLS.get(str(step.get("tool") or ""), ToolRule())
        args = step.get("args") or {}
        said = []
        for key in rule.paths:
            if key in args:
                said.append("the newest file" if args[key] == tag else str(args[key]))
        what = f": {', '.join(said)}" if said else ""
        lines.append(f"{n}. {tool_own_name(str(step.get('tool') or ''))}{what}")
    return "\n".join(lines)


__all__ = [
    "FIXED_TOOLS", "INPUT_NAME", "InputMissing", "NEWEST", "NotFixed", "Plan", "QUESTION", "TEXT_KINDS",
    "SAME_WAY_WORDS", "is_fixed", "not_text_words", "run_problem", "asks_first", "calls_of", "check_inputs", "folder_inside", "folder_is_local", "input_words",
    "leak_problem", "newest_each_time", "note_inputs", "plan", "relative", "resolve_inputs", "resolve_inputs_with",
    "step_lines", "uses_no_model",
]
