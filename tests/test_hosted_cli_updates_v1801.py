"""v1.801.0: Automagic CLI auto-attach, update manager, compatibility self-check
(doctor), visible update terminal launch, and warm session restart-cli.

100% hermetic: tmp_path fake scripts & seams, zero real CLIs, zero real network.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import claude as C
from iron_jarvis.hosted import claude_catalog as CCAT
from iron_jarvis.hosted import cli_updates as CU
from iron_jarvis.hosted import pi as P
from iron_jarvis.hosted import pi_catalog as PC
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted.driver import Driver
from iron_jarvis.hosted.events import make as make_event
from iron_jarvis.providers import egress
from tests._build_app_helpers_v1409 import client, new_session, stop_all
from tests.test_vocabulary_beyond_dashboard_v13580 import _hits as retired_word_hits

pytestmark = [pytest.mark.usefixtures("no_network")]


def _write_fake_cli(path: Path, version: str, help_text: str, *, fail_version: bool = False) -> Path:
    code = (
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if '--version' in args:\n"
        + ("    sys.exit(1)\n" if fail_version else f"    print({version!r})\n    sys.exit(0)\n")
        + "if '--help' in args:\n"
        f"    print({help_text!r})\n"
        "    sys.exit(0)\n"
        "print('ok')\n"
    )
    path.write_text(code, encoding="utf-8")
    return path


class _FakeProc:
    def __init__(self) -> None:
        self.alive = True
        self.pid = 777777
        self.stopped = False
        self.stop_calls = 0

    def stop(self) -> None:
        self.alive = False
        self.stopped = True
        self.stop_calls += 1


class _NoopDriver(Driver):
    def __init__(self) -> None:
        self.commands: list[dict[str, str]] = []
        self.session_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    async def open(self, *, session_id: str = "", resume: bool = False) -> None:
        return None

    async def send_user(self, text: str, files: list[str]) -> None:
        return None

    async def interrupt(self) -> None:
        return None

    async def answer(self, ask, decision: str, message: str, answers: Any) -> None:
        return None


class _FakeTerminalSession:
    def __init__(self, tid: str, name: str, shell: str = "powershell", setup_job: str | None = None) -> None:
        self.id = tid
        self.name = name
        self.shell = shell
        self.setup_job = setup_job
        self.alive = True
        self.output_seq = 1
        self.shell_pid = None
        self.written: list[str] = []
        self.autodrained = False

    def start_autodrain(self) -> None:
        self.autodrained = True

    def write(self, data: str) -> None:
        self.written.append(data)

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "cwd": "",
            "shell": self.shell,
            "alive": self.alive,
            "agent_cli": None,
            "state": "idle",
        }


class _FakeTerminalManager:
    def __init__(self) -> None:
        self.created: list[_FakeTerminalSession] = []

    def create(self, **kwargs: Any) -> _FakeTerminalSession:
        sess = _FakeTerminalSession(
            f"term-{len(self.created) + 1}",
            name=str(kwargs.get("name") or ""),
            setup_job=kwargs.get("setup_job"),
        )
        self.created.append(sess)
        return sess


# --------------------------------------------------------------------------- #
# 1. GET /build/app/cli-status, caching, doctor self-check, vocabulary hygiene
# --------------------------------------------------------------------------- #


async def test_cli_status_fingerprints_doctor_and_caches_by_fingerprint(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    claude_py = _write_fake_cli(
        tmp_path / "fake_claude.py",
        "2.1.319 (Claude Code)",
        "Usage: claude [options]\n  --output-format stream-json  Stream JSON events\n",
    )
    pi_py = _write_fake_cli(
        tmp_path / "fake_pi.py",
        "1.3.0",
        "Usage: pi [options]\n  --mode rpc  RPC JSON mode\n",
    )
    broken_oc = _write_fake_cli(
        tmp_path / "fake_opencode.py",
        "1.18.0",
        "Usage: opencode [options]\n  serve  Start server only (no protocol listed)\n",
    )
    broken_grok = _write_fake_cli(
        tmp_path / "fake_grok.py",
        "1.0.0",
        "Usage: grok",
        fail_version=True,
    )

    bins = {
        "claude-code": [sys.executable, str(claude_py)],
        "pi": [sys.executable, str(pi_py)],
        "opencode": [sys.executable, str(broken_oc)],
        "grok": [sys.executable, str(broken_grok)],
    }
    monkeypatch.setattr(S, "binary_for", lambda tid: bins.get(tid))

    version_calls: list[str] = []
    real_default_ver = CU._default_version_probe

    def _counting_ver(tid: str, argv0: list[str]) -> str:
        version_calls.append(tid)
        return real_default_ver(tid, argv0)

    monkeypatch.setattr(CU, "_version_probe", _counting_ver)

    latest_calls: list[str] = []
    monkeypatch.setattr(CU, "_latest_fetcher", lambda tid, pkg: latest_calls.append(tid) or "9.9.9")

    app = create_app(str(home))
    try:
        async with client(app) as c:
            r1 = await c.get("/build/app/cli-status")
            assert r1.status_code == 200, r1.text
            tools = {t["id"]: t for t in r1.json()["tools"]}
            assert tuple(t["id"] for t in r1.json()["tools"]) == CU.ALL_TOOLS

            # Opt-in latest check NEVER ran silently on default GET
            assert latest_calls == []
            for row in tools.values():
                assert row["latestVersion"] == ""
                assert row["updateAvailable"] is False
                assert row["checkedAt"].endswith("Z")
                # Zero retired words in any doctorNote!
                assert retired_word_hits(row["doctorNote"]) == [], row["doctorNote"]

            # Healthy installed tools
            assert tools["claude-code"]["installed"] is True
            assert tools["claude-code"]["installedVersion"] == "2.1.319"
            assert tools["claude-code"]["doctorOk"] is True
            assert tools["claude-code"]["fingerprintChanged"] is False
            assert tools["claude-code"]["updateCommand"] == "claude update"

            assert tools["pi"]["installed"] is True
            assert tools["pi"]["installedVersion"] == "1.3.0"
            assert tools["pi"]["doctorOk"] is True

            # OpenCode missing `acp` in --help -> doctorOk False
            assert tools["opencode"]["installed"] is True
            assert tools["opencode"]["doctorOk"] is False
            assert "acp" in tools["opencode"]["doctorNote"]

            # Grok failing --version -> doctorOk False
            assert tools["grok"]["installed"] is True
            assert tools["grok"]["doctorOk"] is False

            # Missing tools -> installed False, doctorOk False
            assert tools["codex"]["installed"] is False
            assert tools["codex"]["doctorOk"] is False
            assert tools["antigravity"]["installed"] is False
            assert tools["antigravity"]["doctorOk"] is False

            # Second GET with unchanged binaries hits cache (zero new version probes!)
            count_after_first = len(version_calls)
            r2 = await c.get("/build/app/cli-status")
            assert r2.status_code == 200
            assert len(version_calls) == count_after_first
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 2. Auto-Attach on Disk Upgrade + Warm Session Stamping + restart-cli
# --------------------------------------------------------------------------- #


async def test_disk_upgrade_invalidates_catalogs_stamps_warm_session_and_restarts(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    work = tmp_path / "work"
    work.mkdir()
    pi_py = _write_fake_cli(
        tmp_path / "fake_pi.py",
        "1.3.0",
        "Usage: pi [options]\n  --mode rpc  RPC JSON mode\n",
    )
    monkeypatch.setattr(S, "binary_for", lambda tid: [sys.executable, str(pi_py)] if tid == "pi" else None)
    monkeypatch.setattr(C, "LAST_COMMANDS", {"pi": [{"name": "skill:old", "description": "Old"}]})

    app = create_app(str(home))
    try:
        svc = S.service_for(app.state.platform)
        # Seed Pi catalog with a fresh timestamp (would normally wait 10-min TTL!)
        P.save_catalog(
            svc._pi_catalog,
            models=[{"id": "a/b", "label": "B"}],
            commands=[{"name": "skill:old", "description": "Old"}],
            fetched_at=time.time(),
        )
        invalidate_calls: list[str] = []
        orig_inv = PC.invalidate_and_refresh

        def _spy_invalidate(path, h, argv0, **kw):
            invalidate_calls.append(str(path))
            return orig_inv(path, h, argv0, **kw)

        monkeypatch.setattr(PC, "invalidate_and_refresh", _spy_invalidate)

        async with client(app) as c:
            # First status check baselines v1.3.0
            r0 = await c.get("/build/app/cli-status")
            assert r0.status_code == 200
            pi0 = next(t for t in r0.json()["tools"] if t["id"] == "pi")
            assert pi0["installedVersion"] == "1.3.0"
            assert pi0["fingerprintChanged"] is False

            # Create a warm running Pi session stamped with the v1.3.0 binary
            sess = await new_session(c, work, harness="pi")
            sid = sess["id"]
            row = await svc._row(sid)
            live = svc._live(row)
            proc = _FakeProc()
            live.proc = proc  # type: ignore[assignment]
            live.driver = _NoopDriver()
            CU.note_session_started(svc, live, [sys.executable, str(pi_py)])
            assert live.cli_version == "1.3.0"

            # Before upgrade, view() omits cli_updated_from / cli_updated_to
            view_before = (await c.get(f"/build/app/sessions/{sid}")).json()
            assert "cli_updated_from" not in view_before["session"]
            assert "cli_updated_to" not in view_before["session"]

            # Simulate an on-disk CLI upgrade to v1.4.0 (size + mtime_ns change)
            _write_fake_cli(
                pi_py,
                "1.4.0",
                "Usage: pi [options]\n  --mode rpc  RPC JSON mode (upgraded build)\n",
            )
            st = pi_py.stat()
            os.utime(pi_py, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

            # Next status check detects fingerprint change IMMEDIATELY!
            r1 = await c.get("/build/app/cli-status")
            assert r1.status_code == 200
            pi1 = next(t for t in r1.json()["tools"] if t["id"] == "pi")
            assert pi1["fingerprintChanged"] is True
            assert pi1["installedVersion"] == "1.4.0"

            # Catalog cache was invalidated immediately (LAST_COMMANDS cleared & pi_catalog invalidated)
            assert "pi" not in C.LAST_COMMANDS
            assert len(invalidate_calls) == 1
            assert P._read_doc(svc._pi_catalog).get("fetched_at") == 0.0

            # Warm session is stamped with cli_updated_from -> cli_updated_to in view()!
            view_after = (await c.get(f"/build/app/sessions/{sid}")).json()
            assert view_after["session"]["cli_updated_from"] == "1.3.0"
            assert view_after["session"]["cli_updated_to"] == "1.4.0"

            # Second status poll does not re-flag fingerprintChanged and preserves 1.3.0 -> 1.4.0
            r2 = await c.get("/build/app/cli-status")
            pi2 = next(t for t in r2.json()["tools"] if t["id"] == "pi")
            assert pi2["fingerprintChanged"] is False
            assert live.cli_updated_from == "1.3.0"
            assert live.cli_updated_to == "1.4.0"

            # While a turn is running/streaming, restart-cli refuses with 409!
            live.turn = S.HostedTurn("turn-busy", sid)
            r_busy = await c.post(f"/build/app/sessions/{sid}/restart-cli")
            assert r_busy.status_code == 409
            assert proc.alive is True
            live.turn.end("completed")
            live.turn = None

            # Once idle, restart-cli cleanly stops the old warm process and clears stamps!
            r_restart = await c.post(f"/build/app/sessions/{sid}/restart-cli")
            assert r_restart.status_code == 200, r_restart.text
            body = r_restart.json()
            assert body["ok"] is True
            assert body["restarted"] is True
            assert proc.stop_calls == 1
            assert "cli_updated_from" not in body["session"]
            assert "cli_updated_to" not in body["session"]

            view_clean = (await c.get(f"/build/app/sessions/{sid}")).json()
            assert "cli_updated_from" not in view_clean["session"]
            assert "cli_updated_to" not in view_clean["session"]

            # Unknown session -> 404
            assert (await c.post("/build/app/sessions/no-such-sid/restart-cli")).status_code == 404
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 3. Opt-in latest version check, Local only respect & offline graceful fallback
# --------------------------------------------------------------------------- #


async def test_opt_in_latest_version_respects_local_only_and_offline_fallback(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    pi_py = _write_fake_cli(tmp_path / "fake_pi.py", "1.3.0", "--mode rpc")
    monkeypatch.setattr(S, "binary_for", lambda tid: [sys.executable, str(pi_py)] if tid == "pi" else None)

    fetched: list[tuple[str, str]] = []

    def _fake_latest(tid: str, pkg: str) -> str:
        fetched.append((tid, pkg))
        return "1.5.0" if tid == "pi" else ""

    monkeypatch.setattr(CU, "_latest_fetcher", _fake_latest)

    app = create_app(str(home))
    try:
        svc = S.service_for(app.state.platform)
        # 1. Under Local only, check_latest=True MUST NOT hit network!
        with egress.local_only_scope(True):
            res_local = CU.cli_status(svc, check_latest=True)
        assert fetched == []
        pi_local = next(t for t in res_local["tools"] if t["id"] == "pi")
        assert pi_local["latestVersion"] == ""
        assert pi_local["updateAvailable"] is False

        # 2. Outside Local only, ?check_latest=1 fetches latest and computes updateAvailable
        async with client(app) as c:
            r = await c.get("/build/app/cli-status", params={"check_latest": "1"})
            assert r.status_code == 200
            pi_row = next(t for t in r.json()["tools"] if t["id"] == "pi")
            assert pi_row["latestVersion"] == "1.5.0"
            assert pi_row["updateAvailable"] is True
            assert any(tid == "pi" for tid, _ in fetched)

            # 3. Offline/raising fetcher degrades gracefully (never fails endpoint)
            def _boom(tid: str, pkg: str) -> str:
                raise OSError("network unreachable")

            monkeypatch.setattr(CU, "_latest_fetcher", _boom)
            r_ref = await c.post(
                "/build/app/cli-status/refresh",
                json={"tool": "pi", "checkLatest": True},
            )
            assert r_ref.status_code == 200, r_ref.text
            data = r_ref.json()
            assert data["ok"] is True
            assert data["refreshed"] == ["pi"]
            pi_off = next(t for t in data["tools"] if t["id"] == "pi")
            assert pi_off["latestVersion"] == ""
            assert pi_off["updateAvailable"] is False

            # Unknown tool on refresh -> 400
            r_bad = await c.post("/build/app/cli-status/refresh", json={"tool": "invalid-tool"})
            assert r_bad.status_code == 400
            assert retired_word_hits(r_bad.json()["detail"]) == []
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 4. Visible update terminal spawn + Emergency stop gate
# --------------------------------------------------------------------------- #


async def test_update_route_spawns_visible_terminal_and_honors_emergency_stop(tmp_path, monkeypatch):
    home = tmp_path / "ij-home"
    claude_py = _write_fake_cli(tmp_path / "fake_claude.py", "2.1.319", "--output-format stream-json")
    monkeypatch.setattr(
        S, "binary_for", lambda tid: [sys.executable, str(claude_py)] if tid == "claude-code" else None
    )

    app = create_app(str(home))
    fake_terms = _FakeTerminalManager()
    app.state.platform.terminals = fake_terms
    try:
        async with client(app) as c:
            # Invalid tool -> 400
            r_bad = await c.post("/build/app/cli-status/unknown/update")
            assert r_bad.status_code == 400
            assert retired_word_hits(r_bad.json()["detail"]) == []
            assert fake_terms.created == []

            # Emergency stop ON -> 409, zero terminals spawned!
            app.state.platform.config.autonomy_kill_switch = True
            r_es = await c.post("/build/app/cli-status/claude-code/update")
            assert r_es.status_code == 409
            assert "Emergency stop" in r_es.json()["detail"]
            assert retired_word_hits(r_es.json()["detail"]) == []
            assert fake_terms.created == []

            # Emergency stop OFF -> spawns visible Build terminal with official update command
            app.state.platform.config.autonomy_kill_switch = False
            r_ok = await c.post("/build/app/cli-status/claude-code/update")
            assert r_ok.status_code == 200, r_ok.text
            payload = r_ok.json()
            assert payload["ok"] is True
            assert payload["terminal_id"] == "term-1"
            assert payload["command"] == "claude update"
            assert payload["pane"]["id"] == "term-1"
            assert len(fake_terms.created) == 1
            assert fake_terms.created[0].setup_job == "cli-update-claude-code"
            assert fake_terms.created[0].written == ["claude update\r"]
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 5. LiveSession retool attribute accounting + semver comparison edge cases
# --------------------------------------------------------------------------- #


def test_live_session_retool_accounts_for_cli_update_fields(tmp_path):
    from iron_jarvis.hosted.events import EventLog

    live = S.LiveSession("s1", "claude-code", EventLog(tmp_path, "s1"))
    live.cli_fingerprint = ("/bin/claude", 123, 456)
    live.cli_version = "2.1.0"
    live.cli_updated_from = "2.1.0"
    live.cli_updated_to = "2.2.0"

    attrs = set(live.__dict__.keys())
    assert attrs == (S.LiveSession.KEPT_ON_RETOOL | S.LiveSession.RESET_ON_RETOOL)
    assert not (S.LiveSession.KEPT_ON_RETOOL & S.LiveSession.RESET_ON_RETOOL)

    live.retool("pi")
    assert live.harness == "pi"
    assert live.cli_fingerprint is None
    assert live.cli_version == ""
    assert live.cli_updated_from == ""
    assert live.cli_updated_to == ""


def test_semver_comparison_edge_cases():
    assert CU.is_update_available("1.2.3", "1.2.4") is True
    assert CU.is_update_available("1.2.3", "1.2.3") is False
    assert CU.is_update_available("2.0.0", "1.9.9") is False
    assert CU.is_update_available("1.2.0-beta.1", "1.2.0") is True
    assert CU.is_update_available("1.2.0", "1.2.0-beta.1") is False
    assert CU.is_update_available("", "1.2.0") is False
    assert CU.is_update_available("1.2.0", "") is False
    assert CU.is_update_available("custom-dev", "1.2.0") is False


# --------------------------------------------------------------------------- #
# 6. Round-1 review regressions (#1–#5)
# --------------------------------------------------------------------------- #


def test_default_latest_fetcher_encodes_scoped_and_unscoped_npm_dist_tags(monkeypatch):
    import json

    import httpx

    seen_urls: list[str] = []
    seen_kwargs: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self.status_code = 200
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield self._body

    class _FakeClient:
        def __init__(self, **kwargs):
            seen_kwargs.append(dict(kwargs))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method: str, url: str, headers=None):
            seen_urls.append(url)
            if "%2F" in url:
                return _FakeResp(json.dumps({"latest": "2.2.0", "next": "2.3.0-beta.1"}).encode("utf-8"))
            return _FakeResp(json.dumps({"latest": "1.19.2"}).encode("utf-8"))

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    got_scoped = CU._default_latest_fetcher("claude-code", "@anthropic-ai/claude-code")
    got_unscoped = CU._default_latest_fetcher("opencode", "opencode-ai")

    assert got_scoped == "2.2.0"
    assert got_unscoped == "1.19.2"
    assert seen_urls == [
        "https://registry.npmjs.org/-/package/@anthropic-ai%2Fclaude-code/dist-tags",
        "https://registry.npmjs.org/-/package/opencode-ai/dist-tags",
    ]
    assert all(kw.get("trust_env") is False and kw.get("follow_redirects") is False for kw in seen_kwargs)


async def test_restart_for_cli_update_holds_claim_and_reports_stopped_programs(tmp_path, monkeypatch):
    import asyncio
    from iron_jarvis.hosted import programs as PG

    home = tmp_path / "ij-home"
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(home))
    try:
        svc = S.service_for(app.state.platform)
        async with client(app) as c:
            sess = await new_session(c, work, harness="claude-code")
            sid = sess["id"]
            row = await svc._row(sid)
            live = svc._live(row)
            proc = _FakeProc()
            live.proc = proc  # type: ignore[assignment]
            live.driver = _NoopDriver()
            live.cli_updated_from = "2.1.0"
            live.cli_updated_to = "2.2.0"

            stop_entered = asyncio.Event()
            release_stop = asyncio.Event()
            orig_stop = svc._stop_process

            async def _slow_stop(lv, **kw):
                stop_entered.set()
                await release_stop.wait()
                return await orig_stop(lv, **kw)

            monkeypatch.setattr(svc, "_stop_process", _slow_stop)

            fake_prog = PG.Program(pid=4242, created=1.0, ports=(3000,), command="node server.js")

            async def _fake_read_many(lives):
                return {sid: PG.Reading(known=True, programs=[fake_prog])}

            monkeypatch.setattr(PG, "read_many", _fake_read_many)

            restart_task = asyncio.create_task(svc.restart_for_cli_update(sid))
            await stop_entered.wait()

            # While restart holds the claim, a concurrent start_turn is refused cleanly (409).
            assert live.claim == "restarting for an updated coding tool"
            with pytest.raises(S.Refused) as exc_info:
                await svc.start_turn(sid, "hello while restarting", "")
            assert exc_info.value.status == 409

            release_stop.set()
            res = await restart_task
            assert res["ok"] is True
            assert res["restarted"] is True
            assert res["stopped"] == [fake_prog.words()]
            assert live.claim == ""
            assert "cli_updated_from" not in res["session"]
    finally:
        await stop_all(app)


def test_invalidate_tool_catalog_invalidates_antigravity_agents_disk_cache(tmp_path):
    from iron_jarvis.hosted import antigravity_agents as AGA

    home = tmp_path / "ij-home"
    app = create_app(str(home))
    svc = S.service_for(app.state.platform)
    AGA.save(
        svc._agy_agents,
        {"agents": ["my-agent"], "fetched_at": time.time(), "watch": [["x", 1, 2]]},
    )
    assert not AGA.is_stale(AGA.read_doc(svc._agy_agents))

    CU.invalidate_tool_catalog(svc, "antigravity", None)

    after = AGA.read_doc(svc._agy_agents)
    assert after.get("fetched_at") == 0.0
    assert after.get("watch") == []
    assert AGA.is_stale(after)


def test_codex_update_command_npm_vs_native_and_partial_refresh_reports_other_upgrades(tmp_path, monkeypatch):
    # 1. Codex npm vs native Windows/POSIX path classification
    monkeypatch.setattr(CU, "_ON_WINDOWS", True)
    assert (
        CU.update_command_for(
            "codex",
            installed=True,
            binary_path=r"C:\Users\VR\AppData\Roaming\npm\node_modules\@openai\codex\bin\codex.exe",
        )
        == "npm install -g @openai/codex@latest"
    )
    assert (
        CU.update_command_for(
            "codex",
            installed=True,
            binary_path=r"C:\Users\VR\AppData\Roaming\npm\codex.cmd",
        )
        == "npm install -g @openai/codex@latest"
    )
    assert (
        CU.update_command_for(
            "codex",
            installed=True,
            binary_path=r"C:\Users\VR\AppData\Local\Programs\OpenAI\Codex\bin\codex.exe",
        )
        == "irm https://chatgpt.com/codex/install.ps1 | iex"
    )
    assert (
        CU.update_command_for(
            "codex",
            installed=True,
            binary_path=r"C:\Users\VR\.local\bin\codex.exe",
        )
        == "irm https://chatgpt.com/codex/install.ps1 | iex"
    )
    monkeypatch.setattr(CU, "_ON_WINDOWS", False)
    assert (
        CU.update_command_for(
            "codex",
            installed=True,
            binary_path="/usr/local/lib/node_modules/@openai/codex/bin/codex.js",
        )
        == "npm install -g @openai/codex@latest"
    )
    assert (
        CU.update_command_for("codex", installed=True, binary_path="/usr/local/bin/codex")
        == "curl -fsSL https://chatgpt.com/codex/install.sh | sh"
    )

    # 2. Partial refresh for "pi" also reports "claude-code" in `refreshed` when claude changed on disk
    pi_py = _write_fake_cli(tmp_path / "fake_pi.py", "1.3.0", "--mode rpc")
    claude_py = _write_fake_cli(tmp_path / "fake_claude.py", "2.1.0", "--output-format stream-json")
    bins = {
        "pi": [sys.executable, str(pi_py)],
        "claude-code": [sys.executable, str(claude_py)],
    }
    monkeypatch.setattr(S, "binary_for", lambda tid: bins.get(tid))
    app = create_app(str(tmp_path / "ij-home"))
    svc = S.service_for(app.state.platform)

    CU.cli_status(svc)  # baseline both
    _write_fake_cli(claude_py, "2.2.0", "--output-format stream-json upgraded")
    st = claude_py.stat()
    os.utime(claude_py, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    res = CU.refresh_cli_status(svc, tool_id="pi")
    assert "pi" in res["refreshed"]
    assert "claude-code" in res["refreshed"]


def test_doctor_skips_redundant_version_subprocess_when_version_already_probed(tmp_path, monkeypatch):
    log_file = tmp_path / "invocations.log"
    cli_py = tmp_path / "counting_claude.py"
    cli_py.write_text(
        "import sys\n"
        f"with open({str(log_file)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "if '--version' in sys.argv[1:]:\n"
        "    print('2.1.319')\n"
        "elif '--help' in sys.argv[1:]:\n"
        "    print('--output-format stream-json')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        S, "binary_for", lambda tid: [sys.executable, str(cli_py)] if tid == "claude-code" else None
    )
    app = create_app(str(tmp_path / "ij-home"))
    svc = S.service_for(app.state.platform)

    res = CU.cli_status(svc)
    claude = next(t for t in res["tools"] if t["id"] == "claude-code")
    assert claude["installedVersion"] == "2.1.319"
    assert claude["doctorOk"] is True

    calls = [ln.strip() for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert calls.count("--version") == 1, f"expected 1 --version call, got {calls}"
    assert calls.count("--help") == 1, f"expected 1 --help call, got {calls}"

