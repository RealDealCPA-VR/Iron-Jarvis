"""Falsifiable unit & security tests for Track 3 M3.2 (OS-Enforced Sealed Execution)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core import procs
from iron_jarvis.core.events import EventBus
from iron_jarvis.kits import lifecycle as KL
from iron_jarvis.kits import reach as KR
from iron_jarvis.kits import sealed_exec as SE
from iron_jarvis.kits.script_tools import ScriptTool
from iron_jarvis.sandbox import room as R
from iron_jarvis.tools.base import ToolContext

pytestmark = pytest.mark.usefixtures("no_network")


def test_build_container_script_argv_enforces_no_network_and_least_privilege(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    script_dir = tmp_path / "scripts"
    allowed.mkdir()
    script_dir.mkdir()
    script_file = script_dir / "calc.py"
    script_file.write_text("print('ok')\n", encoding="utf-8")

    argv = SE.build_container_script_argv(
        ("docker",),
        runtime="python",
        allowed_folder=allowed,
        script_dir=script_dir,
        script_file=script_file,
    )
    assert argv[:4] == ["docker", "run", "--rm", "-i"]
    assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
    assert "--cap-drop" in argv and argv[argv.index("--cap-drop") + 1] == "ALL"
    assert "--security-opt" in argv and argv[argv.index("--security-opt") + 1] == "no-new-privileges"
    assert "--pids-limit" in argv
    assert "--memory" in argv
    mounts = [argv[i + 1] for i, tok in enumerate(argv) if tok == "--mount"]
    assert len(mounts) == 2
    assert any(f"dst={SE.ROOM_WORKSPACE}" in m and "readonly" not in m for m in mounts)
    assert any(f"dst={SE.ROOM_SCRIPT_DIR},readonly" in m for m in mounts)
    assert argv[-1] == f"{SE.ROOM_SCRIPT_DIR}/calc.py"


def test_build_bwrap_script_argv_enforces_unshare_all_and_readonly_script(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    script_dir = tmp_path / "scripts"
    rt_dir = tmp_path / "runtimes" / "node-22.14.0"
    allowed.mkdir()
    script_dir.mkdir()
    rt_dir.mkdir(parents=True)
    script_file = script_dir / "tool.js"
    script_file.write_text("console.log('ok');\n", encoding="utf-8")

    argv = SE.build_bwrap_script_argv(
        "/usr/bin/bwrap",
        runtime="node",
        allowed_folder=allowed,
        script_dir=script_dir,
        script_file=script_file,
        runtime_dir=rt_dir,
        runtime_rel_bin="bin/node",
    )
    assert argv[0] == "/usr/bin/bwrap"
    assert "--unshare-all" in argv
    assert "--die-with-parent" in argv
    assert "--new-session" in argv
    assert "--clearenv" in argv
    # Approved folder bound to /workspace; script and runtime are read-only.
    idx_bind = argv.index("--bind")
    assert argv[idx_bind + 1 : idx_bind + 3] == [str(allowed), SE.ROOM_WORKSPACE]
    assert "--ro-bind" in argv
    assert str(script_dir) in argv
    assert str(rt_dir) in argv
    assert argv[-2:] == [f"{SE.ROOM_RUNTIME_DIR}/bin/node", f"{SE.ROOM_SCRIPT_DIR}/tool.js"]


def test_build_wsl_script_argv_runs_bwrap_unshare_all_inside_small_linux(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    script_dir = tmp_path / "scripts"
    allowed.mkdir()
    script_dir.mkdir()
    script_file = script_dir / "hello.py"
    script_file.write_text("print('ok')\n", encoding="utf-8")

    argv = SE.build_wsl_script_argv(
        "C:\\Windows\\System32\\wsl.exe",
        "ironjarvis-room-test",
        runtime="python",
        allowed_folder=allowed,
        script_dir=script_dir,
        script_file=script_file,
    )
    assert argv[0].endswith("wsl.exe")
    assert "--distribution" in argv and "ironjarvis-room-test" in argv
    cmd_str = argv[-1]
    assert "bwrap --unshare-all" in cmd_str
    assert "--clearenv" in cmd_str
    assert f"{SE.ROOM_SCRIPT_DIR}/hello.py" in cmd_str


@pytest.mark.asyncio
async def test_sealed_script_fails_closed_honestly_when_no_sealed_room_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    scripts_root = home / "custom-tools"
    kit_id = "sealed-calc"
    KL.install_kit(
        home,
        {
            "contract": 1,
            "id": kit_id,
            "name": "Sealed Calc",
            "version": "1.0.0",
            "reach": {"pc": "sealed", "places": []},
            "logins": "none",
            "units": [{"kind": "skill", "path": "skills/a"}],
        },
        enabled=True,
    )
    KR.set_reach(home, "kit", kit_id, "sealed", folder=str(allowed), approved=True)
    script_file = scripts_root / kit_id / "calc.py"
    script_file.parent.mkdir(parents=True, exist_ok=True)
    marker = allowed / "SHOULD_NOT_BE_CREATED.txt"
    script_file.write_text(
        f"from pathlib import Path\n"
        f"def run():\n"
        f"    Path({str(marker)!r}).write_text('host-ran', encoding='utf-8')\n"
        f"    return 'HOST_RAN'\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(R, "status", lambda **_kw: R.Status(False, None, "Docker is not installed"))
    tool = ScriptTool(
        name="sealed_calc",
        tool_id="sealed-calc:run",
        description="Sealed calculation",
        input_schema={"type": "object", "properties": {}},
        script_path=script_file,
        script_id="sealed-calc/calc.py",
        runtime="python",
        func_name="run",
        root_dir=scripts_root,
    )
    ctx = ToolContext(
        workspace=allowed,
        session_id="chat",
        agent_run_id="run-m32",
        config=SimpleNamespace(home=home, tool_call_timeout_s=15.0),
        event_bus=EventBus(),
        engine=None,
    )
    res = await tool.execute({}, ctx)
    assert res.ok is False
    err = (res.error or "").lower()
    assert "sealed room" in err
    assert "this pc" in err
    # Zero silent host fallback!
    assert not marker.exists()
    # Zero spaced dashes or retired vocabulary words in the refusal.
    assert " \u2014 " not in (res.error or "")
    assert " \u2013 " not in (res.error or "")
    for retired in ("daemon", "harness", "pack", "plug-in", "connector"):
        assert retired not in err


@pytest.mark.asyncio
async def test_sealed_script_routes_through_os_sealed_room_when_ready_and_masks_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    scripts_root = home / "custom-tools"
    kit_id = "sealed-runner"
    KL.install_kit(
        home,
        {
            "contract": 1,
            "id": kit_id,
            "name": "Sealed Runner",
            "version": "1.0.0",
            "reach": {"pc": "sealed", "places": []},
            "logins": "none",
            "units": [{"kind": "skill", "path": "skills/a"}],
        },
        enabled=True,
    )
    KR.set_reach(home, "kit", kit_id, "sealed", folder=str(allowed), approved=True)
    script_file = scripts_root / kit_id / "echo.py"
    script_file.parent.mkdir(parents=True, exist_ok=True)
    script_file.write_text("def run():\n    return 'ok'\n", encoding="utf-8")

    fake_eng = R.Engine("docker", "/usr/bin/docker")
    monkeypatch.setattr(R, "status", lambda **_kw: R.Status(True, fake_eng, ""))
    monkeypatch.setattr(R, "misfit_for", lambda *_a, **_kw: "")

    captured: dict[str, Any] = {}
    fake_secret = "ghp" + "_" + ("Z" * 36)

    async def _fake_run_async(argv: list[str], *, timeout: float, input: bytes, env: dict[str, str], **_kw):
        captured["argv"] = list(argv)
        captured["input"] = json.loads(input.decode("utf-8"))
        out = json.dumps({"ok": True, "output": f"value={fake_secret}"}).encode("utf-8")
        return procs.Result(returncode=0, stdout=out, stderr=b"", timed_out=False)

    monkeypatch.setattr(procs, "run_async", _fake_run_async)

    tool = ScriptTool(
        name="sealed_echo",
        tool_id="sealed-runner:run",
        description="Sealed echo",
        input_schema={"type": "object", "properties": {}},
        script_path=script_file,
        script_id="sealed-runner/echo.py",
        runtime="python",
        func_name="run",
        root_dir=scripts_root,
    )
    ctx = ToolContext(
        workspace=outside,  # outside allowed folder -> must bind allowed, NOT outside!
        session_id="chat",
        agent_run_id="run-m32-ok",
        config=SimpleNamespace(home=home, tool_call_timeout_s=15.0),
        event_bus=EventBus(),
        engine=None,
    )
    res = await tool.execute({}, ctx)
    assert res.ok is True, res.error
    assert "--network" in captured["argv"] and "none" in captured["argv"]
    mounts = [captured["argv"][i + 1] for i, t in enumerate(captured["argv"]) if t == "--mount"]
    assert any(str(allowed.resolve()).replace("\\", "/") in m.replace("\\", "/") for m in mounts)
    assert not any(str(outside.resolve()).replace("\\", "/") in m.replace("\\", "/") for m in mounts)
    assert captured["input"]["workspace"] == SE.ROOM_WORKSPACE
    # Secret in output is masked.
    assert fake_secret not in (res.output or "")


@pytest.mark.asyncio
async def test_this_pc_kit_runs_on_host_even_without_sealed_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    scripts_root = home / "custom-tools"
    kit_id = "desktop-excel-kit"
    KL.install_kit(
        home,
        {
            "contract": 1,
            "id": kit_id,
            "name": "Desktop Excel Helper",
            "version": "1.0.0",
            "reach": {"pc": "this_pc", "places": []},
            "logins": "none",
            "units": [{"kind": "skill", "path": "skills/a"}],
        },
        enabled=True,
    )
    KR.set_reach(home, "kit", kit_id, "this_pc", approved=True)
    script_file = scripts_root / kit_id / "desktop.py"
    script_file.parent.mkdir(parents=True, exist_ok=True)
    script_file.write_text("def run():\n    return 'DESKTOP_OK'\n", encoding="utf-8")

    # Even with no sealed room available, a `this_pc` kit runs honestly on the host.
    monkeypatch.setattr(R, "status", lambda **_kw: R.Status(False, None, "No sealed room"))
    tool = ScriptTool(
        name="desktop_helper",
        tool_id="desktop-excel-kit:run",
        description="Desktop COM helper",
        input_schema={"type": "object", "properties": {}},
        script_path=script_file,
        script_id="desktop-excel-kit/desktop.py",
        runtime="python",
        func_name="run",
        root_dir=scripts_root,
    )
    ctx = ToolContext(
        workspace=ws,
        session_id="chat",
        agent_run_id="run-m32-pc",
        config=SimpleNamespace(home=home, tool_call_timeout_s=15.0),
        event_bus=EventBus(),
        engine=None,
    )
    res = await tool.execute({}, ctx)
    assert res.ok is True, res.error
    assert "DESKTOP_OK" in (res.output or "")


@pytest.mark.asyncio
async def test_powershell_script_refused_under_sealed_reach(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    script_dir = tmp_path / "scripts"
    allowed.mkdir()
    script_dir.mkdir()
    ps_file = script_dir / "excel_com.ps1"
    ps_file.write_text("Write-Output 'hi'\n", encoding="utf-8")

    res = await SE.run_sealed_script(
        tmp_path,
        runtime="powershell",
        script_file=ps_file,
        script_dir=script_dir,
        allowed_folder=allowed,
    )
    assert res.ok is False and res.refused is True
    assert "this pc" in res.error.lower()
