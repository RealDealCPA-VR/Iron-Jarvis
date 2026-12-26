"""One chat turn's deliverables: the small object both chat lanes hold
(v1.481.0). MIRROR NOTE: ``daemon/chat_turn.run_chat_turn`` and
``daemon/routes/chat.py``'s stream lane make the same five calls at the same
seams (start, prompt, top of a round, the reply ending on words, the end).

Plain chat only (never a coding session: it has its own finish check), and
only when the chat is bound to a folder and the user's message names a
required file or a write rule. With no scope nothing here runs and the turn is
byte-identical.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from .check import (
    _office_paths_for,
    _office_problem_lines,
    missing_now,
    scope_block,
    turn_note,
)
from .office_audit import OfficeAuditReport, audit_office_deliverables, is_office_file
from .scope import TaskScope, _inside, scope_for_turn
from .steps import StepLog, failed_step_note

#: Steps left in the reply when Iron Jarvis says what is still missing (once).
RESERVE_ROUNDS = 3

#: Tools that may create or modify Office files on disk during a turn.
_OFFICE_WRITE_TOOLS = frozenset({
    "write_document", "write_file", "convert_document", "excel_edit",
    "excel_apply_spec", "excel_reconcile", "docx_edit", "pptx_edit",
    "pdf_arrange", "pdf_split", "pdf_form_fill", "redact_pii",
    "restore_document_version", "run_data_script", "rename_file",
})
#: Explicit output-only argument keys (never an input path).
_OFFICE_EXPLICIT_OUTPUT_ARG_KEYS = ("output", "output_path", "target", "new_path", "save_as")
#: Tools whose ``args["path"]`` is the file written/edited in place.
_OFFICE_INPLACE_TOOLS = frozenset({
    "write_document", "write_file", "excel_edit", "excel_apply_spec",
    "restore_document_version",
})
#: Tools that only edit ``args["path"]`` in place when ``in_place=True`` and no output arg is given.
_OFFICE_OPTIONAL_INPLACE_TOOLS = frozenset({"docx_edit", "pptx_edit"})


class TurnDeliverables:
    def __init__(self, scope: TaskScope, *, client_wall: Any = None) -> None:
        self.scope = scope
        self.steps = StepLog()
        self.nudged = False
        self.warned = False
        #: The user declined (or the permission table refused) a call in this
        #: reply: their answer stands, and the model is never asked to try
        #: again. Set by both lanes.
        self.declined = False
        #: Each required file's state as the END check found it
        #: (:meth:`final`), for the record of checks (``checks/existing``).
        self.states: list[Any] = []
        #: Active ``(TurnWall, ClientMap)`` pair when a client wall is active
        #: on this turn; passed into ``audit_office_deliverables`` to catch
        #: cross-client mentions in Office files without leaking client names.
        self.client_wall: Any = client_wall
        #: Deterministic Office audit report when the turn involves Office
        #: deliverables (``.xlsx``/``.xlsm``/``.docx``/``.pptx``/``.pdf``);
        #: ``None`` for non-office turns.
        self.office_audit: "OfficeAuditReport | None" = None
        #: Office files written or modified during this turn (tracked from
        #: :meth:`observe` so audits cover changed Office outputs too).
        self._changed_office: list[Path] = []
        self._changed_office_keys: set[str] = set()

    @classmethod
    async def start(
        cls,
        messages: Any,
        ws_resolved: "tuple[Path, bool] | None",
        *,
        client_wall: Any = None,
    ) -> "TurnDeliverables | None":
        """The turn's deliverables, read off the loop; None = nothing to do.
        Only for a folder the chat is really bound to (``ws_resolved[1]``)."""
        if not ws_resolved or not ws_resolved[1]:
            return None
        scope = await asyncio.to_thread(scope_for_turn, messages, ws_resolved[0])
        return cls(scope, client_wall=client_wall) if scope is not None else None

    def resolved(self, ws_resolved: "tuple[Path, bool] | None") -> "tuple[Path, bool] | None":
        """The folder the turn's tools work in: the task folder when the
        user's paths mean it (``rebase``), else unchanged."""
        if self.scope.rebase:
            return (self.scope.root, True)
        return ws_resolved

    def prompt(self, armed: Any = None) -> str:
        return scope_block(self.scope, armed or ())

    def _note_office_path(self, raw: Any) -> None:
        if not isinstance(raw, (str, Path)) or not str(raw).strip():
            return
        p = Path(str(raw).strip())
        if not p.is_absolute():
            p = self.scope.root / p
        if not is_office_file(p):
            return
        if not _inside(p, self.scope.root):
            return
        if any(_inside(p, ro) for ro in self.scope.read_only):
            return
        try:
            key = os.path.normcase(str(p.resolve()))
        except OSError:
            key = os.path.normcase(os.path.abspath(str(p)))
        if key not in self._changed_office_keys:
            self._changed_office_keys.add(key)
            self._changed_office.append(p)

    async def reserve_note(self, round_index: int, rounds: int) -> str:
        """ONCE, when only :data:`RESERVE_ROUNDS` steps are left and a
        required file is still missing (or an Office deliverable has defects):
        what is missing or broken (a user-role note)."""
        left = rounds - round_index
        if self.declined or self.warned or round_index == 0 or left > RESERVE_ROUNDS or left < 2:
            return ""
        self.warned = True
        office_out: list[OfficeAuditReport] = []
        note = await asyncio.to_thread(
            missing_now,
            self.scope,
            left,
            extra_office_paths=tuple(self._changed_office),
            office_out=office_out,
            client_wall=self.client_wall,
        )
        if office_out:
            self.office_audit = office_out[0]
        return note

    async def end_note(self, round_index: int, rounds: int) -> str:
        """ONCE, when the model ends on words with a step left: the files still
        missing or Office defects to fix, for one more try. "" = let the reply end."""
        if self.declined or self.nudged or rounds - round_index < 2:
            return ""
        self.nudged = True
        office_out: list[OfficeAuditReport] = []
        note = await asyncio.to_thread(
            missing_now,
            self.scope,
            None,
            extra_office_paths=tuple(self._changed_office),
            office_out=office_out,
            client_wall=self.client_wall,
        )
        if office_out:
            self.office_audit = office_out[0]
        return note

    def open_now(self) -> "tuple[str, str]":
        """BLOCKING. ``(words, signature)`` of the required files that are not
        done right now (or Office deliverables with audit defects): the words
        for the check-again note (``daemon/until_done``, v1.495.0), and a
        signature that changes when any file's state, size, or audit issues do
        (a try that changed nothing has the same one). ``("", "")`` when every
        required file is done and clean."""
        from .check import _state_line, check_deliverables

        states = check_deliverables(self.scope)
        bad = [s for s in states if not s.done]
        office_paths = _office_paths_for(self.scope, states, self._changed_office)
        office_report: "OfficeAuditReport | None" = None
        if office_paths:
            office_report = audit_office_deliverables(
                office_paths,
                workspace=self.scope.root,
                client_wall=self.client_wall,
            )
            self.office_audit = office_report
        office_bad = office_report is not None and not office_report.ok
        if not bad and not office_bad:
            return "", ""
        lines: list[str] = []
        if bad:
            lines.append("Iron Jarvis looked for this task's required files on disk:")
            lines += [_state_line(s) for s in states]
        if office_bad and office_report is not None:
            lines.append(f"Office audit found issues ({office_report.summary_line}):")
            lines += _office_problem_lines(office_report)
        if bad:
            lines.append(
                "Write the missing ones now, directly (not through a script), in the folder the "
                "task allows, then check they exist."
            )
        else:
            lines.append(
                "Fix the Office deliverable issues now before finishing, then verify they are clean."
            )
        sig = ";".join(f"{s.rel}={s.status}/{s.size}" for s in states)
        if office_bad and office_report is not None:
            sig += "|office:" + ";".join([
                *office_report.formula_errors,
                *office_report.structural_issues,
                *office_report.leak_warnings,
            ])
        return "\n  ".join(lines), sig

    def observe(self, name: str, args: Any, result: Any) -> None:
        self.steps.note(name, args, result)
        if result is None or not getattr(result, "ok", False):
            return
        try:
            recorded_from_result = False
            created = getattr(result, "created_paths", None) or ()
            for p in created:
                recorded_from_result = True
                self._note_office_path(p)
            if name not in _OFFICE_WRITE_TOOLS:
                return
            data = getattr(result, "data", None)
            if isinstance(data, dict):
                if data.get("abs_path"):
                    recorded_from_result = True
                    self._note_office_path(data["abs_path"])
                for p in data.get("abs_paths") or ():
                    recorded_from_result = True
                    self._note_office_path(p)
                for entry in data.get("output_files") or ():
                    if isinstance(entry, dict) and entry.get("path"):
                        recorded_from_result = True
                        self._note_office_path(entry["path"])
            if not recorded_from_result and isinstance(args, dict):
                found_explicit = False
                for key in _OFFICE_EXPLICIT_OUTPUT_ARG_KEYS:
                    val = args.get(key)
                    if isinstance(val, (str, Path)) and str(val).strip():
                        found_explicit = True
                        self._note_office_path(val)
                if not found_explicit:
                    if name in _OFFICE_INPLACE_TOOLS or (
                        name in _OFFICE_OPTIONAL_INPLACE_TOOLS and bool(args.get("in_place"))
                    ):
                        if "path" in args:
                            self._note_office_path(args["path"])
        except Exception:  # noqa: BLE001 — observation never breaks a turn
            pass

    async def final(self) -> str:
        office_out: list[OfficeAuditReport] = []
        note = await asyncio.to_thread(
            turn_note,
            self.scope,
            self.steps,
            self.states,
            extra_office_paths=tuple(self._changed_office),
            office_out=office_out,
            client_wall=self.client_wall,
        )
        if office_out:
            self.office_audit = office_out[0]
        return note


def step_note(name: str, result: Any) -> str:
    """Added to a program's result when it answered ok but printed an error
    (every chat turn, scoped or not)."""
    try:
        return failed_step_note(name, result)
    except Exception:  # noqa: BLE001
        return ""
