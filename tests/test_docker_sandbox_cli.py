"""29-a (R3.9, review): the Docker runtime rewritten on the engine's OWN
PROGRAM (``sandbox/docker_runtime``), so it works in the packaged app.

It used the Python ``docker`` library, which ``packaging/ironjarvis.spec``
leaves out: in the installed app ``available()`` was always False, the
advanced "Sandbox runtime: Docker" setting did nothing, and a low-trust
``shell`` was always refused. Now ``docker`` / ``podman`` runs as a child
process through ``core/procs`` (a FAKE engine on PATH here,
``tests/_sealed_room_fake``; nothing reaches a real Docker):

* the line (``sandbox_argv``, PURE) keeps the sealed room's rules: no home
  folder, no engine socket, no privilege flag, every capability dropped,
  nothing of the PC's environment, the folder's ``.git`` read-only, the
  network none unless the policy allows it, and no download (``--pull
  never``);
* with ``import docker`` made to fail (the packaged app), a low-trust
  ``shell`` RUNS, in the box ("sandbox"), instead of being refused; with no
  engine it is still refused and nothing runs;
* a Stop and a time-out remove the box (which ends its command);
* an image that is not on the PC, and a box the engine could not make, read
  as "nothing started" in the runtime's own words.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from iron_jarvis.core.config import load_config
from iron_jarvis.core.trust import LOW_TRUST_SHELL_REFUSAL
from iron_jarvis.sandbox import docker_runtime as D
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox.policy import SandboxPolicy
from iron_jarvis.sandbox.shell_tool import SandboxedShellTool
from iron_jarvis.tools.base import ToolContext
from tests import _sealed_room_fake as F

PRIVILEGE_FLAGS = ("--privileged", "--cap-add", "--pid", "--ipc", "--userns", "--uts", "--device",
                   "--volumes-from", "-v", "--volume", "--add-host", "--group-add", "--env-file")


def _mounts(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def test_the_line_keeps_the_sealed_rooms_rules(tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    argv = D.sandbox_argv("docker", name="ij-room-sb-1", image="python:3.12-slim", folder=str(folder),
                          policy=SandboxPolicy(), command="echo hi", token="tok", user="1000:1000")
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
    assert argv[argv.index("--pull") + 1] == "never"
    assert "--rm" in argv and argv[argv.index("--name") + 1].startswith(R.ROOM_PREFIX)
    for flag in PRIVILEGE_FLAGS:
        assert flag not in argv, flag
    assert _mounts(argv) == [
        f"type=bind,src={folder},dst=/workspace",
        f"type=bind,src={folder / '.git'},dst=/workspace/.git,readonly",
    ]
    envs = [argv[i + 1] for i, a in enumerate(argv) if a in ("-e", "--env")]
    assert envs == [f"HOME={R.ROOM_HOME}"]
    line = " ".join(argv).lower()
    assert not any(sock.lower() in line for sock in R.ENGINE_SOCKETS)
    home = os.path.normcase(str(Path.home()))
    for m in _mounts(argv):
        src = os.path.normcase(m.split("src=", 1)[1].split(",dst=", 1)[0])
        assert src != home
    assert argv[-1] == "echo hi" and argv[-2] == "tok" and argv[-3] == "ij"


def test_the_network_is_on_only_when_the_policy_allows_it(tmp_path):
    def line(internet: str) -> list[str]:
        return D.sandbox_argv("docker", name="ij-room-sb-1", image="python:3.12-slim", folder=str(tmp_path),
                              policy=SandboxPolicy(internet=internet), command="x", token="t", user="1:1")

    assert "--network" not in line("allow")
    for internet in ("ask", "deny"):
        argv = line(internet)
        assert argv[argv.index("--network") + 1] == "none", internet


def test_the_home_folder_is_never_a_box(tmp_path, monkeypatch):
    F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    res = D.DockerSandbox().run("echo hi", cwd=tmp_path)
    assert res.returncode == 1 and res.stderr.startswith(D.RUN_FAILED) and "home folder" in res.stderr


def test_a_command_runs_through_the_engine_with_no_docker_library(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "docker", None)  # the packaged app
    eng = F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    ws = tmp_path / "ws"
    ws.mkdir()
    res = D.DockerSandbox().run(_py("open('m.txt','w').write('x'); print('ran')"), cwd=ws, timeout=60)
    assert res.returncode == 0 and "ran" in res.stdout
    assert (ws / "m.txt").exists()
    runs = [c for c in eng.calls() if c[:2] == ["run", "--rm"]]
    assert len(runs) == 1 and "never" in runs[0]


def test_an_image_not_on_this_pc_is_never_downloaded_and_nothing_runs(tmp_path, monkeypatch):
    eng = F.install(tmp_path, monkeypatch, images=())
    ws = tmp_path / "ws"
    ws.mkdir()
    res = D.DockerSandbox().run(_py("open('m.txt','w').write('x')"), cwd=ws, timeout=60)
    assert res.returncode == 1 and res.stderr.startswith(D.RUN_FAILED) and "not on this PC" in res.stderr
    assert not (ws / "m.txt").exists()
    assert not [c for c in eng.calls() if c[:1] in (["pull"], ["run"])]


def test_a_stop_removes_the_box_and_ends_its_command(tmp_path, monkeypatch):
    eng = F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    ws = tmp_path / "ws"
    ws.mkdir()
    from iron_jarvis.core import procs

    flag: dict = {"stop": False, "proc": None}

    def stop() -> None:  # what the shell tool's Stop does: mark, then kill the client
        flag["stop"] = True
        if flag["proc"] is not None:
            procs.kill_tree(flag["proc"])

    def spawned(proc) -> bool:
        flag["proc"] = proc
        return False

    timer = threading.Timer(1.5, stop)
    timer.start()
    began = time.monotonic()
    try:
        D.DockerSandbox().run(_py("import time; time.sleep(8); open('late.txt','w').write('x')"), cwd=ws,
                              timeout=60, on_spawn=spawned, cancelled=lambda: flag["stop"])
    finally:
        timer.cancel()
    assert time.monotonic() - began < 7.5
    removed = [c for c in eng.calls() if c[:2] == ["rm", "-f"]]
    assert removed and removed[-1][-1].startswith(D.NAME_PREFIX)
    time.sleep(8.5)
    assert not (ws / "late.txt").exists(), "the box's command kept running after the Stop"


def test_a_box_the_engine_could_not_make_ran_nothing(tmp_path, monkeypatch):
    eng = F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    eng.set("fail_run")
    ws = tmp_path / "ws"
    ws.mkdir()
    res = D.DockerSandbox().run("echo hi", cwd=ws, timeout=30)
    assert (res.returncode, res.stdout) == (1, "") and res.stderr.startswith(D.RUN_FAILED)


def _ctx(tmp_path: Path, runtime: str = "native") -> ToolContext:
    config = load_config(str(tmp_path))
    config.sandbox_runtime = runtime
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(workspace=ws, session_id="s1", agent_run_id="r1", config=config, event_bus=None, engine=None)


async def test_a_low_trust_shell_runs_in_the_box_in_the_packaged_app(tmp_path, monkeypatch):
    """The review's gap: in the packaged app a low-trust ``shell`` was ALWAYS
    refused. With the library gone and an engine answering, it runs — in the
    box."""
    monkeypatch.setitem(sys.modules, "docker", None)
    F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    ctx = _ctx(tmp_path)
    res = await SandboxedShellTool().execute({"command": _py("print(5)"), "_isolate": True}, ctx)
    assert res.ok, res
    assert res.data["confinement"] == "sandbox"
    assert "5" in res.output


async def test_a_low_trust_shell_with_no_engine_is_still_refused(tmp_path, monkeypatch):
    F.no_engine(monkeypatch)
    ctx = _ctx(tmp_path)
    marker = ctx.workspace / "m.txt"
    res = await SandboxedShellTool().execute(
        {"command": _py("open('m.txt','w').write('x')"), "_isolate": True}, ctx)
    assert not res.ok and res.error == LOW_TRUST_SHELL_REFUSAL
    assert not marker.exists()


async def test_the_sandbox_runtime_setting_runs_in_the_box(tmp_path, monkeypatch):
    F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    res = await SandboxedShellTool().execute({"command": _py("print(9)")}, _ctx(tmp_path, runtime="docker"))
    assert res.ok, res
    assert res.data["confinement"] == "sandbox"


@pytest.mark.parametrize("runtime", ["docker"])
async def test_a_stop_of_the_shell_call_reaches_the_box(tmp_path, monkeypatch, runtime):
    import asyncio

    eng = F.install(tmp_path, monkeypatch, images=(D.DEFAULT_IMAGE,))
    ctx = _ctx(tmp_path, runtime=runtime)
    call = asyncio.ensure_future(SandboxedShellTool().execute(
        {"command": _py("import time; time.sleep(8); open('late.txt','w').write('x')")}, ctx))
    await asyncio.sleep(2.0)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.sleep(8.5)
    assert not (ctx.workspace / "late.txt").exists(), "a stopped shell call's box kept running"
    assert [c for c in eng.calls() if c[:2] == ["rm", "-f"]]
