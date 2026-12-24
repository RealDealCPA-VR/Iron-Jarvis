"""v1.798.0 — Remaining Build Smoothness backend tests.

Covers:
1. ``POST /build/app/sessions/{sid}/prewarm``:
   * Opt-in non-blocking background pre-warm calling ``_ensure_running``.
   * Emergency stop guard (never starts when ``autonomy_kill_switch`` is on).
   * ``MAX_LIVE`` guard (never evicts any busy session or waits in pool).
   * Clean no-ops when already running, already warming, archived, missing
     folder, not installed, or not signed in (cached verdict only, never
     spawning a sign-in probe).
   * Never triggered by ``GET /build/app/sessions/{sid}``.
   * Cancelled cleanly on ``HostedService.shutdown()``.
2. ``POST /build/app/terminals/{tid}/adopt``:
   * One-click handoff of a live supported CLI terminal (all 6 CLIs: Claude
     Code, Codex, Pi, OpenCode, Grok, Antigravity) into Build › Code.
   * Clean exit command per CLI (``/quit`` for Pi, ``/exit`` for the other 5)
     before calling ``from_terminal(tid)`` and returning
     ``{"session": <row>, "handed_off": True}``.
   * Clean 409 on unsupported CLI, dead terminal, exit timeout, or concurrent
     duplicate adopt; 404 on unknown terminal; 400 on invalid folder BEFORE
     writing anything to the live PTY.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import terminals as term_routes
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import store
from iron_jarvis.hosted import words as W
from iron_jarvis.providers import cli_auth
from tests._build_app_helpers_v1409 import client, new_session, stop_all, until
from tests.test_build_app_review_v1409 import EXITED, RUNNING, _panes, _write_claude

CLAUDE_SID = "1a1a1a1a-2222-4333-8444-555555555555"
OTHER_SID = "2b2b2b2b-3333-4444-8555-666666666666"


@pytest.fixture(autouse=True)
def _fast_exit_timings_and_pi_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(term_routes, "_EXIT_SETTLE_S", 0.0)
    monkeypatch.setattr(term_routes, "_EXIT_POLL_S", 0.01)
    monkeypatch.setattr(term_routes, "_EXIT_WAIT_S", 0.25)
    pi_agent = tmp_path / "pi-agent-scratch"
    pi_agent.mkdir(exist_ok=True)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(pi_agent))
    return pi_agent


@pytest.fixture()
def work(tmp_path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


class _LiveCliPane:
    """Controllable stand-in terminal pane that transitions to a shell prompt
    when it receives its expected exit command (unless ``refuse_exit=True``)."""

    def __init__(
        self,
        folder: Path,
        cli: str | None,
        *,
        pane_id: str = "t1",
        sid: str | None = None,
        exited: bool = False,
        alive: bool = True,
        refuse_exit: bool = False,
        expected_exit: str = "/exit",
    ) -> None:
        self.id = pane_id
        self.cwd = str(folder)
        self.shell = "pwsh"
        self.alive = alive
        self.agent_cli = cli
        self.resume_cli = cli
        self.claude_session_id = sid
        self.accounts: dict = {}
        self.created_at = datetime.now(timezone.utc)
        self.shell_pid = None
        self.output_seq = 1
        self._tail = EXITED if exited else RUNNING
        self._refuse_exit = refuse_exit
        self._expected_exit = expected_exit
        self.written: list[str] = []
        self._saw_exit_cmd = False

    def output_tail(self) -> str:
        return self._tail

    def activity(self):
        return SimpleNamespace(cli=self.agent_cli)

    def write(self, data: str) -> None:
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        self.written.append(text)
        if self._expected_exit in text:
            self._saw_exit_cmd = True
        if self._saw_exit_cmd and "\r" in text and not self._refuse_exit:
            self._tail = EXITED
            self.output_seq += 1


# --------------------------------------------------------------------------- #
# 1. Opt-in Pre-warm (`POST /build/app/sessions/{sid}/prewarm`)
# --------------------------------------------------------------------------- #


async def test_prewarm_starts_ensure_running_in_background_without_blocking_http(
    tmp_path, work, monkeypatch
):
    monkeypatch.setattr(S, "binary_for", lambda h: ["fake-tool"])
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def fake_ensure(live, row, **kw):
        calls.append(row.id)
        started.set()
        await release.wait()
        live.proc = SimpleNamespace(alive=True)

    monkeypatch.setattr(svc, "_ensure_running", fake_ensure)

    async with client(app) as c:
        s = await new_session(c, work, harness="pi")
        # GET must NEVER trigger prewarm or _ensure_running.
        g = await c.get(f"/build/app/sessions/{s['id']}")
        assert g.status_code == 200
        assert calls == []

        # POST /prewarm returns IMMEDIATELY while fake_ensure is still blocked!
        r = await asyncio.wait_for(c.post(f"/build/app/sessions/{s['id']}/prewarm"), 2.0)
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "warmed": True, "reason": "warming"}
        await asyncio.wait_for(started.wait(), 2.0)
        assert not release.is_set()

        # Second call while warming is a clean no-op.
        r2 = await c.post(f"/build/app/sessions/{s['id']}/prewarm")
        assert r2.status_code == 200
        assert r2.json() == {"ok": True, "warmed": False, "reason": "already_warming"}

        release.set()
        await until(lambda: svc.live[s["id"]].running)
        assert calls == [s["id"]]

        # Once running, prewarm no-ops cleanly.
        r3 = await c.post(f"/build/app/sessions/{s['id']}/prewarm")
        assert r3.status_code == 200
        assert r3.json() == {"ok": True, "warmed": False, "reason": "already_running"}

        # Clear synthetic proc before shutdown.
        svc.live[s["id"]].proc = None
    await stop_all(app)


async def test_prewarm_respects_emergency_stop_and_max_live_without_evicting_busy(
    tmp_path, work, monkeypatch
):
    monkeypatch.setattr(S, "binary_for", lambda h: ["fake-tool"])
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    calls: list[str] = []

    async def fake_ensure(live, row, **kw):
        calls.append(row.id)

    monkeypatch.setattr(svc, "_ensure_running", fake_ensure)

    async with client(app) as c:
        target = await new_session(c, work, harness="pi")

        # 1) Emergency stop blocks prewarm.
        app.state.platform.config.autonomy_kill_switch = True
        r_es = await c.post(f"/build/app/sessions/{target['id']}/prewarm")
        assert r_es.status_code == 200
        assert r_es.json() == {"ok": True, "warmed": False, "reason": "emergency_stop"}
        assert calls == []
        app.state.platform.config.autonomy_kill_switch = False

        # 2) MAX_LIVE busy sessions block prewarm and none is evicted.
        busy_sessions = []
        for i in range(S.MAX_LIVE):
            row = await new_session(c, work, harness="pi", title=f"busy-{i}")
            lv = svc._live(store.get(app.state.platform.engine, row["id"]))
            lv.proc = SimpleNamespace(alive=True)
            lv.turn = S.HostedTurn(f"turn-{i}", row["id"])
            busy_sessions.append(lv)

        r_full = await c.post(f"/build/app/sessions/{target['id']}/prewarm")
        assert r_full.status_code == 200
        assert r_full.json() == {"ok": True, "warmed": False, "reason": "pool_full"}
        assert calls == []
        assert all(lv.running and lv.turn.running for lv in busy_sessions)

        for lv in busy_sessions:
            lv.turn.end("completed")
            lv.proc = None
    await stop_all(app)


async def test_prewarm_noops_when_not_installed_not_signed_in_no_folder_or_404(
    tmp_path, work, monkeypatch
):
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    calls: list[str] = []
    probed: list[str] = []

    monkeypatch.setattr(cli_auth.DEFAULT_PROBE, "_start", lambda b: probed.append(b))
    monkeypatch.setattr(svc, "_ensure_running", lambda live, row, **kw: calls.append(row.id))

    async with client(app) as c:
        # 404 for missing session.
        assert (await c.post("/build/app/sessions/no-such-sid/prewarm")).status_code == 404

        # Session with no folder yet -> no_folder (never creates a folder).
        r_make_nf = await c.post("/build/app/sessions", json={"harness": "pi", "folder": ""})
        assert r_make_nf.status_code == 201, r_make_nf.text
        s_nofolder = r_make_nf.json()
        monkeypatch.setattr(S, "binary_for", lambda h: ["fake-tool"])
        r_nf = await c.post(f"/build/app/sessions/{s_nofolder['id']}/prewarm")
        assert r_nf.json() == {"ok": True, "warmed": False, "reason": "no_folder"}

        # Tool not installed -> not_installed.
        s_claude = await new_session(c, work, harness="claude-code")
        monkeypatch.setattr(S, "binary_for", lambda h: None)
        r_ni = await c.post(f"/build/app/sessions/{s_claude['id']}/prewarm")
        assert r_ni.json() == {"ok": True, "warmed": False, "reason": "not_installed"}

        # Tool installed but cached verdict is False (signed out) -> not_signed_in, ZERO probes.
        monkeypatch.setattr(S, "binary_for", lambda h: ["fake-claude"])
        monkeypatch.setattr(cli_auth.DEFAULT_PROBE, "verdict", lambda cli: False)
        r_ns = await c.post(f"/build/app/sessions/{s_claude['id']}/prewarm")
        assert r_ns.json() == {"ok": True, "warmed": False, "reason": "not_signed_in"}
        assert probed == []

        # Archived session -> archived.
        await c.post(f"/build/app/sessions/{s_claude['id']}/archive")
        r_ar = await c.post(f"/build/app/sessions/{s_claude['id']}/prewarm")
        assert r_ar.json() == {"ok": True, "warmed": False, "reason": "archived"}

    assert calls == []
    await stop_all(app)


# --------------------------------------------------------------------------- #
# 2. One-click Adopt Live CLI Terminal (`POST /build/app/terminals/{tid}/adopt`)
# --------------------------------------------------------------------------- #


async def test_adopt_live_claude_terminal_exits_cleanly_and_hands_off(
    tmp_path, work, monkeypatch
):
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    _write_claude(home, work, CLAUDE_SID, "live terminal task")

    app = create_app(str(tmp_path / "home"))
    pane = _LiveCliPane(work, "claude", pane_id="t-claude", sid=CLAUDE_SID, expected_exit="/exit")
    _panes(app, monkeypatch, {"t-claude": pane})

    async with client(app) as c:
        r = await c.post("/build/app/terminals/t-claude/adopt")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["handed_off"] is True
    assert body["session"]["harness"] == "claude-code"
    assert body["session"]["harness_session_id"] == CLAUDE_SID
    assert "\x03" in "".join(pane.written)
    assert "/exit" in "".join(pane.written)


@pytest.mark.parametrize(
    "cli,expected_harness,expected_cmd",
    [
        ("codex", "codex", "/exit"),
        ("pi", "pi", "/quit"),
        ("opencode", "opencode", "/exit"),
        ("grok", "grok", "/exit"),
        ("agy", "antigravity", "/exit"),
    ],
)
async def test_adopt_live_other_five_clis_sends_their_exit_command_and_hands_off(
    tmp_path, work, monkeypatch, cli, expected_harness, expected_cmd
):
    app = create_app(str(tmp_path / "home"))
    pane = _LiveCliPane(work, cli, pane_id=f"t-{cli}", expected_exit=expected_cmd)
    _panes(app, monkeypatch, {f"t-{cli}": pane})

    expected_sid = "ses_abc12345" if expected_harness == "opencode" else OTHER_SID
    monkeypatch.setattr(
        S,
        "disk_sessions",
        lambda harness, home, folder, since=None: (
            [{"id": expected_sid, "title": f"{cli} session", "project": str(work)}]
            if harness == expected_harness
            else []
        ),
    )

    async with client(app) as c:
        r = await c.post(f"/build/app/terminals/t-{cli}/adopt")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["handed_off"] is True
    assert body["session"]["harness"] == expected_harness
    assert body["session"]["harness_session_id"] == expected_sid
    written = "".join(pane.written)
    assert "\x03" in written
    assert expected_cmd in written


async def test_adopt_handles_already_exited_timeout_unsupported_dead_and_missing(
    tmp_path, work, monkeypatch
):
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    _write_claude(home, work, CLAUDE_SID, "already exited")

    app = create_app(str(tmp_path / "home"))
    p_exited = _LiveCliPane(work, "claude", pane_id="t-exited", sid=CLAUDE_SID, exited=True)
    p_stuck = _LiveCliPane(work, "pi", pane_id="t-stuck", refuse_exit=True, expected_exit="/quit")
    p_plain = _LiveCliPane(work, None, pane_id="t-plain")
    p_dead = _LiveCliPane(work, "pi", pane_id="t-dead", alive=False)
    p_bad_folder = _LiveCliPane(tmp_path / "missing-dir", "pi", pane_id="t-bad")
    _panes(
        app,
        monkeypatch,
        {
            "t-exited": p_exited,
            "t-stuck": p_stuck,
            "t-plain": p_plain,
            "t-dead": p_dead,
            "t-bad": p_bad_folder,
        },
    )

    async with client(app) as c:
        # Unknown terminal -> 404.
        assert (await c.post("/build/app/terminals/no-such-term/adopt")).status_code == 404

        # Unsupported plain shell -> 409, nothing typed into PTY.
        r_plain = await c.post("/build/app/terminals/t-plain/adopt")
        assert r_plain.status_code == 409
        assert r_plain.json()["detail"] == W.NOT_A_CODING_TERMINAL
        assert p_plain.written == []

        # Missing folder -> 400 BEFORE touching the live CLI.
        r_bad = await c.post("/build/app/terminals/t-bad/adopt")
        assert r_bad.status_code == 400
        assert p_bad_folder.written == []

        # Dead terminal -> 409.
        r_dead = await c.post("/build/app/terminals/t-dead/adopt")
        assert r_dead.status_code == 409
        assert p_dead.written == []

        # CLI refuses to exit before timeout -> clean 409 naming CLI and /quit.
        r_stuck = await c.post("/build/app/terminals/t-stuck/adopt")
        assert r_stuck.status_code == 409
        assert "Pi" in r_stuck.json()["detail"] and "/quit" in r_stuck.json()["detail"]
        assert "/quit" in "".join(p_stuck.written)

        # Already exited CLI -> hands off immediately without typing into shell.
        r_ok = await c.post("/build/app/terminals/t-exited/adopt")
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["handed_off"] is True
        assert p_exited.written == []


async def test_prewarm_shutdown_cancels_inflight_prewarm_task_cleanly(
    tmp_path, work, monkeypatch
):
    monkeypatch.setattr(S, "binary_for", lambda h: ["fake-tool"])
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_ensure(live, row, **kw):
        started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(svc, "_ensure_running", slow_ensure)
    async with client(app) as c:
        s = await new_session(c, work, harness="pi")
        r = await c.post(f"/build/app/sessions/{s['id']}/prewarm")
        assert r.json() == {"ok": True, "warmed": True, "reason": "warming"}
        await asyncio.wait_for(started.wait(), 2.0)
        await svc.shutdown()
        await asyncio.wait_for(cancelled.wait(), 2.0)
        assert svc._prewarming == set()


async def test_adopt_concurrent_double_click_refuses_second_in_plain_words(
    tmp_path, work, monkeypatch
):
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    _write_claude(home, work, CLAUDE_SID, "concurrent adopt")

    app = create_app(str(tmp_path / "home"))
    pane = _LiveCliPane(work, "claude", pane_id="t-race", sid=CLAUDE_SID, expected_exit="/exit")
    _panes(app, monkeypatch, {"t-race": pane})

    import threading

    gate = threading.Event()
    entered = threading.Event()

    def slow_quit(session, harness):
        entered.set()
        gate.wait(timeout=3.0)
        session._tail = EXITED
        session.output_seq += 1
        return True

    monkeypatch.setattr(term_routes, "quit_cli", slow_quit)

    async with client(app) as c:
        t1 = asyncio.create_task(c.post("/build/app/terminals/t-race/adopt"))
        await until(entered.is_set)
        r2 = await c.post("/build/app/terminals/t-race/adopt")
        assert r2.status_code == 409
        assert "already being handed over" in r2.json()["detail"]
        gate.set()
        r1 = await asyncio.wait_for(t1, 5.0)
        assert r1.status_code == 200 and r1.json()["handed_off"] is True


async def test_prewarm_concurrent_race_at_max_live_never_evicts_idle_or_emits_pool_waiting(
    tmp_path, work, monkeypatch
):
    monkeypatch.setattr(S, "binary_for", lambda h: ["fake-tool"])
    clock_now = [1000.0]
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    svc.clock = lambda: clock_now[0]

    started_sids: list[str] = []
    first_entered = asyncio.Event()
    release_start = asyncio.Event()

    async def fake_start_process(live, row, argv0):
        started_sids.append(row.id)
        first_entered.set()
        await release_start.wait()
        live.proc = SimpleNamespace(alive=True)

    monkeypatch.setattr(svc, "_start_process", fake_start_process)

    async with client(app) as c:
        # Fill MAX_LIVE - 1 slots (include an IDLE session that MUST NOT be evicted).
        existing: list[S.LiveSession] = []
        for i in range(S.MAX_LIVE - 1):
            row = await new_session(c, work, harness="pi", title=f"existing-{i}")
            lv = svc._live(store.get(app.state.platform.engine, row["id"]))
            lv.proc = SimpleNamespace(alive=True)
            if i > 0:
                lv.turn = S.HostedTurn(f"t-{i}", row["id"])
            existing.append(lv)
        idle_session = existing[0]

        cand_a = await new_session(c, work, harness="pi", title="cand-a")
        cand_b = await new_session(c, work, harness="pi", title="cand-b")

        # Fire BOTH prewarms concurrently at MAX_LIVE - 1.
        clock_now[0] = 5555.0
        ra, rb = await asyncio.gather(
            c.post(f"/build/app/sessions/{cand_a['id']}/prewarm"),
            c.post(f"/build/app/sessions/{cand_b['id']}/prewarm"),
        )
        assert ra.status_code == 200 and rb.status_code == 200
        await asyncio.wait_for(first_entered.wait(), 2.0)
        # Let the second prewarm task hit _reserve_slot while the first holds live.starting.
        await asyncio.sleep(0.1)
        release_start.set()
        await until(lambda: not svc._prewarm_tasks)

        # Exactly ONE of the two prewarmed; idle_session was NEVER evicted.
        assert len(started_sids) == 1
        assert idle_session.running is True and idle_session.stopped_why == ""
        winner_live = svc.live[started_sids[0]]
        assert winner_live.last_active == 5555.0 and winner_live.last_heard == 5555.0

        # Neither candidate received a bogus POOL_WAITING notice.
        for sid in (cand_a["id"], cand_b["id"]):
            evs = (await c.get(f"/build/app/sessions/{sid}")).json()["events"]
            assert not any(W.POOL_WAITING in str(e.get("text") or "") for e in evs)

        for lv in existing:
            if lv.turn is not None:
                lv.turn.end("completed")
            lv.proc = None
        winner_live.proc = None
    await stop_all(app)


async def test_prewarm_never_restarts_running_session_with_restart_flag(
    tmp_path, work, monkeypatch
):
    monkeypatch.setattr(S, "binary_for", lambda h: ["fake-tool"])
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    calls: list[str] = []
    monkeypatch.setattr(svc, "_ensure_running", lambda live, row, **kw: calls.append(row.id))

    async with client(app) as c:
        s = await new_session(c, work, harness="pi")
        lv = svc._live(store.get(app.state.platform.engine, s["id"]))
        lv.proc = SimpleNamespace(alive=True)
        lv.restart = True

        r = await c.post(f"/build/app/sessions/{s['id']}/prewarm")
        assert r.status_code == 200
        assert r.json() == {"ok": True, "warmed": False, "reason": "already_running"}
        assert calls == []
        assert lv.running is True and lv.restart is True
        lv.proc = None
    await stop_all(app)


async def test_prewarm_clears_declined_pi_folder_trust_before_starting(
    tmp_path, work, monkeypatch, _fast_exit_timings_and_pi_isolation
):
    import json

    from iron_jarvis.hosted import pi_trust as PT

    agent = _fast_exit_timings_and_pi_isolation
    (work / ".pi" / "extensions").mkdir(parents=True)
    spelled = PT.pi_path(str(work))
    assert spelled is not None
    (agent / "trust.json").write_text(json.dumps({spelled: False}), encoding="utf-8")

    monkeypatch.setattr(S, "binary_for", lambda h: ["fake-pi"])
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    seen_rows: list = []

    async def capture_ensure(live, row, **kw):
        seen_rows.append(row)
        live.proc = SimpleNamespace(alive=True)

    monkeypatch.setattr(svc, "_ensure_running", capture_ensure)

    async with client(app) as c:
        s = await new_session(c, work, harness="pi")
        store.update(app.state.platform.engine, s["id"], load_folder_resources=True)
        r = await c.post(f"/build/app/sessions/{s['id']}/prewarm")
        assert r.json() == {"ok": True, "warmed": True, "reason": "warming"}
        await until(lambda: len(seen_rows) == 1)
        assert seen_rows[0].load_folder_resources is False
        assert store.get(app.state.platform.engine, s["id"]).load_folder_resources is False
        svc.live[s["id"]].proc = None
    await stop_all(app)


@pytest.mark.parametrize("cli", ["claude", "pi"])
async def test_adopt_returns_clean_409_when_pty_write_raises_oserror(
    tmp_path, work, monkeypatch, cli
):
    app = create_app(str(tmp_path / "home"))
    pane = _LiveCliPane(work, cli, pane_id=f"t-broken-{cli}")

    def broken_write(data):
        raise OSError("Broken pipe")

    pane.write = broken_write
    _panes(app, monkeypatch, {f"t-broken-{cli}": pane})

    async with client(app) as c:
        r = await c.post(f"/build/app/terminals/t-broken-{cli}/adopt")
    assert r.status_code == 409, r.text
    assert "did not exit cleanly" in r.json()["detail"]
