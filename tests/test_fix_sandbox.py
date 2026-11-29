"""Regression tests for sandbox audit fixes F9, F11, F13.

29-a (R3.9): the Docker runtime is the engine's OWN PROGRAM now (``docker`` or
``podman`` through ``core/procs``), never the Python ``docker`` library the
packaged app leaves out. Its command line is read as data
(``docker_runtime.sandbox_argv``, PURE), and a FAKE engine on PATH
(``tests/_sealed_room_fake``) stands in for Docker, so these run with no live
daemon. F9 (a leaked library client) has nothing left to leak: no library is
imported at all, pinned below.
"""

from __future__ import annotations

import sys
from pathlib import Path

from iron_jarvis.core.config import load_config
from iron_jarvis.sandbox.docker_runtime import DockerSandbox, sandbox_argv
from iron_jarvis.sandbox.policy import SandboxPolicy
from iron_jarvis.sandbox.shell_tool import SandboxedShellTool
from iron_jarvis.tools.base import ToolContext
from tests import _sealed_room_fake as F


def _argv(tmp_path: Path, policy: SandboxPolicy) -> list[str]:
    return sandbox_argv("docker", name="ij-room-sb-t", image="python:3.12-slim", folder=str(tmp_path),
                        policy=policy, command="echo hi", token="t", user="1000:1000")


def test_docker_run_network_disabled_for_default_ask_policy(tmp_path):
    argv = _argv(tmp_path, SandboxPolicy())  # internet defaults to "ask"
    # F13: unattended 'ask' must keep the container offline (fail-closed).
    assert argv[argv.index("--network") + 1] == "none"


def test_docker_run_network_enabled_only_when_allow(tmp_path):
    assert "--network" not in _argv(tmp_path, SandboxPolicy(internet="allow"))
    deny = _argv(tmp_path, SandboxPolicy(internet="deny"))
    assert deny[deny.index("--network") + 1] == "none"


def test_docker_run_passes_cpu_limit(tmp_path):
    argv = _argv(tmp_path, SandboxPolicy(cpu_seconds=30, timeout_s=60))
    # F13: a CPU cap from the CPU-seconds budget over the timeout (30/60).
    assert argv[argv.index("--cpus") + 1] == "0.5"
    assert argv[argv.index("--pids-limit") + 1] == "512"
    assert argv[argv.index("--memory") + 1] == "1024m"


def test_docker_runtime_needs_no_docker_library(tmp_path, monkeypatch):
    """F9's leak is gone with the library: with ``import docker`` made to
    fail (as in the packaged app), the runtime still answers and runs."""
    monkeypatch.setitem(sys.modules, "docker", None)
    F.install(tmp_path, monkeypatch, images=("python:3.12-slim",))
    sb = DockerSandbox(SandboxPolicy())
    assert sb.available() is True
    ws = tmp_path / "ws"
    ws.mkdir()
    res = sb.run(f'"{sys.executable}" -c "print(6*7)"', cwd=ws)
    assert res.returncode == 0 and "42" in res.stdout


def test_docker_available_follows_the_engine(tmp_path, monkeypatch):
    eng = F.install(tmp_path, monkeypatch)
    assert DockerSandbox(SandboxPolicy()).available() is True
    F.install(tmp_path, monkeypatch)  # forget the remembered answer
    eng.set("down")
    assert DockerSandbox(SandboxPolicy()).available() is False


def _ctx(tmp_path) -> ToolContext:
    config = load_config(str(tmp_path))
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(
        workspace=ws,
        session_id="s1",
        agent_run_id="r1",
        config=config,
        event_bus=None,
        engine=None,
    )


async def test_shell_tool_annotates_confinement_none_on_native_fallback(
    tmp_path, monkeypatch
):
    # Force Docker to be unreachable so the manager falls back to native.
    F.no_engine(monkeypatch)

    tool = SandboxedShellTool()
    # default policy => filesystem=workspace_only, internet=ask => isolating
    res = await tool.execute({"command": 'python -c "print(1+1)"'}, _ctx(tmp_path))
    assert res.ok
    assert "2" in res.output
    # F11: native fallback under an isolating policy is flagged unconfined.
    assert res.data["confinement"] == "native-unconfined"
    assert "confinement_warning" in res.data
    assert "warning" in res.output.lower()


async def test_shell_tool_reports_docker_confinement_when_available(
    tmp_path, monkeypatch
):
    F.install(tmp_path, monkeypatch, images=("python:3.12-slim",))
    tool = SandboxedShellTool()
    ctx = _ctx(tmp_path)
    # 29-a: the default (isolating) policy alone no longer moves commands into
    # Docker — the runtime works in the packaged app now, and that would have
    # changed every shell command for everyone with Docker Desktop running.
    # It still says the run was not confined (F11).
    plain = await tool.execute({"command": f'"{sys.executable}" -c "print(1)"'}, ctx)
    assert plain.data["confinement"] == "native-unconfined"
    # The user's own choice, "Sandbox runtime: Docker", runs confined.
    ctx.config.sandbox_runtime = "docker"
    res = await tool.execute({"command": f'"{sys.executable}" -c "print(1)"'}, ctx)
    assert res.data["confinement"] == "sandbox"
    assert "confinement_warning" not in res.data
    assert res.ok, res
