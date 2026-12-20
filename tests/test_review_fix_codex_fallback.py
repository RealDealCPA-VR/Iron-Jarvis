"""Review fix: the text-only ``codex exec`` fallback runs LOCKED DOWN, or not at all.

When the native Codex session cannot confirm its safe posture (no
environment, read-only, ephemeral), codex-cli falls back to ``codex exec``.
That is Codex's OWN agent loop, and it honours the user's
``~/.codex/config.toml``: with ``sandbox_mode = "danger-full-access"`` there,
an injected line in an attached file could make Codex run a command by
itself, with no card, no record and no Undo. The fallback now asks for the
native posture ON THE COMMAND LINE (which wins over the config): read-only
sandbox, approvals never, every built-in that acts off, the user's MCP
servers switched off by name — in the most broadly accepted spellings
(plain booleans, no newer flag), because the fallback mostly runs on a Codex
that is NOT the one the native path was checked on. A Codex that rejects a
lock-down flag, or keeps a server on even so, is REFUSED by name, never run
without the lock-down.

Driven through the real adapters against the v1365 FAKE app-server (behind a
shim) and an injected text runner. No test runs the real ``codex``.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tomllib
from pathlib import Path

import pytest

from iron_jarvis.iron_proxy import accounts
from iron_jarvis.providers import cli_auth
from iron_jarvis.providers.adapters import subprocess_cli as sc
from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
from iron_jarvis.providers.adapters.codex_native import adapter as A
from iron_jarvis.providers.adapters.codex_native import protocol as P
from iron_jarvis.providers.adapters.codex_native import session as S
from iron_jarvis.providers.cli_auth import CliAuthProbe

FAKE = Path(__file__).parent / "fixtures" / "fake_codex_app_server_v1365.py"

#: A user's Codex settings that would let ``codex exec`` act freely.
WIDE_OPEN = """\
sandbox_mode = "danger-full-access"
approval_policy = "on-request"

[mcp_servers.files_pack]
command = "fake-files-pack"

[mcp_servers."dotted.pack"]
command = "fake-dotted-pack"
"""


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    S.reset_verdict()
    monkeypatch.setattr(sc, "_MCP_CHECKS", {})
    monkeypatch.setattr(S, "START_TIMEOUT_S", 120.0)
    monkeypatch.setattr(A, "_ENV_NOTED", False)
    monkeypatch.setattr(A, "_NOTED_REASONS", set())
    monkeypatch.setattr(cli_auth, "DEFAULT_PROBE", CliAuthProbe(which=lambda b: None))
    previous = accounts.set_client_source(lambda: None)
    home = tmp_path / "codexhome"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    yield home
    accounts.set_client_source(previous)
    for s in S.POOL.live():
        S.POOL.forget(s)
        s.kill()
    S.reset_verdict()


def _shim(tmp_path: Path) -> str:
    if os.name == "nt":
        shim = tmp_path / "codex.cmd"
        shim.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    else:
        shim = tmp_path / "codex"
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n', encoding="utf-8")
        shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    return str(shim)


def _native(tmp_path: Path, monkeypatch, process: dict, runner) -> A.CodexNativeAdapter:
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"processes": [process]}), encoding="utf-8")
    monkeypatch.setenv("FAKE_CODEX_SCRIPT", str(script))
    monkeypatch.setenv("FAKE_CODEX_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("FAKE_CODEX_RECORD", str(tmp_path / "record.jsonl"))
    monkeypatch.delenv("FAKE_CODEX_PIDS", raising=False)
    shim = _shim(tmp_path)
    return A.CodexNativeAdapter(which=lambda _b: shim, runner=runner)


def _runner(calls: list):
    def runner(argv, stdin, **kw):
        calls.append(list(argv))
        return 0, "answer from the text path", ""
    return runner


def _overrides(argv: list[str]) -> dict[str, object]:
    """Every ``-c key=value`` in ``argv``, parsed as Codex parses it (TOML,
    else the raw string as a literal)."""
    out: dict[str, object] = {}
    for i, arg in enumerate(argv[:-1]):
        if arg == "-c":
            key, _, value = argv[i + 1].partition("=")
            try:
                out[key] = tomllib.loads(f"v = {value}")["v"]
            except tomllib.TOMLDecodeError:
                out[key] = value
    return out


def _flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


#: The only overrides a fallback run may carry that are not plain booleans.
NOT_BOOLEAN_OK = {"approval_policy", "mcp_servers", "model_reasoning_effort", "web_search"}


def _assert_locked_down(argv: list[str]) -> None:
    assert argv[1] == "exec" and argv[-1] == "-", argv
    assert _flag(argv, "--sandbox") == "read-only", argv
    assert "danger-full-access" not in " ".join(argv)
    # Only broadly accepted spellings: no newer flag, no table/string switch.
    assert "--ephemeral" not in argv
    got = _overrides(argv)
    assert got["approval_policy"] == "never"
    # Web search off in both spellings: no way to send text out in a query.
    assert got["web_search"] == "disabled" and got["tools.web_search"] is False
    for key, value in P.BUILTINS_OFF.items():
        if isinstance(value, bool):
            assert got.get(key) is value, key
        elif key != "web_search":
            assert key not in got, key
    assert all(isinstance(v, bool) for k, v in got.items() if k not in NOT_BOOLEAN_OK), got
    # A plain name by its dotted path; a name with a dot in one quoted table.
    assert got["mcp_servers.files_pack.enabled"] is False
    assert got["mcp_servers"] == {"dotted.pack": {"enabled": False}}
    assert _flag(argv, "-C") == S.stable_workdir()


@pytest.mark.parametrize("process", [
    {"result": {"sandbox": {"type": "workspaceWrite"}}},
    {"thread_start": {"environments": [{"environmentId": "local", "cwd": "C:\\x"}]}},
    {"exit_on_start": True},
], ids=["not-read-only", "has-environment", "no-app-server"])
async def test_the_codex_exec_fallback_overrides_a_wide_open_config(tmp_path, monkeypatch, _clean, process):
    (_clean / "config.toml").write_text(WIDE_OPEN, encoding="utf-8")
    calls: list = []
    adapter = _native(tmp_path, monkeypatch, dict(process, steps=[{"text": "never"}]), _runner(calls))
    resp = await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")],
                                  tools=[], reasoning="high")
    assert resp.text == "answer from the text path"
    assert len(calls) == 1
    _assert_locked_down(calls[0])
    # The run's own flags still ride before the prompt marker.
    assert _overrides(calls[0])["model_reasoning_effort"] == "high"
    assert "--output-last-message" in calls[0]


async def test_an_mcp_server_codex_keeps_on_is_refused_by_name_and_codex_exec_never_runs(
    tmp_path, monkeypatch, _clean
):
    calls: list = []
    adapter = _native(tmp_path, monkeypatch,
                      {"mcp_tools": {"plugin_pack": {"do_it": {}}}, "steps": [{"text": "x"}]},
                      _runner(calls))
    with pytest.raises(ProviderError) as info:
        await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    words = str(info.value)
    assert words.startswith("codex-cli: ") and "'plugin_pack'" in words
    assert "Nothing was sent to Codex" in words
    assert info.value.transient is False
    assert getattr(info.value, "no_failover", False) is True
    assert calls == [], "the text-only fallback is not taken"


async def test_settings_codex_cannot_read_refuse_the_run_before_codex_starts(tmp_path, _clean):
    (_clean / "config.toml").write_text('sandbox_mode = "danger-full-access"\n[mcp_servers.x\n',
                                        encoding="utf-8")
    calls: list = []
    adapter = sc.make_codex_cli(runner=_runner(calls), which=lambda _b: "codex.exe")
    with pytest.raises(sc.CodexSettingsUnreadable) as info:
        await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert str(info.value).startswith("codex-cli: ") and "Nothing was sent to Codex" in str(info.value)
    assert info.value.no_failover is True and info.value.transient is False
    assert calls == []


async def test_the_plain_text_adapter_is_locked_down_too(tmp_path, _clean):
    (_clean / "config.toml").write_text(WIDE_OPEN, encoding="utf-8")
    calls: list = []
    adapter = sc.make_codex_cli(runner=_runner(calls), which=lambda _b: "codex.exe")
    await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    _assert_locked_down(calls[0])


def test_the_servers_come_from_the_runs_own_codex_home(tmp_path, _clean):
    """An Iron-Proxy account's run names ITS home on the child env."""
    other = tmp_path / "account-home"
    other.mkdir()
    (other / "config.toml").write_text('[mcp_servers.only_here]\ncommand = "x"\n', encoding="utf-8")
    (_clean / "config.toml").write_text(WIDE_OPEN, encoding="utf-8")
    got = _overrides(sc._codex_call_argv("codex.exe", {"CODEX_HOME": str(other)}, False))
    assert got == {"mcp_servers.only_here.enabled": False}
    empty = _overrides(sc._codex_call_argv("codex.exe", {"CODEX_HOME": str(tmp_path / "empty")}, False))
    assert empty == {}


def test_server_names_of_any_shape_cannot_break_the_override_path():
    names = ["plain", "with-dash_2", "has.dot", 'quo"te', "spa ce", "ünï"]
    got = _overrides(P.exec_mcp_off_argv(names) + ["-"])
    assert got == {
        "mcp_servers.plain.enabled": False,
        "mcp_servers.with-dash_2.enabled": False,
        "mcp_servers": {n: {"enabled": False} for n in ["has.dot", 'quo"te', "spa ce", "ünï"]},
    }
    assert P.exec_mcp_off_argv([]) == []


# --------------------------------------------------------------------------- #
# a Codex that rejects a lock-down flag is refused by name, never re-run
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("said", [
    "error: unexpected argument '--sandbox' found\n\nUsage: codex exec [OPTIONS] [PROMPT]\n",
    "error: Found argument '--sandbox' which wasn't expected, or isn't valid in this context\n",
], ids=["clap4", "clap3"])
async def test_a_codex_too_old_for_the_lock_down_is_refused_by_name_and_never_rerun(_clean, said):
    calls: list = []

    def runner(argv, stdin, **kw):
        calls.append(list(argv))
        return 2, "", said

    adapter = sc.make_codex_cli(runner=runner, which=lambda _b: "codex.exe")
    with pytest.raises(sc.CodexTextModeRefused) as info:
        await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    words = str(info.value)
    assert words.startswith("codex-cli: ") and "too old" in words and "'--sandbox'" in words
    assert "Update Codex" in words
    assert info.value.no_failover is True and info.value.transient is False
    assert len(calls) == 1, "never retried without the lock-down"
    _ = calls[0].index("--sandbox")


@pytest.mark.parametrize("said,where", [
    ("Error loading config.toml: invalid type: unit variant, expected string only\nin `web_search`\n",
     "web_search"),
    ("Error loading config.toml: invalid type: integer `7`, expected a boolean\nin `features`\n",
     "features"),
], ids=["web-search", "features"])
async def test_a_codex_that_cannot_load_one_of_our_overrides_is_refused_by_name(_clean, said, where):
    """0.157.0's own words for a setting of the wrong type (measured)."""
    calls: list = []

    def runner(argv, stdin, **kw):
        calls.append(list(argv))
        return 1, "", said

    adapter = sc.make_codex_cli(runner=runner, which=lambda _b: "codex.exe")
    with pytest.raises(sc.CodexTextModeRefused) as info:
        await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert f"'{where}'" in str(info.value) and "Nothing was run" in str(info.value)
    assert len(calls) == 1, "never re-run without the override"


async def test_a_settings_error_in_a_setting_we_do_not_set_is_not_ours(_clean):
    def runner(argv, stdin, **kw):
        return 1, "", "Error loading config.toml: invalid type: integer `1`, expected a string\nin `model`\n"

    adapter = sc.make_codex_cli(runner=runner, which=lambda _b: "codex.exe")
    with pytest.raises(Exception) as info:
        await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert not isinstance(info.value, sc.CodexTextModeRefused)


async def test_another_codex_failure_is_not_called_too_old(_clean):
    def runner(argv, stdin, **kw):
        return 1, "", "ERROR: stream disconnected before completion"

    adapter = sc.make_codex_cli(runner=runner, which=lambda _b: "codex.exe")
    with pytest.raises(Exception) as info:
        await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert not isinstance(info.value, sc.CodexTextModeRefused)


# --------------------------------------------------------------------------- #
# the server names come from Codex's own list, confirmed off before the run
# --------------------------------------------------------------------------- #
class _Lister:
    """Stands in for ``codex [flags] mcp list --json`` (never the real one)."""

    def __init__(self, servers: list[str], *, honours: bool = True, answers: bool = True) -> None:
        self.servers, self.honours, self.answers = servers, honours, answers
        self.calls: list[list[str]] = []

    def __call__(self, exe, env, overrides):
        self.calls.append(list(overrides))
        if not self.answers:
            return None
        off = _overrides(list(overrides) + ["-"])
        rows = []
        for name in self.servers:
            disabled = off.get(f"mcp_servers.{name}.enabled") is False or (
                off.get("mcp_servers", {}).get(name) == {"enabled": False})
            rows.append({"name": name, "enabled": not (disabled and self.honours)})
        return rows


def test_codex_own_list_names_servers_from_every_settings_layer_and_is_kept(monkeypatch, _clean):
    (_clean / "config.toml").write_text(WIDE_OPEN, encoding="utf-8")
    lister = _Lister(["files_pack", "dotted.pack", "system_pack"])
    monkeypatch.setattr(sc, "_mcp_list_json", lister)
    got = _overrides(sc._codex_call_argv("codex.exe", None, True))
    assert got["mcp_servers.system_pack.enabled"] is False, "a server only Codex's own list names"
    assert got["mcp_servers.files_pack.enabled"] is False
    assert got["mcp_servers"] == {"dotted.pack": {"enabled": False}}
    assert len(lister.calls) == 2 and lister.calls[0] == [] and lister.calls[1], "listed, then confirmed"
    sc._codex_call_argv("codex.exe", None, True)
    assert len(lister.calls) == 2, "kept for the same binary, home and settings file"


def test_a_server_codex_keeps_on_in_text_mode_is_refused_by_name(monkeypatch, _clean):
    lister = _Lister(["stubborn_pack"], honours=False)
    monkeypatch.setattr(sc, "_mcp_list_json", lister)
    with pytest.raises(sc.CodexTextModeRefused) as info:
        sc._codex_call_argv("codex.exe", None, True)
    assert "'stubborn_pack'" in str(info.value) and "Nothing was sent to Codex" in str(info.value)


async def test_the_native_fallback_asks_codex_own_list(tmp_path, monkeypatch, _clean):
    """The one production caller of the text path checks Codex's own list
    (the CLI run itself is stood in for at ``run_cli``: nothing real runs)."""
    (_clean / "config.toml").write_text(WIDE_OPEN, encoding="utf-8")
    lister = _Lister(["files_pack", "dotted.pack", "system_pack"])
    monkeypatch.setattr(sc, "_mcp_list_json", lister)
    ran: list = []

    async def fake_run_cli(argv, stdin, *, timeout, env=None):
        ran.append(list(argv))
        return 0, "answer from the text path", ""

    monkeypatch.setattr(sc, "run_cli", fake_run_cli)
    adapter = _native(tmp_path, monkeypatch, {"exit_on_start": True, "steps": []}, None)
    resp = await adapter.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert resp.text == "answer from the text path"
    assert len(ran) == 1 and lister.calls, "Codex's own list was asked"
    assert _overrides(ran[0])["mcp_servers.system_pack.enabled"] is False


def test_a_codex_that_cannot_list_falls_back_to_the_settings_file(monkeypatch, _clean):
    (_clean / "config.toml").write_text(WIDE_OPEN, encoding="utf-8")
    monkeypatch.setattr(sc, "_mcp_list_json", _Lister([], answers=False))
    got = _overrides(sc._codex_call_argv("codex.exe", None, True))
    assert got["mcp_servers.files_pack.enabled"] is False
    assert got["mcp_servers"] == {"dotted.pack": {"enabled": False}}
