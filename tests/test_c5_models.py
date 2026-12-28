"""Cycle 5B hardening regression tests (C5-B1 through C5-B11).

Covers all 11 verified findings in Track 5B with falsifiable repros:
  1. C5-B1  (P0): data_sandbox.py Windows os.listdrives + POSIX xattrs/mkfifo/mknod/statvfs/pathconf
  2. C5-B2  (P0): Shared case-insensitive _DAEMON_ONLY_ENV scrubber across all CLI adapters
  3. C5-B3  (P0): comm/channels.py Authentication-Results quoted/nested-comment parser + single-From guard
  4. C5-B4  (P1): egress.set_thread_local_only + Scheduler.update_task fail closed on corrupt JSON
  5. C5-B5  (P1): ConnectionRegistry._oauth_access_token disconnect/reconnect race guards
  6. C5-B6  (P1): GrokCliAdapter.stream() narrow fallback (stubs & empty 200 SSE only; no error replay)
  7. C5-B7  (P1): AnthropicFleetAdapter._client() per-event-loop scoping (no Event loop is closed)
  8. C5-B8  (P1): ModelRouter._resolve / _resolve_auto pass candidate model into _stays()
  9. C5-B9  (P2): context/agent_window.plan_agent_transcript clears stale tool images & trims image-only tools
 10. C5-B10 (P2): documents/redact._redact_xlsx scrubs comments, headers/footers, wb.properties + read-back
 11. C5-B11 (P2): comm/base.Channel._post scrubs Telegram/Discord/Slack tokens/URLs from detail
"""

from __future__ import annotations

import asyncio
import dis
import http.server
import json
import os
import posixpath
import re
import socketserver
import sys
import threading
import types
import zipfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import openpyxl
from openpyxl.comments import Comment
import pytest

from iron_jarvis.comm import channels as chmod
from iron_jarvis.comm.base import Channel
from iron_jarvis.comm.channels import DiscordChannel, EmailChannel, SlackChannel, TelegramChannel
from iron_jarvis.connections.registry import ConnectionRegistry
from iron_jarvis.context.agent_window import _TOOL_TRIMMED, plan_agent_transcript
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.scheduling.models import ScheduledTaskRecord
from iron_jarvis.documents import data_sandbox as SB
from iron_jarvis.documents.redact import _check_xlsx_output, redact_file
from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.providers import claude_models, egress
from iron_jarvis.providers.adapters import opencode_cli, subprocess_cli
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse, ProviderError, ToolCall
from iron_jarvis.providers.adapters.codex_native import adapter as codex_adapter_mod
from iron_jarvis.providers.adapters.codex_native import session as codex_session_mod
from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.router import ModelRouter
from iron_jarvis.scheduling.service import Scheduler


# =========================================================================== #
# Shared helpers
# =========================================================================== #


def _collect_load_globals(code_obj) -> list[str]:
    found: list[str] = []
    for ins in dis.get_instructions(code_obj):
        if ins.opname == "LOAD_GLOBAL":
            found.append(str(ins.argval))
    for const in code_obj.co_consts:
        if isinstance(const, types.CodeType):
            found.extend(_collect_load_globals(const))
    return found


class _MemSecrets:
    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._store.get(name)

    def set(self, name: str, value: str, *, kind: str = "api_key", description: str = "") -> None:
        with self._lock:
            self._store[name] = value

    def delete(self, name: str, **_kw: Any) -> None:
        with self._lock:
            self._store.pop(name, None)

    def get_oauth(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            raw = self._store.get(name)
            return json.loads(raw) if raw else None

    def set_oauth(self, name: str, data: dict[str, Any]) -> None:
        with self._lock:
            self._store[name] = json.dumps(data)


class _FakeResp:
    def __init__(self, status_code: int, json_body: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._json_body = json_body
        self.text = text

    def json(self) -> Any:
        if self._json_body is None:
            raise ValueError("no json")
        return self._json_body


# =========================================================================== #
# 1. C5-B1 (P0): data_sandbox.py os.listdrives + POSIX xattrs/mkfifo/mknod/statvfs/pathconf
# =========================================================================== #


@pytest.mark.asyncio
async def test_c5_b1_live_sandbox_blocks_listdrives_and_keeps_office_and_rmtree_working(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    script = """
import os, shutil
import openpyxl

if hasattr(os, "listdrives"):
    try:
        drives = os.listdrives()
        raise AssertionError(f"os.listdrives was NOT blocked: {drives!r}")
    except PermissionError:
        pass

# Office libraries + shutil.rmtree(OUTPUT_DIR / ...) stay fully functional.
sub = OUTPUT_DIR / "tmp_sub"
sub.mkdir(exist_ok=True)
(sub / "scratch.txt").write_text("ok", encoding="utf-8")
shutil.rmtree(sub)
assert not sub.exists()

wb = openpyxl.Workbook()
ws_out = wb.active
ws_out["A1"] = "clean"
wb.save(str(OUTPUT_DIR / "report.xlsx"))
assert (OUTPUT_DIR / "report.xlsx").is_file()
print("C5_B1_LIVE_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C5_B1_LIVE_OK" in res.stdout
    assert (Path(res.output_dir) / "report.xlsx").is_file()


def test_c5_b1_posix_audit_events_and_unaudited_guards(monkeypatch):
    """Cross-platform simulation verifying C5-B1 guards on both Windows & POSIX:
    - os.listdrives blocked in audit hook
    - os.setxattr / os.removexattr enforced as _WRITE_EVENTS (and reject int FDs)
    - os.getxattr / os.listxattr enforced as _READ_EVENTS (and reject int FDs)
    - os.statvfs / os.pathconf present in _UNAUDITED_POSIX (os & posix) and guarded via _ij_sandbox_op
    - os.mkfifo / os.mknod blocked unconditionally on both os & posix with isolated closures
    """
    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_c5_b1>", "exec"), ns, ns)  # noqa: S102

    # Static policy checks
    assert "os.setxattr" in ns["_WRITE_EVENTS"]
    assert "os.removexattr" in ns["_WRITE_EVENTS"]
    assert "os.getxattr" in ns["_READ_EVENTS"]
    assert "os.listxattr" in ns["_READ_EVENTS"]
    assert "statvfs" in ns["_UNAUDITED_POSIX"]["os"]
    assert "pathconf" in ns["_UNAUDITED_POSIX"]["os"]
    assert "statvfs" in ns["_UNAUDITED_POSIX"]["posix"]
    assert "pathconf" in ns["_UNAUDITED_POSIX"]["posix"]

    def _posix_abs(p):
        s = str(p)
        return posixpath.normpath(s if s.startswith("/") else "/tmp/ws/" + s)

    fake_os = types.SimpleNamespace(
        name="posix",
        sep="/",
        O_WRONLY=1,
        O_RDWR=2,
        O_APPEND=8,
        O_CREAT=64,
        O_TRUNC=512,
        O_EXCL=128,
        O_DIRECTORY=65536,
        path=types.SimpleNamespace(
            realpath=_posix_abs,
            abspath=_posix_abs,
            normcase=lambda p: p,
            basename=posixpath.basename,
            dirname=posixpath.dirname,
            join=posixpath.join,
            islink=lambda _p: False,
        ),
        fspath=os.fspath,
        fsdecode=os.fsdecode,
    )
    ns["os"] = fake_os
    ns["_REAL_REALPATH"] = _posix_abs
    ns["_REAL_ABSPATH"] = _posix_abs
    ns["_USE_C_PATH"] = False
    ns["_C_GETFULLPATHNAME"] = None
    ns["_C_GETFINALPATHNAME"] = None
    ns["_C_GETCWD"] = None
    ns["_C_LSTAT"] = None
    ns["_C_READLINK"] = None

    statvfs_calls: list[str] = []
    pathconf_calls: list[tuple[str, str]] = []
    raw_ops = {
        "os.statvfs": lambda p: (statvfs_calls.append(p), {"f_bavail": 100})[1],
        "posix.statvfs": lambda p: (statvfs_calls.append(p), {"f_bavail": 100})[1],
        "os.pathconf": lambda p, name: (pathconf_calls.append((p, name)), 255)[1],
        "posix.pathconf": lambda p, name: (pathconf_calls.append((p, name)), 255)[1],
    }
    _check_path, hook, _guard_fn, _rt, _dyn = ns["_build_guards"](
        "/tmp/ws", "/tmp/ws/output", "/tmp/scratch", ["/etc", "/root"], [],
        clean_sys_path=False, raw_ops=raw_ops,
    )

    # 1. os.listdrives blocked
    with pytest.raises(PermissionError, match="os.listdrives"):
        hook("os.listdrives", ())

    # 2. xattr write events blocked on INPUT_DIR, host paths, and integer FDs; allowed in OUTPUT_DIR
    for ev, args_out, args_in, args_fd, args_ok in (
        (
            "os.setxattr",
            ("/etc/passwd", "user.pwn", b"1", 0),
            ("/tmp/ws/in.txt", "user.pwn", b"1", 0),
            (3, "user.pwn", b"1", 0),
            ("/tmp/ws/output/out.txt", "user.ok", b"1", 0),
        ),
        (
            "os.removexattr",
            ("/etc/passwd", "user.pwn"),
            ("/tmp/ws/in.txt", "user.pwn"),
            (3, "user.pwn"),
            ("/tmp/ws/output/out.txt", "user.ok"),
        ),
    ):
        with pytest.raises(PermissionError):
            hook(ev, args_out)
        with pytest.raises(PermissionError):
            hook(ev, args_in)
        with pytest.raises(PermissionError):
            hook(ev, args_fd)
        hook(ev, args_ok)  # permitted in OUTPUT_DIR

    # 3. xattr read events blocked on host paths and integer FDs; allowed in INPUT_DIR/OUTPUT_DIR
    for ev, args_out, args_fd, args_ok in (
        ("os.getxattr", ("/etc/passwd", "user.secret"), (3, "user.secret"), ("/tmp/ws/in.txt", "user.ok")),
        ("os.listxattr", ("/etc/passwd",), (3,), ("/tmp/ws/in.txt",)),
    ):
        with pytest.raises(PermissionError):
            hook(ev, args_out)
        with pytest.raises(PermissionError):
            hook(ev, args_fd)
        hook(ev, args_ok)

    # 4. statvfs / pathconf guarded via _ij_sandbox_op for both os & posix
    for op_name, bad_args, bad_kw, ok_args in (
        ("os.statvfs", ("/etc/passwd",), {}, ("/tmp/ws/in.txt",)),
        ("posix.statvfs", (), {"path": "/etc/passwd"}, ("/tmp/ws/output/out.txt",)),
        ("os.pathconf", ("/etc/passwd", "PC_NAME_MAX"), {}, ("/tmp/ws/in.txt", "PC_NAME_MAX")),
        ("posix.pathconf", (), {"path": "/etc/passwd", "name": "PC_NAME_MAX"}, ("/tmp/ws/output", "PC_NAME_MAX")),
    ):
        box: list[Any] = []
        with pytest.raises(PermissionError):
            hook("_ij_sandbox_op", (op_name, bad_args, bad_kw, box))
        assert box == []
        hook("_ij_sandbox_op", (op_name, ok_args, {}, box))
        assert len(box) == 1

    # 5. _wrap_fileio_and_os_open blocks mkfifo / mknod / fchdir on both os and posix
    fake_posix_mod = types.SimpleNamespace(
        open=lambda *a, **k: 0,
        fchdir=lambda fd: None,
        mkfifo=lambda path, mode=0o666: None,
        mknod=lambda path, mode=0o600: None,
    )
    fake_os_wrap = types.SimpleNamespace(
        name="posix",
        open=lambda *a, **k: 0,
        fchdir=lambda fd: None,
        mkfifo=lambda path, mode=0o666: None,
        mknod=lambda path, mode=0o600: None,
    )
    fake_io = types.SimpleNamespace(FileIO=type("_DummyFileIO", (), {}))
    fake_shutil = types.SimpleNamespace()
    monkeypatch.setitem(sys.modules, "_io", types.SimpleNamespace(FileIO=fake_io.FileIO))
    ns["os"] = fake_os_wrap
    ns["io"] = fake_io
    ns["shutil"] = fake_shutil
    ns["importlib"] = types.SimpleNamespace(
        import_module=lambda name: fake_posix_mod if name == "posix" else None
    )
    ns["_wrap_fileio_and_os_open"](wrap_os_open=False)

    for mod in (fake_os_wrap, fake_posix_mod):
        for fn_name in ("fchdir", "mkfifo", "mknod"):
            fn = getattr(mod, fn_name)
            with pytest.raises(PermissionError, match=f"os.{fn_name}"):
                fn("/tmp/outside")
            assert _collect_load_globals(fn.__code__) == []


# =========================================================================== #
# 2. C5-B2 (P0): Daemon bearer token scrubbing across CLI adapters
# =========================================================================== #


def test_c5_b2_scrub_daemon_env_case_insensitive_and_non_mutating():
    raw = {
        "PATH": "/usr/bin",
        "IRONJARVIS_TOKEN": "daemon-bearer-placeholder",
        "ironjarvis_mcp_token": "mcp-bearer-placeholder",
        "IronJarvis_Token": "mixed-case-placeholder",
        "KEEP_ME": "yes",
    }
    snap = dict(raw)
    cleaned = claude_models.scrub_daemon_env(raw)
    assert raw == snap  # original never mutated
    assert cleaned == {"PATH": "/usr/bin", "KEEP_ME": "yes"}

    claude_cleaned = claude_models.child_env(raw)
    for k in claude_cleaned:
        assert k.upper() not in ("IRONJARVIS_TOKEN", "IRONJARVIS_MCP_TOKEN")


@pytest.mark.asyncio
async def test_c5_b2_all_cli_adapters_strip_daemon_tokens_with_and_without_lease(monkeypatch, tmp_path):
    monkeypatch.setenv("IRONJARVIS_TOKEN", "daemon-tok-c5-test")
    monkeypatch.setenv("IRONJARVIS_MCP_TOKEN", "mcp-tok-c5-test")
    monkeypatch.setenv("IJ_C5_SAFE_MARKER", "present")

    def _assert_scrubbed(env: Any) -> None:
        assert isinstance(env, dict), f"expected scrubbed dict, got {env!r}"
        upper_keys = {k.upper() for k in env}
        assert "IRONJARVIS_TOKEN" not in upper_keys
        assert "IRONJARVIS_MCP_TOKEN" not in upper_keys
        assert env.get("IJ_C5_SAFE_MARKER") == "present"

    class _FakeLease:
        def apply(self, e: dict[str, str]) -> dict[str, str]:
            out = dict(e)
            out["CODEX_HOME"] = str(tmp_path / "acct")
            return out

    # --- 1. codex_native/session.py: CodexSession.spawn() scrubs even if env=None or dirty ---
    spawn_envs: list[Any] = []

    class _FakeProc:
        stdout = iter([])
        stderr = iter([])

    def _fake_procs_spawn(argv, **kw):
        spawn_envs.append(kw.get("env"))
        return _FakeProc()

    monkeypatch.setattr(codex_session_mod.procs, "spawn", _fake_procs_spawn)
    s_none = codex_session_mod.CodexSession("codex", env=None)
    s_none.spawn()
    s_dirty = codex_session_mod.CodexSession(
        "codex",
        env={"IRONJARVIS_TOKEN": "leaked", "ironjarvis_mcp_token": "leaked", "IJ_C5_SAFE_MARKER": "present"},
    )
    s_dirty.spawn()
    assert len(spawn_envs) == 2
    for e in spawn_envs:
        _assert_scrubbed(e)

    # --- 2. codex_native/adapter.py: _run_new builds scrubbed env with & without lease ---
    captured_session_envs: list[Any] = []

    class _StopAfterInit(RuntimeError):
        pass

    class _CaptureSession:
        def __init__(self, exe, env, lease=None):
            captured_session_envs.append(env)
            raise _StopAfterInit("captured")

    monkeypatch.setattr(codex_adapter_mod.S, "CodexSession", _CaptureSession)
    codex_adapter = codex_adapter_mod.CodexNativeAdapter(model="gpt-5.4")
    for lease in (None, _FakeLease()):
        with pytest.raises(_StopAfterInit):
            async for _ in codex_adapter._run_new(
                exe="codex",
                key=("k",),
                lease=lease,
                system="",
                messages=[LLMMessage("user", "hi")],
                tools=[],
                reasoning="",
                attempt=codex_adapter_mod._Attempt(),
            ):
                pass
    assert len(captured_session_envs) == 2
    for e in captured_session_envs:
        _assert_scrubbed(e)
    assert captured_session_envs[1]["CODEX_HOME"] == str(tmp_path / "acct")

    # --- 3. subprocess_cli.py: _spawn + SubprocessCLIAdapter._complete_once (lease & no lease) ---
    sub_spawn_envs: list[Any] = []
    monkeypatch.setattr(
        subprocess_cli.procs,
        "spawn",
        lambda argv, **kw: (sub_spawn_envs.append(kw.get("env")), _FakeProc())[1],
    )
    subprocess_cli._spawn(["echo", "hi"], env=None)
    subprocess_cli._spawn(
        ["echo", "hi"],
        env={"IRONJARVIS_TOKEN": "x", "IRONJARVIS_MCP_TOKEN": "y", "IJ_C5_SAFE_MARKER": "present"},
    )
    assert len(sub_spawn_envs) == 2
    for e in sub_spawn_envs:
        _assert_scrubbed(e)

    runner_envs: list[Any] = []

    def _env_runner(argv, stdin, *, env=None):
        runner_envs.append(env)
        return 0, "hello from cli", ""

    sub_adapter = subprocess_cli.SubprocessCliAdapter(
        provider="codex-cli",
        binary="codex",
        model="gpt-5.4",
        argv_builder=lambda _p, _m: ["exec", "-"],
        parse=lambda s: s,
        runner=_env_runner,
        which=lambda _b: "codex",
    )
    res_no_lease = await sub_adapter._complete_once(
        "codex", "", [LLMMessage("user", "hi")], "", lease=None
    )
    assert res_no_lease.text == "hello from cli"
    res_lease = await sub_adapter._complete_once(
        "codex", "", [LLMMessage("user", "hi")], "", lease=_FakeLease()
    )
    assert res_lease.text == "hello from cli"
    assert len(runner_envs) == 2
    for e in runner_envs:
        _assert_scrubbed(e)
    assert runner_envs[1]["CODEX_HOME"] == str(tmp_path / "acct")

    # Legacy 2-arg test runners still work cleanly when lease is None.
    legacy_adapter = subprocess_cli.SubprocessCliAdapter(
        provider="codex-cli",
        binary="codex",
        model="gpt-5.4",
        argv_builder=lambda _p, _m: ["exec", "-"],
        parse=lambda s: s,
        runner=lambda argv, stdin: (0, "legacy ok", ""),
        which=lambda _b: "codex",
    )
    assert (
        await legacy_adapter._complete_once("codex", "", [LLMMessage("user", "hi")], "", lease=None)
    ).text == "legacy ok"

    # --- 4. opencode_cli.py: text_only_setup + OpenCodeCLIAdapter.complete ---
    oc_env, _agent = opencode_cli.text_only_setup(dict(os.environ), str(tmp_path))
    _assert_scrubbed(oc_env)

    oc_captured: list[Any] = []

    def _oc_runner(argv, stdin, *, env=None):
        oc_captured.append(env)
        ev = json.dumps({"type": "text", "part": {"type": "text", "text": "opencode ok"}})
        return 0, ev + "\n", ""

    monkeypatch.setattr("iron_jarvis.providers.opencode.binary", lambda _w: "opencode")
    oc_adapter = opencode_cli.OpencodeCliAdapter(
        model="ollama/qwen2.5:7b",
        runner=_oc_runner,
        allowed=lambda: ["ollama/qwen2.5:7b"],
    )
    oc_resp = await oc_adapter.complete(
        system="", messages=[LLMMessage("user", "hi")], tools=[]
    )
    assert oc_resp.text == "opencode ok"
    assert len(oc_captured) == 1
    _assert_scrubbed(oc_captured[0])


# =========================================================================== #
# 3. C5-B3 (P0): Email sender_proof spoofing bypass & duplicate From headers
# =========================================================================== #


def _build_email(from_headers: list[str], auth_header: str | None = None, body: str = "run it"):
    import email

    lines: list[str] = []
    if auth_header is not None:
        lines.append(f"Authentication-Results: {auth_header}")
    for fh in from_headers:
        lines.append(f"From: {fh}")
    lines.append("To: jarvis@example.com")
    lines.append("Subject: approve")
    lines.append("")
    lines.append(body)
    return email.message_from_bytes("\r\n".join(lines).encode("utf-8"))


def test_c5_b3_auth_results_blocks_quoted_semicolon_nested_comment_and_missing_header_from():
    # 1. Quoted local-part containing "; dmarc=pass"
    em_quoted = _build_email(
        ["boss@acme.com"],
        'mx.example.com; spf=fail smtp.mailfrom="a; dmarc=pass"@evil.com; dmarc=fail header.from=acme.com',
    )
    assert chmod.sender_proof(em_quoted, "boss@acme.com")[0] is False
    parsed = chmod._auth_results(em_quoted["Authentication-Results"])
    assert not any(m == "dmarc" and r == "pass" for m, r, _ in parsed)

    # 2. Escaped quote inside quoted local-part
    em_esc_quote = _build_email(
        ["boss@acme.com"],
        r'mx.example.com; spf=fail smtp.mailfrom="a\"; dmarc=pass"@evil.com; dmarc=fail header.from=acme.com',
    )
    assert chmod.sender_proof(em_esc_quote, "boss@acme.com")[0] is False

    # 3. Nested comment containing "; dmarc=pass"
    em_nested = _build_email(
        ["boss@acme.com"],
        "mx.example.com; (outer (inner); dmarc=pass); dmarc=fail header.from=acme.com",
    )
    assert chmod.sender_proof(em_nested, "boss@acme.com")[0] is False

    # 4. Escaped paren inside nested comment
    em_esc_paren = _build_email(
        ["boss@acme.com"],
        r"mx.example.com; (outer (inner \); dmarc=pass)); dmarc=fail header.from=acme.com",
    )
    assert chmod.sender_proof(em_esc_paren, "boss@acme.com")[0] is False

    # 5. Bare dmarc=pass without header.from (both alone and with dmarc=fail)
    em_bare_dmarc = _build_email(["boss@acme.com"], "mx.example.com; dmarc=pass")
    assert chmod.sender_proof(em_bare_dmarc, "boss@acme.com")[0] is False

    em_conflict_dmarc = _build_email(
        ["boss@acme.com"],
        "mx.example.com; dmarc=pass header.from=acme.com; dmarc=fail header.from=acme.com",
    )
    assert chmod.sender_proof(em_conflict_dmarc, "boss@acme.com")[0] is False

    # 6. Legitimate nested comment + explicit aligned header.from still passes
    em_legit = _build_email(
        ["Boss <boss@acme.com>"],
        "mx.example.com; dmarc=pass (p=REJECT (verified)) header.from=acme.com",
    )
    assert chmod.sender_proof(em_legit, "boss@acme.com") == (True, "dmarc")

    # 7. Adversarial quote-boundary & duplicate-property spoofing bypasses (RFC 8601 §2.2)
    spoof_headers = [
        'mx.ex.com; dkim=pass header.d=evil.com reason="ok header.d=acme.com "',
        'mx.ex.com; dmarc=pass header.from=evil.com reason="ok header.from=acme.com "',
        'mx.ex.com; dmarc=pass reason="ok header.from=acme.com "',
        'mx.ex.com; spf=pass smtp.mailfrom=evil.com reason="ok smtp.mailfrom=acme.com "',
        'mx.ex.com; dmarc=pass header.from=evil.com x.y=a"b header.from=acme.com "',
        'mx.ex.com; dmarc=pass header.from=evil.com reason="unclosed header.from=acme.com',
        r'mx.ex.com; dmarc=pass reason="escaped \" header.from=acme.com"',
        "mx.ex.com; dmarc=pass header.from=evil.com header.from=acme.com",
        "mx.ex.com; dkim=pass header.d=evil.com header.d=acme.com header.i=@acme.com",
        "mx.ex.com; spf=pass smtp.mailfrom=evil.com smtp.mailfrom=acme.com",
    ]
    for hdr in spoof_headers:
        em_spoof = _build_email(["boss@acme.com"], hdr)
        assert chmod.sender_proof(em_spoof, "boss@acme.com")[0] is False, f"spoof passed: {hdr}"

    # Quoted local-part with legitimate aligned domain still passes.
    em_quoted_ok = _build_email(
        ["boss@acme.com"],
        'mx.ex.com; spf=pass smtp.mailfrom="a; b"@acme.com',
    )
    assert chmod.sender_proof(em_quoted_ok, "boss@acme.com") == (True, "spf")


def test_c5_b3_email_poll_and_sender_proof_reject_duplicate_and_multi_address_from(monkeypatch):
    class _SingleIMAP:
        def __init__(self, raw: bytes) -> None:
            self.raw = raw

        def login(self, *_a):
            return "OK", [b""]

        def select(self, *_a):
            return "OK", [b"1"]

        def uid(self, cmd, *_a):
            if cmd.upper() == "SEARCH":
                return "OK", [b"7"]
            return "OK", [(b"7 (UID 7 RFC822 {1}", self.raw), b")"]

        def logout(self):
            return "BYE", [b""]

    def _poll_raw(em: EmailMessage):
        monkeypatch.setattr(chmod, "_imap_connect", lambda h, p: _SingleIMAP(em.as_bytes()))
        ch = EmailChannel(
            {
                "imap_host": "imap.example.com",
                "username": "jarvis@example.com",
                "password_secret": "imap_pw",
                "inbound_enabled": True,
                "allowed_senders": ["boss@acme.com"],
            },
            secret_resolver=lambda name: "pw" if name == "imap_pw" else None,
        )
        msgs, next_off = ch.poll(1)  # C9-B9: offset=0 seeds high-water UID; start at 1 to read UID 7
        return ch, msgs, next_off

    # Case A: Duplicate From headers (boss@acme.com + attacker@evil.com)
    em_dup = _build_email(
        ["boss@acme.com", "attacker@evil.com"],
        "mx.example.com; dmarc=pass header.from=acme.com; dkim=pass header.d=acme.com",
    )
    assert chmod.sender_proof(em_dup, "boss@acme.com")[0] is False
    ch, msgs, next_off = _poll_raw(em_dup)
    assert next_off == 8
    assert len(msgs) == 1
    assert msgs[0].raw["sender_verified"] is False
    assert ch.is_authorized(msgs[0].sender_id) is False
    assert msgs[0].files == []
    assert ch.unverified_note and "multiple From" in ch.unverified_note

    # Case B: Single From header with multiple comma-separated addresses
    em_multi = _build_email(
        ["boss@acme.com, attacker@evil.com"],
        "mx.example.com; dmarc=pass header.from=acme.com",
    )
    assert chmod.sender_proof(em_multi, "boss@acme.com")[0] is False
    ch2, msgs2, next_off2 = _poll_raw(em_multi)
    assert next_off2 == 8
    assert msgs2[0].raw["sender_verified"] is False
    assert ch2.is_authorized(msgs2[0].sender_id) is False

    # Case C: Valid single From header still authorizes cleanly
    em_ok = _build_email(
        ["Boss <boss@acme.com>"],
        "mx.example.com; dmarc=pass header.from=acme.com",
    )
    ch3, msgs3, _ = _poll_raw(em_ok)
    assert msgs3[0].raw["sender_verified"] is True
    assert ch3.is_authorized(msgs3[0].sender_id) is True


# =========================================================================== #
# 4. C5-B4 (P1): Corrupt JSON fail-closed in egress & Scheduler.update_task
# =========================================================================== #


def test_c5_b4_set_thread_local_only_fails_closed_on_corrupt_and_non_dict_setup_json(tmp_path):
    engine = make_engine(tmp_path / "c5_b4_egress.db")
    init_db(engine)

    corrupt_raw = '{"local_only": true, "local_only_holds": ["m365"]'
    non_dict_raw = '["local_only"]'
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id="t_corrupt", title="corrupt", setup_json=corrupt_raw))
        db.add(ChatThreadRecord(id="t_list", title="list", setup_json=non_dict_raw))
        db.add(ChatThreadRecord(id="t_empty", title="empty", setup_json=""))
        db.commit()

    # Corrupt JSON: both False and True return None and leave setup_json untouched.
    assert egress.set_thread_local_only(engine, "t_corrupt", False) is None
    assert egress.set_thread_local_only(engine, "t_corrupt", True) is None
    assert egress.set_thread_local_only(engine, "t_list", False) is None
    with session_scope(engine) as db:
        assert db.get(ChatThreadRecord, "t_corrupt").setup_json == corrupt_raw
        assert db.get(ChatThreadRecord, "t_list").setup_json == non_dict_raw

    # Empty setup_json still toggles cleanly.
    assert egress.set_thread_local_only(engine, "t_empty", True) is True
    assert egress.set_thread_local_only(engine, "t_empty", False) is False


def test_c5_b4_scheduler_update_task_raises_on_corrupt_payload_json(tmp_path):
    engine = make_engine(tmp_path / "c5_b4_sched.db")
    init_db(engine)
    sched = Scheduler(engine, run_callback=lambda _rec: None)

    corrupt_payload = '{"local_only": true, "mode": "rehearse_first", "task": "tax check"'
    non_dict_payload = '["not-a-dict"]'
    valid_payload = json.dumps({"local_only": True, "mode": "rehearse_first", "task": "old"})

    with session_scope(engine) as db:
        db.add(ScheduledTaskRecord(
            name="corrupt_job", trigger_type="cron", cron="0 9 * * *",
            kind="task", payload_json=corrupt_payload, enabled=True,
        ))
        db.add(ScheduledTaskRecord(
            name="list_job", trigger_type="cron", cron="0 9 * * *",
            kind="task", payload_json=non_dict_payload, enabled=True,
        ))
        db.add(ScheduledTaskRecord(
            name="valid_job", trigger_type="cron", cron="0 9 * * *",
            kind="task", payload_json=valid_payload, enabled=True,
        ))
        db.commit()

    with pytest.raises(ValueError, match="corrupt payload_json"):
        sched.update_task("corrupt_job", payload={"task": "edited"})
    with pytest.raises(ValueError, match="non-object payload_json"):
        sched.update_task("list_job", payload={"task": "edited"})

    # Corrupt rows remain untouched in DB.
    with session_scope(engine) as db:
        from sqlmodel import select

        c_rec = db.exec(select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == "corrupt_job")).first()
        l_rec = db.exec(select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == "list_job")).first()
        assert c_rec.payload_json == corrupt_payload
        assert l_rec.payload_json == non_dict_payload

    # Valid row preserves local_only and mode on edit.
    updated = sched.update_task("valid_job", payload={"task": "new task", "local_only": False, "mode": "live"})
    saved = json.loads(updated.payload_json)
    assert saved["task"] == "new task"
    assert saved["local_only"] is True
    assert saved["mode"] == "rehearse_first"


# =========================================================================== #
# 5. C5-B5 (P1): OAuth refresh races with disconnect() and complete_oauth()
# =========================================================================== #


def test_c5_b5_oauth_refresh_races_disconnect_and_reconnect(tmp_path):
    expired_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()

    # --- Race 1: disconnect() during in-flight refresh success ---
    engine1 = make_engine(tmp_path / "c5_b5_r1.db")
    init_db(engine1)
    secrets1 = _MemSecrets()
    secrets1.set_oauth("google_oauth", {
        "access_token": "A1_OLD", "refresh_token": "R1_OLD", "expires_at": expired_at,
    })
    in_refresh = threading.Event()
    allow_finish = threading.Event()

    class _Race1Http:
        def post(self, *_a, **_kw):
            in_refresh.set()
            assert allow_finish.wait(timeout=5)
            return _FakeResp(200, {"access_token": "A2_STALE_REFRESH", "refresh_token": "R2_STALE", "expires_in": 3600})

    reg1 = ConnectionRegistry(
        engine1, secrets1,
        http_factory=lambda: _Race1Http(),
        oauth_app=lambda _p: {"client_id": "cid", "client_secret": "csec"},
    )
    reg1._upsert("google", status="connected", account="user@example.com")

    out1: list[Any] = []
    t1 = threading.Thread(target=lambda: out1.append(reg1.credential("google")))
    t1.start()
    assert in_refresh.wait(timeout=5)
    reg1.disconnect("google")
    allow_finish.set()
    t1.join(timeout=5)

    assert out1 == [None], f"disconnected refresh must return None, got {out1}"
    assert secrets1.get_oauth("google_oauth") is None, "deleted OAuth secret was resurrected!"
    assert reg1._get_record("google").status == "disconnected"

    # --- Race 2: disconnect() during in-flight 400 invalid_grant ---
    engine2 = make_engine(tmp_path / "c5_b5_r2.db")
    init_db(engine2)
    secrets2 = _MemSecrets()
    secrets2.set_oauth("google_oauth", {
        "access_token": "A1_OLD", "refresh_token": "R1_OLD", "expires_at": expired_at,
    })
    in_fail = threading.Event()
    allow_fail = threading.Event()

    class _Race2Http:
        def post(self, *_a, **_kw):
            in_fail.set()
            assert allow_fail.wait(timeout=5)
            return _FakeResp(400, {"error": "invalid_grant"})

    reg2 = ConnectionRegistry(
        engine2, secrets2,
        http_factory=lambda: _Race2Http(),
        oauth_app=lambda _p: {"client_id": "cid", "client_secret": "csec"},
    )
    reg2._upsert("google", status="connected", account="user@example.com")

    out2: list[Any] = []
    t2 = threading.Thread(target=lambda: out2.append(reg2.credential("google")))
    t2.start()
    assert in_fail.wait(timeout=5)
    reg2.disconnect("google")
    allow_fail.set()
    t2.join(timeout=5)

    assert out2 == [None]
    assert secrets2.get_oauth("google_oauth") is None
    assert reg2._get_record("google").status == "disconnected", "disconnect overwritten back to needs_auth!"

    # --- Race 3: complete_oauth() reconnect during in-flight refresh success ---
    engine3 = make_engine(tmp_path / "c5_b5_r3.db")
    init_db(engine3)
    secrets3 = _MemSecrets()
    secrets3.set_oauth("google_oauth", {
        "access_token": "A1_OLD", "refresh_token": "R1_OLD", "expires_at": expired_at,
    })
    in_r3 = threading.Event()
    allow_r3 = threading.Event()

    class _Race3Http:
        def post(self, url, data=None, **_kw):
            grant = (data or {}).get("grant_type")
            if grant == "refresh_token":
                in_r3.set()
                assert allow_r3.wait(timeout=5)
                return _FakeResp(200, {
                    "access_token": "A_STALE_OLD_SESSION",
                    "refresh_token": "R_STALE_OLD_SESSION",
                    "expires_in": 3600,
                })
            # authorization_code exchange from complete_oauth()
            return _FakeResp(200, {
                "access_token": "A_FRESH_RECONNECT",
                "refresh_token": "R_FRESH_RECONNECT",
                "expires_in": 3600,
                "email": "user@example.com",
            })

    reg3 = ConnectionRegistry(
        engine3, secrets3,
        http_factory=lambda: _Race3Http(),
        oauth_app=lambda _p: {
            "client_id": "cid",
            "client_secret": "csec",
            "redirect_uri": "http://localhost:8787/oauth/google/callback",
        },
    )
    reg3._upsert("google", status="connected", account="user@example.com")

    out3: list[Any] = []
    t3 = threading.Thread(target=lambda: out3.append(reg3.credential("google")))
    t3.start()
    assert in_r3.wait(timeout=5)
    started = reg3.start_oauth("google")
    reg3.complete_oauth("google", code="auth-code-123", state=started["state"])
    allow_r3.set()
    t3.join(timeout=5)

    assert out3 == ["A_FRESH_RECONNECT"], f"expected fresh reconnect token, got {out3}"
    stored3 = secrets3.get_oauth("google_oauth")
    assert stored3 is not None
    assert stored3["access_token"] == "A_FRESH_RECONNECT"
    assert stored3["refresh_token"] == "R_FRESH_RECONNECT"
    assert reg3._get_record("google").status == "connected"


# =========================================================================== #
# 6. C5-B6 (P1): GrokCliAdapter.stream() narrow fallback (no error replay)
# =========================================================================== #


_GROK_SESSION = {
    "token": "grok-tok-c5-test",
    "base_url": "https://x.test",
    "expires_at": "2999-01-01T00:00:00Z",
    "version": "0.2.82",
}


def _grok_completed_sse(text: str = "hello") -> str:
    ev = {
        "type": "response.completed",
        "response": {
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 5, "output_tokens": 2},
        },
    }
    return f"data: {json.dumps(ev)}\n\n"


@pytest.mark.asyncio
async def test_c5_b6_grok_stream_no_replay_on_http_or_timeout_and_fallback_on_stub_or_empty_200():
    class _StreamCtx:
        def __init__(self, status: int = 200, lines: list[str] | None = None, text: str = "", exc: Exception | None = None):
            self.status_code = status
            self._lines = list(lines or [])
            self.text = text
            self._exc = exc
            self.headers: dict[str, str] = {}

        async def __aenter__(self):
            if self._exc is not None:
                raise self._exc
            return self

        async def __aexit__(self, *_a):
            return False

        async def aread(self):
            return self.text.encode("utf-8")

        def json(self):
            raise ValueError("not json")

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    class _RecordingHttp:
        def __init__(self, stream_ctx, post_resp=None):
            self._stream_ctx = stream_ctx
            self._post_resp = post_resp
            self.stream_calls = 0
            self.post_calls = 0

        def stream(self, method, url, *, headers=None, json=None):
            self.stream_calls += 1
            return self._stream_ctx

        async def post(self, url, *, headers=None, json=None):
            self.post_calls += 1
            return self._post_resp

    # 1. HTTP 404 model gone: raised honestly after 1 stream hit, 0 post hits.
    http_404 = _RecordingHttp(_StreamCtx(status=404, text='{"error":"The model grok-missing does not exist"}'))
    adapter_404 = GrokCliAdapter(model="grok-missing", http=http_404, session_provider=lambda: dict(_GROK_SESSION))
    with pytest.raises(ProviderError) as ei_404:
        async for _ in adapter_404.stream(system="", messages=[LLMMessage("user", "hi")], tools=[]):
            pass
    assert ei_404.value.status_code == 404
    assert http_404.stream_calls == 1 and http_404.post_calls == 0

    # 2. httpx.ReadTimeout: raised honestly after 1 stream hit, 0 post hits.
    http_to = _RecordingHttp(_StreamCtx(exc=httpx.ReadTimeout("timed out")))
    adapter_to = GrokCliAdapter(model="grok-4", http=http_to, session_provider=lambda: dict(_GROK_SESSION))
    with pytest.raises(httpx.ReadTimeout):
        async for _ in adapter_to.stream(system="", messages=[LLMMessage("user", "hi")], tools=[]):
            pass
    assert http_to.stream_calls == 1 and http_to.post_calls == 0

    # 3. HTTP 500: raised honestly after 1 stream hit, 0 post hits.
    http_500 = _RecordingHttp(_StreamCtx(status=500, text="upstream boom"))
    adapter_500 = GrokCliAdapter(model="grok-4", http=http_500, session_provider=lambda: dict(_GROK_SESSION))
    with pytest.raises(ProviderError) as ei_500:
        async for _ in adapter_500.stream(system="", messages=[LLMMessage("user", "hi")], tools=[]):
            pass
    assert ei_500.value.status_code == 500
    assert http_500.stream_calls == 1 and http_500.post_calls == 0

    # 4. Stub transport lacking .stream (AttributeError) -> falls back to complete().
    class _PostOnlyStub:
        def __init__(self):
            self.post_calls = 0

        async def post(self, url, *, headers=None, json=None):
            self.post_calls += 1
            return types.SimpleNamespace(status_code=200, text=_grok_completed_sse("stub ok"), headers={})

    stub = _PostOnlyStub()
    adapter_stub = GrokCliAdapter(model="grok-4", http=stub, session_provider=lambda: dict(_GROK_SESSION))
    frames = [f async for f in adapter_stub.stream(system="", messages=[LLMMessage("user", "hi")], tools=[])]
    assert stub.post_calls == 1
    assert frames[-1]["response"].text == "stub ok"

    # 5. Empty-body 200 SSE -> falls back cleanly to complete().
    http_empty = _RecordingHttp(
        _StreamCtx(status=200, lines=[]),
        post_resp=types.SimpleNamespace(status_code=200, text=_grok_completed_sse("empty fallback ok"), headers={}),
    )
    adapter_empty = GrokCliAdapter(model="grok-4", http=http_empty, session_provider=lambda: dict(_GROK_SESSION))
    frames_empty = [f async for f in adapter_empty.stream(system="", messages=[LLMMessage("user", "hi")], tools=[])]
    assert http_empty.stream_calls == 1 and http_empty.post_calls == 1
    assert frames_empty[-1]["response"].text == "empty fallback ok"

    # 6. Non-empty 200 SSE missing response.completed -> raises RuntimeError without replaying.
    http_trunc = _RecordingHttp(_StreamCtx(status=200, lines=['data: {"type":"response.created","response":{}}']))
    adapter_trunc = GrokCliAdapter(model="grok-4", http=http_trunc, session_provider=lambda: dict(_GROK_SESSION))
    with pytest.raises(RuntimeError, match="response.completed"):
        async for _ in adapter_trunc.stream(system="", messages=[LLMMessage("user", "hi")], tools=[]):
            pass
    assert http_trunc.stream_calls == 1 and http_trunc.post_calls == 0


# =========================================================================== #
# 7. C5-B7 (P1): AnthropicFleetAdapter per-event-loop AsyncClient scoping
# =========================================================================== #


def test_c5_b7_anthropic_fleet_adapter_replaces_client_across_closed_event_loops():
    payload = json.dumps({
        "id": "msg_c5",
        "type": "message",
        "role": "assistant",
        "model": "claude-local-1",
        "content": [{"type": "text", "text": "hello"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 5, "output_tokens": 2},
    }).encode("utf-8")

    class _KeepAliveHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_a):
            pass

    class _ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    srv = _ThreadedServer(("127.0.0.1", 0), _KeepAliveHandler)
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    try:
        node = FleetNode(
            id="local-anth",
            label="Local Anth",
            base_url=f"http://127.0.0.1:{port}",
            source="user",
            routable=True,
            default_model="claude-local-1",
            protocol="anthropic",
        )
        adapter = AnthropicFleetAdapter(node=node)

        async def _call_once():
            c1 = adapter._client()
            c2 = adapter._client()
            assert c1 is c2  # reused within the same loop
            resp = await adapter.complete(
                system="", messages=[LLMMessage("user", "hi")], tools=[]
            )
            return resp.text, id(c1)

        text1, cid1 = asyncio.run(_call_once())
        text2, cid2 = asyncio.run(_call_once())

        assert text1 == "hello"
        assert text2 == "hello"
        assert cid1 != cid2  # fresh AsyncClient created on loop 2; no Event loop is closed
        assert len(adapter._loop_clients) == 1  # closed loop 1 pruned
    finally:
        srv.shutdown()
        srv.server_close()


# =========================================================================== #
# 8. C5-B8 (P1): ModelRouter._resolve and _resolve_auto pass model into _stays()
# =========================================================================== #


class _StubLocalAdapter(LLMAdapter):
    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        self._endpoint = "http://127.0.0.1:11434"
        self.calls: list[str] = []

    async def complete(self, *, system, messages, tools, **_kw) -> LLMResponse:
        self.calls.append(self.model)
        return LLMResponse(text=f"answered by {self.provider}:{self.model}", tool_calls=[], usage={})


@pytest.mark.asyncio
async def test_c5_b8_resolve_and_resolve_auto_pass_candidate_model_to_stays():
    mgr = ProviderManager(default_model="qwen2.5:7b")
    mgr._endpoints = {"ollama": "http://127.0.0.1:11434"}  # type: ignore[attr-defined]
    mgr.available = lambda p: p == "ollama"  # type: ignore[method-assign]
    mgr.default_model_for = lambda p: "qwen2.5:7b"  # type: ignore[method-assign]
    mgr.get = lambda p, m=None: _StubLocalAdapter(p, m or "qwen2.5:7b")  # type: ignore[method-assign]

    # Sanity check: _stays distinguishes local vs :cloud Ollama model
    router_oracle = ModelRouter(
        mgr,
        "ollama",
        EventBus(),
        local_oracle=lambda _tc: ("ollama", "deepseek-v3.1:671b-cloud"),
    )
    assert router_oracle._stays("ollama", "qwen2.5:7b") is True
    assert router_oracle._stays("ollama", "deepseek-v3.1:671b-cloud") is False

    # 1. _resolve under LOCAL_ONLY rejects :cloud oracle pick and falls through to local default
    with egress.local_only_scope(True):
        adapter, prov, downgraded = router_oracle._resolve(None, None, "general")
        assert downgraded is False
        assert prov == "ollama"
        assert adapter.model == "qwen2.5:7b"
        assert router_oracle._resolve_reason != "local-oracle"

    # When oracle picks a truly local model, it IS accepted under LOCAL_ONLY.
    router_local_oracle = ModelRouter(
        mgr,
        "ollama",
        EventBus(),
        local_oracle=lambda _tc: ("ollama", "qwen2.5:7b"),
    )
    with egress.local_only_scope(True):
        adapter_ok, prov_ok, _ = router_local_oracle._resolve(None, None, "general")
        assert prov_ok == "ollama"
        assert adapter_ok.model == "qwen2.5:7b"
        assert router_local_oracle._resolve_reason == "local-oracle"

    # 2. _resolve_auto under LOCAL_ONLY rejects :cloud decision and falls back to local default
    async def _cloud_auto_route(_system, _messages, _tools, _task_class):
        return {
            "provider": "ollama",
            "model": "deepseek-v3.1:671b-cloud",
            "tier": "strong",
            "classifier": "test",
        }

    router_auto = ModelRouter(
        mgr,
        "auto",
        EventBus(),
        auto_route=_cloud_auto_route,
    )
    with egress.local_only_scope(True):
        adapter_auto, prov_auto, downgraded_auto, info = await router_auto._resolve_auto(
            "", [LLMMessage("user", "hello")], [], "general"
        )
        assert downgraded_auto is False
        assert prov_auto == "ollama"
        assert adapter_auto.model == "qwen2.5:7b"
        assert info is not None and info.get("fallback") is True

    # When auto_route picks a truly local model, it IS accepted directly (not fallback).
    async def _local_auto_route(_system, _messages, _tools, _task_class):
        return {
            "provider": "ollama",
            "model": "qwen2.5:7b",
            "tier": "fast",
            "classifier": "test",
        }

    router_auto_local = ModelRouter(
        mgr,
        "auto",
        EventBus(),
        auto_route=_local_auto_route,
    )
    with egress.local_only_scope(True):
        adapter_ok2, prov_ok2, downgraded_ok2, info2 = await router_auto_local._resolve_auto(
            "", [LLMMessage("user", "hello")], [], "general"
        )
        assert downgraded_ok2 is False
        assert prov_ok2 == "ollama"
        assert adapter_ok2.model == "qwen2.5:7b"
        assert info2 is not None and not info2.get("fallback")


# =========================================================================== #
# 9. C5-B9 (P2): plan_agent_transcript clears stale tool images & image-only tools
# =========================================================================== #


def test_c5_b9_plan_agent_transcript_clears_stale_images_and_trims_image_only_tool_results():
    fake_img = {"data_b64": "AAAA" * 100, "media_type": "image/png"}
    t1 = LLMMessage(role="tool", tool_call_id="c1", name="screenshot", content="captured page", images=[dict(fake_img)])
    t2 = LLMMessage(role="tool", tool_call_id="c2", name="screenshot", content="", images=[dict(fake_img), dict(fake_img)])
    t3 = LLMMessage(role="tool", tool_call_id="c3", name="read_file", content="plain stale text")
    recent1 = LLMMessage(role="tool", tool_call_id="c4", name="screenshot", content="", images=[dict(fake_img)])
    recent2 = LLMMessage(role="tool", tool_call_id="c5", name="read_file", content="latest")

    messages = [
        LLMMessage(role="user", content="Inspect the form."),
        LLMMessage(role="assistant", content="step 1", tool_calls=[ToolCall("c1", "screenshot", {})]),
        t1,
        LLMMessage(role="assistant", content="step 2", tool_calls=[ToolCall("c2", "screenshot", {})]),
        t2,
        LLMMessage(role="assistant", content="step 3", tool_calls=[ToolCall("c3", "read_file", {})]),
        t3,
        LLMMessage(role="assistant", content="step 4", tool_calls=[ToolCall("c4", "screenshot", {})]),
        recent1,
        LLMMessage(role="assistant", content="step 5", tool_calls=[ToolCall("c5", "read_file", {})]),
        recent2,
    ]

    # Window 7,500: raw has 4 images (~8,200+ tokens) > budget, but once the 3 stale
    # images are cleared, only recent1's 1 image (~2,048 tokens) remains — ZERO blocks dropped!
    plan = plan_agent_transcript(messages, window=7_500)
    assert plan.tools_trimmed == 3
    assert plan.dropped_blocks == 0

    by_cid = {m.tool_call_id: m for m in plan.messages if m.role == "tool"}
    # c1 (text + 1 image): images cleared, placeholder notes 1 image omitted
    assert by_cid["c1"].images == []
    assert "1 image omitted" in by_cid["c1"].content
    # c2 (image-only, content=""): trimmed, images cleared, placeholder notes 2 images omitted
    assert by_cid["c2"].images == []
    assert "2 images omitted" in by_cid["c2"].content
    # c3 (text-only): keeps exact historical _TOOL_TRIMMED marker
    assert by_cid["c3"].content == _TOOL_TRIMMED
    assert by_cid["c3"].images == []
    # Recent blocks (c4, c5) are untouched
    assert len(by_cid["c4"].images) == 1
    assert by_cid["c5"].content == "latest"
    # Original transcript objects are NOT mutated in place
    assert len(t1.images) == 1
    assert len(t2.images) == 2


# =========================================================================== #
# 10. C5-B10 (P2): _redact_xlsx scrubs comments, headers/footers, wb.properties + read-back
# =========================================================================== #


def test_c5_b10_redact_xlsx_scrubs_comments_headers_footers_properties_and_verifies_readback(tmp_path):
    src = tmp_path / "client_return.xlsx"
    dst = tmp_path / "client_return.redacted.xlsx"
    ssn = "123-45-6789"

    wb = openpyxl.Workbook()
    wb.properties.creator = f"Prepared by {ssn}"
    wb.properties.description = f"Client SSN {ssn}"
    ws = wb.active
    ws["A1"] = f"Taxpayer {ssn}"
    ws["A1"].comment = Comment(f"Verify {ssn}", f"Reviewer {ssn}")
    ws["A2"] = 123456789  # numeric cell: untouched
    ws["A3"] = "=SUM(1,2)"  # formula cell: untouched
    ws.oddHeader.left.text = f"Header {ssn}"
    ws.oddFooter.right.text = f"Footer {ssn}"
    ws.evenHeader.center.text = f"Even {ssn}"
    wb.save(str(src))

    counts, note = redact_file(src, dst, style="label")
    assert counts == {"ssn": 8}
    assert "comments" in note and "headers/footers" in note and "properties" in note
    assert "formulas" in note and "read-back" in note

    # Verify ZERO occurrences of the SSN remain in ANY XML part of the saved .xlsx zip.
    with zipfile.ZipFile(str(dst)) as zf:
        for info in zf.infolist():
            if info.filename.lower().endswith(".xml"):
                raw = zf.read(info).decode("utf-8", errors="ignore")
                assert ssn not in raw, f"SSN leaked in {info.filename}"

    # Verify numeric & formula cells stayed intact, and comments/headers/properties are redacted.
    out_wb = openpyxl.load_workbook(str(dst))
    out_ws = out_wb.active
    assert "[SSN]" in out_ws["A1"].value
    assert "[SSN]" in out_ws["A1"].comment.text
    assert "[SSN]" in out_ws["A1"].comment.author
    assert out_ws["A2"].value == 123456789
    assert out_ws["A3"].value == "=SUM(1,2)"
    assert "[SSN]" in out_ws.oddHeader.left.text
    assert "[SSN]" in out_ws.oddFooter.right.text
    assert "[SSN]" in out_ws.evenHeader.center.text
    assert "[SSN]" in out_wb.properties.creator
    assert "[SSN]" in out_wb.properties.description

    # Sheet tab names are now redacted (C6-B5) and verified clean on read-back.
    src_tab = tmp_path / "tab_leak.xlsx"
    dst_tab = tmp_path / "tab_leak.redacted.xlsx"
    wb_tab = openpyxl.Workbook()
    ws_tab = wb_tab.active
    ws_tab.title = ssn
    ws_tab["A1"] = f"Taxpayer {ssn}"
    wb_tab.save(str(src_tab))

    tab_counts, tab_note = redact_file(src_tab, dst_tab, style="label")
    assert tab_counts.get("ssn", 0) >= 2 and "read-back" in tab_note
    with zipfile.ZipFile(str(dst_tab)) as zf:
        for info in zf.infolist():
            if info.filename.lower().endswith(".xml"):
                assert ssn not in zf.read(info).decode("utf-8", errors="ignore")

    # External links (xl/externalLinks/externalLink1.xml) are now redacted cleanly (C9-B1),
    # while read-back STILL catches any uneditable XML survivor (e.g. xl/connections.xml) and deletes dst.
    src_ext = tmp_path / "ext_link_scrub.xlsx"
    dst_ext = tmp_path / "ext_link_scrub.redacted.xlsx"
    wb_ext = openpyxl.Workbook()
    wb_ext.active["A1"] = "Clean cell"
    wb_ext.save(str(src_ext))
    with zipfile.ZipFile(str(src_ext), "a") as zf:
        zf.writestr(
            "xl/externalLinks/externalLink1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<externalBook><sheetNames><sheetName val=\"{ssn}\"/></sheetNames></externalBook>"
            "</externalLink>",
        )
    ext_counts, _ = redact_file(src_ext, dst_ext, style="label", only_terms=[ssn])
    assert sum(ext_counts.values()) >= 1
    with zipfile.ZipFile(str(dst_ext)) as zf:
        assert ssn not in zf.read("xl/externalLinks/externalLink1.xml").decode("utf-8")

    src_unedit = tmp_path / "uneditable_leak.xlsx"
    dst_unedit = tmp_path / "uneditable_leak.redacted.xlsx"
    wb_unedit = openpyxl.Workbook()
    wb_unedit.active["A1"] = "Clean cell"
    wb_unedit.save(str(src_unedit))
    with zipfile.ZipFile(str(src_unedit), "a") as zf:
        zf.writestr(
            "xl/connections.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<connections xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<connection id="1" name="{ssn}" type="1"/>'
            "</connections>",
        )
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src_unedit, dst_unedit, style="label", only_terms=[ssn])
    assert not dst_unedit.exists()

    # Excel Table column headers (xl/tables/table1.xml) are scrubbed cleanly alongside header cells.
    from openpyxl.worksheet.table import Table

    src_tbl = tmp_path / "table_book.xlsx"
    dst_tbl = tmp_path / "table_book.redacted.xlsx"
    wb_tbl = openpyxl.Workbook()
    ws_tbl = wb_tbl.active
    ws_tbl["A1"] = ssn
    ws_tbl["A2"] = "value"
    ws_tbl.add_table(Table(displayName="ClientTable", ref="A1:A2"))
    wb_tbl.save(str(src_tbl))

    tbl_counts, tbl_note = redact_file(src_tbl, dst_tbl, style="label")
    assert tbl_counts.get("ssn", 0) >= 2
    assert "read-back" in tbl_note
    with zipfile.ZipFile(str(dst_tbl)) as zf:
        tbl_xml = zf.read("xl/tables/table1.xml").decode("utf-8")
        assert ssn not in tbl_xml
        assert "[SSN]" in tbl_xml

    # Table displayName carrying a confirmed term is now redacted cleanly (C6-B5) and verified gone.
    src_tname = tmp_path / "table_name_leak.xlsx"
    dst_tname = tmp_path / "table_name_leak.redacted.xlsx"
    wb_tname = openpyxl.Workbook()
    ws_tname = wb_tname.active
    ws_tname["A1"] = "Header"
    ws_tname["A2"] = "Row"
    ws_tname.add_table(Table(displayName="SmithTable", ref="A1:A2"))
    wb_tname.save(str(src_tname))
    tname_counts, _ = redact_file(src_tname, dst_tname, style="label", only_terms=["Smith"])
    assert sum(tname_counts.values()) >= 1
    with zipfile.ZipFile(str(dst_tname)) as zf:
        assert "smith" not in zf.read("xl/tables/table1.xml").decode("utf-8").lower()

    # <6-char confirmed term ("Smith") in xl/threadedComments/threadedComment1.xml is now redacted cleanly (C6-B5).
    src_tc = tmp_path / "threaded_comment.xlsx"
    dst_tc = tmp_path / "threaded_comment.redacted.xlsx"
    wb_tc = openpyxl.Workbook()
    wb_tc.active["A1"] = "Clean cell"
    wb_tc.save(str(src_tc))
    with zipfile.ZipFile(str(src_tc), "a") as zf:
        zf.writestr(
            "xl/threadedComments/threadedComment1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ThreadedComments xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments">'
            '<threadedComment ref="A1" id="{1}"><text>Ask Smith</text></threadedComment>'
            "</ThreadedComments>",
        )
    tc_counts, _ = redact_file(src_tc, dst_tc, style="label", only_terms=["Smith"])
    assert sum(tc_counts.values()) >= 1
    with zipfile.ZipFile(str(dst_tc)) as zf:
        assert "smith" not in zf.read("xl/threadedComments/threadedComment1.xml").decode("utf-8").lower()

    # Split-run rich text (<si><r><t>123-</t></r><r><t>45-6789</t></r></si> and
    # <text><r><t>123-</t></r><r><t>45-6789</t></r></text>) caught by _check_xlsx_output read-back.
    for part_name, xml_body in (
        (
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
            "<si><r><t>123-</t></r><r><t>45-6789</t></r></si></sst>",
        ),
        (
            "xl/comments1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<authors><author>Reviewer</author></authors>"
            '<commentList><comment ref="A1" authorId="0">'
            "<text><r><t>123-</t></r><r><t>45-6789</t></r></text>"
            "</comment></commentList></comments>",
        ),
    ):
        split_dst = tmp_path / f"split_{Path(part_name).stem}.xlsx"
        with zipfile.ZipFile(str(split_dst), "w") as zf:
            zf.writestr(part_name, xml_body)
        with pytest.raises(ValueError, match="still in the copy"):
            _check_xlsx_output(split_dst, {ssn: ("ssn", "[SSN]")}, None)
        assert not split_dst.exists()


# =========================================================================== #
# 11. C5-B11 (P2): Channel._post scrubs Telegram/Discord/Slack tokens & URLs
# =========================================================================== #


def test_c5_b11_channel_post_scrubs_tokens_from_http_errors_and_exceptions():
    # 1. Discord webhook 404 echoing request path
    discord_tok = "FAKE_DISCORD_WEBHOOK_TOKEN_C5"
    discord_url = f"https://discord.com/api/webhooks/111/{discord_tok}"
    dc = DiscordChannel(
        {"webhook_url": discord_url},
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=404,
            text=f"Not Found: /api/webhooks/111/{discord_tok}",
        ),
    )
    res_dc = dc.send("hello")
    assert res_dc["ok"] is False
    assert discord_tok not in res_dc["detail"]
    assert "/api/webhooks/***" in res_dc["detail"]

    # 2. Telegram bot token echoed in proxy error & transport exception
    tg_tok = "99999:FAKE_TG_BOT_TOKEN_C5"
    tg_http_err = TelegramChannel(
        {"token_secret": "tg_tok", "chat_id": 42},
        secret_resolver=lambda k: tg_tok if k == "tg_tok" else None,
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=502,
            text=f"Bad Gateway for {url} (token {tg_tok})",
        ),
    )
    res_tg = tg_http_err.send("hello")
    assert res_tg["ok"] is False
    assert tg_tok not in res_tg["detail"]
    assert "FAKE_TG_BOT_TOKEN_C5" not in res_tg["detail"]

    def _boom_post(url, payload):
        raise ConnectionError(f"failed connecting to {url}")

    tg_exc = TelegramChannel(
        {"token_secret": "tg_tok", "chat_id": 42},
        secret_resolver=lambda k: tg_tok if k == "tg_tok" else None,
        http_post=_boom_post,
    )
    res_tg_exc = tg_exc.send("hello")
    assert res_tg_exc["ok"] is False
    assert tg_tok not in res_tg_exc["detail"]
    assert "/bot***/sendMessage" in res_tg_exc["detail"]

    # 3. Slack incoming webhook /services/... echoed by WAF
    slack_tok = "FAKE_SLACK_HOOK_SECRET_C5"
    slack_url = f"https://hooks.slack.com/services/T111/B222/{slack_tok}"
    sc_hook = SlackChannel(
        {"webhook_url": slack_url},
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=403,
            text=f"Blocked /services/T111/B222/{slack_tok}",
        ),
    )
    res_sc_hook = sc_hook.send("hello")
    assert res_sc_hook["ok"] is False
    assert slack_tok not in res_sc_hook["detail"]
    assert "/services/***" in res_sc_hook["detail"]

    # 4. Slack Bot API Authorization Bearer header echoed back
    bearer_tok = "FAKE_SLACK_BEARER_C5"
    sc_bot = SlackChannel(
        {"token_secret": "slack_bot", "channel": "C123"},
        secret_resolver=lambda k: bearer_tok if k == "slack_bot" else None,
        http_post=lambda url, payload, headers: types.SimpleNamespace(
            status_code=401,
            text=f"Unauthorized: {headers['Authorization']}",
        ),
    )
    res_sc_bot = sc_bot.send("hello")
    assert res_sc_bot["ok"] is False
    assert bearer_tok not in res_sc_bot["detail"]

    # 5. Truncated trailing token fragment at 200-char boundary is also scrubbed
    class _DummyChannel(Channel):
        name = "dummy"

        def send(self, message: str, **kw: Any) -> dict[str, Any]:
            return self._post(discord_url, {"text": message})

    prefix = "E" * 188
    dummy = _DummyChannel(
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=500,
            text=prefix + discord_tok,  # interpret_response slices [:200], cutting discord_tok mid-word
        )
    )
    res_trunc = dummy.send("hi")
    assert res_trunc["ok"] is False
    assert "FAKE_DIS" not in res_trunc["detail"]

    # 6. Telegram post-colon secret echoed standalone is scrubbed
    tg_post_only = TelegramChannel(
        {"token_secret": "tg_tok", "chat_id": 42},
        secret_resolver=lambda k: tg_tok if k == "tg_tok" else None,
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=403,
            text="Rejected credential FAKE_TG_BOT_TOKEN_C5",
        ),
    )
    res_tg_post = tg_post_only.send("hi")
    assert res_tg_post["ok"] is False
    assert "FAKE_TG_BOT_TOKEN_C5" not in res_tg_post["detail"]

    # 7. Discord webhook with trailing /messages/<id> path still scrubs segs[1] token standalone
    discord_msg_url = f"https://discord.com/api/webhooks/111/{discord_tok}/messages/999"

    class _DiscordMsgChannel(Channel):
        name = "discord"

        def send(self, message: str, **kw: Any) -> dict[str, Any]:
            return self._post(discord_msg_url, {"content": message})

    dc_msg = _DiscordMsgChannel(
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=400,
            text=f"bad token {discord_tok} on message 999",
        )
    )
    res_dc_msg = dc_msg.send("hi")
    assert res_dc_msg["ok"] is False
    assert discord_tok not in res_dc_msg["detail"]

    # 8. Unrelated /bottom/page path on non-Telegram URL is NOT mangled
    class _PlainChannel(Channel):
        name = "plain"

        def send(self, message: str, **kw: Any) -> dict[str, Any]:
            return self._post("https://example.com/bottom/page", {"text": message})

    plain_ch = _PlainChannel(
        http_post=lambda url, payload: types.SimpleNamespace(
            status_code=404,
            text="Not Found: /bottom/page",
        )
    )
    res_plain = plain_ch.send("hi")
    assert res_plain["ok"] is False
    assert "/bottom/page" in res_plain["detail"]
