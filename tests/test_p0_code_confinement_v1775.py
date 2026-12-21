"""P0-1 regression tests: deny-floor lockdown for ``run_code`` / ``code_run``
and sandbox confinement enforcement in ``RunCodeTool`` and ``ReplTool``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.capability.store import floor_violation
from iron_jarvis.core import procs
from iron_jarvis.core.config import default_permissions
from iron_jarvis.core.models import PermissionMode
from iron_jarvis.sandbox import fence as _fence
from iron_jarvis.sandbox import room as _room
from iron_jarvis.sandbox.base import SandboxResult
from iron_jarvis.sandbox.native import NativeSandbox
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import DENY_FLOOR_TOOLS, PermissionEngine
from iron_jarvis.tools.repl_tool import ReplTool
from iron_jarvis.tools.runcode import RunCodeTool


def _ctx(
    tmp_path: Path,
    *,
    session_id: str = "sess-1",
    config: Any = None,
    rehearsal_id: str = "",
) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    ctx = ToolContext(
        workspace=ws,
        session_id=session_id,
        agent_run_id="run-1",
        config=config,
        event_bus=None,
        engine=None,
    )
    if rehearsal_id:
        ctx.rehearsal_id = rehearsal_id
    return ctx


# --------------------------------------------------------------------------- #
# 1. DENY_FLOOR_TOOLS includes run_code & code_run
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool_name", ["run_code", "code_run"])
def test_run_code_and_code_run_are_on_deny_floor(tool_name: str):
    assert tool_name in DENY_FLOOR_TOOLS
    assert default_permissions()[tool_name] == "ask"
    assert floor_violation("tool", tool_name) != ""


@pytest.mark.parametrize("tool_name", ["run_code", "code_run"])
def test_agent_override_cannot_raise_code_execution_past_deny_floor(tool_name: str):
    eng = PermissionEngine({tool_name: "ask"})
    # Dynamic override trying to elevate to allow is dropped -> fail-closed ask
    dec = eng.authorize(tool_name, {}, agent_overrides={tool_name: "allow"})
    assert dec.mode is PermissionMode.ASK
    assert dec.allowed is False

    # Base deny remains a hard floor even with override or session_allow
    eng_deny = PermissionEngine({tool_name: "deny"})
    assert not eng_deny.authorize(
        tool_name, {}, agent_overrides={tool_name: "allow"}, session_allow=[tool_name]
    ).allowed

    # Override may still lower to deny even with an interactive resolver
    eng_yes = PermissionEngine({tool_name: "ask"}, ask_resolver=lambda _n, _a: True)
    assert not eng_yes.authorize(tool_name, {}, agent_overrides={tool_name: "deny"}).allowed

    # Interactive per-session grant still lifts an ask floor tool
    assert eng.authorize(tool_name, {}, session_allow=[tool_name]).allowed


# --------------------------------------------------------------------------- #
# 2. RunCodeTool confinement
# --------------------------------------------------------------------------- #


def test_run_code_routes_through_sealed_room_and_refuses_powershell(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, session_id="build:t-sealed")
    spec = {"image": "python:3.12-slim", "kind": "docker"}
    seen: list[dict[str, Any]] = []

    monkeypatch.setattr(_room, "sealed_spec", lambda sid, engine=None: spec)

    def fake_run_sealed(sid, sp, cmd, *, cwd, timeout, home, engine, on_spawn=None, cancelled=None):
        seen.append({"sid": sid, "spec": sp, "cmd": cmd, "cwd": cwd, "timeout": timeout})
        return SandboxResult(stdout="from-sealed-room\n", stderr="", returncode=0, timed_out=False, duration_s=0.1)

    monkeypatch.setattr(_room, "run_sealed", fake_run_sealed)

    def fail_host(*a, **kw):
        raise AssertionError("unconfined host execution must not run when sealed room is active")

    monkeypatch.setattr(procs, "run", fail_host)
    monkeypatch.setattr(procs, "run_async", fail_host)

    tool = RunCodeTool()
    res = asyncio.run(tool.execute({"language": "python", "code": "print('hi')"}, ctx))
    assert res.ok is True, res.error
    assert "from-sealed-room" in res.output
    assert res.data["confinement"] == "room"
    assert len(seen) == 1
    assert ".scratch/" in seen[0]["cmd"]

    # PowerShell must be refused rather than escaping to host powershell -ExecutionPolicy Bypass
    ps = asyncio.run(tool.execute({"language": "powershell", "code": "Write-Output hi"}, ctx))
    assert ps.ok is False
    assert ps.data["confinement"] == "room-refused"
    assert "PowerShell" in (ps.error or "")


def test_run_code_sealed_room_refusal_never_falls_back_to_host(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, session_id="build:t-sealed-fail")
    monkeypatch.setattr(_room, "sealed_spec", lambda sid, engine=None: {"image": "python:3.12-slim"})

    def boom(*a, **kw):
        raise _room.RoomRefused("Docker is not running")

    monkeypatch.setattr(_room, "run_sealed", boom)

    def fail_host(*a, **kw):
        raise AssertionError("must not fall back to host when sealed room refuses")

    monkeypatch.setattr(procs, "run", fail_host)
    monkeypatch.setattr(procs, "run_async", fail_host)

    res = asyncio.run(RunCodeTool().execute({"language": "python", "code": "print(1)"}, ctx))
    assert res.ok is False
    assert res.data["confinement"] == "room-refused"
    assert "Docker is not running" in (res.error or "")


def test_run_code_enforces_windows_fence_and_refuses_on_fence_error(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, session_id="build:t-fenced")
    fence_tmp = tmp_path / "fence_tmp"
    fence_tmp.mkdir()
    fence_spec = {"tmp": str(fence_tmp), "copy": str(ctx.workspace), "at": "2026-01-01"}

    monkeypatch.setattr(_room, "sealed_spec", lambda sid, engine=None: None)
    monkeypatch.setattr(_room, "pc_command_begin", lambda sid, stop: 42)
    monkeypatch.setattr(_room, "pc_command_end", lambda sid, tok: None)
    monkeypatch.setattr(_fence, "fenced_spec", lambda sid, engine=None: fence_spec)
    monkeypatch.setattr(
        _fence,
        "run_args",
        lambda spec, env: {"low_integrity": True, "env": _fence.fenced_env(env, spec["tmp"])},
    )

    captured: list[dict[str, Any]] = []

    def fake_procs_run(argv, **kw):
        captured.append({"argv": list(argv), "low_integrity": kw.get("low_integrity"), "env": kw.get("env")})
        return procs.Result(0, b"fenced-ok\n", b"")

    monkeypatch.setattr(procs, "run", fake_procs_run)

    tool = RunCodeTool()
    # Both python and powershell must run with low_integrity=True and fenced TEMP
    for lang, code in [("python", "print(1)"), ("powershell", "Write-Output 1")]:
        res = asyncio.run(tool.execute({"language": lang, "code": code}, ctx))
        assert res.ok is True, res.error
        assert res.data["confinement"] == "fenced"
        assert captured[-1]["low_integrity"] is True
        assert captured[-1]["env"]["TEMP"] == str(fence_tmp)

    # If FenceRefused is raised, fail closed (nothing runs unconfined)
    def raise_fence(*a, **kw):
        raise procs.FenceRefused("job assignment failed")

    monkeypatch.setattr(procs, "run", raise_fence)
    res_fail = asyncio.run(tool.execute({"language": "powershell", "code": "Write-Output 1"}, ctx))
    assert res_fail.ok is False
    assert res_fail.data["confinement"] == "fenced-refused"
    assert "job assignment failed" in (res_fail.error or "")


def test_run_code_enforces_docker_runtime_and_low_trust_isolation(tmp_path, monkeypatch):
    from iron_jarvis.sandbox.manager import SandboxManager

    class _FakeDocker:
        def __init__(self):
            self.commands: list[str] = []

        def run(self, command, *, cwd, timeout=None, **kw):
            self.commands.append(command)
            return SandboxResult(stdout="in-docker\n", stderr="", returncode=0, timed_out=False, duration_s=0.1)

    fake = _FakeDocker()
    monkeypatch.setattr(SandboxManager, "get", lambda self: fake)

    cfg = SimpleNamespace(sandbox={}, sandbox_runtime="docker")
    ctx = _ctx(tmp_path, config=cfg)
    tool = RunCodeTool()

    res = asyncio.run(tool.execute({"language": "python", "code": "print('ok')"}, ctx))
    assert res.ok is True, res.error
    assert res.data["confinement"] == "sandbox"
    assert "in-docker" in res.output
    assert len(fake.commands) == 1

    # PowerShell refused under Docker confinement
    ps = asyncio.run(tool.execute({"language": "powershell", "code": "Write-Output hi"}, ctx))
    assert ps.ok is False
    assert ps.data["confinement"] == "refused"

    # When Docker is unavailable, refuse (both sandbox_runtime="docker" and _isolate=True)
    monkeypatch.setattr(SandboxManager, "get", lambda self: NativeSandbox())
    no_docker = asyncio.run(tool.execute({"language": "python", "code": "print('ok')"}, ctx))
    assert no_docker.ok is False
    assert no_docker.data["confinement"] == "refused"

    low_ctx = _ctx(tmp_path, config=SimpleNamespace(sandbox={}, sandbox_runtime="native"))
    low_res = asyncio.run(
        tool.execute({"language": "python", "code": "print('ok')", "_isolate": True}, low_ctx)
    )
    assert low_res.ok is False
    assert low_res.data["confinement"] == "refused"
    assert low_res.data["low_trust"] is True


# --------------------------------------------------------------------------- #
# 3. ReplTool confinement
# --------------------------------------------------------------------------- #


class _SpyRegistry:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def execute(self, session_id: str, code: str, *, workspace: Path, timeout: float = 30.0):
        self.calls.append((session_id, code))
        return {
            "ok": True, "stdout": "ran\n", "stderr": "", "result": "",
            "error": "", "truncated": False, "restarted": False,
        }


def test_repl_refuses_when_sealed_room_or_fence_or_docker_or_tryout_active(tmp_path, monkeypatch):
    reg = _SpyRegistry()
    tool = ReplTool(reg)

    # 1. Sealed room active -> refuse, never touch host REPL registry
    monkeypatch.setattr(_room, "sealed_spec", lambda sid, engine=None: {"image": "python:3.12-slim"})
    res_room = asyncio.run(tool.execute({"code": "print(1)"}, _ctx(tmp_path, session_id="build:s1")))
    assert res_room.ok is False
    assert res_room.data["confinement"] == "room-refused"
    assert reg.calls == []

    # 2. Windows fence active -> refuse, never touch host REPL registry
    monkeypatch.setattr(_room, "sealed_spec", lambda sid, engine=None: None)
    monkeypatch.setattr(_fence, "fenced_spec", lambda sid, engine=None: {"tmp": str(tmp_path), "copy": str(tmp_path)})
    res_fence = asyncio.run(tool.execute({"code": "print(1)"}, _ctx(tmp_path, session_id="build:s2")))
    assert res_fence.ok is False
    assert res_fence.data["confinement"] == "fenced-refused"
    assert reg.calls == []

    # 3. Fence lookup error -> fail closed
    def _fence_err(sid, engine=None):
        raise _fence.FenceRefused("setup unreadable")

    monkeypatch.setattr(_fence, "fenced_spec", _fence_err)
    res_ferr = asyncio.run(tool.execute({"code": "print(1)"}, _ctx(tmp_path, session_id="build:s3")))
    assert res_ferr.ok is False
    assert res_ferr.data["confinement"] == "fenced-refused"
    assert reg.calls == []

    # 4. Docker runtime configured -> refuse
    cfg_docker = SimpleNamespace(sandbox={}, sandbox_runtime="docker")
    res_docker = asyncio.run(tool.execute({"code": "print(1)"}, _ctx(tmp_path, config=cfg_docker)))
    assert res_docker.ok is False
    assert res_docker.data["confinement"] == "refused"
    assert reg.calls == []

    # 5. Low-trust _isolate=True -> refuse
    res_iso = asyncio.run(tool.execute({"code": "print(1)", "_isolate": True}, _ctx(tmp_path)))
    assert res_iso.ok is False
    assert res_iso.data["confinement"] == "refused"
    assert res_iso.data["low_trust"] is True
    assert reg.calls == []

    # 6. Skill tryout -> refuse
    res_try = asyncio.run(tool.execute({"code": "print(1)"}, _ctx(tmp_path, rehearsal_id="tryout-abc")))
    assert res_try.ok is False
    assert res_try.data["confinement"] == "room-refused"
    assert reg.calls == []

    # 7. Normal non-confined session still runs cleanly with original data shape
    res_ok = asyncio.run(tool.execute({"code": "print(1)"}, _ctx(tmp_path)))
    assert res_ok.ok is True
    assert res_ok.data == {"truncated": False, "restarted": False, "created": []}
    assert len(reg.calls) == 1
