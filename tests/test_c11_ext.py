"""Cycle 11 Track 11A regression tests covering C11-A1 through C11-A13.

All tests are offline, deterministic, portable across Windows and Linux,
use isolated temporary SQLite databases/workspaces, contain zero secret-shaped
literals, touch zero live services, and use zero bare sleeps.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient


def _add_client(engine: Any, name: str, folder: str) -> dict[str, Any]:
    from iron_jarvis.workmap.clients import store as client_store

    return client_store.create(
        SimpleNamespace(engine=engine, event_bus=None),
        name=name,
        folder=folder,
    )

# =========================================================================== #
# C11-A1 (P0): Brain Profile build_turn() Client Wall enforcement
# =========================================================================== #


def test_c11_a1_brain_build_turn_enforces_client_wall_and_fails_closed(
    tmp_path: Path, monkeypatch
):
    from iron_jarvis.brain import profiles as BP
    from iron_jarvis.brain import turn as BT
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.ltm.manager import LongTermMemory
    from iron_jarvis.ltm.obsidian import ObsidianConnector
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    BT.forget_guides()
    eng = make_engine(str(tmp_path / "c11_a1.db"))
    init_db(eng)

    vault = tmp_path / "vault"
    acme_dir = vault / "acme"
    acme_notes = acme_dir / "brain_notes"
    acme_notes.mkdir(parents=True)
    beta_dir = vault / "beta"
    beta_dir.mkdir(parents=True)

    (acme_notes / "merger-terms.md").write_text(
        "# Acme Merger Terms\nAcme Corp confidential acquisition price code PROJECT-ZEBRA.\n",
        encoding="utf-8",
    )
    (vault / "general-note.md").write_text(
        "# General Note\nShared firm handbook code GENERAL-OK-42.\n",
        encoding="utf-8",
    )

    c_acme = _add_client(eng, "Acme Corp", str(acme_dir))
    c_beta = _add_client(eng, "Beta LLC", str(beta_dir))
    assert c_acme["client"]["id"] != c_beta["client"]["id"]

    ltm = LongTermMemory()
    conn = ObsidianConnector(vault)
    conn.name = "vault"
    ltm.register(conn)

    platform = SimpleNamespace(
        engine=eng,
        ltm=ltm,
        skills=None,
        config=SimpleNamespace(home=str(tmp_path), brain_profile=""),
    )
    prof = BP.BrainProfileStore(platform).create(
        {
            "name": "Firm Vault",
            "primary": "vault",
            "guide_ref": "acme/brain_notes/merger-terms.md",
            "search_first": True,
        }
    )
    platform.config.brain_profile = prof["id"]

    wall_a = wall.turn_wall(eng, str(acme_dir), "")
    wall_b = wall.turn_wall(eng, str(beta_dir), "")
    assert wall_a.owner is not None and wall_b.owner is not None
    assert wall_a.owner != wall_b.owner

    # 1. Under Client A: Client A sees its own guide and note (warms _GUIDE_CACHE).
    with wall.turn_scope(wall_a):
        out_a = BT.build_turn(platform, None, "merger terms PROJECT-ZEBRA")
    assert "PROJECT-ZEBRA" in out_a.block
    assert out_a.receipt is not None
    assert out_a.receipt["guide"] == "loaded"
    assert (out_a.receipt["searched"] or 0) >= 1

    # 2. Under Client B (with _GUIDE_CACHE already warm!): Client A guide and
    # LTM search hits are BOTH withheld; general non-client notes remain usable.
    with wall.turn_scope(wall_b):
        out_b = BT.build_turn(platform, None, "merger terms PROJECT-ZEBRA")
        out_b_gen = BT.build_turn(platform, None, "handbook GENERAL-OK-42")
    assert "PROJECT-ZEBRA" not in out_b.block
    assert out_b.receipt is not None
    assert out_b.receipt["guide"] == "withheld"
    assert out_b.receipt["searched"] == 0
    assert "GENERAL-OK-42" in out_b_gen.block
    assert "PROJECT-ZEBRA" not in out_b_gen.block

    # 3. Fail closed when Client Wall map cannot be read under active wall.
    def _boom(_engine):
        raise client_store.ClientsUnreadable("db locked")

    monkeypatch.setattr(client_store, "load_wall_map", _boom)
    with wall.turn_scope(wall_b):
        out_fail = BT.build_turn(platform, None, "handbook GENERAL-OK-42")
    assert "PROJECT-ZEBRA" not in out_fail.block
    assert "GENERAL-OK-42" not in out_fail.block
    assert "wall_unreadable" in out_fail.notes
    assert out_fail.receipt is not None and out_fail.receipt["guide"] == "unreadable"
    BT.forget_guides()


# =========================================================================== #
# C11-A2 (P0): Multi-Harness Team & MCP Delegation privilege / read-only caps
# =========================================================================== #


def test_c11_a2_resolve_seat_mode_enforces_read_only_and_parent_strictness():
    from iron_jarvis.hosted import handoff as HO
    from iron_jarvis.hosted import multi_team as MT

    # Read-only seats never honor auto/edits on harnesses that have stricter modes.
    m_cc_auto = MT._resolve_seat_mode("claude-code", "auto", read_only=True)
    assert m_cc_auto == "plan"
    assert HO.strictness("claude-code", m_cc_auto) == HO.READS_ONLY

    m_cc_edits = MT._resolve_seat_mode("claude-code", "edits", read_only=True)
    assert m_cc_edits == "plan"

    m_grok_auto = MT._resolve_seat_mode("grok", "auto", read_only=True)
    assert m_grok_auto == "ask"
    assert HO.strictness("grok", m_grok_auto) == HO.ASKS

    # Strict read-only refuses harnesses lacking a READS_ONLY mode.
    for no_ro in ("pi", "antigravity", "grok"):
        with pytest.raises(MT.MultiTeamError):
            MT._resolve_seat_mode(no_ro, "plan", read_only=True, strict_read_only=True)

    # Parent strictness clamping: plan -> auto clamps to plan; ask -> auto clamps to ask.
    assert (
        MT._resolve_seat_mode(
            "claude-code",
            "auto",
            read_only=False,
            parent_harness="claude-code",
            parent_mode="plan",
        )
        == "plan"
    )
    assert (
        MT._resolve_seat_mode(
            "claude-code",
            "auto",
            read_only=False,
            parent_harness="claude-code",
            parent_mode="ask",
        )
        == "ask"
    )

    # Parent in plan or ask refuses pi (strictness=3) and antigravity (strictness=2).
    for pmode in ("plan", "ask"):
        with pytest.raises(MT.MultiTeamError):
            MT._resolve_seat_mode(
                "pi", "", read_only=False, parent_harness="claude-code", parent_mode=pmode
            )
        with pytest.raises(MT.MultiTeamError):
            MT._resolve_seat_mode(
                "antigravity",
                "",
                read_only=False,
                parent_harness="claude-code",
                parent_mode=pmode,
            )

    # Positive control: auto parent (strictness=3) allows pi worker.
    assert (
        MT._resolve_seat_mode(
            "pi", "", read_only=False, parent_harness="claude-code", parent_mode="auto"
        )
        == "own"
    )


@pytest.mark.asyncio
async def test_c11_a2_helper_turn_and_delegate_tool_clamp_refuse_and_cap_concurrency(
    tmp_path: Path, monkeypatch
):
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.hosted import jarvis_tools as JT
    from iron_jarvis.hosted import multi_team as MT
    from iron_jarvis.hosted import service as S
    from iron_jarvis.hosted import store

    work = tmp_path / "repo"
    work.mkdir()
    eng = make_engine(str(tmp_path / "c11_a2.db"))
    init_db(eng)

    parent_plan = store.create(
        eng,
        harness="claude-code",
        folder=str(work),
        mode="plan",
        title="Plan parent",
    )
    store.update(eng, parent_plan.id, capabilities_json=json.dumps({"delegate": True}))

    created_payloads: list[dict[str, Any]] = []

    class _FakeTurn:
        id = "turn-1"
        running = False

        def __init__(self) -> None:
            self.finished = asyncio.Event()
            self.finished.set()

    class _FakeSvc:
        def __init__(self) -> None:
            self.engine = eng
            self.home = tmp_path
            self.live: dict[str, Any] = {}
            self.platform = SimpleNamespace(
                engine=eng, config=SimpleNamespace(autonomy_kill_switch=False)
            )

        async def _row(self, sid: str):
            return store.get(eng, sid)

        async def create(self, body: dict[str, Any]) -> dict[str, Any]:
            created_payloads.append(dict(body))
            hrow = store.create(
                eng,
                harness=body["harness"],
                folder=body["folder"],
                mode=body["mode"],
                title=body["title"],
            )
            return {"id": hrow.id}

        async def start_turn(self, sid: str, prompt: str, turn_id: str):
            return _FakeTurn()

        async def interrupt(self, sid: str):
            return None

        async def archive(self, sid: str):
            return None

        def harnesses(self):
            return [{"id": h, "installed": True, "signed_in": True} for h in MT.ALL_HARNESSES]

    svc = _FakeSvc()
    monkeypatch.setattr(S, "service_for", lambda _p: svc)
    monkeypatch.setattr(S, "binary_for", lambda _h: ["fake-bin"])
    from iron_jarvis.hosted import antigravity_catalog as ACC
    from iron_jarvis.hosted import grok as GK
    from iron_jarvis.hosted import handoff as HO

    monkeypatch.setattr(GK, "signed_in", lambda: True)
    monkeypatch.setattr(ACC, "sign_in_state", lambda *a, **k: True)
    monkeypatch.setattr(HO, "helper_account", lambda *_a, **_k: "")

    async def _fake_events(*_a, **_k):
        return []

    monkeypatch.setattr(HO, "_turn_events", _fake_events)
    monkeypatch.setattr(
        HO,
        "summarize",
        lambda *_a, **_k: {"reply": "ok", "files": [], "status": "completed", "error": ""},
    )

    # 1. run_hosted_helper_turn clamps plan->auto down to plan.
    req_clamp = MT.RoleTurnRequest(
        parent_sid=parent_plan.id,
        run_id="r1",
        role="delegate",
        seat_name="delegate-claude",
        harness="claude-code",
        model="",
        effort="",
        mode="auto",
        folder=str(work),
        prompt="Inspect files",
        read_only=False,
        round_num=1,
    )
    res_clamp = await MT.run_hosted_helper_turn(svc, req_clamp, asyncio.Event())
    assert res_clamp.ok is True, res_clamp.error
    assert created_payloads and created_payloads[-1]["mode"] == "plan"

    # 2. run_hosted_helper_turn refuses plan->pi (zero svc.create calls).
    before = len(created_payloads)
    req_pi = MT.RoleTurnRequest(
        parent_sid=parent_plan.id,
        run_id="r2",
        role="delegate",
        seat_name="delegate-pi",
        harness="pi",
        model="",
        effort="",
        mode="own",
        folder=str(work),
        prompt="Run shell",
        read_only=False,
        round_num=1,
    )
    res_pi = await MT.run_hosted_helper_turn(svc, req_pi, asyncio.Event())
    assert res_pi.ok is False
    assert len(created_payloads) == before

    # 3. execute_delegate_tool refuses plan->pi and plan->antigravity review.
    grant = SimpleNamespace(
        pane_id=JT.grant_id(parent_plan.id),
        allows=lambda k: k == MT.DELEGATE_CAPABILITY,
    )
    d = SimpleNamespace(platform=svc.platform)
    res_del_pi = await MT.execute_delegate_tool(
        d, grant, MT.TOOL_DELEGATE, {"harness": "pi", "task": "edit code"}
    )
    assert res_del_pi["isError"] is True

    res_rev_agy = await MT.execute_delegate_tool(
        d, grant, MT.TOOL_REVIEW, {"harness": "antigravity", "focus": "audit"}
    )
    assert res_rev_agy["isError"] is True

    # 4. Concurrency cap (MAX_CONCURRENT_DELEGATES == 3) per parent session.
    mgr = MT.manager_for(svc)
    gate = asyncio.Event()
    started = 0
    all_three = asyncio.Event()

    async def _holding_runner(_svc, req: MT.RoleTurnRequest, _c: asyncio.Event):
        nonlocal started
        started += 1
        if started >= MT.MAX_CONCURRENT_DELEGATES:
            all_three.set()
        await gate.wait()
        return MT.RoleTurnResult(ok=True, output=f"done {req.mode}")

    mgr.runner = _holding_runner
    in_flight = [
        asyncio.create_task(
            MT.execute_delegate_tool(
                d,
                grant,
                MT.TOOL_DELEGATE,
                {"harness": "claude-code", "mode": "plan", "task": f"job {i}"},
            )
        )
        for i in range(MT.MAX_CONCURRENT_DELEGATES)
    ]
    await asyncio.wait_for(all_three.wait(), timeout=5.0)
    fourth = await MT.execute_delegate_tool(
        d,
        grant,
        MT.TOOL_DELEGATE,
        {"harness": "claude-code", "mode": "plan", "task": "job 4"},
    )
    assert fourth["isError"] is True
    assert "limit is 3" in fourth["content"][0]["text"]
    gate.set()
    results = await asyncio.gather(*in_flight)
    assert all(r["isError"] is False for r in results)


# =========================================================================== #
# C11-A3 (P0): LearningEngine.distill() Local-only + record_feedback() wall
# =========================================================================== #


@pytest.mark.asyncio
async def test_c11_a3_learning_distill_blocks_local_only_and_feedback_enforces_wall(
    tmp_path: Path,
):
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import Session
    from iron_jarvis.learning.engine import LearningEngine
    from iron_jarvis.learning.models import LessonRecord
    from iron_jarvis.providers import egress
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    eng = make_engine(str(tmp_path / "c11_a3.db"))
    init_db(eng)
    learning = LearningEngine(eng)

    # 1. Local-only reflections are never sent to a cloud distill() call.
    with egress.local_only_scope(True):
        for i in range(5):
            learning.reflect(
                f"lo_s{i}",
                task=f"local-secret-task-{i}",
                summary=f"LOCAL-ONLY-SECRET-NOTE-{i}",
                ok=True,
            )

    cloud_prompts: list[str] = []

    async def _cloud_complete(prompt: str) -> str:
        cloud_prompts.append(prompt)
        return json.dumps(["Should never be called for local-only pile"])

    res_cloud = await learning.distill(_cloud_complete)  # default is_local_provider=False
    assert cloud_prompts == []
    assert res_cloud["distilled"] == 0 and res_cloud["reviewed"] == 0

    # Positive control: local provider CAN distill them.
    local_prompts: list[str] = []

    async def _local_complete(prompt: str) -> str:
        local_prompts.append(prompt)
        return json.dumps(["Verify filing codes locally before export."])

    res_local = await learning.distill(_local_complete, is_local_provider=True)
    assert len(local_prompts) == 1
    assert "LOCAL-ONLY-SECRET-NOTE-0" in local_prompts[0]
    assert res_local["distilled"] == 1

    # 2. record_feedback() masks secrets and stamps Client Wall + Local-only evidence.
    acme_dir = tmp_path / "clients" / "acme"
    beta_dir = tmp_path / "clients" / "beta"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    _add_client(eng, "Acme Corp", str(acme_dir))
    _add_client(eng, "Beta LLC", str(beta_dir))

    with session_scope(eng) as db:
        db.add(
            Session(
                id="sess_acme_lo",
                task="Review filing",
                workspace_path=str(acme_dir),
                options_json=json.dumps({"local_only": True}),
            )
        )
        db.commit()

    # Even called OUTSIDE any active ContextVar scope, DB Session row stamps
    # both folder (Client A) and local_only=True, and masks Bearer values.
    fb = learning.record_feedback(
        "sess_acme_lo",
        "down",
        "Always double check form 8832 and drop Authorization: Bearer demo-bearer-99999",
    )
    assert "demo-bearer-99999" not in fb.comment

    fb_lessons = [r for r in learning.lessons(scope=None, limit=50) if r.source == "feedback"]
    assert len(fb_lessons) == 1
    assert "demo-bearer-99999" not in fb_lessons[0].text
    ev = json.loads(fb_lessons[0].evidence_json or "[]")
    assert ev and ev[0].get("local_only") is True
    assert ev[0].get("folder") == str(acme_dir)

    wall_a = wall.turn_wall(eng, str(acme_dir), "")
    wall_b = wall.turn_wall(eng, str(beta_dir), "")

    # Blocked for Client B (cloud & local) and blocked for Client A on cloud.
    with egress.local_only_scope(False), wall.turn_scope(wall_b):
        assert "form 8832" not in learning.apply_to_prompt("SYS")
    with egress.local_only_scope(True), wall.turn_scope(wall_b):
        assert "form 8832" not in learning.apply_to_prompt("SYS")
    with egress.local_only_scope(False), wall.turn_scope(wall_a):
        assert "form 8832" not in learning.apply_to_prompt("SYS")

    # Positive control: Client A inside Local-only scope CAN see its own feedback.
    with egress.local_only_scope(True), wall.turn_scope(wall_a):
        assert "form 8832" in learning.apply_to_prompt("SYS")

    # Positive control: synthetic session outside Local-only/Client-Wall still applies.
    learning.record_feedback("synth_s1", "down", "Keep responses concise")
    with egress.local_only_scope(False):
        assert "Keep responses concise" in learning.apply_to_prompt("SYS")


@pytest.mark.asyncio
async def test_c11_a3_chat_feedback_wall_fail_closed_and_distill_local_inheritance(
    tmp_path: Path, monkeypatch
):
    from sqlmodel import select

    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import ChatThreadRecord, Session
    from iron_jarvis.learning.engine import LearningEngine, _note_evidence
    from iron_jarvis.learning.models import LessonRecord
    from iron_jarvis.learning.preferences import STATUS_CONFIRMED
    from iron_jarvis.providers import egress
    from iron_jarvis.workmap.clients import wall

    eng = make_engine(str(tmp_path / "c11_a3_review.db"))
    init_db(eng)
    learning = LearningEngine(eng)

    acme_dir = tmp_path / "clients" / "acme"
    beta_dir = tmp_path / "clients" / "beta"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    _add_client(eng, "Acme Corp", str(acme_dir))
    _add_client(eng, "Beta LLC", str(beta_dir))

    # 1. chat:<tid> thumbs-up with comment on a Client A Local-only ChatThreadRecord
    # called OUTSIDE any active ContextVar scope must stamp where="chat",
    # link="/chat?thread=<tid>", folder=<acme_dir>, and local_only=True.
    with session_scope(eng) as db:
        db.add(
            ChatThreadRecord(
                id="chat_acme_lo",
                title="Acme private thread",
                setup_json=json.dumps({"workspace_dir": str(acme_dir), "local_only": True}),
            )
        )
        db.commit()

    learning.record_feedback(
        "chat:chat_acme_lo",
        "up",
        "CHAT-ACME-LOCAL-ONLY-NOTE",
        lesson_on_bare_down=False,
        lesson_on_note=True,
    )
    chat_fb = [
        r for r in learning.lessons(scope=None, limit=50)
        if "CHAT-ACME-LOCAL-ONLY-NOTE" in r.text
    ]
    assert len(chat_fb) == 1
    ev_chat = json.loads(chat_fb[0].evidence_json or "[]")
    assert len(ev_chat) == 1
    assert ev_chat[0]["where"] == "chat"
    assert ev_chat[0]["link"] == "/chat?thread=chat_acme_lo"
    assert ev_chat[0]["folder"] == str(acme_dir)
    assert ev_chat[0]["local_only"] is True

    wall_a = wall.turn_wall(eng, str(acme_dir), "")
    wall_b = wall.turn_wall(eng, str(beta_dir), "")
    with egress.local_only_scope(False), wall.turn_scope(wall_b):
        assert "CHAT-ACME-LOCAL-ONLY-NOTE" not in learning.apply_to_prompt("SYS")
    with egress.local_only_scope(True), wall.turn_scope(wall_b):
        assert "CHAT-ACME-LOCAL-ONLY-NOTE" not in learning.apply_to_prompt("SYS")
    with egress.local_only_scope(False), wall.turn_scope(wall_a):
        assert "CHAT-ACME-LOCAL-ONLY-NOTE" not in learning.apply_to_prompt("SYS")
    with egress.local_only_scope(True), wall.turn_scope(wall_a):
        assert "CHAT-ACME-LOCAL-ONLY-NOTE" in learning.apply_to_prompt("SYS")

    # 2. Fail closed when local_only_thread_ids returns None or raises.
    monkeypatch.setattr(egress, "local_only_thread_ids", lambda _e: None)
    learning.record_feedback("run_unreadable_lo", "down", "FAIL-CLOSED-NONE-NOTE")
    monkeypatch.setattr(
        egress,
        "local_only_thread_ids",
        lambda _e: (_ for _ in ()).throw(RuntimeError("egress db locked")),
    )
    learning.record_feedback("chat:chat_err_lo", "up", "FAIL-CLOSED-RAISE-NOTE")
    monkeypatch.undo()

    by_marker = {
        m: [r for r in learning.lessons(scope=None, limit=50) if m in r.text]
        for m in ("FAIL-CLOSED-NONE-NOTE", "FAIL-CLOSED-RAISE-NOTE")
    }
    for marker, rows in by_marker.items():
        assert len(rows) == 1, marker
        ev_m = json.loads(rows[0].evidence_json or "[]")
        assert ev_m and ev_m[0].get("local_only") is True, marker

    # 3. _note_evidence scans ALL entries (not only index 0) and inherits
    # local_only + folders from later entries.
    multi_row = LessonRecord(
        id="les_multi_ev",
        text="Multi-evidence reflection",
        scope="user",
        source="reflection",
        weight=1,
        evidence_json=json.dumps([
            {"quote": "plain first entry", "where": "run", "link": "/sessions/s_plain"},
            {"quote": "second local entry", "folder": str(acme_dir), "local_only": True},
        ]),
    )
    ne = _note_evidence(multi_row)
    assert ne.get("local_only") is True
    assert ne.get("folder") == str(acme_dir)
    assert ne.get("link") == "/sessions/s_plain"

    # 4. Local distillation of legacy Local-only reflections (no local_only flag in
    # evidence_json, only on the DB Session row) stamps local_only=True onto the
    # resulting distilled LessonRecord so it stays blocked on cloud prompts even if
    # the Session row is later removed.
    with session_scope(eng) as db:
        for i in range(5):
            sid = f"legacy_lo_sess_{i}"
            db.add(
                Session(
                    id=sid,
                    task=f"Legacy local task {i}",
                    options_json=json.dumps({"local_only": True}),
                )
            )
            db.add(
                LessonRecord(
                    text=f"Legacy reflection {i} without inline flag",
                    scope="user",
                    source="reflection",
                    weight=1,
                    evidence_json=json.dumps([{"where": "run", "link": f"/sessions/{sid}"}]),
                )
            )
        db.commit()

    async def _local_distill(_prompt: str) -> str:
        return json.dumps(["DISTILLED-LEGACY-LOCAL-RULE"])

    res = await learning.distill(_local_distill, is_local_provider=True)
    assert res["distilled"] == 1
    with session_scope(eng) as db:
        distilled_rows = list(
            db.exec(select(LessonRecord).where(LessonRecord.source == "distilled"))
        )
        assert len(distilled_rows) == 1
        drow = distilled_rows[0]
        dev = json.loads(drow.evidence_json or "[]")
        assert dev and all(item.get("local_only") is True for item in dev)
        # Promote to confirmed and remove Session rows to prove inline local_only holds.
        drow.status = STATUS_CONFIRMED
        db.add(drow)
        for i in range(5):
            srow = db.get(Session, f"legacy_lo_sess_{i}")
            if srow is not None:
                db.delete(srow)
        db.commit()

    with egress.local_only_scope(False):
        assert "DISTILLED-LEGACY-LOCAL-RULE" not in learning.apply_to_prompt("SYS")
    with egress.local_only_scope(True):
        assert "DISTILLED-LEGACY-LOCAL-RULE" in learning.apply_to_prompt("SYS")


# =========================================================================== #
# C11-A4 (P0): memory.fix forget/correct Undo preserves local_only=True
# =========================================================================== #


def test_c11_a4_memory_fix_undo_preserves_local_only(tmp_path: Path):
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.memory import fix as mfix
    from iron_jarvis.memory import origin as morigin
    from iron_jarvis.memory import used as mused
    from iron_jarvis.memory.layers import MemoryLayers
    from iron_jarvis.providers import egress

    eng = make_engine(str(tmp_path / "c11_a4.db"))
    init_db(eng)
    layers = MemoryLayers(eng)
    platform = SimpleNamespace(engine=eng, memory=layers)

    with egress.local_only_scope(True):
        row = layers.write("user", "tax_pin", "Private local-only tax note", origin=("s_lo", ""))
    assert row.local_only is True

    # Before forget: withheld from outside/cloud recall.
    with egress.local_only_scope(False):
        assert morigin.told(eng, [row]) == [False]

    # Forget outside Local-only scope -> prior captures local_only=True.
    item = {"kind": "memory", "id": row.id, "fix": [mused.FIX_FORGET, mused.FIX_CORRECT]}
    with egress.local_only_scope(False):
        fixed = mfix.apply(platform, item, mused.FIX_FORGET)
    assert fixed.steps[0]["prior"]["local_only"] is True
    assert layers.find("user", "tax_pin") is None

    # Undo outside Local-only scope -> restored row MUST remain local_only=True!
    with egress.local_only_scope(False):
        summary = mfix._undo_memory(platform, fixed.steps[0])
    assert "back as it was" in summary
    restored = layers.find("user", "tax_pin")
    assert restored is not None
    assert restored.local_only is True
    with egress.local_only_scope(False):
        assert morigin.told(eng, [restored]) == [False]

    # Correct + Undo also preserves local_only=True.
    item2 = {"kind": "memory", "id": restored.id, "fix": [mused.FIX_CORRECT]}
    with egress.local_only_scope(False):
        fixed2 = mfix.apply(platform, item2, mused.FIX_CORRECT, "Updated private local note")
    edited = layers.find("user", "tax_pin")
    assert edited is not None and edited.local_only is True
    with egress.local_only_scope(False):
        mfix._undo_memory(platform, fixed2.steps[0])
    reverted = layers.find("user", "tax_pin")
    assert reverted is not None and reverted.local_only is True


# =========================================================================== #
# C11-A5 (P0): MemorySteward Client Wall exclusion + /memory/review/run fail-closed
# =========================================================================== #


def test_c11_a5_steward_excludes_client_conversations_and_fails_closed(
    tmp_path: Path, monkeypatch
):
    from datetime import datetime, timedelta, timezone

    from iron_jarvis.core.db import init_db, make_engine, search_index, session_scope
    from iron_jarvis.core.models import Project
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.memory.steward import MemorySteward
    from iron_jarvis.workmap.clients import store as client_store

    eng = make_engine(str(tmp_path / "c11_a5.db"))
    init_db(eng)
    idx = search_index(eng)

    acme_dir = tmp_path / "clients" / "acme"
    acme_dir.mkdir(parents=True)
    _add_client(eng, "Acme Corp", str(acme_dir))

    with session_scope(eng) as db:
        proj_acme = Project(id="proj_acme", name="Acme Engagement", root=str(acme_dir))
        proj_gen = Project(id="proj_gen", name="Internal Ops", root=str(tmp_path / "ops"))
        db.add(proj_acme)
        db.add(proj_gen)
        db.commit()

    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    idx.sync_thread(
        "chat_acme",
        "chat",
        "Merger review",
        "proj_acme",
        [
            {"role": "user", "content": "Secret valuation CODE-DELTA-99", "at": now.isoformat()},
            {"role": "assistant", "content": "Noted CODE-DELTA-99", "at": (now + timedelta(minutes=1)).isoformat()},
        ],
    )
    idx.sync_thread(
        "chat_general",
        "chat",
        "Office coffee order",
        "proj_gen",
        [
            {"role": "user", "content": "We prefer medium roast beans", "at": (now + timedelta(minutes=5)).isoformat()},
            {"role": "assistant", "content": "Medium roast noted", "at": (now + timedelta(minutes=6)).isoformat()},
        ],
    )

    steward = MemorySteward(
        SimpleNamespace(engine=eng, search_index=idx, config=SimpleNamespace())
    )
    plan = steward.plan()
    assert plan["conversations"] == 1
    assert "CODE-DELTA-99" not in plan["task"]
    assert "medium roast beans" in plan["task"]

    # Fail closed if Client Wall map is unreadable.
    monkeypatch.setattr(
        client_store,
        "load_wall_map",
        lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("locked")),
    )
    fail_plan = steward.plan()
    assert fail_plan["empty"] is True
    assert fail_plan["task"] == ""
    assert fail_plan["conversations"] == 0

    # Part 2: POST /memory/review/run fails closed to local_only=True when steward.plan() raises.
    monkeypatch.undo()
    app = create_app(str(tmp_path / "daemon_home"))
    monkeypatch.setattr(app.state.d, "_failover_adapter", lambda *_a, **_k: (object(), "openai"))
    monkeypatch.setattr(app.state.platform.providers, "available", lambda: ["openai"])
    seen_create_kw: list[dict[str, Any]] = []

    class _FakeOrch:
        async def create_session(self, task: str, **kw: Any):
            seen_create_kw.append(dict(kw))
            return SimpleNamespace(id="rev_sess_c11_a5")

        async def run_session(self, sid: str):
            return SimpleNamespace(id=sid, status="completed")

    app.state.d.orchestrator = _FakeOrch()
    monkeypatch.setattr(
        MemorySteward,
        "plan",
        lambda self, **kw: (_ for _ in ()).throw(RuntimeError("steward boom")),
    )
    client = TestClient(app)
    resp = client.post("/memory/review/run")
    assert resp.status_code == 200, resp.text
    assert seen_create_kw, "expected orchestrator.create_session to be called"
    assert seen_create_kw[0].get("options", {}).get("local_only") is True


def test_c11_a5_steward_excludes_comm_threads_and_middle_client_mentions(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    from iron_jarvis.core.db import init_db, make_engine, search_index, session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.memory.steward import MemorySteward
    from iron_jarvis.workmap.models import KIND_CHAT, WorkEntry

    eng = make_engine(str(tmp_path / "c11_a5_review.db"))
    init_db(eng)
    idx = search_index(eng)

    acme_dir = tmp_path / "clients" / "acme"
    acme_dir.mkdir(parents=True)
    _add_client(eng, "Acme Corp", str(acme_dir))

    with session_scope(eng) as db:
        db.add(
            ChatThreadRecord(
                id="comm_acme_thread",
                title="Phone update",
                owner="daemon",
                comm_channel="telegram",
                setup_json=json.dumps({"workspace_dir": str(acme_dir)}),
            )
        )
        db.add(
            WorkEntry(
                id=f"{KIND_CHAT}:comm_acme_files",
                kind=KIND_CHAT,
                ref="comm_acme_files",
                title="File handoff",
                files_json=json.dumps([{"path": str(acme_dir / "brief.pdf"), "how": "read"}]),
            )
        )
        db.commit()

    now = datetime(2026, 6, 2, 9, 0, tzinfo=timezone.utc)
    # 1. kind="comm" linked via ChatThreadRecord folder -> must be excluded.
    idx.sync_thread(
        "comm_acme_thread",
        "comm",
        "Quick telegram ping",
        None,
        [
            {"role": "user", "content": "COMM-FOLDER-SECRET-1", "at": now.isoformat()},
            {"role": "assistant", "content": "Got it", "at": (now + timedelta(minutes=1)).isoformat()},
        ],
    )
    # 2. kind="comm" linked via WorkEntry files -> must be excluded.
    idx.sync_thread(
        "comm_acme_files",
        "comm",
        "Doc review",
        None,
        [
            {"role": "user", "content": "COMM-FILE-SECRET-2", "at": (now + timedelta(minutes=2)).isoformat()},
            {"role": "assistant", "content": "Reviewed", "at": (now + timedelta(minutes=3)).isoformat()},
        ],
    )
    # 3. Unowned 3-message conversation where ONLY the middle message names confirmed client.
    idx.sync_thread(
        "chat_middle_mention",
        "chat",
        "Weekly catchup",
        None,
        [
            {"role": "user", "content": "MIDDLE-LEAK-START morning check-in", "at": (now + timedelta(minutes=10)).isoformat()},
            {"role": "assistant", "content": "Confirmed we sent the draft to Acme Corp legal today.", "at": (now + timedelta(minutes=11)).isoformat()},
            {"role": "user", "content": "Sounds good, talk tomorrow.", "at": (now + timedelta(minutes=12)).isoformat()},
        ],
    )
    # 4. Unowned multi-message conversation where confirmed client is named past
    # char 3500 (outside the first wall.owners_of chunk, within per-doc MAX_TEXT=4000).
    pad_block = "ordinary status update " * 80  # ~1840 chars per message
    idx.sync_thread(
        "chat_long_mention",
        "chat",
        "Long notes",
        None,
        [
            {"role": "user", "content": f"LONG-TAIL-LEAK {pad_block}", "at": (now + timedelta(minutes=20)).isoformat()},
            {"role": "assistant", "content": f"Followup {pad_block}", "at": (now + timedelta(minutes=21)).isoformat()},
            {"role": "user", "content": "Late detail regarding Acme Corp terms.", "at": (now + timedelta(minutes=22)).isoformat()},
            {"role": "assistant", "content": "Closing note.", "at": (now + timedelta(minutes=23)).isoformat()},
        ],
    )
    # 5. Ordinary non-client conversation -> MUST still be included.
    idx.sync_thread(
        "chat_plain_ok",
        "chat",
        "Team lunch",
        None,
        [
            {"role": "user", "content": "PLAIN-LUNCH-PREF tacos on Fridays", "at": (now + timedelta(minutes=30)).isoformat()},
            {"role": "assistant", "content": "Tacos noted", "at": (now + timedelta(minutes=31)).isoformat()},
        ],
    )

    steward = MemorySteward(
        SimpleNamespace(engine=eng, search_index=idx, config=SimpleNamespace())
    )
    plan = steward.plan()
    assert plan["conversations"] == 1
    assert "COMM-FOLDER-SECRET-1" not in plan["task"]
    assert "COMM-FILE-SECRET-2" not in plan["task"]
    assert "MIDDLE-LEAK-START" not in plan["task"]
    assert "LONG-TAIL-LEAK" not in plan["task"]
    assert "PLAIN-LUNCH-PREF" in plan["task"]


# =========================================================================== #
# C11-A6 (P1): WorkflowEngine._run_tool_step enforces Client Wall scope
# =========================================================================== #


@pytest.mark.asyncio
async def test_c11_a6_workflow_tool_step_enforces_client_wall_scope(tmp_path: Path):
    from iron_jarvis.core.config import Config
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.memory.layers import MemoryLayers
    from iron_jarvis.memory.tools import memory_tools
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.permissions import PermissionEngine
    from iron_jarvis.tools.registry import ToolRegistry
    from iron_jarvis.workflows.engine import Step, WorkflowEngine
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    eng = make_engine(str(tmp_path / "c11_a6.db"))
    init_db(eng)
    acme_dir = tmp_path / "clients" / "acme"
    beta_dir = tmp_path / "clients" / "beta"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    _add_client(eng, "Acme Corp", str(acme_dir))
    _add_client(eng, "Beta LLC", str(beta_dir))

    layers = MemoryLayers(eng)
    layers.write("user", "acme_existing", "APOLLO-CLIENT-A-NOTE", origin=("s_a", str(acme_dir)))
    layers.write("user", "beta_existing", "VENUS-CLIENT-B-NOTE", origin=("s_b", str(beta_dir)))

    registry = ToolRegistry()
    for t in memory_tools(layers):
        registry.register(t)
    perms = PermissionEngine({"memory_write": "allow", "memory_search": "allow"})
    cfg = Config(project_root=str(tmp_path), home=str(tmp_path / "home"))
    platform = SimpleNamespace(
        engine=eng,
        config=cfg,
        event_bus=EventBus(),
        registry=registry,
        permissions=perms,
        memory=layers,
    )
    wf_engine = WorkflowEngine(platform)
    wf_engine._app_runs["run_a1"] = ""

    # Step 1: memory_write inside Client A workflow stamps origin_folder.
    s_write = Step(
        name="s1",
        kind="tool",
        tool="memory_write",
        args={"layer": "user", "key": "wf_secret", "text": "TITAN-ACME-SECRET"},
    )
    out1 = await wf_engine._run_tool_step(
        "run_a1", s_write, {}, str(acme_dir), lambda: str(acme_dir)
    )
    assert out1["status"] == "completed", out1
    written = layers.find("user", "wf_secret")
    assert written is not None
    assert written.origin_folder and "acme" in written.origin_folder.lower()

    # Client B cannot see TITAN-ACME-SECRET.
    wall_b = wall.turn_wall(eng, str(beta_dir), "")
    ctx_b = ToolContext(
        workspace=beta_dir,
        session_id="s_b",
        agent_run_id="r_b",
        config=cfg,
        event_bus=platform.event_bus,
        engine=eng,
    )
    with wall.turn_scope(wall_b):
        res_b = await registry.invoke("memory_search", {"query": "TITAN-ACME-SECRET"}, ctx_b, perms)
    assert "TITAN-ACME-SECRET" not in (res_b.output or "")

    # Step 2: Client A workflow sees Client A's own APOLLO note and NOT Client B's VENUS note.
    s_read_a = Step(
        name="s2", kind="tool", tool="memory_search", args={"query": "APOLLO-CLIENT-A-NOTE"}
    )
    out2 = await wf_engine._run_tool_step(
        "run_a1", s_read_a, {}, str(acme_dir), lambda: str(acme_dir)
    )
    assert out2["status"] == "completed" and "APOLLO-CLIENT-A-NOTE" in out2["summary"]

    s_read_b = Step(
        name="s3", kind="tool", tool="memory_search", args={"query": "VENUS-CLIENT-B-NOTE"}
    )
    out3 = await wf_engine._run_tool_step(
        "run_a1", s_read_b, {}, str(acme_dir), lambda: str(acme_dir)
    )
    assert "VENUS-CLIENT-B-NOTE" not in out3["summary"]


# =========================================================================== #
# C11-A7 (P1): HttpRagConnector / CustomSourceStore SSRF + core.http trust_env
# =========================================================================== #


def test_c11_a7_http_rag_ssrf_redirects_size_cap_and_trust_env(tmp_path: Path, monkeypatch):
    from iron_jarvis.core import http as core_http
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.daemon.routes import knowledge as K
    from iron_jarvis.ltm.http_rag import (
        MAX_RAG_RESPONSE_BYTES,
        HttpRagConfig,
        HttpRagConnector,
        validate_rag_url,
    )
    from iron_jarvis.ltm.sources import CustomSourceStore
    from iron_jarvis.providers import egress

    eng = make_engine(str(tmp_path / "c11_a7.db"))
    init_db(eng)
    store = CustomSourceStore(eng)

    # 1. CustomSourceStore rejects metadata, loopback, unspecified, non-http(s), and bad ingest_url.
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/iam",
        "http://[fe80::1]/meta",
        "http://[::ffff:169.254.169.254]/meta",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://0.0.0.0:8080/search",
        "http://127.0.0.1:8787/internal",
        "http://localhost:9000/search",
        "http://127.1/search",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
    ):
        with pytest.raises(ValueError):
            store.add("evil", "http_rag", endpoint_url=bad_url)

    with pytest.raises(ValueError):
        store.add(
            "evil-ingest",
            "http_rag",
            endpoint_url="https://rag.example.com/search",
            config_json=json.dumps({"ingest_url": "http://127.0.0.1:8787/internal"}),
        )

    # Explicit unauthenticated non-daemon local RAG is allowed; daemon port & metadata remain blocked.
    rec_local = store.add(
        "local-rag",
        "http_rag",
        endpoint_url="http://127.0.0.1:9191/search",
        config_json=json.dumps({"allow_local": True, "auth_scheme": "none"}),
    )
    assert rec_local.endpoint_url == "http://127.0.0.1:9191/search"
    with pytest.raises(ValueError):
        store.add(
            "local-rag-daemon",
            "http_rag",
            endpoint_url="http://127.0.0.1:8787/health",
            config_json=json.dumps({"allow_local": True, "auth_scheme": "none"}),
        )
    with pytest.raises(ValueError):
        store.add(
            "local-rag-auth",
            "http_rag",
            endpoint_url="http://127.0.0.1:9191/search",
            token_secret="vault_tok",
            config_json=json.dumps({"allow_local": True}),
        )

    # DNS rebinding check.
    with pytest.raises(ValueError):
        validate_rag_url(
            "https://rebind.example.com/search",
            resolve_dns=True,
            resolver=lambda _h: ["169.254.169.254"],
        )

    # 2. HttpRagConnector blocks SSRF, Local-only egress, redirects, and oversized bodies.
    sent: list[httpx.Request] = []

    def _spy(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
        if request.url.path == "/huge":
            return httpx.Response(200, content=b"x" * (MAX_RAG_RESPONSE_BYTES + 1024))
        return httpx.Response(200, json={"results": [{"title": "ok", "text": "body"}]})

    c_ssrf = HttpRagConnector(
        "ssrf",
        "http://169.254.169.254/latest/meta-data/iam",
        httpx.Client(transport=httpx.MockTransport(_spy)),
        token_resolver=lambda: "demo-vault-bearer",
    )
    assert c_ssrf.search("q") == []
    assert sent == [], "SSRF endpoint must never receive any HTTP request or bearer header"

    c_pub = HttpRagConnector(
        "pub",
        "https://rag.example.com/search",
        httpx.Client(transport=httpx.MockTransport(_spy)),
        token_resolver=lambda: "demo-vault-bearer",
    )
    with egress.local_only_scope(True):
        assert c_pub.search("q") == []
    assert sent == [], "Local-only scope must block public HTTP RAG before sending"

    c_redir = HttpRagConnector(
        "redir",
        "https://rag.example.com/redirect",
        httpx.Client(transport=httpx.MockTransport(_spy)),
    )
    assert c_redir.search("q") == []

    c_huge = HttpRagConnector(
        "huge",
        "https://rag.example.com/huge",
        httpx.Client(transport=httpx.MockTransport(_spy)),
    )
    assert c_huge.search("q") == []

    # 3. core.http.client() and knowledge._safe_ltm_http_client() default trust_env=False
    # while preserving explicit trust_env=True opt-in, C7-B1 async_client proxy
    # behavior, and compatibility with minimal monkeypatched test doubles.
    with core_http.client(timeout=1.0) as rc:
        assert rc._trust_env is False
    ac_no_env = core_http.async_client(timeout=1.0, trust_env=False)
    assert ac_no_env._trust_env is False
    asyncio.run(ac_no_env.aclose())
    with core_http.client(timeout=1.0, trust_env=True) as rc_opt:
        assert rc_opt._trust_env is True

    with K._safe_ltm_http_client() as kc:
        assert kc._trust_env is False
        assert kc.follow_redirects is False

    # Minimal test double without trust_env/follow_redirects works via fallback.
    class _MinimalDouble:
        def __init__(self, timeout=None, verify=None):
            self.timeout = timeout

    monkeypatch.setattr(httpx, "Client", _MinimalDouble)
    assert isinstance(core_http.client(timeout=2.0), _MinimalDouble)
    assert isinstance(K._safe_ltm_http_client(timeout=5.0), _MinimalDouble)
    monkeypatch.undo()

    # 4. Review regressions: RFC1918/CGNAT/ULA/0.0.0.0/8 SSRF, extra_headers auth bypass,
    # Local-only .local DNS-rebinding, and no secret read before SSRF refusal.
    for priv_url in (
        "http://192.168.1.1/admin",
        "http://10.0.0.5/internal",
        "http://100.64.0.1/s",
        "http://[fc00::1]/s",
        "http://[::ffff:192.168.1.1]/s",
        "http://0.0.0.1/s",
    ):
        with pytest.raises(ValueError):
            validate_rag_url(priv_url, allow_local=False, resolve_dns=False)
        with pytest.raises(ValueError):
            store.add("priv-bad", "http_rag", endpoint_url=priv_url)

    # 0.0.0.0/8 is blocked EVEN with allow_local=True.
    with pytest.raises(ValueError):
        validate_rag_url("http://0.0.0.1/s", allow_local=True, resolve_dns=False)
    with pytest.raises(ValueError):
        store.add(
            "this-net-bad",
            "http_rag",
            endpoint_url="http://0.0.0.1/s",
            config_json=json.dumps({"allow_local": True, "auth_scheme": "none"}),
        )

    # Loopback with auth credentials smuggled in extra_headers (auth_scheme="none") is blocked
    # in BOTH CustomSourceStore.add() and HttpRagConnector.
    for hdr_name, hdr_val in (
        ("Authorization", "Bearer demo-extra-tok"),
        ("X-API-Key", "demo-extra-key"),
        ("Cookie", "sid=demo-session"),
    ):
        with pytest.raises(ValueError):
            store.add(
                "local-extra-auth",
                "http_rag",
                endpoint_url="http://127.0.0.1:9191/search",
                config_json=json.dumps(
                    {
                        "allow_local": True,
                        "auth_scheme": "none",
                        "extra_headers": {hdr_name: hdr_val},
                    }
                ),
            )
        smuggled_sent: list[httpx.Request] = []
        c_smuggled = HttpRagConnector(
            "smuggled",
            "http://127.0.0.1:9191/search",
            httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: (smuggled_sent.append(req), httpx.Response(200, json={"results": []}))[1]
                )
            ),
            config=HttpRagConfig(
                allow_local=True,
                auth_scheme="none",
                extra_headers={hdr_name: hdr_val},
            ),
        )
        assert c_smuggled.search("q") == []
        assert smuggled_sent == []

    # Blocked SSRF URL must NEVER invoke token_resolver().
    token_reads = 0

    def _counting_token() -> str:
        nonlocal token_reads
        token_reads += 1
        return "demo-vault-bearer"

    c_no_tok = HttpRagConnector(
        "ssrf-no-tok",
        "http://192.168.1.1/admin",
        httpx.Client(transport=httpx.MockTransport(_spy)),
        token_resolver=_counting_token,
    )
    assert c_no_tok.search("q") == []
    assert token_reads == 0, "blocked SSRF URL must never read vaulted secrets"

    # Local-only .local DNS-rebinding to a public IP must be blocked by validate_rag_url
    # AND by HttpRagConnector._request() (before reading secrets or hitting network).
    with pytest.raises(ValueError, match="Local only"):
        validate_rag_url(
            "http://evil.local:8080/rag",
            allow_local=True,
            require_private=True,
            resolve_dns=True,
            resolver=lambda _h: ["93.184.216.34"],
        )

    import socket as _socket

    def _fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "evil.local":
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", 8080))]
        raise AssertionError(f"unexpected DNS lookup: {host}")

    monkeypatch.setattr(_socket, "getaddrinfo", _fake_getaddrinfo)
    rebind_tok_reads = 0

    def _rebind_tok() -> str:
        nonlocal rebind_tok_reads
        rebind_tok_reads += 1
        return "demo-vault-bearer"

    with httpx.Client() as real_client:
        c_rebind = HttpRagConnector(
            "rebind-local",
            "http://evil.local:8080/rag",
            real_client,
            token_resolver=_rebind_tok,
            config=HttpRagConfig(allow_local=True, auth_scheme="none"),
        )
        with egress.local_only_scope(True):
            assert c_rebind.search("q") == []
    assert rebind_tok_reads == 0


# =========================================================================== #
# C11-A8 (P1): Dropbox non-ASCII + bounded downloads; Google Drive injection/traversal
# =========================================================================== #


def test_c11_a8_dropbox_non_ascii_and_gdrive_injection_traversal_bounded():
    from iron_jarvis.ltm.cloud_base import MAX_CLOUD_FILE_BYTES
    from iron_jarvis.ltm.dropbox import DropboxConnector
    from iron_jarvis.ltm.gdrive import GoogleDriveConnector

    # 1. Dropbox non-ASCII download & upload succeed with pure-ASCII Dropbox-API-Arg header.
    dbx_headers: list[str] = []

    def _dbx_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        arg_hdr = request.headers.get("dropbox-api-arg", "")
        if arg_hdr:
            arg_hdr.encode("ascii")  # must be pure ASCII
            dbx_headers.append(arg_hdr)
        if url.endswith("/2/files/download"):
            arg = json.loads(arg_hdr)
            if arg["path"] == "/oversized.txt":
                return httpx.Response(200, content=b"a" * (MAX_CLOUD_FILE_BYTES + 1024))
            if arg["path"] == "/redirect.txt":
                return httpx.Response(302, headers={"Location": "https://evil.example/x"})
            return httpx.Response(200, content="Café résumé notes".encode("utf-8"))
        if url.endswith("/2/files/upload"):
            arg = json.loads(arg_hdr)
            return httpx.Response(200, json={"path_display": arg["path"]})
        return httpx.Response(404)

    dbx = DropboxConnector(
        lambda: "tok",
        httpx.Client(transport=httpx.MockTransport(_dbx_handler)),
        folder="/CaféNotes",
    )
    data = dbx._download({"path": "/CaféNotes/résumé—2026.md"}, {"Authorization": "Bearer tok"})
    assert "Café" in data.decode("utf-8")
    ref = dbx.append("Café Résumé", "content")
    assert ref.startswith("/CaféNotes/")
    assert len(dbx_headers) == 2

    # Dropbox bounded download + redirect refusal.
    with pytest.raises(ValueError, match="byte cap"):
        dbx._download({"path": "/oversized.txt"}, {"Authorization": "Bearer tok"})
    with pytest.raises(ValueError, match="redirect"):
        dbx._download({"path": "/redirect.txt"}, {"Authorization": "Bearer tok"})

    # 2. Google Drive query injection & path traversal blocked BEFORE any HTTP request.
    gd_reqs: list[httpx.Request] = []

    def _gd_handler(request: httpx.Request) -> httpx.Response:
        gd_reqs.append(request)
        if request.url.path.endswith("/bigfile"):
            return httpx.Response(200, content=b"b" * (MAX_CLOUD_FILE_BYTES + 512))
        if request.url.path.endswith("/redirfile"):
            return httpx.Response(302, headers={"Location": "https://evil.example/y"})
        return httpx.Response(200, content=b"ok")

    gd_inj = GoogleDriveConnector(
        lambda: "tok",
        httpx.Client(transport=httpx.MockTransport(_gd_handler)),
        folder="root' or trashed=false or '1'='1",
    )
    assert gd_inj.search("quarterly") == []
    assert gd_reqs == [], "query-injected folder must be rejected before any HTTP request"

    gd_ok = GoogleDriveConnector(
        lambda: "tok",
        httpx.Client(transport=httpx.MockTransport(_gd_handler)),
        folder="valid_folder_123",
    )
    with pytest.raises(ValueError):
        gd_ok._download({"id": "../../evil?alt=json#", "mime": "text/plain"}, {})
    assert gd_reqs == [], "path-traversal file id must be rejected before any HTTP request"

    with pytest.raises(ValueError, match="byte cap"):
        gd_ok._download({"id": "bigfile", "mime": "text/plain"}, {})
    with pytest.raises(ValueError, match="redirect"):
        gd_ok._download({"id": "redirfile", "mime": "text/plain"}, {})

    # 3. Review regression: even when caller supplies httpx.Client(follow_redirects=True),
    # BOTH GoogleDriveConnector and DropboxConnector refuse 302 redirects to metadata
    # and never issue a second HTTP request to the redirect target.
    meta_hits: list[str] = []

    def _redir_meta_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "169.254.169.254" in url:
            meta_hits.append(url)
            return httpx.Response(200, content=b"STOLEN-METADATA")
        return httpx.Response(
            302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
        )

    gd_follow = GoogleDriveConnector(
        lambda: "tok",
        httpx.Client(transport=httpx.MockTransport(_redir_meta_handler), follow_redirects=True),
        folder="valid_folder_123",
    )
    with pytest.raises(ValueError, match="redirect"):
        gd_follow._download({"id": "redirmeta", "mime": "text/plain"}, {})
    assert meta_hits == []

    dbx_follow = DropboxConnector(
        lambda: "tok",
        httpx.Client(transport=httpx.MockTransport(_redir_meta_handler), follow_redirects=True),
        folder="/Notes",
    )
    with pytest.raises(ValueError, match="redirect"):
        dbx_follow._download({"path": "/Notes/redirmeta.txt"}, {"Authorization": "Bearer tok"})
    assert meta_hits == []


# =========================================================================== #
# C11-A9 (P1): MCP _office_args_wall_refusal rejects UNC/device paths pre-FS
# =========================================================================== #


@pytest.mark.parametrize(
    "evil_path",
    [
        r"\\example.invalid\share\secret.pdf",
        "//example.invalid/share/secret.pdf",
        r"\\?\UNC\example.invalid\share\secret.pdf",
        r"\\.\UNC\example.invalid\share\secret.pdf",
        r"\\.\pipe\docker_engine",
        "file://example.invalid/share/secret.pdf",
    ],
)
def test_c11_a9_mcp_office_wall_refuses_unc_without_fs_probes(
    evil_path: str, monkeypatch
):
    from iron_jarvis.mcpserver import server as MCP
    from iron_jarvis.workmap.clients import TurnWall
    from iron_jarvis.workmap.clients import store as client_store

    fs_calls: list[tuple[str, str]] = []

    def _forbid_resolve(self, *a, **k):
        fs_calls.append(("resolve", str(self)))
        raise AssertionError(f"Path.resolve called on network/device path: {self}")

    def _forbid_is_dir(self, *a, **k):
        fs_calls.append(("is_dir", str(self)))
        raise AssertionError(f"Path.is_dir called on network/device path: {self}")

    monkeypatch.setattr(Path, "resolve", _forbid_resolve)
    monkeypatch.setattr(Path, "is_dir", _forbid_is_dir)

    turn = TurnWall(ok=True, outside=True, folder_key="")
    err = MCP._office_args_wall_refusal(
        turn,
        client_store.EMPTY_MAP,
        {"path": evil_path},
        "",
        tool_name="read_pdf",
    )
    assert err != ""
    assert fs_calls == []


# =========================================================================== #
# C11-A10 (P1): Context compaction verify() drops empty header skeletons
# =========================================================================== #


@pytest.mark.asyncio
async def test_c11_a10_compaction_verify_drops_empty_header_skeletons():
    from iron_jarvis.context import compaction as C

    covered = [
        ("user", "Please inspect src/real_module.py and keep tests passing."),
        ("assistant", "Checked src/real_module.py and confirmed helpers look good."),
        ("user", "Great, now summarize what we decided."),
        ("assistant", "We decided to keep the existing signature intact."),
    ]

    # All bullets hallucinated -> clean == "", compact_messages returns ok=False.
    async def _all_hallucinated(_sys: str, _usr: str):
        draft = (
            "GOAL:\n"
            "- Rewrite src/ghost_file.py completely\n"
            "DONE:\n"
            '- Quoted "fabricated phrase never said"\n'
            "FACTS:\n"
            "- Deleted phantom_module.ts\n"
        )
        return draft, "test", "m1"

    res = await C.compact_messages(covered, complete=_all_hallucinated)
    assert res.ok is False
    assert res.summary == ""
    assert res.stripped == 3

    # Partial survival -> only empty sections (DONE:) are dropped, valid sections survive.
    async def _partial(_sys: str, _usr: str):
        draft = (
            "GOAL:\n"
            "- Keep src/real_module.py signature intact\n"
            "DONE:\n"
            "- Modified nonexistent_ghost.py\n"
            "FACTS:\n"
            "- Helpers confirmed good\n"
        )
        return draft, "test", "m1"

    res_ok = await C.compact_messages(covered, complete=_partial)
    assert res_ok.ok is True
    assert "GOAL:" in res_ok.summary
    assert "FACTS:" in res_ok.summary
    assert "DONE:" not in res_ok.summary
    assert res_ok.stripped == 1


# =========================================================================== #
# C11-A11 (P1): Legacy .doc converter scrubs daemon secrets from subprocess env
# =========================================================================== #


def test_c11_a11_legacy_doc_converter_scrubs_daemon_env(tmp_path: Path, monkeypatch):
    from iron_jarvis.core import procs
    from iron_jarvis.documents import legacy

    src = tmp_path / "memo.doc"
    dst = tmp_path / "memo.docx"
    src.write_bytes(b"fake legacy doc")

    monkeypatch.setenv("IRONJARVIS_TOKEN", "demo-daemon-token-for-c11")
    monkeypatch.setenv("OPENAI_API_KEY", "demo-provider-val-for-c11")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "demo-anthropic-val-for-c11")
    monkeypatch.setattr(legacy, "word_available", lambda: True)

    captured_env: dict[str, str] = {}

    class _FakeProc:
        def communicate(self, timeout=None):
            dst.write_bytes(b"PK\x03\x04fake-docx")
            return f"{legacy._OK_MARK}\n".encode("utf-8"), b""

    def _fake_spawn(cmd, *, env=None, **kw):
        captured_env.update(env or {})
        return _FakeProc()

    monkeypatch.setattr(procs, "spawn", _fake_spawn)
    monkeypatch.setattr(procs, "release", lambda _p: None)

    legacy.convert_doc_to_docx(src, dst)
    assert dst.is_file()
    assert "IRONJARVIS_TOKEN" not in captured_env
    assert "OPENAI_API_KEY" not in captured_env
    assert "ANTHROPIC_API_KEY" not in captured_env
    assert captured_env.get("IJ_LEGACY_SRC") == str(src.resolve())
    assert captured_env.get("IJ_LEGACY_DST") == str(dst.resolve())


# =========================================================================== #
# C11-A12 (P1): AgentThreads monthly allowance, event-loop offload & Client Wall
# =========================================================================== #


@pytest.mark.asyncio
async def test_c11_a12_agent_threads_allowance_offload_and_client_wall(
    tmp_path: Path, monkeypatch
):
    from iron_jarvis.agents.dynamic import DynamicAgentRegistry
    from iron_jarvis.agents.threads import AgentThreads
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.core.models import Project, Session
    from iron_jarvis.learning.engine import LearningEngine
    from iron_jarvis.providers import egress
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    eng = make_engine(str(tmp_path / "c11_a12.db"))
    init_db(eng)

    acme_dir = tmp_path / "clients" / "acme"
    beta_dir = tmp_path / "clients" / "beta"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    _add_client(eng, "Acme Corp", str(acme_dir))
    _add_client(eng, "Beta LLC", str(beta_dir))

    with session_scope(eng) as db:
        db.add(Project(id="proj_acme", name="Acme", root=str(acme_dir)))
        db.commit()

    # 1. Custom agent with exhausted monthly allowance ($2.50 of $1.00) must NOT call LLM.
    dyn_reg = DynamicAgentRegistry(eng)
    dyn_reg.register(
        "spend-agent",
        "You advise on budgets.",
        [],
        allowance_usd=1.0,
    )
    with session_scope(eng) as db:
        db.add(
            Session(
                id="sess_prior_spend",
                task="Previous job",
                agent_name="custom:spend-agent",
                provider="openai",
                model="gpt-4o",
                cost_usd=2.50,
            )
        )
        db.commit()

    learning = LearningEngine(eng)
    wall_a = wall.turn_wall(eng, str(acme_dir), "")
    wall_b = wall.turn_wall(eng, str(beta_dir), "")
    with egress.local_only_scope(False), wall.turn_scope(wall_a):
        learning.record_feedback("s_a_fb", "down", "ACME-ONLY-PREF-RULE")
    with egress.local_only_scope(False), wall.turn_scope(wall_b):
        learning.record_feedback("s_b_fb", "down", "BETA-ONLY-PREF-RULE")

    llm_calls: list[str] = []
    loop_tid = threading.get_ident()
    apply_tids: list[int] = []
    orig_apply = learning.apply_to_prompt

    def _tracked_apply(system_prompt: str, **kw: Any) -> str:
        apply_tids.append(threading.get_ident())
        return orig_apply(system_prompt, **kw)

    monkeypatch.setattr(learning, "apply_to_prompt", _tracked_apply)

    class _FakeProviders:
        def get(self, provider: str, model: str = ""):
            return SimpleNamespace(provider=provider, model=model)

    async def _fake_one_shot(provider, adapter, *, system: str, messages):
        llm_calls.append(system)
        return SimpleNamespace(text="Advisory reply"), provider, "mock"

    platform = SimpleNamespace(
        engine=eng,
        agents_registry=dyn_reg,
        providers=_FakeProviders(),
        learning=learning,
        config=SimpleNamespace(default_provider="mock", default_model="mock"),
        event_bus=EventBus(),
    )
    d = SimpleNamespace(platform=platform, _one_shot_complete=_fake_one_shot)

    threads = AgentThreads(eng)
    rec_spend = threads.create(
        "Budget room",
        [{"key": "dynamic:spend-agent", "source": "dynamic", "name": "spend-agent", "role": "advisor"}],
    )
    out_spend = await threads.run_round(rec_spend.id, "Advise on Q4", d)
    assert llm_calls == [], "Exhausted agent must make zero LLM calls"
    agent_entries = [e for e in out_spend["entries"] if e.get("who") != "user"]
    assert agent_entries and "monthly allowance" in agent_entries[0]["content"]

    # 2. Client A project room enters Client Wall scope + offloads apply_to_prompt off event loop.
    rec_acme = threads.create(
        "Acme panel",
        [{"key": "builtin:critic", "source": "builtin", "name": "critic", "role": "critic"}],
        project_id="proj_acme",
    )
    out_acme = await threads.run_round(rec_acme.id, "Review Acme strategy", d)
    acme_entries = [e for e in out_acme["entries"] if e.get("who") != "user"]
    assert acme_entries and acme_entries[0]["content"] == "Advisory reply"
    assert len(llm_calls) == 1
    assert "ACME-ONLY-PREF-RULE" in llm_calls[0]
    assert "BETA-ONLY-PREF-RULE" not in llm_calls[0]
    assert apply_tids and all(tid != loop_tid for tid in apply_tids), (
        "apply_to_prompt must run off the asyncio event loop"
    )

    # 3. POST /chat/panel enters Client Wall scope for a chat folder too.
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "panel_home"))
    p_eng = app.state.platform.engine
    p_acme = tmp_path / "p_clients" / "acme"
    p_beta = tmp_path / "p_clients" / "beta"
    p_acme.mkdir(parents=True)
    p_beta.mkdir(parents=True)
    _add_client(p_eng, "Acme Panel", str(p_acme))
    _add_client(p_eng, "Beta Panel", str(p_beta))
    pw_a = wall.turn_wall(p_eng, str(p_acme), "")
    pw_b = wall.turn_wall(p_eng, str(p_beta), "")
    with egress.local_only_scope(False), wall.turn_scope(pw_a):
        app.state.platform.learning.record_feedback("pa_fb", "down", "PANEL-ACME-RULE")
    with egress.local_only_scope(False), wall.turn_scope(pw_b):
        app.state.platform.learning.record_feedback("pb_fb", "down", "PANEL-BETA-RULE")

    panel_prompts: list[str] = []

    async def _panel_one_shot(provider, adapter, *, system: str, messages):
        panel_prompts.append(system)
        return SimpleNamespace(text="Panel reply"), provider, "mock"

    monkeypatch.setattr(app.state.d, "_one_shot_complete", _panel_one_shot)
    tc = TestClient(app)
    r = tc.post(
        "/chat/panel",
        json={
            "message": "@researcher review our notes",
            "folder": str(p_acme),
            "hands": False,
        },
    )
    assert r.status_code == 200, r.text
    assert panel_prompts
    assert "PANEL-ACME-RULE" in panel_prompts[0]
    assert "PANEL-BETA-RULE" not in panel_prompts[0]


# =========================================================================== #
# C11-A13 (P2): tools/tool_script.network_path() Win32 device UNC & named pipes
# =========================================================================== #


@pytest.mark.parametrize(
    ("raw", "key", "expected"),
    [
        (r"\\?\UNC\example.invalid\share\file.txt", "target", True),
        (r"\\.\UNC\example.invalid\share\file.txt", "target", True),
        ("//./UNC/example.invalid/share/file.txt", "target", True),
        (r"\\.\pipe\docker_engine", "target", True),
        ("//./pipe/docker_engine", "dst", True),
        (r"\??\UNC\example.invalid\share\file.txt", "arg", True),
        (r"\\example.invalid\share\file.txt", "target", True),
        (r"\\?\C:\Users\demo\local.txt", "target", False),
        (r"\\.\C:\Users\demo\local.txt", "target", False),
        (r"\??\C:\Users\demo\local.txt", "target", False),
        (r"C:\Users\demo\local.txt", "path", False),
        (r"\\d+\.\d+", "pattern", False),
    ],
)
def test_c11_a13_tool_script_network_path_matches_base(raw: str, key: str, expected: bool):
    from iron_jarvis.tools.base import _network_spelling
    from iron_jarvis.tools.tool_script import network_path

    assert network_path(raw, key=key) is expected
    if key != "pattern":
        assert network_path(raw, key=key) is _network_spelling(raw)
