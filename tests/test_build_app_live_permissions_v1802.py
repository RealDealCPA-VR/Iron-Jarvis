"""v1.802.0: ACP command/detail deduplication, native tool permission modes
(Antigravity dynamic ``auto`` & session-scoped options, Grok 1.0.106
``edits``/``plan`` & ACP ``session/set_mode``), live mid-run permission
switching, ACP ``allow_commands``, atomic ``live.asks`` drain, and every
safety exclusion.

100% hermetic: zero real CLIs, zero real credentials, zero real network.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.core import approvals as AP
from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import acp as ACP
from iron_jarvis.hosted import antigravity as A
from iron_jarvis.hosted import codex as X
from iron_jarvis.hosted import grok as G
from iron_jarvis.hosted import opencode as O
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import store
from iron_jarvis.hosted import words as W
from iron_jarvis.hosted.driver import Ask, AskRefused
from iron_jarvis.hosted.events import EventLog
from iron_jarvis.hosted.process import HarnessGone
from iron_jarvis.phone import context as phone_ctx
from tests._build_app_helpers_v1409 import client, new_session, stop_all
from tests.test_vocabulary_beyond_dashboard_v13580 import _hits as retired_word_hits


class _Wire:
    def __init__(self) -> None:
        self.out: list[dict[str, Any]] = []

    async def write(self, obj: dict[str, Any]) -> None:
        self.out.append(obj)


class _FakeProc:
    def __init__(self) -> None:
        self.alive = True
        self.pid = 888888
        self.stopped = False

    def stop(self) -> None:
        self.alive = False
        self.stopped = True


def _perm_req(
    rid: Any,
    *,
    tc_id: str = "tc1",
    name: str = "run_command",
    acp_kind: str = "execute",
    title: str = "",
    raw_input: dict[str, Any] | None = None,
    options: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tc: dict[str, Any] = {
        "toolCallId": tc_id,
        "name": name,
        "kind": acp_kind,
        "rawInput": raw_input if raw_input is not None else {"CommandLine": "echo hi"},
    }
    if title:
        tc["title"] = title
    params: dict[str, Any] = {
        "sessionId": "sess-1",
        "toolCall": tc,
        "options": options if options is not None else [
            {"optionId": "allow", "kind": "allow_once"},
            {"optionId": "deny", "kind": "reject_once"},
        ],
    }
    if extra:
        params.update(extra)
    return {"jsonrpc": "2.0", "id": rid, "method": "session/request_permission", "params": params}


# --------------------------------------------------------------------------- #
# Area 1: ACP command/detail deduplication & autoReview escalation reason
# --------------------------------------------------------------------------- #
def test_acp_deduplicates_multiline_command_detail_and_duplicate_title():
    wire = _Wire()
    asks: list[Ask] = []
    d = A.AntigravityDriver(
        write=wire.write, emit=lambda _e: None, ask=asks.append,
        on_session_id=lambda _s: None, mode=A.OWN,
    )
    multiline = "$css = Get-Content style.css -Raw\n$css.Length\nWrite-Output 'done'"
    # 1. Exact multiline command echoed as toolCall.title -> detail cleared.
    d.on_message(_perm_req("r1", title=multiline, raw_input={"CommandLine": multiline}))
    assert asks[-1].event["command"] == multiline
    assert asks[-1].event["detail"] == ""

    # 2. "Run <cmd>" with collapsed whitespace -> detail cleared.
    d.on_message(_perm_req(
        "r2", tc_id="tc2",
        title="Run $css = Get-Content style.css -Raw $css.Length Write-Output 'done'",
        raw_input={"CommandLine": multiline},
    ))
    assert asks[-1].event["detail"] == ""

    # 3. Truncated prefix detail ("Run <prefix>...") -> detail cleared.
    d.on_message(_perm_req(
        "r3", tc_id="tc3",
        title="Run $css = Get-Content style.css...",
        raw_input={"CommandLine": multiline},
    ))
    assert asks[-1].event["detail"] == ""

    # 4. Distinct human description -> preserved.
    d.on_message(_perm_req(
        "r4", tc_id="tc4",
        title="Inspect stylesheet size before build",
        raw_input={"CommandLine": multiline},
    ))
    assert asks[-1].event["detail"] == "Inspect stylesheet size before build"

    # 5. Non-command card where detail == title -> detail cleared.
    d.on_message(_perm_req(
        "r5", tc_id="tc5", name="edit_file", acp_kind="edit",
        title="Edit app.py", raw_input={"Path": "src/app.py"},
    ))
    assert asks[-1].event["title"] == "Edit app.py"
    assert asks[-1].event["detail"] == ""


def test_antigravity_auto_review_escalation_reason_surfaced_and_masked():
    wire = _Wire()
    asks: list[Ask] = []
    d = A.AntigravityDriver(
        write=wire.write, emit=lambda _e: None, ask=asks.append,
        on_session_id=lambda _s: None, mode="auto",
    )
    tok = "ghp_" + "Z" * 36  # built dynamically; never a literal token
    d.on_message(_perm_req(
        "r-ar",
        title="rm -rf dist",
        raw_input={"CommandLine": "rm -rf dist"},
        extra={"_meta": {"autoReview": {"reason": f"Deletes build output using {tok}"}}},
    ))
    ev = asks[-1].event
    assert "Deletes build output" in ev["detail"]
    assert "Deletes build output" in ev["why"]
    assert tok not in ev["detail"] and "ZZZZZZZZ" not in ev["detail"]
    assert tok not in ev["why"] and "ZZZZZZZZ" not in ev["why"]
    assert "***" in ev["detail"] and "***" in ev["why"]
    assert retired_word_hits(ev["detail"]) == []
    assert retired_word_hits(ev["why"]) == []

    # Secret straddling the 300-char clip boundary is masked BEFORE clipping.
    d.on_message(_perm_req(
        "r-ar-cut",
        tc_id="tc-cut",
        title="echo x",
        raw_input={"CommandLine": "echo x"},
        extra={"_meta": {"autoReview": {"reason": "x" * 285 + " " + tok}}},
    ))
    ev2 = asks[-1].event
    assert "ghp_Z" not in ev2["detail"] and "ZZZZ" not in ev2["detail"]
    assert "ghp_Z" not in ev2["why"] and "ZZZZ" not in ev2["why"]


def test_acp_preserves_persist_flag_so_allow_session_never_picks_persist_true():
    wire = _Wire()
    asks: list[Ask] = []
    d = A.AntigravityDriver(
        write=wire.write, emit=lambda _e: None, ask=asks.append,
        on_session_id=lambda _s: None, mode=A.OWN,
    )
    d.on_message(_perm_req(
        "r-persist",
        options=[
            {"optionId": "allow", "kind": "allow_once"},
            {"optionId": "allow_conversation", "kind": "allow_always", "persist": True},
            {"optionId": "allow_task", "kind": "allow_always", "persist": False},
            {"optionId": "deny", "kind": "reject_once"},
        ],
    ))
    ask = asks[-1]
    assert ask.can_session is True
    by_id = {o["optionId"]: o for o in ask.data["options"]}
    assert by_id["allow_conversation"]["persist"] is True
    assert by_id["allow_task"]["persist"] is False
    ans = d.prepare_answer(ask, "allow_session", "", None)
    assert ans["result"]["outcome"]["optionId"] == "allow_task"


# --------------------------------------------------------------------------- #
# Area 2: Native tool permission modes (Antigravity + Grok 1.0.106)
# --------------------------------------------------------------------------- #
def test_antigravity_dynamic_auto_and_session_scoped_options():
    # Default: auto hidden with platform-availability note.
    assert "auto" not in S.modes_for("antigravity")
    hidden = {r["id"]: r["reason"] for r in S.hidden_mode_rows("antigravity")}
    assert "auto" in hidden and "platform" in hidden["auto"].lower()
    assert retired_word_hits(hidden["auto"]) == []
    assert retired_word_hits(A.MODE_ABOUT["plan"]) == []
    assert retired_word_hits(A.MODE_ABOUT["auto"]) == []

    # Session-scoped options accepted; persistent allow_always explicitly rejected.
    d = A.AntigravityDriver(
        write=_Wire().write, emit=lambda _e: None, ask=lambda _a: None,
        on_session_id=lambda _s: None, mode=A.OWN,
    )
    assert d.session_option([
        {"optionId": "allow", "kind": "allow_once"},
        {"optionId": "allow_always", "kind": "allow_always"},
        {"optionId": "deny", "kind": "reject_once"},
    ]) is None
    assert d.session_option([
        {"optionId": "allow_conversation", "kind": "allow_always", "persist": True},
    ]) is None
    picked_conv = d.session_option([
        {"optionId": "allow", "kind": "allow_once"},
        {"optionId": "allow_task", "kind": "allow_always"},
        {"optionId": "allow_conversation", "kind": "allow_always"},
        {"optionId": "allow_always", "kind": "allow_always"},
    ])
    assert picked_conv is not None and picked_conv["optionId"] == "allow_conversation"
    picked_task = d.session_option([
        {"optionId": "allow", "kind": "allow_once"},
        {"optionId": "allow_task", "kind": "allow_always"},
    ])
    assert picked_task is not None and picked_task["optionId"] == "allow_task"

    # Dynamic advertisement in session/new modes exposes auto & allows set_mode("auto").
    async def go() -> None:
        wire = _Wire()
        drv = A.AntigravityDriver(
            write=wire.write, emit=lambda _e: None, ask=lambda _a: None,
            on_session_id=lambda _s: None, mode=A.OWN, cwd=str(Path.cwd()),
        )
        task = asyncio.ensure_future(drv.open(session_id="", resume=False))
        await asyncio.sleep(0)
        init_id = wire.out[0]["id"]
        drv.on_message({"jsonrpc": "2.0", "id": init_id, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
        await asyncio.sleep(0)
        new_id = wire.out[1]["id"]
        drv.on_message({
            "jsonrpc": "2.0",
            "id": new_id,
            "result": {
                "sessionId": "agy-sess-1",
                "modes": {"availableModes": [{"id": "default"}, {"id": "accept-edits"}, {"id": "plan"}, {"id": "auto"}]},
            },
        })
        await task
        assert A.AUTO_AVAILABLE is True
        assert "auto" in S.modes_for("antigravity")
        assert all(r["id"] != "auto" for r in S.hidden_mode_rows("antigravity"))
        set_task = asyncio.ensure_future(drv.set_mode("auto"))
        await asyncio.sleep(0)
        req = wire.out[-1]
        assert req["method"] == "session/set_mode" and req["params"] == {"sessionId": "agy-sess-1", "modeId": "auto"}
        drv.on_message({"jsonrpc": "2.0", "id": req["id"], "result": {}})
        assert await set_task == "now"

    asyncio.run(go())


def test_grok_1_0_106_extended_modes_cli_flags_and_acp_set_mode():
    assert G.version_supports_extended_modes("1.0.70") is False
    assert G.version_supports_extended_modes("1.0.105") is False
    assert G.version_supports_extended_modes("1.0.106") is True
    assert G.version_supports_extended_modes("grok 1.2.0") is True
    assert "edits" not in S.modes_for("grok") and "plan" not in S.modes_for("grok")

    # note_version enables for >= 1.0.106 and resets False on downgrade below 1.0.106.
    assert G.note_version("grok 1.0.106") is True and G.EXTENDED_MODES_AVAILABLE is True
    assert G.note_version("grok 1.0.70") is False and G.EXTENDED_MODES_AVAILABLE is False

    for txt in (G.MODE_ABOUT["edits"], G.MODE_ABOUT["plan"]):
        assert retired_word_hits(txt) == []

    # argv for ask/auto/full unchanged; edits/plan add --permission-mode before agent.
    for mode, want in (
        ("ask", ["agent", "--no-leader", "stdio"]),
        ("auto", ["agent", "--no-leader", "stdio"]),
        ("full", ["agent", "--no-leader", "stdio"]),
        ("edits", ["--permission-mode", "acceptEdits", "agent", "--no-leader", "stdio"]),
        ("plan", ["--permission-mode", "plan", "agent", "--no-leader", "stdio"]),
    ):
        d = G.GrokDriver(write=_Wire().write, emit=lambda _e: None, ask=lambda _a: None,
                         on_session_id=lambda _s: None, mode=mode)
        assert d.argv(session_id="", resume=False) == want

    # Advertised modes enable edits/plan and switch live via session/set_mode.
    async def go() -> None:
        wire = _Wire()
        drv = G.GrokDriver(write=wire.write, emit=lambda _e: None, ask=lambda _a: None,
                           on_session_id=lambda _s: None, mode="ask", cwd=str(Path.cwd()))
        task = asyncio.ensure_future(drv.open(session_id="", resume=False))
        await asyncio.sleep(0)
        init_id = wire.out[0]["id"]
        drv.on_message({
            "jsonrpc": "2.0", "id": init_id,
            "result": {"protocolVersion": 1, "agentInfo": {"name": "grok", "version": "1.0.106"}, "agentCapabilities": {}},
        })
        await asyncio.sleep(0)
        new_id = wire.out[1]["id"]
        drv.on_message({
            "jsonrpc": "2.0", "id": new_id,
            "result": {
                "sessionId": "grok-sess-1",
                "modes": {"availableModes": [
                    {"id": "default"}, {"id": "acceptEdits"}, {"id": "plan"}, {"id": "auto"}, {"id": "bypassPermissions"},
                ]},
            },
        })
        await task
        assert G.EXTENDED_MODES_AVAILABLE is True
        assert {"ask", "edits", "plan", "auto", "full"} <= set(S.modes_for("grok"))
        assert S.hidden_mode_rows("grok") == []

        st = asyncio.ensure_future(drv.set_mode("edits"))
        await asyncio.sleep(0)
        req = wire.out[-1]
        assert req["method"] == "session/set_mode"
        assert req["params"] == {"sessionId": "grok-sess-1", "modeId": "acceptEdits"}
        drv.on_message({"jsonrpc": "2.0", "id": req["id"], "result": {}})
        assert await st == "now" and drv.restart_needed is False

        # Fallback when modes were NOT advertised (grok 1.0.70): sets restart_needed.
        old = G.GrokDriver(write=_Wire().write, emit=lambda _e: None, ask=lambda _a: None,
                           on_session_id=lambda _s: None, mode="ask")
        old.session_id = "old-1"
        assert await old.set_mode("auto") == "next"
        assert old.restart_needed is True

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# Area 3: Live mid-run permission switching, ACP allow_commands & safety gates
# --------------------------------------------------------------------------- #
async def _attach_acp(app, work: Path, *, harness: str = "antigravity", mode: str = A.OWN,
                      handed_from: str = ""):
    svc = S.service_for(app.state.platform)
    row = store.create(
        app.state.platform.engine,
        harness=harness,
        folder=str(work),
        title="t",
        mode=mode,
        handed_from=handed_from,
    )
    live = svc._live(row)
    wire = _Wire()
    proc = _FakeProc()
    cls = {"antigravity": A.AntigravityDriver, "opencode": O.OpenCodeDriver, "grok": G.GrokDriver}[harness]
    async def _write(obj: dict[str, Any]) -> None:
        await wire.write(obj)
        if obj.get("method") == "session/set_mode" and "id" in obj:
            drv.on_message({"jsonrpc": "2.0", "id": obj["id"], "result": {}})

    drv = cls(
        write=_write,
        emit=lambda ev: svc._emit(live, ev),
        ask=lambda a: svc._ask(live, a),
        on_session_id=lambda _s: None,
        mode=mode,
        cwd=str(work),
    )
    drv.session_id = "sess-1"
    drv.turn_open = True
    drv._started_mode = mode
    live.proc = proc
    live.driver = drv
    turn = S.HostedTurn("t-live", row.id)
    live.turn = turn
    return svc, row, live, drv, wire, proc


async def test_mid_run_upgrade_to_full_drains_swarm_asks_and_auto_answers_incoming(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    metrics: list[tuple[str, dict[str, Any]]] = []
    bus = app.state.platform.event_bus
    bus.add_handler(lambda ev: metrics.append((ev.type, dict(ev.payload))) if ev.type == AP.INTERRUPT_ANSWERED else None)
    try:
        svc, row, live, drv, wire, proc = await _attach_acp(app, work, harness="antigravity", mode=A.OWN)
        # Two parallel /swarm command cards waiting (each offers allow + allow_always + deny).
        opts = [
            {"optionId": "allow", "kind": "allow_once"},
            {"optionId": "allow_always", "kind": "allow_always"},
            {"optionId": "deny", "kind": "reject_once"},
        ]
        drv.on_message(_perm_req("c1", tc_id="tc1", raw_input={"CommandLine": "Get-Content a.css"}, options=opts))
        drv.on_message(_perm_req("c2", tc_id="tc2", raw_input={"CommandLine": "Get-Content b.css"}, options=opts))
        assert len(live.asks) == 2
        drained_ids = list(live.asks)

        async with client(app) as c:
            # Mandatory two-press confirm gate still enforced.
            r_no = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "full"})
            assert r_no.status_code == 400 and len(live.asks) == 2

            # With confirm=True: applies "now", drains both atomically, never kills process/turn.
            r = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "full", "confirm": True})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["applied"]["mode"] == "now"
            assert body["resolved_asks"] == 2
            assert live.asks == {}
            assert live.live_auto_mode == "full"
            assert proc.alive is True and proc.stopped is False
            assert live.restart is True  # queued for idle restart only, active turn untouched

            # Concurrent user click on already-drained ask returns 404 (no double-write).
            r_late = await c.post(
                f"/build/app/sessions/{row.id}/answer",
                json={"request_id": drained_ids[0], "decision": "allow"},
            )
            assert r_late.status_code == 404

        # Both JSON-RPC answers used one-shot allow_once ("allow"), NEVER allow_always!
        picked = [(m["id"], m["result"]["outcome"]["optionId"]) for m in wire.out if "result" in m]
        assert picked == [("c1", "allow"), ("c2", "allow")]

        # Subsequent incoming command ask during the same run auto-answers immediately.
        drv.on_message(_perm_req("c3", tc_id="tc3", raw_input={"CommandLine": "Get-Content c.css"}, options=opts))
        await asyncio.sleep(0.05)
        assert live.asks == {}
        picked_after = [(m["id"], m["result"]["outcome"]["optionId"]) for m in wire.out if "result" in m]
        assert picked_after == [("c1", "allow"), ("c2", "allow"), ("c3", "allow")]

        # Full ledger honesty: resolved events + concise notice + autonomy metrics.
        evs = live.turn.events
        resolved = [e for e in evs if e["type"] == "resolved"]
        assert len(resolved) == 3
        assert all(e["decision"] == "allow" and e.get("actor") == "mode_switch" for e in resolved)
        notices = [e["text"] for e in evs if e["type"] == "notice"]
        assert any("Full access" in n and "2 waiting requests" in n for n in notices)
        assert all(retired_word_hits(n) == [] for n in notices)
        await asyncio.sleep(0.05)
        assert len(metrics) >= 3
        assert all(m[1].get("actor") == "auto" for m in metrics)

        # Downgrading back to own before idle restart clears bridge & restart immediately ("now").
        async with client(app) as c:
            r_back = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": A.OWN})
            assert r_back.status_code == 200, r_back.text
            assert r_back.json()["applied"]["mode"] == "now"
        assert live.live_auto_mode == "" and live.allow_all_commands is False and live.restart is False

        # Next ask prompts again!
        drv.on_message(_perm_req("c4", tc_id="tc4", raw_input={"CommandLine": "echo ask-again"}, options=opts))
        await asyncio.sleep(0.02)
        assert len(live.asks) == 1
    finally:
        await stop_all(app)


async def test_downgrade_from_started_full_process_stays_honestly_next(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    try:
        svc, row, live, drv, _wire, _proc = await _attach_acp(app, work, harness="antigravity", mode="full")
        assert drv._started_mode == "full"
        async with client(app) as c:
            r = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": A.OWN})
            assert r.status_code == 200, r.text
            assert r.json()["applied"]["mode"] == "next"
        assert live.live_auto_mode == "" and live.restart is True
        notices = [e["text"] for e in live.turn.events if e["type"] == "notice"]
        assert any("started in Full access" in n and "next message" in n for n in notices)
        assert all(retired_word_hits(n) == [] for n in notices)
    finally:
        await stop_all(app)


async def test_edits_upgrade_allows_only_safe_in_folder_edits_and_blocks_guarded_paths(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    app = create_app(str(tmp_path / "home"))
    try:
        svc, row, live, drv, wire, _proc = await _attach_acp(app, work, harness="opencode", mode="ask")
        # Queue: 1 safe in-folder edit, 1 command, 7 guarded/outside edits.
        drv.on_message(_perm_req("e-safe", tc_id="t0", name="edit_file", acp_kind="edit",
                                 raw_input={"path": str(work / "src" / "app.py")}))
        drv.on_message(_perm_req("cmd-1", tc_id="t1", name="bash", acp_kind="execute",
                                 raw_input={"command": "pytest"}))
        guarded_paths = [
            str(work / ".git" / "config"),
            str(work / ".ironjarvis" / "state.json"),
            str(work / ".claude" / "settings.json"),
            str(work / "CLAUDE.md"),
            str(work / "AGENTS.md"),
            str(work / ".github" / "workflows" / "ci.yml"),
            str(work / ".vscode" / "tasks.json"),
            str(outside),
        ]
        for i, gp in enumerate(guarded_paths):
            drv.on_message(_perm_req(f"g-{i}", tc_id=f"tg-{i}", name="edit_file", acp_kind="edit",
                                     raw_input={"path": gp}))
        assert len(live.asks) == 2 + len(guarded_paths)

        async with client(app) as c:
            r = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "edits"})
            assert r.status_code == 200, r.text
            assert r.json()["applied"]["mode"] == "now"
            assert r.json()["resolved_asks"] == 1

        answered_ids = [m["id"] for m in wire.out if "result" in m]
        assert answered_ids == ["e-safe"]
        remaining_natives = {a.native for a in live.asks.values()}
        assert "cmd-1" in remaining_natives
        for i in range(len(guarded_paths)):
            assert f"g-{i}" in remaining_natives

        # Even upgrading to full STILL leaves guarded inside-folder paths open!
        async with client(app) as c:
            r_full = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "full", "confirm": True})
            assert r_full.status_code == 200, r_full.text
        remaining_after_full = {a.native for a in live.asks.values()}
        assert "cmd-1" not in remaining_after_full
        for i in range(7):  # first 7 are guarded inside-folder paths
            assert f"g-{i}" in remaining_after_full, f"guarded path {guarded_paths[i]} must never auto-approve"
    finally:
        await stop_all(app)


@pytest.mark.parametrize("harness,mode", [("antigravity", A.OWN), ("opencode", "ask"), ("grok", "ask")])
async def test_acp_allow_commands_drains_commands_uses_one_shot_and_leaves_edits_questions_open(
    tmp_path, harness, mode
):
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    try:
        svc, row, live, drv, wire, _proc = await _attach_acp(app, work, harness=harness, mode=mode)
        opts = [
            {"optionId": "allow-once", "kind": "allow_once"},
            {"optionId": "always-allow", "kind": "allow_always"},
            {"optionId": "reject-once", "kind": "reject_once"},
        ]
        drv.on_message(_perm_req("cmd-1", tc_id="tc1", raw_input={"command": "echo 1"}, options=opts))
        drv.on_message(_perm_req("cmd-2", tc_id="tc2", raw_input={"command": "echo 2"}, options=opts))
        drv.on_message(_perm_req("edit-1", tc_id="tc3", name="edit_file", acp_kind="edit",
                                 raw_input={"path": str(work / "a.py")}, options=opts))
        cmd1 = next(a for a in live.asks.values() if a.native == "cmd-1")
        assert cmd1.event.get("can_all_commands") is True

        async with client(app) as c:
            r = await c.post(
                f"/build/app/sessions/{row.id}/answer",
                json={"request_id": cmd1.id, "decision": "allow_commands"},
            )
            assert r.status_code == 200, r.text
            assert r.json()["resolved_asks"] == 1
        assert live.allow_all_commands is True
        # Both cmd-1 and cmd-2 answered with one-shot allow_once — NEVER always-allow!
        picked = [(m["id"], m["result"]["outcome"]["optionId"]) for m in wire.out if "result" in m]
        assert picked == [("cmd-1", "allow-once"), ("cmd-2", "allow-once")]
        # Edit card stayed open!
        assert {a.native for a in live.asks.values()} == {"edit-1"}

        # Incoming cmd-3 auto-answers with allow-once; incoming edit-2 stays open.
        drv.on_message(_perm_req("cmd-3", tc_id="tc4", raw_input={"command": "echo 3"}, options=opts))
        drv.on_message(_perm_req("edit-2", tc_id="tc5", name="edit_file", acp_kind="edit",
                                 raw_input={"path": str(work / "b.py")}, options=opts))
        await asyncio.sleep(0.05)
        assert ("cmd-3", "allow-once") in [(m["id"], m["result"]["outcome"]["optionId"]) for m in wire.out if "result" in m]
        assert {a.native for a in live.asks.values()} == {"edit-1", "edit-2"}

        # Downgrading to plan clears allow_all_commands.
        if harness == "grok":
            G.EXTENDED_MODES_AVAILABLE = True
        async with client(app) as c:
            r_down = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "plan"})
            assert r_down.status_code == 200, r_down.text
        assert live.allow_all_commands is False
        drv.on_message(_perm_req("cmd-4", tc_id="tc6", raw_input={"command": "echo 4"}, options=opts))
        await asyncio.sleep(0.02)
        assert "cmd-4" in {a.native for a in live.asks.values()}
    finally:
        await stop_all(app)


async def test_safety_exclusions_never_auto_approve_questions_plans_once_only_phone_or_helpers(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    try:
        svc, row, live, drv, wire, _proc = await _attach_acp(app, work, harness="antigravity", mode=A.OWN)
        opts = [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}]

        # 1. Question card
        q_ask = Ask("q1", "question", "ask_question", "nq1", {"questions": []}, {"type": "question"}, "", False)
        # 2. Plan card
        plan_ask = Ask("p1", "approval", "ExitPlanMode", "np1", {"options": opts},
                       {"type": "approval", "kind": "tool", "title": W.PLAN_CARD_TITLE, "plan": "# Plan"}, "", False)
        # 3. Safety once_reason card (git push / guarded)
        git_ask = Ask("g1", "approval", "bash", "ng1", {"options": opts},
                      {"type": "approval", "kind": "command", "once_only": True, "once_reason": "git"}, "", False)
        # 4. Local-only card
        local_ask = Ask("l1", "approval", "web", "nl1", {"options": opts},
                        {"type": "approval", "kind": "network", "local_only": True}, "", False)
        # 5. Priced card (cost_note)
        cost_ask = Ask("m1", "approval", "tool", "nm1", {"options": opts},
                       {"type": "approval", "kind": "tool", "cost_note": "$0.25"}, "", False)
        # 6. Explicit once_only despite can_session=True
        strict_once = Ask("s1", "approval", "bash", "ns1", {"options": opts},
                          {"type": "approval", "kind": "command", "once_only": True, "can_session": True}, "", True)

        for a in (q_ask, plan_ask, git_ask, local_ask, cost_ask, strict_once):
            live.asks[a.id] = a

        async with client(app) as c:
            r = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "full", "confirm": True})
            assert r.status_code == 200, r.text
            assert "resolved_asks" not in r.json()
        assert set(live.asks) == {"q1", "p1", "g1", "l1", "m1", "s1"}
        assert [m for m in wire.out if "result" in m] == []

        # 7. Helper session (handed_from non-empty) never activates live bridge or drains asks.
        _svc2, h_row, h_live, h_drv, h_wire, _h_proc = await _attach_acp(
            app, work, harness="antigravity", mode=A.OWN, handed_from="app_parent",
        )
        h_drv.on_message(_perm_req("hc1", tc_id="htc1", raw_input={"CommandLine": "echo hi"}, options=opts))
        assert len(h_live.asks) == 1
        async with client(app) as c:
            r_h = await c.patch(f"/build/app/sessions/{h_row.id}", json={"mode": "full", "confirm": True})
            assert r_h.status_code == 200, r_h.text
        assert h_live.live_auto_mode == "" and len(h_live.asks) == 1
        assert [m for m in h_wire.out if "result" in m] == []

        # 8. Unattended carry-on turn never activates live bridge or drains asks.
        _svc3, u_row, u_live, u_drv, u_wire, _u_proc = await _attach_acp(
            app, work, harness="antigravity", mode=A.OWN,
        )
        u_live.turn.carry = {"why": "limit"}
        u_drv.on_message(_perm_req("uc1", tc_id="utc1", raw_input={"CommandLine": "echo hi"}, options=opts))
        async with client(app) as c:
            r_u = await c.patch(f"/build/app/sessions/{u_row.id}", json={"mode": "full", "confirm": True})
            assert r_u.status_code == 200, r_u.text
        assert u_live.live_auto_mode == "" and len(u_live.asks) == 1
        assert [m for m in u_wire.out if "result" in m] == []

        # 9. Stale paired phone cannot drain once_only cards via PATCH mode=full.
        _svc4, p_row, p_live, p_drv, p_wire, _p_proc = await _attach_acp(
            app, work, harness="antigravity", mode=A.OWN,
        )
        p_drv.on_message(_perm_req("pc1", tc_id="ptc1", raw_input={"CommandLine": "echo hi"}, options=opts))
        with phone_ctx.as_phone("ph-1", "Phone", fresh=False):
            res = await svc.patch(p_row.id, {"mode": "full", "confirm": True})
            assert "resolved_asks" not in res
            assert p_live.live_auto_mode == "" and len(p_live.asks) == 1
            assert [m for m in p_wire.out if "result" in m] == []
    finally:
        await stop_all(app)


def test_live_session_retool_and_words_vocabulary(tmp_path):
    live = S.LiveSession("s1", "antigravity", EventLog(tmp_path, "s1"))
    live.live_auto_mode = "full"
    live.allow_all_commands = True
    live.is_helper = True
    live.retool("claude-code")
    assert live.live_auto_mode == ""
    assert live.allow_all_commands is False
    assert live.is_helper is True
    assert set(live.__dict__) == set(S.LiveSession.KEPT_ON_RETOOL) | set(S.LiveSession.RESET_ON_RETOOL)
    for template in (W.MODE_LIVE_DRAINED, W.ALLOW_COMMANDS_DRAINED, W.MODE_DOWNGRADE_NEXT):
        assert retired_word_hits(template) == [], template


def test_acp_prepare_answer_refuses_allow_commands_when_not_offered_or_in_plan():
    d = A.AntigravityDriver(write=_Wire().write, emit=lambda _e: None, ask=lambda _a: None,
                            on_session_id=lambda _s: None, mode=A.OWN)
    opts = [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}]
    edit_ask = Ask("e1", "approval", "edit_file", 1, {"options": opts}, {"type": "approval", "kind": "edit"})
    with pytest.raises(AskRefused):
        d.prepare_answer(edit_ask, "allow_commands", "", None)
    cmd_ask = Ask("c1", "approval", "run_command", 2, {"options": opts, "all_commands": True},
                  {"type": "approval", "kind": "command"})
    d.mode = "plan"
    with pytest.raises(AskRefused):
        d.prepare_answer(cmd_ask, "allow_commands", "", None)


async def test_multifile_edits_check_all_paths_in_codex_and_acp(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    app = create_app(str(tmp_path / "home"))
    try:
        # 1. ACP multi-location edit: safe primary path + guarded/outside secondary location.
        svc, row, live, drv, wire, _proc = await _attach_acp(app, work, harness="opencode", mode="ask")
        drv.on_message({
            "jsonrpc": "2.0", "id": "acp-guarded", "method": "session/request_permission",
            "params": {
                "sessionId": "sess-1",
                "toolCall": {
                    "toolCallId": "tc-g", "name": "edit_file", "kind": "edit",
                    "rawInput": {"path": str(work / "src" / "app.py")},
                    "locations": [{"path": str(work / "src" / "app.py")}, {"path": str(work / ".git" / "config")}],
                },
                "options": [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}],
            },
        })
        drv.on_message({
            "jsonrpc": "2.0", "id": "acp-outside", "method": "session/request_permission",
            "params": {
                "sessionId": "sess-1",
                "toolCall": {
                    "toolCallId": "tc-o", "name": "edit_file", "kind": "edit",
                    "rawInput": {"path": str(work / "src" / "app.py")},
                    "locations": [{"path": str(work / "src" / "app.py")}, {"path": str(outside)}],
                },
                "options": [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}],
            },
        })
        drv.on_message({
            "jsonrpc": "2.0", "id": "acp-safe", "method": "session/request_permission",
            "params": {
                "sessionId": "sess-1",
                "toolCall": {
                    "toolCallId": "tc-s", "name": "edit_file", "kind": "edit",
                    "rawInput": {"path": str(work / "src" / "a.py")},
                    "locations": [{"path": str(work / "src" / "a.py")}, {"path": str(work / "src" / "b.py")}],
                },
                "options": [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}],
            },
        })
        async with client(app) as c:
            r = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "edits"})
            assert r.status_code == 200 and r.json().get("resolved_asks") == 1
        assert [m["id"] for m in wire.out if "result" in m] == ["acp-safe"]
        assert {a.native for a in live.asks.values()} == {"acp-guarded", "acp-outside"}

        async with client(app) as c:
            r_full = await c.patch(f"/build/app/sessions/{row.id}", json={"mode": "full", "confirm": True})
            assert r_full.status_code == 200
        # Even in full, the multi-file edit touching .git/config MUST stay open!
        assert "acp-guarded" in {a.native for a in live.asks.values()}

        # 2. Codex multi-file applyPatchApproval: safe first file + .git/config / outside second file.
        c_row = store.create(app.state.platform.engine, harness="codex", folder=str(work), title="cx", mode="ask")
        c_live = svc._live(c_row)
        c_wire = _Wire()
        c_drv = X.CodexDriver(
            write=c_wire.write,
            emit=lambda ev: svc._emit(c_live, ev),
            ask=lambda a: svc._ask(c_live, a),
            on_session_id=lambda _s: None,
            mode="ask",
            cwd=str(work),
        )
        c_drv.session_id = "th-1"
        c_drv.turn_open = True
        c_live.proc = _FakeProc()
        c_live.driver = c_drv
        c_live.turn = S.HostedTurn("t-cx", c_row.id)
        c_drv.on_message({
            "jsonrpc": "2.0", "id": "cx-guarded", "method": "applyPatchApproval",
            "params": {"fileChanges": {
                str(work / "src" / "app.py"): {"type": "update", "unified_diff": "+a"},
                str(work / ".git" / "config"): {"type": "update", "unified_diff": "+b"},
            }},
        })
        c_drv.on_message({
            "jsonrpc": "2.0", "id": "cx-outside", "method": "applyPatchApproval",
            "params": {"fileChanges": {
                str(work / "src" / "app.py"): {"type": "update", "unified_diff": "+a"},
                str(outside): {"type": "update", "unified_diff": "+b"},
            }},
        })
        c_drv.on_message({
            "jsonrpc": "2.0", "id": "cx-safe", "method": "applyPatchApproval",
            "params": {"fileChanges": {
                str(work / "src" / "a.py"): {"type": "update", "unified_diff": "+a"},
                str(work / "src" / "b.py"): {"type": "update", "unified_diff": "+b"},
            }},
        })
        assert len(c_live.asks) == 3
        # Check edits-mode bridge eligibility directly (Codex hides edits on Windows,
        # so exercise both _drain_eligible_asks(edits) and PATCH mode=full).
        drained_edits = await svc._drain_eligible_asks(
            c_live, mode="edits", allow_commands=False, actor="mode_switch", metric_actor="auto", folder=str(work),
        )
        assert drained_edits == 1
        assert [m["id"] for m in c_wire.out if "result" in m] == ["cx-safe"]
        assert {a.native for a in c_live.asks.values()} == {"cx-guarded", "cx-outside"}

        async with client(app) as c:
            r_cx_full = await c.patch(f"/build/app/sessions/{c_row.id}", json={"mode": "full", "confirm": True})
            assert r_cx_full.status_code == 200
        assert "cx-guarded" in {a.native for a in c_live.asks.values()}
    finally:
        await stop_all(app)


async def test_stop_during_off_loop_path_check_denies_ask_without_stranding_card(tmp_path, monkeypatch):
    import threading

    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    metrics: list[dict[str, Any]] = []
    app.state.platform.event_bus.add_handler(
        lambda ev: metrics.append(dict(ev.payload)) if ev.type == AP.INTERRUPT_ANSWERED else None,
    )
    entered = threading.Event()
    release = threading.Event()
    real_safe = S._is_bridge_paths_safe

    def slow_safe(mode: str, paths: list[str], folder: str) -> bool:
        entered.set()
        release.wait(timeout=5.0)
        return real_safe(mode, paths, folder)

    monkeypatch.setattr(S, "_is_bridge_paths_safe", slow_safe)
    try:
        svc, _row, live, drv, wire, _proc = await _attach_acp(app, work, harness="antigravity", mode=A.OWN)
        live.live_auto_mode = "edits"
        drv.on_message(_perm_req("e-race", tc_id="tc-race", name="edit_file", acp_kind="edit",
                                 raw_input={"path": str(work / "src" / "app.py")}))
        # Wait until off-loop path check is in flight.
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        # User presses Stop while off-loop path check is running.
        drv.stopping()
        live.turn.stop_asked_at = svc.clock()
        release.set()
        await asyncio.sleep(0.08)

        # Card MUST NOT be stranded in live.asks; Stop cancelled/denied it cleanly.
        assert live.asks == {}
        outcomes = [m["result"]["outcome"] for m in wire.out if m.get("id") == "e-race" and "result" in m]
        assert outcomes == [{"outcome": "cancelled"}]
        resolved = [e for e in live.turn.events if e["type"] == "resolved"]
        assert len(resolved) == 1 and resolved[0]["decision"] == "deny"
        assert len(metrics) == 1 and metrics[0]["decision"] == "stopped"
    finally:
        release.set()
        await stop_all(app)


async def test_failed_write_during_drain_emits_no_phantom_resolved_or_double_metric(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    metrics: list[dict[str, Any]] = []
    app.state.platform.event_bus.add_handler(
        lambda ev: metrics.append(dict(ev.payload)) if ev.type == AP.INTERRUPT_ANSWERED else None,
    )
    try:
        # Case A: write raises HarnessGone -> no phantom resolved, metric recorded ONCE as "stopped".
        svc, row, live, drv, _wire, _proc = await _attach_acp(app, work, harness="antigravity", mode=A.OWN)
        drv.on_message(_perm_req("gone-1", tc_id="tc-g1", raw_input={"CommandLine": "echo hi"}))
        assert len(live.asks) == 1

        async def fail_gone(_obj: dict[str, Any]) -> None:
            raise HarnessGone("process died")

        drv.write = fail_gone
        count = await svc._drain_eligible_asks(
            live, mode="full", allow_commands=False, actor="mode_switch", metric_actor="auto", folder=str(work),
        )
        await asyncio.sleep(0.05)
        assert count == 0
        assert [e for e in live.turn.events if e["type"] == "resolved"] == []
        assert len(metrics) == 1 and metrics[0]["decision"] == "stopped"

        # Case B: generic write failure -> no phantom resolved, ask restored open, zero new metrics.
        metrics.clear()
        _svc2, _row2, live2, drv2, _wire2, _proc2 = await _attach_acp(app, work, harness="antigravity", mode=A.OWN)
        drv2.on_message(_perm_req("err-1", tc_id="tc-e1", raw_input={"CommandLine": "echo hi"}))
        ask_id = next(iter(live2.asks))

        async def fail_io(_obj: dict[str, Any]) -> None:
            raise OSError("broken pipe")

        drv2.write = fail_io
        count2 = await svc._drain_eligible_asks(
            live2, mode="full", allow_commands=False, actor="mode_switch", metric_actor="auto", folder=str(work),
        )
        await asyncio.sleep(0.05)
        assert count2 == 0
        assert ask_id in live2.asks
        assert [e for e in live2.turn.events if e["type"] == "resolved"] == []
        assert metrics == []
    finally:
        await stop_all(app)
