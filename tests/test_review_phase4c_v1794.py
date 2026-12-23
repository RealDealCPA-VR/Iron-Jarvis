"""Falsifiable regression suite for Phase 4C (v1.794.0) architectural deduplication.

Covers all five Phase 4C tracks:
1. Unified ``CodingSessionAdapter`` & ``daemon/routes/_coding_shared.py``
2. Shared ``daemon/chat_engine/`` modules + monkeypatch propagation
3. ``improvement/`` -> ``improve/`` merge with ``sys.modules`` alias shim & zero cycle
4. Flat decomposition of ``routes/agents.py``, ``routes/comm.py``, ``routes/system.py``
   with exact route-table order parity, ``GET /vault`` absence, and facade re-exports
5. Declarative ``settings/record_helpers.py`` + ``settings/record_registry.py``
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "iron_jarvis"


def _read_norm(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


# ---------------------------------------------------------------------------
# Track 1: CodingSessionAdapter & routes/_coding_shared.py
# ---------------------------------------------------------------------------


class TestTrack1CodingShared:
    def test_adapters_conform_to_protocol_and_preserve_surface_wording(self):
        from iron_jarvis.daemon.routes import _coding_shared as CS

        code_ad = CS.CodeSessionAdapter(
            session_id="s-code",
            engine_of=lambda: None,
            setup_of=lambda _row: {},
            facts={"branch": "feat/code"},
        )
        hosted_ad = CS.HostedSessionAdapter(session_id="s-tool", engine=None)

        assert isinstance(code_ad, CS.CodingSessionAdapter)
        assert isinstance(hosted_ad, CS.CodingSessionAdapter)
        assert code_ad.kind == "code" and code_ad.discard_subject == "The worktree"
        assert hosted_ad.kind == "tool" and hosted_ad.discard_subject == "Its copy of the folder"
        assert code_ad.branch_for_press({}) == "feat/code"
        assert hosted_ad.branch_for_press({"branch": "feat/hosted"}) == "feat/hosted"

    def test_format_discard_note_variants_and_leftover_clause(self):
        from iron_jarvis.daemon.routes._coding_shared import format_discard_note

        moved = format_discard_note({"moved": True}, "ij/demo", subject="The worktree")
        assert "The worktree is in Iron Jarvis's trash" in moved
        assert "ij/demo" in moved
        assert "leftover" not in moved.lower()

        gone = format_discard_note(
            {"moved": False, "leftover": "/tmp/locked-dir"},
            "ij/demo",
            subject="Its copy of the folder",
        )
        assert "Its copy of the folder was already gone" in gone
        assert "/tmp/locked-dir" in gone
        assert "deleted once nothing uses it" in gone

    def test_git_refused_and_attempt_error_response_preserve_status_and_overrides(self):
        from iron_jarvis.daemon.routes._coding_shared import (
            attempt_error_response,
            git_refused_response,
        )
        from iron_jarvis.harness import attempts as A
        from iron_jarvis.harness import branches as B

        refused = git_refused_response(B.GitRefused("Nothing to commit.", status=409, details="clean tree"))
        assert refused.status_code == 409
        body = json.loads(refused.body)
        assert body == {"detail": "Nothing to commit.", "details": "clean tree"}

        att_resp = attempt_error_response(A.AttemptsRefused("Too many copies.", status=400))
        assert att_resp.status_code == 400
        assert json.loads(att_resp.body)["detail"] == "Too many copies."

        class _LockBusy(Exception):
            status = 409

        busy = attempt_error_response(
            _LockBusy("busy-marker"),
            git_busy_match="busy-marker",
            git_busy_override="A git step is running; wait a moment.",
        )
        assert busy.status_code == 409
        assert json.loads(busy.body)["detail"] == "A git step is running; wait a moment."

        with pytest.raises(RuntimeError, match="boom"):
            attempt_error_response(RuntimeError("boom"))

    def test_resolve_session_card_reason_codes(self, monkeypatch):
        from iron_jarvis.daemon.routes import _coding_shared as CS
        from iron_jarvis.harness import branches as B
        from iron_jarvis.harness import council_hosts as CH
        from iron_jarvis.harness import sessions as S
        from iron_jarvis.hosted import session_git as SG
        from iron_jarvis.hosted import store as HSTORE

        monkeypatch.setattr(S, "get_row", lambda _eng, _cid: None)
        assert CS.resolve_session_card(None, "code", "c1") == (None, "missing")

        hidden_row = SimpleNamespace(archived_at=None)
        monkeypatch.setattr(S, "get_row", lambda _eng, _cid: hidden_row)
        monkeypatch.setattr(CH, "is_hidden", lambda _row: True)
        assert CS.resolve_session_card(None, "code", "c1", reject_hidden=True) == (None, "hidden")

        archived_row = SimpleNamespace(archived_at="2026-01-01T00:00:00Z")
        monkeypatch.setattr(S, "get_row", lambda _eng, _cid: archived_row)
        monkeypatch.setattr(S, "_setup", lambda _row: {})
        monkeypatch.setattr(S, "checkout_of", lambda _row: "/repo")
        monkeypatch.setattr(B, "facts_of", lambda _setup: {"branch": "b1", "worktree": "/wt"})
        assert CS.resolve_session_card(None, "code", "c1") == (None, "archived")

        no_branch_row = SimpleNamespace(archived_at=None)
        monkeypatch.setattr(S, "get_row", lambda _eng, _cid: no_branch_row)
        monkeypatch.setattr(B, "facts_of", lambda _setup: {})
        assert CS.resolve_session_card(None, "code", "c1") == (None, "no_branch")

        hosted_council = SimpleNamespace(archived_at=None, council_of="parent-1")
        monkeypatch.setattr(HSTORE, "get", lambda _eng, _cid: hosted_council)
        monkeypatch.setattr(SG, "facts_of", lambda _row: {"branch": "b2"})
        monkeypatch.setattr(SG, "checkout_of", lambda _row: "/repo")
        assert CS.resolve_session_card(None, "tool", "t1", reject_council_attempt=True) == (
            None,
            "council_attempt",
        )

        ok_row = SimpleNamespace(archived_at=None, council_of="")
        monkeypatch.setattr(HSTORE, "get", lambda _eng, _cid: ok_row)
        card, reason = CS.resolve_session_card(None, "tool", "t1", reject_council_attempt=True)
        assert reason == "" and card is not None
        assert card.kind == "tool" and card.facts == {"branch": "b2"}

    def test_coding_shared_has_no_task_reads_or_folder_lock_calls(self):
        """AST pins (H3/H12) require .task reads and folder_locked() calls to stay in owning routes."""
        src = _read_norm(SRC / "daemon" / "routes" / "_coding_shared.py")
        tree = ast.parse(src)
        task_reads = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "task"
        ]
        lock_calls = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Attribute) and node.func.attr == "folder_locked")
                or (isinstance(node.func, ast.Name) and node.func.id == "folder_locked")
            )
        ]
        assert task_reads == [], f"Unexpected .task attribute reads at lines {task_reads}"
        assert lock_calls == [], f"Unexpected folder_locked() calls at lines {lock_calls}"

    @pytest.mark.asyncio
    async def test_start_verified_landing_releases_prior_holds_when_second_hold_raises(self, monkeypatch):
        """MUST-FIX #2: exception during 2nd _hold_tool releases 1st hold and deduplicates tool_sids."""
        from iron_jarvis.daemon.routes import _coding_shared as CS
        from iron_jarvis.daemon.routes import board_act as BA

        calls: list[str] = []
        released: list[str] = []

        async def fake_hold_tool(_d, sid):
            calls.append(sid)
            if sid == "s2":
                raise RuntimeError("hold-2-boom")
            return (lambda s=sid: released.append(s)), ""

        monkeypatch.setattr(BA, "_hold_tool", fake_hold_tool)

        with pytest.raises(RuntimeError, match="hold-2-boom"):
            await CS.start_verified_landing(
                SimpleNamespace(),
                "code:x",
                {"id": "prev-1", "base": "main"},
                "prev-1",
                {"id": "prev-1"},
                ["s1", "s1", "s2"],
            )
        assert calls == ["s1", "s2"], f"Duplicate s1 was not deduplicated: {calls}"
        assert released == ["s1"], f"First hold leaked on exception: {released}"


# ---------------------------------------------------------------------------
# Track 2: daemon/chat_engine/ shared package & monkeypatch propagation
# ---------------------------------------------------------------------------


class TestTrack2ChatEngine:
    def test_chat_engine_init_does_not_shadow_submodules(self):
        import iron_jarvis.daemon.chat_engine as ce

        for sub in ("context", "sections", "prep", "post_checks", "tool_bookkeeping"):
            mod = importlib.import_module(f"iron_jarvis.daemon.chat_engine.{sub}")
            assert getattr(ce, sub, mod) is mod
            assert not callable(getattr(ce, sub, None))

    def test_context_module_propagates_chat_turn_monkeypatches(self, monkeypatch):
        from iron_jarvis.daemon import chat_turn as CT
        from iron_jarvis.daemon.chat_engine import context as ctx_mod

        fake_d = SimpleNamespace(
            platform=SimpleNamespace(
                config=SimpleNamespace(default_provider="openai", default_model="gpt-4o")
            )
        )
        monkeypatch.setattr(CT, "_context_window", lambda _d, _p, _m: 42_000)
        assert ctx_mod._local_effective_window(fake_d, "openai", "gpt-4o") == 42_000

        fake_catalog = {"at": 1e18, "rows": {"gpt-6-demo": 123_456}, "busy": False}
        monkeypatch.setattr(CT, "_CODEX_CATALOG", fake_catalog)
        assert ctx_mod.codex_context_window("gpt-6-demo") == 123_456

        fake_learned: dict[Any, Any] = {}
        monkeypatch.setattr(CT, "_LEARNED_WINDOWS", fake_learned)
        ctx_mod.learn_window(fake_d, "openai", "gpt-4o", 32_000)
        assert ctx_mod.learned_window(fake_d, "openai", "gpt-4o") == 32_000
        assert len(fake_learned) == 1

    def test_chat_turn_codex_home_monkeypatch_controls_refresh_codex_windows(self, tmp_path, monkeypatch):
        """MUST-FIX #3: monkeypatching chat_turn._codex_home propagates into refresh_codex_windows()."""
        from iron_jarvis.daemon import chat_turn as CT

        cache_file = tmp_path / "models_cache.json"
        cache_file.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "slug": "gpt-phase4c-custom",
                            "display_name": "GPT Phase4C",
                            "visibility": "list",
                            "priority": 1,
                            "context_window": 200_000,
                            "effective_context_window_percent": 90,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        fresh_catalog: dict[str, Any] = {"at": 0.0, "rows": None, "busy": False}
        monkeypatch.setattr(CT, "_CODEX_CATALOG", fresh_catalog)
        monkeypatch.setattr(CT, "_codex_home", lambda: tmp_path)

        rows = CT.refresh_codex_windows()
        assert rows is not None and rows.get("gpt-phase4c-custom") == 180_000
        assert CT.codex_context_window("gpt-phase4c-custom") == 180_000

    def test_build_trust_and_arming_state_honors_deny_overrides(self):
        from iron_jarvis.daemon.chat_engine.prep import build_trust_and_arming_state

        d = SimpleNamespace(platform=SimpleNamespace(registry=object()))
        body = SimpleNamespace(approval_mode="strict", granted_tools=["read_file", "shell"])
        armed_grant: set[str] = {"read_file"}

        state = build_trust_and_arming_state(
            d,
            body,
            eligible_tools={"read_file", "shell"},
            overrides={"shell": "deny"},
            armed_grant=armed_grant,
            conversation_grants_fn=lambda _reg, granted, elig: set(granted or ()) & set(elig),
            normalize_approval_mode_fn=lambda m: str(m or "ask"),
        )
        assert state.auto_mode == "strict"
        assert state.card_grants == {"read_file"}
        assert "shell" not in armed_grant
        assert "read_file" in armed_grant

    def test_record_tool_artifacts_ignores_relative_created_paths_and_resolves_docs(self, tmp_path):
        from iron_jarvis.daemon.chat_engine.tool_bookkeeping import record_tool_artifacts

        abs_created = str((tmp_path / "made.txt").resolve())
        res = SimpleNamespace(
            data={"path": "sub/report.md"},
            created_paths=["relative/untrusted.txt", abs_created],
        )
        made_docs: list[str] = []
        remembered: list[Any] = []
        config_cards: list[Any] = []
        media_made: list[str] = []

        record_tool_artifacts(
            "write_document",
            res,
            tmp_path,
            made_docs=made_docs,
            remembered=remembered,
            config_cards=config_cards,
            media_made=media_made,
        )
        expected_doc = str((tmp_path / "sub" / "report.md").resolve())
        assert expected_doc in made_docs
        assert abs_created in made_docs
        assert all(Path(p).is_absolute() for p in made_docs)

    def test_evaluate_post_turn_notes_and_build_reply_payload_contract(self):
        from iron_jarvis.core import auto_approve as _auto
        from iron_jarvis.daemon.chat_engine.post_checks import (
            PostNoticeBundle,
            build_reply_payload,
            evaluate_post_turn_notes,
        )
        from iron_jarvis.eval.pricing import UsageTally

        text, declined = evaluate_post_turn_notes(
            reply="Here is the answer.",
            workflow_draft=None,
            cut_end="",
            tools_used=[],
            last_tool_output="",
            f_refusal=None,
            failed_calls={},
            refused_tools=[],
            stopped_note="step cap hit",
            lang_note="",
            plan_note="earlier turns trimmed",
            footnote_place="chat",
            surface="chat",
        )
        assert declined is False
        assert "_Note: step cap hit._" in text
        assert "_Note: earlier turns trimmed._" in text

        notices = PostNoticeBundle(
            suggestion=None,
            client_question=None,
            review_line=None,
            repeat_line=None,
            work_notice=None,
            door_entries=[],
            evidence_rec=None,
            checked=None,
            second={},
        )
        fake_platform = SimpleNamespace(providers=None)
        fake_d = SimpleNamespace(platform=fake_platform)
        fake_body = SimpleNamespace(messages=[], thread_id="")
        fake_grounding = SimpleNamespace(
            folder_rules_used=["CLAUDE.md"],
            late_receipt=lambda: {},
            used_items=(),
            used_more=0,
        )
        fake_plan = SimpleNamespace(as_dict=lambda: {"used": 100})
        fake_tally = UsageTally()
        payload = build_reply_payload(
            fake_d,
            fake_body,
            reply=text,
            route_provider="mock",
            route_model="mock-v1",
            route_requested="",
            route_reason="default",
            route_reasoning="",
            route_from="",
            route_why="",
            text_only_pick=False,
            harness=None,
            cut_times=0,
            cut_end="",
            auto_record=_auto.AutoRecord(),
            resources_receipt=[],
            thread_refs_receipt=[],
            grounding=fake_grounding,
            tools_used=[],
            truncated=False,
            declined_reply=False,
            remembered=[],
            config_cards=[],
            notices=notices,
            doors=[],
            adapted=None,
            trust_state={"level": "full", "reason": "", "note": None, "low": False},
            made_docs=[],
            auto_armed=[],
            approved=[],
            denied_tools=[],
            escalate=False,
            escalate_reason="",
            escalate_agent=None,
            workflow_draft=None,
            tally=fake_tally,
            usage_in=10,
            usage_out=20,
            plan=fake_plan,
            context_report={"level": "ok"},
            refit_note={},
            brain=None,
            workflow_run_info={"run_id": "wr-1", "name": "daily"},
            step_limit=None,
            prior_results=[],
            platform=fake_platform,
            stream_only_fields={"plan_now": True},
        )
        assert payload["folder_rules"] == ["CLAUDE.md"]
        assert payload["workflow_run"] == {"run_id": "wr-1", "name": "daily"}
        assert payload["plan_now"] is True
        assert "refused" not in payload
        assert "step_limit" not in payload
        assert "prior_tool_results" not in payload


# ---------------------------------------------------------------------------
# Track 3: improvement/ -> improve/ merge & sys.modules shim identity
# ---------------------------------------------------------------------------


class TestTrack3ImproveMerge:
    def test_sys_modules_shims_alias_identical_module_objects(self, monkeypatch):
        imp_engine = importlib.import_module("iron_jarvis.improve.engine")
        shim_engine = importlib.import_module("iron_jarvis.improvement.engine")
        imp_models = importlib.import_module("iron_jarvis.improve.outcome_models")
        shim_models = importlib.import_module("iron_jarvis.improvement.models")

        assert shim_engine is imp_engine
        assert sys.modules["iron_jarvis.improvement.engine"] is imp_engine
        assert shim_models is imp_models
        assert sys.modules["iron_jarvis.improvement.models"] is imp_models

        # Monkeypatching the legacy path mutates the canonical module object directly.
        sentinel = lambda *_a, **_kw: False  # noqa: E731
        monkeypatch.setattr("iron_jarvis.improvement.engine.self_dev_available", sentinel)
        assert imp_engine.self_dev_available is sentinel

    def test_improve_package_has_zero_imports_from_improvement(self):
        improve_dir = SRC / "improve"
        offenders: list[str] = []
        for py in sorted(improve_dir.glob("*.py")):
            tree = ast.parse(_read_norm(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if "improvement" in alias.name.split("."):
                            offenders.append(f"{py.name}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if "improvement" in mod.split("."):
                        offenders.append(f"{py.name}:{node.lineno} from {mod}")
        assert offenders == [], f"Cycle reintroduced: {offenders}"


# ---------------------------------------------------------------------------
# Track 4: Flat split of agents / comm / system routes — exact order & facade
# ---------------------------------------------------------------------------


class TestTrack4RouteSplits:
    def test_split_route_modules_live_flat_and_facades_reexport_symbols(self):
        routes_dir = SRC / "daemon" / "routes"
        expected_flat = [
            "agents_mcp.py",
            "agents_remote.py",
            "agents_files.py",
            "agents_panel.py",
            "comm_integrations.py",
            "comm_email_notify.py",
            "system_activity.py",
            "system_schedules.py",
        ]
        for fname in expected_flat:
            assert (routes_dir / fname).is_file(), f"Missing flat route module: {fname}"

        from iron_jarvis.daemon.routes import agents as agents_mod
        from iron_jarvis.daemon.routes import comm as comm_mod
        from iron_jarvis.daemon.routes import system as system_mod

        for sym in (
            "register",
            "add_mcp_pack",
            "remove_mcp_pack",
            "update_mcp_pack",
            "reload_mcp_pack",
            "launcher_ready",
            "_open_folder",
            "_generate_avatar_bytes",
            "append_to_chat_thread",
        ):
            assert hasattr(agents_mod, sym), f"routes.agents missing {sym}"

        for sym in (
            "register",
            "KEPT_INTEGRATION_KEYS",
            "PLAIN_BOX_HOLDS_KEY",
            "_plain_box_holds_a_key",
            "merged_integration_config",
            "shown_integration_config",
            "two_way_note",
            "run_chat_turn",
        ):
            assert hasattr(comm_mod, sym), f"routes.comm missing {sym}"

        for sym in (
            "register",
            "activity_snapshot",
            "_background_running",
            "_browser_health",
            "_code_counts",
            "_KEEP_UNDERSTOOD",
        ):
            assert hasattr(system_mod, sym), f"routes.system missing {sym}"

    def test_route_order_invariants_and_get_vault_stays_deleted(self, tmp_path, monkeypatch):
        from iron_jarvis.daemon.app import create_app

        monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path))
        app = create_app(str(tmp_path))
        try:
            routes = [
                (r.path, tuple(sorted(r.methods or ())))
                for r in app.routes
                if hasattr(r, "methods") and hasattr(r, "path")
            ]
            # GET /vault was removed in Phase 4A and must never return.
            assert not any(path == "/vault" and "GET" in methods for path, methods in routes)

            # Static /agents/* sub-paths must remain registered BEFORE /agents/{name}
            # (compare LAST index of each static route against FIRST index of parameterized route).
            first_idx: dict[str, int] = {}
            last_idx: dict[str, int] = {}
            for idx, (path, _m) in enumerate(routes):
                first_idx.setdefault(path, idx)
                last_idx[path] = idx
            agent_param_first = first_idx["/agents/{name}"]
            for static_path in (
                "/agents/roster",
                "/agents/mentionable",
                "/agents/remote",
                "/agents/task-door",
                "/agents/faces",
            ):
                assert static_path in last_idx, f"Missing route {static_path}"
                assert last_idx[static_path] < agent_param_first, (
                    f"{static_path} (last={last_idx[static_path]}) registered after "
                    f"/agents/{{name}} (first={agent_param_first})"
                )

            # Key split endpoints from comm & system stay registered at exact paths.
            for required in (
                "/mcp/servers",
                "/webhooks",
                "/secrets",
                "/comm/telegram/detect-chat",
                "/comm/notify",
                "/comm/email/compose",
                "/schedules",
                "/system/activity",
                "/health",
            ):
                assert required in first_idx, f"Missing route {required}"
        finally:
            eng = getattr(getattr(app.state, "platform", None), "engine", None)
            if eng is not None:
                eng.dispose()

    def test_system_code_counts_monkeypatch_propagates_to_health_and_activity_snapshot(
        self, tmp_path, monkeypatch
    ):
        """MUST-FIX #1: monkeypatching routes.system._code_counts affects /health and activity_snapshot."""
        from fastapi.testclient import TestClient

        from iron_jarvis.daemon.app import create_app
        from iron_jarvis.daemon.routes import system as sys_mod

        monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path))
        monkeypatch.setattr(
            sys_mod,
            "_code_counts",
            lambda _d: {"running": 3, "working": 1, "tools": ["codex"]},
        )
        app = create_app(str(tmp_path))
        try:
            with TestClient(app) as client:
                health = client.get("/health")
                assert health.status_code == 200, health.text
                rr = health.json()["replies"]
                assert rr["build_app"] == 3
                assert rr["waiting"] >= 2

                act = client.get("/system/activity")
                assert act.status_code == 200, act.text
                body = act.json()
                assert body["code_replies"] == 3
                assert body["code_tools"] == ["codex"]
                assert body["working"] is True
        finally:
            eng = getattr(getattr(app.state, "platform", None), "engine", None)
            if eng is not None:
                eng.dispose()


# ---------------------------------------------------------------------------
# Track 5: settings/record_helpers.py + settings/record_registry.py
# ---------------------------------------------------------------------------


class TestTrack5RecordRegistryAndHelpers:
    def test_pending_desc_and_strip_pressed_flag_and_text_helpers(self):
        from iron_jarvis.settings import record_helpers as H

        # clear_on_note=True clears after one note
        pd_once = H.PendingDesc("test_pd_once", clear_on_note=True)
        d1 = {"pre_inline": json.dumps({"before": 1})}
        pd_once.stash(d1)
        pd_once.note(after=2)
        assert json.loads(d1["pre_inline"]) == {"before": 1, "after": 2}
        pd_once.note(extra=3)
        assert json.loads(d1["pre_inline"]) == {"before": 1, "after": 2}

        # clear_on_note=False allows repeated notes before next stash
        pd_keep = H.PendingDesc("test_pd_keep", clear_on_note=False)
        d2 = {"pre_inline": json.dumps({"before": "a"})}
        pd_keep.stash(d2)
        pd_keep.note(step1=True)
        pd_keep.note(step2=True)
        assert json.loads(d2["pre_inline"]) == {"before": "a", "step1": True, "step2": True}
        pd_keep.stash(None)

        stripped = H.strip_pressed_flag({"pre_inline": json.dumps({"k": 1, "pressed": True})})
        assert stripped is not None
        assert json.loads(stripped["pre_inline"]) == {"k": 1}
        assert H.strip_pressed_flag(None) is None

        assert H.fold_key("My-App_01!") == "myapp01"
        assert H.is_network_folder(r"\\server\share\docs") is True
        assert H.is_network_folder("//server/share") is True
        assert H.is_network_folder("/local/path") is False
        assert H.quote_text("  hello   world  ") == "“hello world”"
        assert H.quote_text("abcdefghij", cap=5, ellipsis=True) == "“abcd…”"

    def test_record_registry_covers_every_delegated_snap_and_dispatches_cleanly(self):
        from iron_jarvis.settings import record_registry as RR
        from iron_jarvis.settings import records as R

        snaps = RR.build_delegated_snaps()
        for fam in RR.RECORD_FAMILIES:
            if fam.snap_mode != "none":
                for kind in fam.kinds:
                    assert kind in snaps, f"Missing snap for {fam.id}:{kind}"
                    assert kind in R._SNAP, f"records._SNAP missing delegated kind {kind}"

        # Unknown record kind returns None from restore_delegated (caller handles fallback).
        assert RR.restore_delegated(None, "unknown_kind_xyz", "", None, {}, error_cls=ValueError) is None

        # Delegated tools load cleanly with unique tool names.
        tools = RR.delegated_record_tools(SimpleNamespace())
        names = [t.name for t in tools]
        assert len(names) > 0
        assert len(names) == len(set(names)), f"Duplicate tool names: {names}"
