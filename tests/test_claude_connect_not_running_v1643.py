"""v1.643.0: Connect Claude desktop blames Claude desktop only when it runs.

Seen on an office PC: Claude desktop was quit, yet Connect said "Claude
desktop is using its settings file". v1.639.1 read every "Access is denied"
(WinError 5) on the swap as Claude desktop holding the file. Now:

* Claude desktop is checked first (:func:`apps._claude_running`). Running:
  the old sentence. Not running: the swap refused is written into the file
  in place, and read back. Cannot tell: the real reason, with "if it is
  running, quit it".
* A read-only file says so; anything else names the real reason and where
  the file is, never "quit Claude desktop".
* v1.645.0: every one of these ends with ONE plain step ("To fix it: ..."),
  naming the button to press again (Connect, or Remove for Remove).
* Every write is read back before the press says it worked.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import types
from pathlib import Path

import pytest

from iron_jarvis.mcpserver import apps
from tests.test_fourth_review_connect_v1538 import (  # noqa: F401 - fixture
    _connect,
    _disconnect,
    _initialize,
    _install,
    _key,
    _status,
    scene,
)

BEFORE = {"mcpServers": {"other": {"command": "x"}}, "preferences": {"a": 1}}


def _access_denied() -> PermissionError:
    exc = PermissionError(13, "Access is denied")
    exc.winerror = 5  # set by hand: on Linux the constructor drops it
    return exc


def _swap_refused(monkeypatch, path: Path) -> None:
    """Windows refuses the swap of ``path`` ("Access is denied"); every other
    write is real. Writing into the file itself is still allowed."""
    real = apps._atomic_write

    def write(p, text):
        if Path(p) == path:
            raise _access_denied()
        return real(p, text)

    monkeypatch.setattr(apps, "_atomic_write", write)


def _in_place_refused(monkeypatch, path: Path) -> None:
    def refuse(p, text):
        raise _access_denied()

    monkeypatch.setattr(apps, "_write_in_place", refuse)


def _claude(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Claude desktop not running
# --------------------------------------------------------------------------- #
def test_a_refused_swap_with_claude_desktop_quit_is_written_in_place(scene, monkeypatch):
    monkeypatch.setattr(apps, "_claude_running", lambda: False)
    path = _install("claude-desktop")
    path.write_text(json.dumps(BEFORE), encoding="utf-8")
    _swap_refused(monkeypatch, path)
    r = _connect(scene, "claude-desktop")
    assert r.status_code == 200, r.text
    after = _claude(path)
    assert after["preferences"] == {"a": 1} and after["mcpServers"]["other"] == {"command": "x"}
    assert apps._ours(after["mcpServers"]["iron-jarvis"])
    assert scene.platform.app_connections.key_path("claude-desktop").exists()
    # The copy of the file as it was is kept first.
    copies = list((scene.home / "backups" / "other-apps").glob("Claude-*-claude_desktop_config.json"))
    assert len(copies) == 1 and json.loads(copies[0].read_text(encoding="utf-8")) == BEFORE


def test_a_refused_change_with_claude_desktop_quit_never_says_to_quit_it(scene, monkeypatch):
    monkeypatch.setattr(apps, "_claude_running", lambda: False)
    path = _install("claude-desktop")
    path.write_text(json.dumps(BEFORE), encoding="utf-8")
    _swap_refused(monkeypatch, path)
    _in_place_refused(monkeypatch, path)
    r = _connect(scene, "claude-desktop")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail == (
        "Windows did not let Iron Jarvis change Claude desktop's settings file (Access is denied), so nothing "
        "was changed. Claude desktop is not running, so it is not the cause: your Windows account may not be "
        "allowed to change this file, or security software stopped it. To fix it: in File Explorer, "
        f"right-click {path}, choose Properties, then Security, and give your Windows account Full control "
        "(or ask whoever looks after this PC), then press Connect again.")
    assert "Quit" not in detail and "still running" not in detail
    assert _claude(path) == BEFORE
    assert not scene.platform.app_connections.key_path("claude-desktop").exists()


def test_a_read_only_file_says_so(scene, monkeypatch):
    monkeypatch.setattr(apps, "_claude_running", lambda: False)
    path = _install("claude-desktop")
    path.write_text(json.dumps(BEFORE), encoding="utf-8")
    _swap_refused(monkeypatch, path)
    os.chmod(path, stat.S_IREAD)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this user can write a read-only file (root)")
        r = _connect(scene, "claude-desktop")
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "Claude desktop's settings file is set to read-only, so nothing was changed. To fix it: in File "
        f"Explorer, right-click {path}, choose Properties, untick Read-only, press OK, then press Connect again.")
    assert _claude(path) == BEFORE


def test_a_remove_with_claude_desktop_quit_never_says_to_quit_it(scene, monkeypatch):
    monkeypatch.setattr(apps, "_claude_running", lambda: False)
    path = _install("claude-desktop")
    path.write_text("{}", encoding="utf-8")
    assert _connect(scene, "claude-desktop").status_code == 200
    token = _key(scene, "claude-desktop")
    _swap_refused(monkeypatch, path)
    _in_place_refused(monkeypatch, path)
    r = _disconnect(scene, "claude-desktop")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail.startswith(
        "Claude desktop can no longer reach Iron Jarvis, but its settings still list it (Access is denied). "
        f"To fix it: in File Explorer, right-click {path}, choose Properties, then Security,")
    assert detail.endswith("then press Remove again.")
    assert "Quit" not in detail and "Connect" not in detail
    assert _initialize(scene, token).status_code == 401  # the key still ended
    assert _status(scene, "claude-desktop")["entry_left"] is True


# --------------------------------------------------------------------------- #
# cannot tell
# --------------------------------------------------------------------------- #
def test_when_it_cannot_tell_it_gives_the_real_reason_and_says_if(scene, monkeypatch):
    monkeypatch.setattr(apps, "_claude_running", lambda: None)
    path = _install("claude-desktop")
    path.write_text(json.dumps(BEFORE), encoding="utf-8")
    _swap_refused(monkeypatch, path)
    wrote_in_place: list[Path] = []
    monkeypatch.setattr(apps, "_write_in_place", lambda p, t: wrote_in_place.append(p))
    r = _connect(scene, "claude-desktop")
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "Claude desktop's settings file could not be changed (Access is denied), so nothing was changed. "
        "Claude desktop may still be running in the background. To fix it: if there is a Claude icon by the "
        "clock (it may be under the ^ arrow), right-click it and choose Quit, then press Connect again.")
    assert wrote_in_place == []  # never in place unless it is known not to run
    assert _claude(path) == BEFORE


# --------------------------------------------------------------------------- #
# read back
# --------------------------------------------------------------------------- #
def test_a_write_the_file_did_not_keep_is_not_called_connected(scene, monkeypatch):
    path = _install("claude-desktop")
    path.write_text(json.dumps(BEFORE), encoding="utf-8")
    real = apps._atomic_write

    def lossy(p, text):
        if Path(p) == path:
            return real(p, json.dumps(BEFORE))  # something put it back
        return real(p, text)

    monkeypatch.setattr(apps, "_atomic_write", lossy)
    r = _connect(scene, "claude-desktop")
    assert r.status_code == 409
    assert apps.NOT_KEPT_WHY in r.json()["detail"]
    assert "To fix it:" in r.json()["detail"]
    assert not scene.platform.app_connections.key_path("claude-desktop").exists()


# --------------------------------------------------------------------------- #
# telling Claude desktop from Claude Code
# --------------------------------------------------------------------------- #
def _fake_processes(monkeypatch, exes: list[str]) -> None:
    procs = [types.SimpleNamespace(info={"name": "claude.exe", "exe": e}) for e in exes]
    fake = types.ModuleType("psutil")
    fake.process_iter = lambda attrs=None: iter(procs)
    monkeypatch.setitem(sys.modules, "psutil", fake)
    monkeypatch.setattr(apps, "TEST_ROOT", None)
    monkeypatch.setattr(apps.sys, "platform", "win32")


@pytest.mark.parametrize(("exes", "running"), [
    ([r"C:\Program Files\WindowsApps\Claude_6.1.0_x64__pzs8sxrjxfjjc\app\claude.exe"], True),
    ([r"C:\Users\me\AppData\Local\AnthropicClaude\app-1.2.3\claude.exe"], True),
    ([r"C:\Users\me\.local\bin\claude.exe",
      r"C:\Users\me\AppData\Roaming\Claude\claude-code\2.1.0\abc\claude.exe"], False),
    ([], False),
    ([r"D:\tools\claude.exe"], None),
    ([""], None),
])
def test_claude_desktop_is_told_apart_from_claude_code(monkeypatch, exes, running):
    _fake_processes(monkeypatch, exes)
    assert apps._claude_running() is running


def test_a_path_with_braces_never_breaks_the_fix_step(scene, monkeypatch):
    monkeypatch.setattr(apps, "_claude_running", lambda: False)
    monkeypatch.setattr(apps, "claude_config_path", lambda: scene.tmp / "odd {name}" / "claude_desktop_config.json")
    path = apps.claude_config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(BEFORE), encoding="utf-8")
    monkeypatch.setattr(apps, "config_path", lambda app: path)
    monkeypatch.setattr(apps, "installed", lambda app: True)
    _swap_refused(monkeypatch, path)
    _in_place_refused(monkeypatch, path)
    r = _connect(scene, "claude-desktop")
    assert r.status_code == 409
    assert str(path) in r.json()["detail"] and r.json()["detail"].endswith("then press Connect again.")
