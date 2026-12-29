"""Model-written code never gets the daemon's install token (code review).

The plain REPL worker (``ReplSession._spawn``), ``run_code`` and an
agent-made ``custom:*`` tool all ran with the daemon's environment as it was,
``IRONJARVIS_TOKEN`` included: the install bearer, full owner rights on the
daemon's port, past the roster and every approval. A prompt-injected document
could have a cell print it into a tool result or call the daemon with it. Now
every one of them starts from ``sandbox.native.build_env`` (the one drop list
a Build session, an app pack and an isolated tool script already use).

Every test here starts a REAL child and reads the environment it really got.
The values set are obvious placeholders, never credential-shaped.
"""

from __future__ import annotations

import json
import os
import re
import sys

import pytest

from iron_jarvis.core.config import load_config
from iron_jarvis.core.models import DynamicToolRecord
from iron_jarvis.repl.session import ReplSession
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.dynamic import CommandTool
from iron_jarvis.tools.runcode import execute_script

#: The daemon's own credentials: never in a model-written child.
INTERNAL = ("IRONJARVIS_TOKEN", "IRONJARVIS_MCP_TOKEN")
#: A provider key in the daemon's environment: dropped too, as for a Build
#: session's commands and an app pack (``build_env``).
PROVIDER = "ANTHROPIC_API_KEY"
#: An ordinary variable of the user's: it must still arrive, with its value.
PLAIN = "IJ_REVIEW_PLAIN_SETTING"
PLAIN_VALUE = "plain-value-kept"
#: Desktop-session plumbing a window needs on Linux, which ``build_env``'s
#: name rule drops (AUTH / SESSION): model code keeps its windows, so these
#: must still arrive (set here on any OS; the name rule is the same).
DISPLAY_SET = {
    "XAUTHORITY": "/run/user/1000/.mutter-Xwaylandauth.PLACEHOLDER",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
}

_PROBE_NAMES = [*INTERNAL, PROVIDER, PLAIN, "PATH", *DISPLAY_SET]

_PROBE = (
    "import os, json\n"
    "names = {names!r}\n"
    "print('PROBE<' + json.dumps([os.environ.get(n) for n in names]) + '>PROBE')\n"
)


def _probe_code() -> str:
    return _PROBE.format(names=_PROBE_NAMES)


def _read_probe(text: str) -> dict:
    m = re.search(r"PROBE<(.*?)>PROBE", text or "", re.S)
    assert m, f"the child printed no probe: {text!r}"
    vals = json.loads(m.group(1))
    assert isinstance(vals, list) and len(vals) == len(_PROBE_NAMES), vals
    return dict(zip(_PROBE_NAMES, vals))


@pytest.fixture()
def daemon_env(monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-token-placeholder")
    monkeypatch.setenv("IRONJARVIS_MCP_TOKEN", "test-pane-placeholder")
    monkeypatch.setenv(PROVIDER, "test-key-placeholder")
    monkeypatch.setenv(PLAIN, PLAIN_VALUE)
    for name, value in DISPLAY_SET.items():
        monkeypatch.setenv(name, value)


def _assert_clean(seen: dict) -> None:
    for name in INTERNAL:
        assert seen.get(name) is None, f"{name} reached model-written code"
    assert seen.get(PROVIDER) is None, f"{PROVIDER} reached model-written code"
    # Ordinary environment still passes: the user's code needs it.
    assert seen.get(PLAIN) == PLAIN_VALUE
    assert seen.get("PATH"), "PATH was lost"
    for name, value in DISPLAY_SET.items():
        assert seen.get(name) == value, f"{name} was lost: a window would not open"


@pytest.mark.asyncio
async def test_plain_repl_worker_never_gets_the_install_token(daemon_env, tmp_path):
    s = ReplSession("token-probe", tmp_path / "ws")  # the REAL worker, not isolated
    assert s.isolated is False
    try:
        res = await s.execute(_probe_code(), timeout=60)
    finally:
        await s.dispose()
    assert res.get("ok"), res
    _assert_clean(_read_probe(f"{res.get('stdout', '')}\n{res.get('result', '')}"))


@pytest.mark.asyncio
async def test_run_code_never_gets_the_install_token(daemon_env, tmp_path):
    rc, output = await execute_script("python", _probe_code(), tmp_path)
    assert rc == 0, output
    _assert_clean(_read_probe(output))


@pytest.mark.asyncio
async def test_agent_made_custom_tool_never_gets_the_install_token(daemon_env, tmp_path):
    record = DynamicToolRecord(
        name="env_probe",
        description="prints which variables it sees",
        params_json="[]",
        argv_json=json.dumps([sys.executable, "-c", _probe_code()]),
        timeout_seconds=60,
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws, session_id="s1", agent_run_id="r1",
        config=load_config(str(tmp_path)), event_bus=None, engine=None,
    )
    result = await CommandTool(record).execute({}, ctx)
    assert result.ok is True, result.error
    _assert_clean(_read_probe(result.output))


def test_the_daemon_itself_keeps_its_token(daemon_env):
    """The fix cleans the CHILD's copy: the daemon reads its own token from
    ``os.environ`` on every request, so it must still be there."""
    from iron_jarvis.sandbox.native import child_env

    child = child_env(None)
    assert "IRONJARVIS_TOKEN" not in child
    assert os.environ.get("IRONJARVIS_TOKEN") == "test-token-placeholder"
    assert child.get("PYTHONIOENCODING") == "utf-8"


# --------------------------------------------------------------------------
# The display put-back: exactly the desktop session's names, never a secret,
# and a Build session's environment unchanged. A fake Linux base, any OS.
# --------------------------------------------------------------------------

_LINUX_BASE = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/home/someone",
    "DISPLAY": ":0",
    "WAYLAND_DISPLAY": "wayland-0",
    "XAUTHORITY": "/run/user/1000/.mutter-Xwaylandauth.PLACEHOLDER",
    "XDG_RUNTIME_DIR": "/run/user/1000",
    "XDG_SESSION_TYPE": "wayland",
    "XDG_CURRENT_DESKTOP": "GNOME",
    "DESKTOP_SESSION": "ubuntu",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    "GNOME_KEYRING_CONTROL": "/run/user/1000/keyring",
    "IRONJARVIS_TOKEN": "test-token-placeholder",
    "ANTHROPIC_API_KEY": "test-key-placeholder",
}


def test_child_env_puts_back_the_desktop_session_and_nothing_else():
    from iron_jarvis.sandbox.native import DISPLAY_SESSION_NAMES, child_env

    env = child_env(dict(_LINUX_BASE))
    for name in DISPLAY_SESSION_NAMES:
        assert env.get(name) == _LINUX_BASE[name], name
    # Never anything else: the keyring's control socket, the token, a key.
    for name in ("GNOME_KEYRING_CONTROL", "IRONJARVIS_TOKEN", "ANTHROPIC_API_KEY"):
        assert name not in env, name
    assert env["HOME"] == "/home/someone"


def test_a_secret_shaped_display_value_is_not_put_back():
    from iron_jarvis.sandbox.native import child_env

    base = dict(_LINUX_BASE, DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus,password=notreal")
    env = child_env(base)
    assert "DBUS_SESSION_BUS_ADDRESS" not in env
    assert env.get("XAUTHORITY") == _LINUX_BASE["XAUTHORITY"]


def test_a_build_sessions_environment_is_unchanged():
    """``build_env`` (a Build session's commands) still drops what its name
    rule drops: the put-back is for model-code spawns only."""
    from iron_jarvis.sandbox.native import build_env

    env = build_env(dict(_LINUX_BASE))
    for name in ("XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE",
                 "DESKTOP_SESSION", "GNOME_KEYRING_CONTROL", "IRONJARVIS_TOKEN"):
        assert name not in env, name
    assert env.get("DISPLAY") == ":0"


def test_the_tools_tell_the_model_their_environment_is_clean():
    from iron_jarvis.tools.dynamic import ToolCreateTool
    from iron_jarvis.tools.runcode import RunCodeTool

    for tool in (RunCodeTool, ToolCreateTool):
        assert "without this app's keys and sign-ins" in tool.description, tool.name
