"""C6 regression tests: Agent Runs and Missions verify produced files on disk
via ``deliverables/check.py`` the same way Chat already does."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl
import pytest

from iron_jarvis.agents.mission import mission_view, verify_mission_deliverables
from iron_jarvis.agents.runtime import AgentRuntime
from iron_jarvis.agents.team import MISSION_MEMBER_ORIGIN, MISSION_ORIGIN
from iron_jarvis.agents.types import get_agent_definition
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import (
    AgentRun,
    AgentState,
    AgentType,
    Session,
    SessionStatus,
    ToolInvocation,
    UndoJournal,
)
from iron_jarvis.daemon.app import create_app
from iron_jarvis.deliverables import check as DC
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.tools.base import Tool, ToolContext, ToolResult

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


def _valid_pdf_bytes() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _make_valid_xlsx(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = "Item"
    ws["B1"] = 42
    wb.save(path)
    wb.close()


class _ScriptedRouter:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def complete(self, *args, **kwargs):
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return SimpleNamespace(
            response=self._responses[idx],
            provider="mock",
            model="mock",
            fallback_used=False,
        )


class _WriteBytesTool(Tool):
    """Test helper tool that writes raw bytes into the session workspace so
    corrupt/empty binary deliverables (PDF/XLSX) can be created cleanly."""

    name = "write_raw_bytes"
    description = "Write raw bytes to a workspace file for testing."
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "kind": {"type": "string"},
        },
        "required": ["path", "kind"],
    }
    permission_key = "write_file"

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        target = ctx.workspace / str(args["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        kind = str(args["kind"])
        if kind == "empty_pdf":
            target.write_bytes(b"")
        elif kind == "corrupt_pdf":
            target.write_bytes(b"NOT A REAL PDF AT ALL")
        elif kind == "truncated_pdf":
            target.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
        elif kind == "valid_pdf":
            target.write_bytes(_valid_pdf_bytes())
        elif kind == "corrupt_xlsx":
            target.write_bytes(b"this is definitely not an xlsx zip package")
        elif kind == "valid_xlsx":
            _make_valid_xlsx(target)
        else:
            target.write_text("hello world\n", encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"Wrote {target}",
            data={"abs_path": str(target), "path": str(target)},
            created_paths=[str(target)],
        )


def _make_session(
    platform,
    ws: Path,
    *,
    task: str = "Produce the requested output file.",
    origin: str = "user:test",
    agent_type: AgentType = AgentType.BUILDER,
) -> Session:
    sess = Session(
        task=task,
        agent_type=agent_type,
        provider="mock",
        model="mock",
        workspace_path=str(ws),
        origin=origin,
        status=SessionStatus.ACTIVE,
        allow_tools_json=json.dumps(["write_raw_bytes", "write_file"]),
    )
    with session_scope(platform.engine) as db:
        db.add(sess)
        db.commit()
        db.refresh(sess)
        return Session(**sess.model_dump())


# --------------------------------------------------------------------------- #
# 1. deliverables/check.py unit checks
# --------------------------------------------------------------------------- #


def test_verify_files_summary_zero_overhead_when_empty():
    res = DC.verify_files_summary([])
    assert res == {
        "checked": 0,
        "ok": True,
        "failed": [],
        "files": [],
        "outside_changes": [],
        "note": "",
    }


def test_verify_files_summary_catches_corrupt_pdf_and_xlsx_and_passes_valid(tmp_path):
    bad_pdf = tmp_path / "broken.pdf"
    bad_pdf.write_bytes(b"not a pdf")
    bad_xlsx = tmp_path / "broken.xlsx"
    bad_xlsx.write_bytes(b"not a zip")
    good_pdf = tmp_path / "good.pdf"
    good_pdf.write_bytes(_valid_pdf_bytes())
    good_xlsx = tmp_path / "good.xlsx"
    _make_valid_xlsx(good_xlsx)
    marker = tmp_path / "__init__.py"
    marker.write_bytes(b"")

    bad_res = DC.verify_files_summary([bad_pdf, bad_xlsx, good_pdf], root=tmp_path)
    assert not bad_res["ok"]
    assert bad_res["checked"] == 3
    failed_names = {f["path"] for f in bad_res["failed"]}
    assert failed_names == {"broken.pdf", "broken.xlsx"}
    assert "Deliverables check" in bad_res["note"]
    assert "broken.pdf" in bad_res["note"]
    assert "broken.xlsx" in bad_res["note"]

    good_res = DC.verify_files_summary([good_pdf, good_xlsx, marker], root=tmp_path)
    assert good_res["ok"]
    assert good_res["failed"] == []
    assert good_res["note"] == ""


# --------------------------------------------------------------------------- #
# 2. AgentRuntime verification on produced files
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("filename, kind, expected_snippet", [
    ("report.pdf", "empty_pdf", "empty"),
    ("report.pdf", "truncated_pdf", "end marker"),
    ("budget.xlsx", "corrupt_xlsx", "not a valid Office file"),
])
def test_agent_run_with_corrupt_or_empty_deliverable_fails_honestly(
    tmp_path, filename, kind, expected_snippet
):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.registry.register(_WriteBytesTool())
    ws = tmp_path / "ws"
    ws.mkdir()

    router = _ScriptedRouter([
        LLMResponse(
            text="",
            tool_calls=[ToolCall(id="tc1", name="write_raw_bytes", arguments={"path": filename, "kind": kind})],
        ),
        LLMResponse(text="All done! I saved the file cleanly."),
    ])
    platform.router = router
    runtime = AgentRuntime(platform)
    session = _make_session(platform, ws)
    agent_def = get_agent_definition(AgentType.BUILDER)
    agent_def = dataclasses.replace(agent_def, tools=[*agent_def.tools, "write_raw_bytes"])

    run = asyncio.run(runtime.run(session, agent_def))
    assert run.state == AgentState.FAILED, (run.state, run.result)
    assert "Deliverables check" in (run.result or "")
    assert filename in (run.result or "")
    assert expected_snippet in (run.result or "")
    from sqlmodel import select
    from iron_jarvis.core.events import EventType
    from iron_jarvis.core.models import EventRecord

    with session_scope(platform.engine) as db:
        ev_rows = list(
            db.exec(
                select(EventRecord).where(
                    EventRecord.session_id == session.id,
                    EventRecord.type == EventType.AGENT_COMPLETED,
                )
            )
        )
    assert ev_rows
    payloads = [json.loads(r.payload_json or "{}") for r in ev_rows]
    assert any(p.get("ok") is False and p.get("deliverables_check", {}).get("ok") is False for p in payloads)


def test_agent_run_with_valid_pdf_and_xlsx_completes_cleanly(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.registry.register(_WriteBytesTool())
    ws = tmp_path / "ws"
    ws.mkdir()

    router = _ScriptedRouter([
        LLMResponse(
            text="",
            tool_calls=[
                ToolCall(id="tc1", name="write_raw_bytes", arguments={"path": "report.pdf", "kind": "valid_pdf"}),
                ToolCall(id="tc2", name="write_raw_bytes", arguments={"path": "budget.xlsx", "kind": "valid_xlsx"}),
            ],
        ),
        LLMResponse(text="Saved both valid files."),
    ])
    platform.router = router
    runtime = AgentRuntime(platform)
    session = _make_session(platform, ws)
    agent_def = get_agent_definition(AgentType.BUILDER)
    agent_def = dataclasses.replace(agent_def, tools=[*agent_def.tools, "write_raw_bytes"])

    run = asyncio.run(runtime.run(session, agent_def))
    assert run.state == AgentState.COMPLETED, (run.state, run.result)
    assert "Saved both valid files." in (run.result or "")
    assert "Deliverables check" not in (run.result or "")


def test_agent_run_with_no_files_has_zero_deliverable_check_overhead(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()

    platform.router = _ScriptedRouter([
        LLMResponse(text="4."),
    ])
    runtime = AgentRuntime(platform)
    session = _make_session(platform, ws, task="What is 2 + 2?")
    agent_def = get_agent_definition(AgentType.BUILDER)

    with patch.object(DC, "check_file", wraps=DC.check_file) as spy:
        run = asyncio.run(runtime.run(session, agent_def))
    assert run.state == AgentState.COMPLETED
    assert run.result == "4."
    assert spy.call_count == 0


# --------------------------------------------------------------------------- #
# 3. Mission deliverable verification (coordinator + delegated teammates)
# --------------------------------------------------------------------------- #


def _seed_mission_with_teammate_file(platform, ws: Path, filename: str, *, corrupt: bool) -> Session:
    target = ws / filename
    if corrupt:
        target.write_bytes(b"corrupt xlsx bytes")
    else:
        _make_valid_xlsx(target)

    root = Session(
        task="Build the Q4 workbook",
        agent_type=AgentType.SUPERVISOR,
        provider="mock",
        model="mock",
        workspace_path=str(ws),
        origin=MISSION_ORIGIN,
        status=SessionStatus.COMPLETED,
        summary="The team finished the workbook.",
        options_json=json.dumps({"deliverable": True}),
    )
    child = Session(
        task="Create the spreadsheet",
        agent_type=AgentType.BUILDER,
        provider="mock",
        model="mock",
        workspace_path=str(ws),
        origin=MISSION_MEMBER_ORIGIN,
        status=SessionStatus.COMPLETED,
        summary="Created workbook.",
    )
    with session_scope(platform.engine) as db:
        db.add(root)
        db.add(child)
        db.commit()
        db.refresh(root)
        db.refresh(child)
        root_run = AgentRun(
            session_id=root.id,
            agent_type=AgentType.SUPERVISOR,
            provider="mock",
            model="mock",
            state=AgentState.COMPLETED,
        )
        db.add(root_run)
        db.commit()
        db.refresh(root_run)
        child_run = AgentRun(
            session_id=child.id,
            parent_id=root_run.id,
            agent_type=AgentType.BUILDER,
            provider="mock",
            model="mock",
            state=AgentState.COMPLETED,
        )
        db.add(child_run)
        inv = ToolInvocation(
            session_id=child.id,
            agent_run_id=child_run.id,
            tool_name="write_document",
            args_json=json.dumps({"path": str(target)}),
            ok=True,
        )
        db.add(inv)
        db.commit()
        db.refresh(inv)
        db.add(
            UndoJournal(
                action_id=inv.id,
                session_id=child.id,
                agent_run_id=child_run.id,
                tool="write_document",
                kind="file_delete",
                pre_inline=json.dumps({"path": str(target)}),
            )
        )
        db.commit()
        return str(root.id)


def test_mission_verification_flags_corrupt_teammate_deliverable(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "mission_ws"
    ws.mkdir()

    root_id = _seed_mission_with_teammate_file(platform, ws, "q4_budget.xlsx", corrupt=True)
    ver = verify_mission_deliverables(platform.engine, root_id)
    assert not ver["ok"]
    assert ver["checked"] == 1
    assert ver["failed"][0]["path"] == "q4_budget.xlsx"

    view = mission_view(platform, root_id)
    assert view is not None and view["found"]
    deliv = view["deliverable"]
    assert deliv["verification"]["ok"] is False
    assert "Deliverables check" in deliv["text"]
    assert "q4_budget.xlsx" in deliv["text"]


def test_mission_verification_passes_valid_teammate_deliverable(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "mission_ws"
    ws.mkdir()

    root_id = _seed_mission_with_teammate_file(platform, ws, "q4_budget.xlsx", corrupt=False)
    ver = verify_mission_deliverables(platform.engine, root_id)
    assert ver["ok"]
    assert ver["checked"] == 1
    assert ver["failed"] == []

    view = mission_view(platform, root_id)
    assert view is not None and view["found"]
    deliv = view["deliverable"]
    assert deliv["verification"]["ok"] is True
    assert deliv["text"] == "The team finished the workbook."


def test_mission_coordinator_runtime_fails_honestly_over_corrupt_teammate_output(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "mission_live"
    ws.mkdir()

    root_id = _seed_mission_with_teammate_file(platform, ws, "final_deck.xlsx", corrupt=True)
    with session_scope(platform.engine) as db:
        root_row = db.get(Session, root_id)
        assert root_row is not None
        root_sess = Session(**root_row.model_dump())

    platform.router = _ScriptedRouter([
        LLMResponse(text="Mission accomplished, final_deck.xlsx is ready."),
    ])
    runtime = AgentRuntime(platform)
    sup_def = get_agent_definition(AgentType.SUPERVISOR)
    run = asyncio.run(runtime.run(root_sess, sup_def))
    assert run.state == AgentState.FAILED, (run.state, run.result)
    assert "Deliverables check" in (run.result or "")
    assert "final_deck.xlsx" in (run.result or "")


# --------------------------------------------------------------------------- #
# 4. Regression tests: rehearsals, rename_file destination, rule-limits scope
# --------------------------------------------------------------------------- #


def test_extract_produced_paths_skips_rehearsed_and_tracks_rename_destination(tmp_path):
    from iron_jarvis.agents.runtime import _extract_produced_paths

    # Rehearsed tool results never record paths (disk was untouched).
    rehearsed = ToolResult(
        ok=True,
        output="Rehearsal: not done.",
        data={"rehearsed": True, "would": "run", "kind": "move"},
    )
    assert _extract_produced_paths(
        "rename_file",
        {"path": "old.pdf", "new_path": "new.pdf"},
        rehearsed,
        tmp_path,
    ) == []

    # Real rename_file tracks the destination (new_path / abs_path), never the old source path.
    real_rename = ToolResult(
        ok=True,
        output="renamed",
        data={
            "from": str(tmp_path / "sub" / "old.pdf"),
            "to": str(tmp_path / "sub" / "new.pdf"),
            "abs_path": str(tmp_path / "sub" / "new.pdf"),
        },
    )
    assert _extract_produced_paths(
        "rename_file",
        {"path": "sub/old.pdf", "new_path": "new.pdf"},
        real_rename,
        tmp_path,
    ) == [str(tmp_path / "sub" / "new.pdf")]

    # Bare new_path fallback preserves the source's parent folder and skips old path.
    bare_rename = ToolResult(ok=True, output="renamed")
    assert _extract_produced_paths(
        "rename_file",
        {"path": "sub/old.pdf", "new_path": "new.pdf"},
        bare_rename,
        tmp_path,
    ) == [str(tmp_path / "sub" / "new.pdf")]


def test_verify_run_deliverables_skips_rehearsals_and_allows_own_workspace_under_rule_limits(tmp_path):
    from iron_jarvis.agents.runtime import _verify_run_deliverables
    from iron_jarvis.deliverables.scope import TaskScope
    from iron_jarvis.reflex import limits as RL

    intake = tmp_path / "Intake"
    intake.mkdir()
    (intake / "2025_W2_smith.pdf").write_bytes(b"%PDF smith")  # tiny dummy fixture
    (intake / "b.txt").write_text("b", encoding="utf-8")

    # 1. Rehearsal session: verification is skipped completely even if dummy PDF is passed.
    reh_sess = Session(
        task="Rename W2s",
        agent_type=AgentType.BUILDER,
        provider="mock",
        model="mock",
        workspace_path=str(intake),
        options_json=json.dumps({"rehearsal_id": "reh_test_1"}),
    )
    res_reh = _verify_run_deliverables(None, reh_sess, [str(intake / "2025_W2_smith.pdf")])
    assert res_reh["ok"] is True and res_reh["checked"] == 0

    # 2. outside_changes returns [] when scope.root is equal to (or inside) a write_root.
    same_root_scope = TaskScope(
        root=intake,
        workspace=intake,
        deliverables=(),
        write_roots=(intake,),
    )
    assert DC.outside_changes(same_root_scope) == []

    # 3. Rule-limits scope: relative paths inside Intake pass cleanly without false outside changes.
    rule_opts = {RL.LIMITS_OPTION: {"rule_id": "rule_1", "folders": [str(intake)]}}
    rule_scope = RL.scope_for(rule_opts, intake)
    assert rule_scope is not None
    rule_sess = Session(
        task="File it",
        agent_type=AgentType.BUILDER,
        provider="mock",
        model="mock",
        workspace_path=str(intake),
        options_json=json.dumps(rule_opts),
    )
    res_rule = _verify_run_deliverables(None, rule_sess, ["b.txt"], task_scope=rule_scope)
    assert res_rule["ok"] is True, res_rule
    assert res_rule["outside_changes"] == []
    assert res_rule["checked"] == 1

