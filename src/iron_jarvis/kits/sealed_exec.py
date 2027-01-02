"""OS-enforced Sealed execution for custom scripts and CLI tools (Track 3 M3.2).

Routes ``reach == "sealed"`` scripts through the OS-enforced sealed-room
backends already verified by :mod:`iron_jarvis.sandbox.room`:

* Docker / Podman container: ``--network none``, ``--cap-drop ALL``,
  ``--security-opt no-new-privileges``, bounded memory/CPU/PIDs, mounting ONLY
  the approved folder (``/workspace``), read-only script folder (``/script``),
  and optional read-only managed runtime folder (``/runtime``).
* Linux ``bubblewrap``: ``--unshare-all`` (zero host network),
  ``--die-with-parent``, ``--new-session``, ``--clearenv``, mounting ONLY the
  approved folder and read-only system/script/runtime paths.
* Windows small Linux (WSL + ``bubblewrap``): invokes ``bwrap --unshare-all``
  inside Iron Jarvis's small Linux with ONLY the approved folder and read-only
  script folder exposed.

Fail-closed contract:
* When no sealed room is ready on this PC (``room.status().ready`` is False),
  execution is refused honestly with plain instructions. It NEVER silently
  falls back to running directly on the host PC.
* Windows desktop/COM runtimes (such as PowerShell) cannot run inside a Linux
  sealed room and are refused under ``sealed`` reach, advising the user to
  switch the item to ``This PC`` only if they trust it directly on this PC.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core import pathcase, procs
from ..core.fs_policy import is_protected_path
from ..core.safe_paths import (
    has_link_or_junction_ancestor,
    is_link_or_junction,
)
from ..detections.redact import mask as redact_mask

#: Resource bounds for one-shot sealed script execution.
SEALED_MEMORY_MB = 512
SEALED_CPUS = 1
SEALED_PIDS_LIMIT = 64

#: Default Linux images for container-backed sealed script execution.
CONTAINER_IMAGES: dict[str, str] = {
    "python": "python:3.12-slim",
    "node": "node:22-slim",
    "shell": "alpine:3.20",
}

#: Standard mount points inside the sealed room.
ROOM_WORKSPACE = "/workspace"
ROOM_SCRIPT_DIR = "/script"
ROOM_RUNTIME_DIR = "/runtime"
ROOM_HOME = "/tmp/ij-home"

SEALED_UNAVAILABLE_MSG = (
    "This sealed tool could not run because no sealed room is ready on this PC ({why}). "
    "Set up a sealed room in Settings, or switch this item's access level to This PC "
    "if you trust it to run directly on this PC."
)

POWERSHELL_SEALED_MSG = (
    "PowerShell scripts interact with Windows programs and cannot run inside a sealed room. "
    "Switch this item's access level to This PC if you trust it to run directly on this PC."
)


@dataclass(frozen=True)
class SealedExecResult:
    """Outcome of a one-shot OS-enforced sealed script run."""

    ok: bool
    refused: bool = False
    error: str = ""
    stdout: str = ""
    stderr: str = ""
    returncode: int = -1
    timed_out: bool = False
    backend: str = ""


def _is_unsafe_path_spelling(raw: str) -> bool:
    s = str(raw or "")
    if not s or "\x00" in s or "\n" in s or "\r" in s:
        return True
    if s.startswith(("\\\\", "//")):
        return True
    return False


def _validate_host_dir(label: str, raw: Path | str) -> tuple[Path | None, str]:
    """Validate a host directory before binding it into a sealed room."""
    text = str(raw or "").strip()
    if not text:
        return None, f"The {label} path is missing, so this sealed tool was stopped."
    if _is_unsafe_path_spelling(text):
        return None, f"The {label} path has an unsafe spelling, so this sealed tool was stopped."
    p = Path(text)
    if is_link_or_junction(p) or has_link_or_junction_ancestor(p):
        return None, f"The {label} path contains a link or junction, so this sealed tool was stopped."
    try:
        resolved = p.resolve()
    except OSError:
        return None, f"The {label} path could not be read, so this sealed tool was stopped."
    if not resolved.is_dir():
        return None, f"The {label} folder does not exist, so this sealed tool was stopped."
    if is_protected_path(resolved):
        return None, f"The {label} folder is a protected system location, so this sealed tool was stopped."
    return resolved, ""


def _validate_host_file(label: str, raw: Path | str, parent: Path) -> tuple[Path | None, str]:
    """Validate the target script file stays strictly inside ``parent``."""
    text = str(raw or "").strip()
    if not text or _is_unsafe_path_spelling(text):
        return None, f"The {label} path is invalid, so this sealed tool was stopped."
    p = Path(text)
    if is_link_or_junction(p) or has_link_or_junction_ancestor(p, stop_at=parent):
        return None, f"The {label} contains a link or junction, so this sealed tool was stopped."
    try:
        resolved = p.resolve()
    except OSError:
        return None, f"The {label} could not be read, so this sealed tool was stopped."
    if not resolved.is_file():
        return None, f"The {label} file does not exist, so this sealed tool was stopped."
    if not (pathcase.same(resolved.parent, parent) or pathcase.within(resolved, parent)):
        return None, f"The {label} is outside its allowed directory, so this sealed tool was stopped."
    return resolved, ""


def _room_script_path(script_file: Path, script_dir: Path) -> str:
    rel = script_file.relative_to(script_dir).as_posix()
    return f"{ROOM_SCRIPT_DIR}/{rel}"


def _rewrite_stdin_payload(stdin_bytes: bytes, *, workspace: str = ROOM_WORKSPACE) -> bytes:
    """Rewrite the JSON stdin payload's ``workspace`` field to the in-room path."""
    if not stdin_bytes:
        return b""
    try:
        obj = json.loads(stdin_bytes.decode("utf-8"))
        if isinstance(obj, dict) and "workspace" in obj:
            obj["workspace"] = workspace
            return json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except (UnicodeDecodeError, ValueError):
        pass
    return stdin_bytes


def _inner_argv(
    runtime: str,
    script_in_room: str,
    *,
    func_name: str = "",
    py_runner_code: str = "",
    runtime_bin_in_room: str = "",
    suffix: str = "",
) -> list[str]:
    """Build the command executed INSIDE the sealed room."""
    rt = str(runtime or "").strip().lower()
    if rt == "python":
        py_bin = runtime_bin_in_room or "python3"
        if func_name and py_runner_code:
            return [py_bin, "-c", py_runner_code, script_in_room, func_name]
        return [py_bin, script_in_room]
    if rt == "node":
        node_bin = runtime_bin_in_room or "node"
        if suffix.lower() == ".ts":
            return [node_bin, "--experimental-strip-types", script_in_room]
        return [node_bin, script_in_room]
    if rt == "shell":
        return ["sh", script_in_room]
    return [runtime_bin_in_room or rt, script_in_room]


def build_container_script_argv(
    engine_cmd: Any,
    *,
    runtime: str,
    allowed_folder: Path,
    script_dir: Path,
    script_file: Path,
    func_name: str = "",
    py_runner_code: str = "",
    image: str = "",
    memory_mb: int = SEALED_MEMORY_MB,
    cpus: int = SEALED_CPUS,
    pids_limit: int = SEALED_PIDS_LIMIT,
) -> list[str]:
    """Build the pure Docker/Podman argv for a one-shot sealed script run.

    Always passes ``--rm``, ``--network none``, ``--cap-drop ALL``,
    ``--security-opt no-new-privileges``, bounded memory/CPU/PIDs, read-only
    script mount, and ONLY ``allowed_folder`` as ``/workspace``.
    """
    from ..sandbox import room as R

    img = image or CONTAINER_IMAGES.get(str(runtime or "").lower(), CONTAINER_IMAGES["shell"])
    img = R.check_image(img)
    in_script = _room_script_path(script_file, script_dir)
    inner = _inner_argv(
        runtime,
        in_script,
        func_name=func_name,
        py_runner_code=py_runner_code,
        suffix=script_file.suffix,
    )
    argv = [
        *R._cmd_of(engine_cmd),
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        str(int(pids_limit)),
        "--memory",
        f"{int(memory_mb)}m",
        "--cpus",
        str(int(cpus)),
        "-w",
        ROOM_WORKSPACE,
        "-e",
        f"HOME={ROOM_HOME}",
        "-e",
        "PYTHONIOENCODING=utf-8",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "IRON_JARVIS_SCRIPT_SANDBOX=1",
        "-e",
        "IRON_JARVIS_SEALED_ROOM=1",
        "--mount",
        f"type=bind,src={R._mount_src(str(allowed_folder))},dst={ROOM_WORKSPACE}",
        "--mount",
        f"type=bind,src={R._mount_src(str(script_dir))},dst={ROOM_SCRIPT_DIR},readonly",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=128m,mode=1777",
        "--tmpfs",
        f"{ROOM_HOME}:rw,noexec,nosuid,size=64m,mode=1777",
        img,
        *inner,
    ]
    return argv


def build_bwrap_script_argv(
    bwrap_bin: str,
    *,
    runtime: str,
    allowed_folder: Path,
    script_dir: Path,
    script_file: Path,
    runtime_dir: Path | None = None,
    runtime_rel_bin: str = "",
    func_name: str = "",
    py_runner_code: str = "",
    system_dirs: tuple[str, ...] = ("/usr", "/bin", "/lib", "/lib64", "/etc/alternatives"),
) -> list[str]:
    """Build the pure Linux ``bubblewrap`` argv for a one-shot sealed script run.

    Uses ``--unshare-all`` (which unshares network, IPC, PID, UTS, and mount
    namespaces), ``--die-with-parent``, ``--new-session``, ``--clearenv``,
    read-only script/runtime mounts, and ONLY ``allowed_folder`` as
    ``/workspace``.
    """
    argv: list[str] = [
        str(bwrap_bin),
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--dir",
        ROOM_HOME,
    ]
    for sys_dir in system_dirs:
        if os.path.exists(sys_dir):
            argv += ["--ro-bind", sys_dir, sys_dir]
    argv += [
        "--bind",
        str(allowed_folder),
        ROOM_WORKSPACE,
        "--ro-bind",
        str(script_dir),
        ROOM_SCRIPT_DIR,
    ]
    runtime_bin_in_room = ""
    if runtime_dir is not None and runtime_rel_bin:
        argv += ["--ro-bind", str(runtime_dir), ROOM_RUNTIME_DIR]
        runtime_bin_in_room = f"{ROOM_RUNTIME_DIR}/{runtime_rel_bin.lstrip('/')}"
    path_val = f"{ROOM_RUNTIME_DIR}/bin:/usr/local/bin:/usr/bin:/bin" if runtime_dir else "/usr/local/bin:/usr/bin:/bin"
    argv += [
        "--setenv", "HOME", ROOM_HOME,
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PATH", path_val,
        "--setenv", "PYTHONIOENCODING", "utf-8",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "IRON_JARVIS_SCRIPT_SANDBOX", "1",
        "--setenv", "IRON_JARVIS_SEALED_ROOM", "1",
        "--chdir", ROOM_WORKSPACE,
        "--",
    ]
    in_script = _room_script_path(script_file, script_dir)
    argv += _inner_argv(
        runtime,
        in_script,
        func_name=func_name,
        py_runner_code=py_runner_code,
        runtime_bin_in_room=runtime_bin_in_room,
        suffix=script_file.suffix,
    )
    return argv


def _windows_to_wsl_path(path: Path) -> str:
    """Translate a Windows drive path ``C:\\foo\\bar`` to ``/mnt/c/foo/bar``."""
    raw = str(path)
    if len(raw) >= 2 and raw[1] == ":":
        drive = raw[0].lower()
        rest = raw[2:].replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    return raw.replace("\\", "/")


def build_wsl_script_argv(
    wsl_bin: str,
    distro: str,
    *,
    runtime: str,
    allowed_folder: Path,
    script_dir: Path,
    script_file: Path,
    func_name: str = "",
    py_runner_code: str = "",
    room_user: str = "room",
) -> list[str]:
    """Build the pure Windows WSL + ``bubblewrap`` argv for a sealed script run."""
    ws_wsl = _windows_to_wsl_path(allowed_folder)
    sc_wsl = _windows_to_wsl_path(script_dir)
    in_script = _room_script_path(script_file, script_dir)
    inner = _inner_argv(
        runtime,
        in_script,
        func_name=func_name,
        py_runner_code=py_runner_code,
        suffix=script_file.suffix,
    )
    bwrap_cmd = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--dir", ROOM_HOME,
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/bin", "/bin",
        "--ro-bind", "/lib", "/lib",
        "--bind", ws_wsl, ROOM_WORKSPACE,
        "--ro-bind", sc_wsl, ROOM_SCRIPT_DIR,
        "--setenv", "HOME", ROOM_HOME,
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
        "--setenv", "PYTHONIOENCODING", "utf-8",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "IRON_JARVIS_SCRIPT_SANDBOX", "1",
        "--setenv", "IRON_JARVIS_SEALED_ROOM", "1",
        "--chdir", ROOM_WORKSPACE,
        "--",
        *inner,
    ]
    shell_line = " ".join(shlex.quote(part) for part in bwrap_cmd)
    return [
        str(wsl_bin),
        "--distribution",
        str(distro),
        "--user",
        str(room_user),
        "--cd",
        "/",
        "--exec",
        "sh",
        "-c",
        shell_line,
    ]


def _check_room_ready(home: Path | str | None) -> tuple[Any, str]:
    """Query :func:`sandbox.room.status` and return ``(status_obj, reason_if_not_ready)``."""
    from ..sandbox import room as R

    if home:
        try:
            R.note_app_home(home)
        except Exception:  # noqa: BLE001
            pass
    st = R.status()
    if not st.ready or st.engine is None:
        why = str(st.reason or "no sealed room engine is set up on this PC").strip().rstrip(".")
        return st, SEALED_UNAVAILABLE_MSG.format(why=why)
    return st, ""


async def run_sealed_script(
    home: Path | str | None,
    *,
    runtime: str,
    script_file: Path | str,
    script_dir: Path | str,
    allowed_folder: Path | str,
    stdin_bytes: bytes = b"",
    timeout: float = 30.0,
    session_id: str | None = None,
    func_name: str = "",
    py_runner_code: str = "",
    runtime_dir: Path | str | None = None,
    runtime_rel_bin: str = "",
) -> SealedExecResult:
    """Execute one ``reach == "sealed"`` script inside an OS-enforced sealed room.

    Fails closed honestly if no sealed room is ready on this PC, if the runtime
    is Windows-desktop-only (PowerShell), or if any folder/file validation fails.
    Never falls back to host execution.
    """
    rt = str(runtime or "").strip().lower()
    if rt == "powershell":
        return SealedExecResult(ok=False, refused=True, error=POWERSHELL_SEALED_MSG)

    ws_dir, ws_err = await asyncio.to_thread(_validate_host_dir, "allowed", allowed_folder)
    if ws_err or ws_dir is None:
        return SealedExecResult(ok=False, refused=True, error=ws_err)

    sc_dir, sc_err = await asyncio.to_thread(_validate_host_dir, "script", script_dir)
    if sc_err or sc_dir is None:
        return SealedExecResult(ok=False, refused=True, error=sc_err)

    sc_file, file_err = await asyncio.to_thread(_validate_host_file, "script", script_file, sc_dir)
    if file_err or sc_file is None:
        return SealedExecResult(ok=False, refused=True, error=file_err)

    rt_dir: Path | None = None
    if runtime_dir is not None:
        rt_dir, rt_err = await asyncio.to_thread(_validate_host_dir, "runtime", runtime_dir)
        if rt_err:
            return SealedExecResult(ok=False, refused=True, error=rt_err)

    # Check workspace sign-in / root safety using sandbox/room's own guard.
    from ..sandbox import room as R

    def _preflight() -> tuple[Any, str]:
        try:
            R.check_workspace(str(ws_dir))
        except R.RoomRefused as exc:
            return None, f"The allowed folder cannot be placed in a sealed room ({exc})."
        misfit_why = R.sign_in_misfit(("the allowed folder", str(ws_dir)))
        if misfit_why:
            return None, f"The allowed folder cannot be placed in a sealed room ({misfit_why})."
        st, unavail = _check_room_ready(home)
        if unavail:
            return None, unavail
        eng_name = str(getattr(st.engine, "name", "") or "").lower()
        kind = (
            R.KIND_BWRAP
            if eng_name == "bwrap"
            else (R.KIND_WSL if eng_name == "wsl" else "container")
        )
        kind_why = R.misfit_for(kind, ("the allowed folder", str(ws_dir)))
        if kind_why:
            return None, f"The allowed folder cannot be placed in a sealed room ({kind_why})."
        return st, ""

    st, preflight_err = await asyncio.to_thread(_preflight)
    if preflight_err or st is None or st.engine is None:
        return SealedExecResult(ok=False, refused=True, error=redact_mask(preflight_err))

    engine = st.engine
    eng_name = str(getattr(engine, "name", "") or "").lower()
    backend = (
        R.KIND_BWRAP
        if eng_name == "bwrap"
        else (R.KIND_WSL if eng_name == "wsl" else "container")
    )
    try:
        if backend == R.KIND_BWRAP:
            argv = build_bwrap_script_argv(
                engine.path,
                runtime=rt,
                allowed_folder=ws_dir,
                script_dir=sc_dir,
                script_file=sc_file,
                runtime_dir=rt_dir,
                runtime_rel_bin=runtime_rel_bin,
                func_name=func_name,
                py_runner_code=py_runner_code,
            )
            env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
        elif backend == R.KIND_WSL:
            from ..sandbox import room_wsl as RW

            distro = RW.distro_name(RW.app_home() or home or "")
            argv = build_wsl_script_argv(
                engine.path,
                distro,
                runtime=rt,
                allowed_folder=ws_dir,
                script_dir=sc_dir,
                script_file=sc_file,
                func_name=func_name,
                py_runner_code=py_runner_code,
                room_user=RW.ROOM_USER,
            )
            env = RW.host_env()
        else:
            argv = build_container_script_argv(
                engine.cmd,
                runtime=rt,
                allowed_folder=ws_dir,
                script_dir=sc_dir,
                script_file=sc_file,
                func_name=func_name,
                py_runner_code=py_runner_code,
            )
            env = await asyncio.to_thread(R.engine_env)
    except R.RoomRefused as exc:
        return SealedExecResult(
            ok=False,
            refused=True,
            error=redact_mask(f"The sealed room could not be prepared ({exc})."),
            backend=backend,
        )

    room_stdin = _rewrite_stdin_payload(stdin_bytes, workspace=ROOM_WORKSPACE)
    try:
        with procs.owned_by(session_id):
            res = await procs.run_async(
                argv,
                timeout=max(1.0, float(timeout)),
                input=room_stdin,
                env=env,
            )
    except OSError as exc:
        return SealedExecResult(
            ok=False,
            refused=True,
            error=redact_mask(f"The sealed room could not be started ({type(exc).__name__})."),
            backend=backend,
        )

    stdout_text = redact_mask(procs.text(res.stdout)) if res.stdout else ""
    stderr_text = redact_mask(procs.text(res.stderr)) if res.stderr else ""
    return SealedExecResult(
        ok=(not res.timed_out and res.returncode == 0),
        refused=False,
        stdout=stdout_text,
        stderr=stderr_text,
        returncode=int(res.returncode) if res.returncode is not None else -1,
        timed_out=bool(res.timed_out),
        backend=backend,
    )


__all__ = [
    "CONTAINER_IMAGES",
    "POWERSHELL_SEALED_MSG",
    "ROOM_HOME",
    "ROOM_RUNTIME_DIR",
    "ROOM_SCRIPT_DIR",
    "ROOM_WORKSPACE",
    "SEALED_UNAVAILABLE_MSG",
    "SealedExecResult",
    "build_bwrap_script_argv",
    "build_container_script_argv",
    "build_wsl_script_argv",
    "run_sealed_script",
]
