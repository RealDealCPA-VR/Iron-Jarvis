"""Cycle 11 Track 11C (`doer-c11-devices`) — Falsifiable regression pins for all
12 verified Track 11C findings (`C11-C1`..`C11-C12`).

Covers:
  1.  C11-C1 (P1): Multi-`@` URL password redaction in `sandbox/native.py`
      (`without_url_credentials` / `build_env`) and `detections/redact.py`
      (`mask`) while preserving username-only non-HTTP URLs
      (`postgres://alice@localhost/app`), `@` in paths/queries, and bare emails.
  2.  C11-C2 (P1): Vendored `desktop/vendor/iron-proxy/iron-proxy.mjs` pure-LF
      + `SOURCE.txt` SHA-256 integrity + live malformed-URL HTTP 400 non-crash.
  3.  C11-C3 (P1): Desktop auto-updater `desktop/main.js` fails closed on
      missing/empty `sha512`, malformed `update-info.json`, and `"unknown"`
      states in `cachedInstallerState`, `cachedInstallerStateAsync`,
      `applyPendingUpdate`, and `verifyPendingUpdateBeforeQuit`.
  4.  C11-C4 (P1): `daemon/routes/terminals.py:_store_snippet` refuses symlinks
      and Windows NTFS junctions in `.ironjarvis` / `.ironjarvis/snippets` /
      `.gitignore` / target, preventing writes outside the workspace or into
      protected directories, and falls back cleanly to `uploads`.
  5.  C11-C5 (P1): `computeruse/tools.py:WebActionTool.execute` re-reads the
      live page and re-verifies URL/allowlist/policy after `_require_approval`
      so redirects during human confirmation cannot hijack clicks or typing.
  6.  C11-C6 (P1): `core/logging.py:RecentErrorsHandler` & `recent_errors()`
      (`GET /diagnostics/errors`) redact URL passwords, Bearer headers, and
      query secrets; `QueryCredentialRedactionFilter` covers `?key=` / `?auth=`,
      scrubs `record.exc_info` / `record.exc_text`, and is attached to app/root
      stderr handlers.
  7.  C11-C7 (P1): `phone/door.py:host_ok` and `own_origin` reject malformed
      IPv6 trailing garbage, invalid ports (`:0`, `:99999`, `:bad`), and
      non-RFC-1123 hostnames (`@`, `/`, whitespace) while keeping valid
      Tailscale IPs, `*.ts.net`, and short names working.
  8.  C11-C8 (P1): `browser/protocol.py:unsupported_page_scheme` and Chrome
      add-on `extensions/chrome/src/background/tabs.ts:unsupportedScheme` block
      `UNSUPPORTED_HOSTS` across explicit ports, queries, fragments, trailing
      dots, and `http://` while allowing lookalike domains.
  9.  C11-C9 (P2): `terminals/backend.py:PipeBackend` spawns with
      `start_new_session=True` on POSIX, tears down its process group once on
      `kill()` (never signalling own pgrp/pid or recycled PIDs), and bounds
      `_queue` RAM with drop-oldest overflow.
  10. C11-C10 (P2): Terminal WebSocket bounds `ws.send_bytes` with
      `_TERMINAL_SEND_TIMEOUT_S` (closing and unsubscribing cleanly on a
      half-open/stalled client), clamps `resize` dimensions (`1..1000` x
      `1..500`), and updates `TerminalSession.cols`/`rows` only after the
      backend resize succeeds.
  11. C11-C11 (P2): `core/jsonish.py` (`first_balanced`, `balanced_spans`,
      `loads_object`) only applies `\\` escapes inside JSON string literals so
      Windows paths (`{C:\\}`) and LaTeX (`\\{foo\\}`) before JSON no longer
      swallow valid objects.
  12. C11-C12 (P2): `core/db.py:make_engine` constructs SQLite URLs via
      `URL.create("sqlite", database=str(path))` so POSIX paths containing `?`
      never truncate `database` or smuggle SQLAlchemy query parameters.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shlex
import shutil
import signal
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import iron_jarvis.browser.protocol as browser_protocol
import iron_jarvis.core.logging as core_logging
import iron_jarvis.daemon.routes.terminals as term_routes
import iron_jarvis.phone.door as phone_door
import iron_jarvis.terminals.backend as term_backend
from iron_jarvis.computeruse.approvals import ApprovalQueue
from iron_jarvis.computeruse.base import Page
from iron_jarvis.computeruse.policy import ComputerUsePolicy
from iron_jarvis.computeruse.tools import CUContext, WebActionTool
from iron_jarvis.core import db as core_db
from iron_jarvis.core import jsonish
from iron_jarvis.daemon.app import create_app
from iron_jarvis.detections import redact
from iron_jarvis.sandbox import native as sandbox_native
from iron_jarvis.terminals.backend import FakeBackend, PipeBackend, PosixPtyBackend, clamp_terminal_size
from iron_jarvis.terminals.session import TerminalSession

REPO_ROOT = Path(__file__).resolve().parents[1]
PROXY_MJS = REPO_ROOT / "desktop" / "vendor" / "iron-proxy" / "iron-proxy.mjs"
PROXY_SOURCE = REPO_ROOT / "desktop" / "vendor" / "iron-proxy" / "SOURCE.txt"
DESKTOP_TEST = REPO_ROOT / "desktop" / "__tests__" / "c11-desktop-security.test.js"

requires_node = pytest.mark.skipif(
    shutil.which("node") is None,
    reason="node binary required for desktop/iron-proxy/tabs.ts pins",
)
_POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="real POSIX filesystem/process-group test runs on Linux/macOS",
)
_WINDOWS_ONLY = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows NTFS junction test runs on Windows",
)

pytestmark = [pytest.mark.timeout(120)]


# =========================================================================== #
# 1. C11-C1 (P1): Multi-@ URL password redaction in native.py & redact.py
# =========================================================================== #


@pytest.mark.parametrize(
    ("raw", "expected_native", "expected_redact", "leaked_pieces"),
    [
        (
            "https://alice:myP@ssw0rd99@api.example.com/v1",
            "https://api.example.com/v1",
            "https://alice:***@api.example.com/v1",
            ("myP", "ssw0rd99"),
        ),
        (
            "postgresql://dbuser:p@ss@word!@db.internal:5432/prod",
            "postgresql://db.internal:5432/prod",
            "postgresql://dbuser:***@db.internal:5432/prod",
            ("p@ss", "word!"),
        ),
        (
            "http://user:a@b@c@proxy.corp:8080/",
            "http://proxy.corp:8080/",
            "http://user:***@proxy.corp:8080/",
            ("a@b", "b@c"),
        ),
        (
            "redis://:d3m0@p@ss@cache.internal:6379/0",
            "redis://cache.internal:6379/0",
            "redis://:***@cache.internal:6379/0",
            ("d3m0", "p@ss"),
        ),
        (
            "postgres://alice@corp.test:p@ss@word@db.internal:5432/app",
            "postgres://db.internal:5432/app",
            "postgres://alice@corp.test:***@db.internal:5432/app",
            ("p@ss", "word"),
        ),
        # RFC 3986 sub-delims: single quote `'` inside single- and multi-`@` passwords
        (
            "postgres://alice:p'ssword@db.internal:5432/app",
            "postgres://db.internal:5432/app",
            "postgres://alice:***@db.internal:5432/app",
            ("p'ssword",),
        ),
        (
            "postgres://alice:p'ss@word@db.internal:5432/app",
            "postgres://db.internal:5432/app",
            "postgres://alice:***@db.internal:5432/app",
            ("p'ss", "word"),
        ),
    ],
)
def test_c11_c1_multi_at_url_passwords_stripped_and_masked(
    raw: str,
    expected_native: str,
    expected_redact: str,
    leaked_pieces: tuple[str, ...],
) -> None:
    stripped = sandbox_native.without_url_credentials(raw)
    assert stripped == expected_native
    masked = redact.mask(raw)
    assert masked == expected_redact
    assert redact.mask(masked) == masked  # idempotent
    for piece in leaked_pieces:
        assert piece not in stripped
        assert piece not in masked

    env = sandbox_native.build_env({"DATABASE_URL": raw})
    assert env["DATABASE_URL"] == expected_native
    for piece in leaked_pieces:
        assert piece not in env["DATABASE_URL"]


def test_c11_c1_preserves_non_http_usernames_path_query_emails_and_json_boundaries() -> None:
    # Single-token HTTP / git+HTTP still stripped (including multi-@ token).
    assert (
        sandbox_native.without_url_credentials("https://tok@en-demo@github.com/o/r.git")
        == "https://github.com/o/r.git"
    )
    assert (
        sandbox_native.without_url_credentials("git+https://demo-tok@github.com/o/r.git")
        == "git+https://github.com/o/r.git"
    )

    # Username-only on non-HTTP scheme MUST be preserved.
    keep_cases = [
        "postgres://alice@localhost/app",
        "postgres://alice@localhost:5432/app",
        "https://example.com/users/alice@example.com?email=a@b",
        "https://example.com:8080/u/a@b?e=c@d#f@g",
        "alice@example.com",
    ]
    for text_val in keep_cases:
        assert sandbox_native.without_url_credentials(text_val) == text_val
        assert redact.mask(text_val) == text_val
    assert (
        sandbox_native.without_url_credentials("https://example.com:8080?email=alice@example.com")
        == "https://example.com:8080?email=alice@example.com"
    )

    # Compact JSON adjacent to an email must not swallow past the quote.
    json_line = '{"url":"https://alice:myP@ss@api.example.com/v1","email":"bob@example.com"}'
    assert (
        sandbox_native.without_url_credentials(json_line)
        == '{"url":"https://api.example.com/v1","email":"bob@example.com"}'
    )
    assert (
        redact.mask(json_line)
        == '{"url":"https://alice:***@api.example.com/v1","email":"bob@example.com"}'
    )


# =========================================================================== #
# 2 & 3. C11-C2 & C11-C3: Iron-Proxy bundle + Desktop Updater Node Suite
# =========================================================================== #


def test_c11_c2_vendored_iron_proxy_pure_lf_and_source_sha() -> None:
    raw = PROXY_MJS.read_bytes()
    assert b"\r\n" not in raw, "iron-proxy.mjs must remain pure LF (0 CRLF)"
    sha = hashlib.sha256(raw).hexdigest()
    source_text = PROXY_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert f"sha256: {sha}" in source_text


@requires_node
def test_c11_c2_c3_c8_desktop_node_security_suite_passes() -> None:
    proc = subprocess.run(
        ["node", "--test", str(DESKTOP_TEST)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"node --test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


# =========================================================================== #
# 4. C11-C4 (P1): Symlink / NTFS-junction escape blocked in _store_snippet
# =========================================================================== #


def test_c11_c4_store_snippet_blocks_symlink_and_junction_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    uploads = tmp_path / "uploads"
    repo.mkdir()
    outside.mkdir()

    # 1. Real POSIX symlink (and Windows if Developer Mode allows).
    link_dir = repo / ".ironjarvis"
    symlink_created = False
    try:
        link_dir.symlink_to(outside, target_is_directory=True)
        symlink_created = True
    except OSError:
        symlink_created = False

    if symlink_created:
        target, where, note = term_routes._store_snippet(str(repo), uploads, "clip.png", b"demo-bytes")
        assert where == "uploads"
        assert target.parent == uploads
        assert target.read_bytes() == b"demo-bytes"
        assert note and " — " not in note and " – " not in note
        assert list(outside.iterdir()) == [], "nothing may be written outside workspace via symlink"
        link_dir.unlink()

    # 2. Platform-independent guard check: mocked _is_link_or_junction on
    #    `.ironjarvis`, `.ironjarvis/snippets`, and `.gitignore`.
    for bad_rel in (".ironjarvis", os.path.join(".ironjarvis", "snippets"), os.path.join(".ironjarvis", ".gitignore")):
        sub_repo = tmp_path / f"repo_{abs(hash(bad_rel))}"
        sub_repo.mkdir(exist_ok=True)
        bad_path = sub_repo / bad_rel
        orig_check = term_routes._is_link_or_junction

        def _fake_link(p: Path, *, _target: Path = bad_path) -> bool:
            if p == _target:
                return True
            return orig_check(p)

        monkeypatch.setattr(term_routes, "_is_link_or_junction", _fake_link)
        target, where, note = term_routes._store_snippet(str(sub_repo), uploads, f"n_{abs(hash(bad_rel))}.png", b"abc")
        assert where == "uploads", (bad_rel, target, note)
        assert target.parent == uploads
        assert note and " — " not in note and " – " not in note
        monkeypatch.undo()

    # 3. Traversal / non-basename `name` must fail closed before writing anywhere.
    for bad_name in ("", ".", "..", "../../escape.png", "..\\..\\escape.png", "sub/file.png", "a\x00b.png"):
        with pytest.raises(ValueError, match="unsafe snippet"):
            term_routes._store_snippet(str(repo), uploads, bad_name, b"escape-bytes")
    assert not (repo / "escape.png").exists()
    assert not (tmp_path / "escape.png").exists()

    # 4. Positive control: normal clean repo still stores in pane folder with .gitignore.
    clean_repo = tmp_path / "clean_repo"
    clean_repo.mkdir()
    target, where, note = term_routes._store_snippet(str(clean_repo), uploads, "ok.png", b"png-data")
    assert where == "pane"
    assert note == ""
    assert target == clean_repo / ".ironjarvis" / "snippets" / "ok.png"
    assert target.read_bytes() == b"png-data"
    assert (clean_repo / ".ironjarvis" / ".gitignore").read_text(encoding="utf-8") == "*\n"


@_WINDOWS_ONLY
def test_c11_c4_store_snippet_blocks_real_windows_ntfs_junction(tmp_path: Path) -> None:
    repo = tmp_path / "repo_junc"
    outside = tmp_path / "outside_target"
    uploads = tmp_path / "uploads_junc"
    repo.mkdir()
    outside.mkdir()

    junc = repo / ".ironjarvis"
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junc), str(outside)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    try:
        target, where, note = term_routes._store_snippet(str(repo), uploads, "note.txt", b"hello from snippet")
        assert where == "uploads"
        assert target.parent == uploads
        assert target.read_bytes() == b"hello from snippet"
        assert note and " — " not in note and " – " not in note
        assert list(outside.iterdir()) == [], "NTFS junction must never write .gitignore or snippet outside repo"
    finally:
        # Remove junction without deleting outside target
        subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True, timeout=10, check=False)


# =========================================================================== #
# 5. C11-C5 (P1): Post-approval URL / policy TOCTOU guard in WebActionTool
# =========================================================================== #


class _RedirectingBrowser:
    def __init__(self, url: str) -> None:
        self.url = url
        self.actions: list[tuple[Any, ...]] = []
        self.navigated: list[str] = []

    async def read(self) -> Page:
        return Page(url=self.url, text="page body", a11y_tree=[])

    async def navigate(self, url: str) -> Page:
        self.navigated.append(url)
        self.url = url
        return await self.read()

    async def type(self, selector: Any, value: str) -> Page:
        self.actions.append(("type", self.url, selector, value))
        return await self.read()

    async def click(self, selector: Any, fallback: bool = False) -> Page:
        self.actions.append(("click", self.url, selector, fallback))
        return await self.read()

    async def screenshot(self) -> bytes:
        return b""


class _MinimalCtx:
    workspace = None
    session_id = "s-c11-c5"
    agent_run_id = "r-c11-c5"


@pytest.mark.asyncio
async def test_c11_c5_web_action_aborts_on_redirect_during_approval(tmp_path: Path) -> None:
    engine = core_db.make_engine(tmp_path / "cu.db")
    core_db.init_db(engine)
    try:
        # Case 1: Redirect to off-allowlist host during approval wait
        browser1 = _RedirectingBrowser("https://example.com/login")

        async def _approve_and_redirect_off(_req: Any) -> bool:
            browser1.url = "https://untrusted-bank.example/transfer"
            return True

        policy1 = ComputerUsePolicy(
            enabled=True,
            domain_allowlist=["example.com"],
            action_allowlist=["navigate", "read", "click", "type"],
        )
        cu1 = CUContext(policy1, browser1, ApprovalQueue(engine), approval_resolver=_approve_and_redirect_off)
        res1 = await WebActionTool(cu1).execute(
            {"kind": "type", "name": "password", "value": "demo-typed-input"},
            _MinimalCtx(),  # type: ignore[arg-type]
        )
        assert res1.ok is False
        assert browser1.actions == [], "must never type onto redirected off-allowlist page"
        assert "about:blank" in browser1.navigated

        # Case 2: Redirect to different path on the SAME allowlisted host during approval wait
        browser2 = _RedirectingBrowser("https://example.com/settings")

        async def _approve_and_redirect_same_host(_req: Any) -> bool:
            browser2.url = "https://example.com/delete-account"
            return True

        cu2 = CUContext(policy1, browser2, ApprovalQueue(engine), approval_resolver=_approve_and_redirect_same_host)
        res2 = await WebActionTool(cu2).execute(
            {"kind": "type", "name": "password", "value": "demo-typed-input"},
            _MinimalCtx(),  # type: ignore[arg-type]
        )
        assert res2.ok is False
        assert "changed while waiting for approval" in (res2.error or "")
        assert browser2.actions == [], "must never act when URL changed during approval"

        # Case 3: Same URL, but policy switches to denied on post-approval re-check
        browser3 = _RedirectingBrowser("https://example.com/form")
        check_calls = {"n": 0}

        class _FlippingPolicy:
            enabled = True
            domain_allowlist = ["example.com"]

            def domain_allowed(self, url: str) -> bool:
                return "example.com" in url

            def check(self, _action: Any, _page: Any) -> Any:
                check_calls["n"] += 1
                if check_calls["n"] == 1:
                    return types.SimpleNamespace(allowed=True, requires_approval=True, reason="sensitive")
                return types.SimpleNamespace(allowed=False, requires_approval=False, reason="blocked now")

        async def _approve_only(_req: Any) -> bool:
            return True

        cu3 = CUContext(
            _FlippingPolicy(),  # type: ignore[arg-type]
            browser3,
            ApprovalQueue(engine),
            approval_resolver=_approve_only,
        )
        res3 = await WebActionTool(cu3).execute(
            {"kind": "click", "text": "Submit"},
            _MinimalCtx(),  # type: ignore[arg-type]
        )
        assert res3.ok is False
        assert "policy denied" in (res3.error or "")
        assert browser3.actions == []

        # Case 4 (control): Same URL + policy stays allowed -> action executes
        browser4 = _RedirectingBrowser("https://example.com/login")
        cu4 = CUContext(policy1, browser4, ApprovalQueue(engine), approval_resolver=_approve_only)
        res4 = await WebActionTool(cu4).execute(
            {"kind": "type", "name": "password", "value": "demo-typed-input"},
            _MinimalCtx(),  # type: ignore[arg-type]
        )
        assert res4.ok is True, res4.error
        assert len(browser4.actions) == 1 and browser4.actions[0][0] == "type"

        # Case 5: Minimal decision test double without `requires_approval` attribute
        browser5 = _RedirectingBrowser("https://example.com/ok")

        class _MinimalDecisionPolicy:
            enabled = True
            domain_allowlist = ["example.com"]

            def domain_allowed(self, url: str) -> bool:
                return "example.com" in url

            def check(self, _action: Any, _page: Any) -> Any:
                return types.SimpleNamespace(allowed=True, reason="ok")

        cu5 = CUContext(_MinimalDecisionPolicy(), browser5, ApprovalQueue(engine))  # type: ignore[arg-type]
        res5 = await WebActionTool(cu5).execute(
            {"kind": "click", "text": "Go"},
            _MinimalCtx(),  # type: ignore[arg-type]
        )
        assert res5.ok is True
        assert len(browser5.actions) == 1
    finally:
        engine.dispose()


# =========================================================================== #
# 6. C11-C6 (P1): Redacted RecentErrorsHandler + QueryCredentialRedactionFilter
# =========================================================================== #


def test_c11_c6_recent_errors_and_query_filter_redact_all_secrets(tmp_path: Path) -> None:
    core_logging.configure_logging()
    core_logging._RECENT_ERRORS.clear()

    # 1. Emit exception record carrying URL userinfo, Bearer header, and ?token/?key/?api_key/?auth
    try:
        raise RuntimeError(
            "Authorization: Bearer demo-bearer-789 at "
            "https://u:myP@ss-demo@host.example/?api_key=demo-ak-321&auth=demo-auth-555"
        )
    except RuntimeError:
        logging.getLogger("iron_jarvis.http").exception(
            "upstream call failed for https://alice:demo-pw-999@api.example.com/v1"
            "?token=demo-tok-123&key=demo-key-456"
        )

    entries = core_logging.recent_errors()
    assert len(entries) == 1
    msg = entries[0]["message"]
    for secret in (
        "demo-pw-999",
        "demo-tok-123",
        "demo-key-456",
        "demo-bearer-789",
        "myP@ss-demo",
        "demo-ak-321",
        "demo-auth-555",
    ):
        assert secret not in msg, f"leaked {secret!r} in recent_errors: {msg}"
    assert "token=REDACTED" in msg
    assert "key=REDACTED" in msg
    assert "api_key=REDACTED" in msg
    assert "auth=REDACTED" in msg

    # Verify GET /diagnostics/errors also returns only redacted messages
    app = create_app(str(tmp_path / "diag_home"))
    with TestClient(app) as client:
        r = client.get("/diagnostics/errors")
        assert r.status_code == 200
        body_text = r.text
        for secret in ("demo-pw-999", "demo-tok-123", "demo-key-456", "demo-bearer-789", "demo-auth-555"):
            assert secret not in body_text

    # 2. QueryCredentialRedactionFilter covers ?key= / ?auth= AND record.exc_info
    flt = core_logging.QueryCredentialRedactionFilter()
    assert (
        core_logging._redact_query_credentials("GET /v1?key=demo-key-999&auth=demo-auth-111 HTTP/1.1")
        == "GET /v1?key=REDACTED&auth=REDACTED HTTP/1.1"
    )
    # Non-secret params containing 'key'/'auth' substrings stay untouched
    assert (
        core_logging._redact_query_credentials("GET /v1?monkey=1&author=alice&since=5 HTTP/1.1")
        == "GET /v1?monkey=1&author=alice&since=5 HTTP/1.1"
    )

    try:
        raise ValueError("GET /ws?token=demo-tok-999&key=demo-k-888&auth=demo-a-777")
    except ValueError:
        exc_info = sys.exc_info()
    rec = logging.LogRecord(
        "uvicorn.error",
        logging.ERROR,
        __file__,
        1,
        "ws failed for %s",
        ("https://alice:demo-p@ss@host.example/ws?key=demo-msg-key",),
        exc_info,
    )
    assert flt.filter(rec) is True
    formatted = logging.Formatter("%(message)s").format(rec)
    for secret in ("demo-tok-999", "demo-k-888", "demo-a-777", "demo-p@ss", "demo-msg-key"):
        assert secret not in formatted, f"leaked {secret!r} in formatted record: {formatted}"
        assert secret not in str(rec.exc_info[1])  # type: ignore[index]

    # 3. Format-placeholder-adjacent labels (%s) must never crash getMessage()
    #    with TypeError, and split-arg secrets (`"%s=%s"`, ("token", val)) must
    #    still be redacted!
    fmt_cases = [
        ("GET /v1?key=%s", ("demo-secret-123",), "demo-secret-123", "key=REDACTED"),
        ("Authorization: Bearer %s", ("demo-bearer-789",), "demo-bearer-789", "Bearer ***"),
        ("token=%s failed", ("demo-tok-456",), "demo-tok-456", "token=***"),
        ("https://alice:%s@db.internal/app", ("demo-pw-999",), "demo-pw-999", "alice:***@db.internal"),
        ("request failed: %s=%s", ("token", "demo-split-secret"), "demo-split-secret", "token=***"),
    ]
    for msg_fmt, args, secret, expected_marker in fmt_cases:
        r_fmt = logging.LogRecord("iron_jarvis.test", logging.WARNING, __file__, 1, msg_fmt, args, None)
        assert flt.filter(r_fmt) is True
        rendered = r_fmt.getMessage()
        assert secret not in rendered, (msg_fmt, rendered)
        assert expected_marker in rendered, (msg_fmt, rendered)

    # Uvicorn 5-tuple args must remain a 5-tuple when per-arg redaction matches.
    uv_rec = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", "/events?token=demo-uv-tok&key=demo-uv-key", "1.1", 200),
        None,
    )
    assert flt.filter(uv_rec) is True
    assert isinstance(uv_rec.args, tuple) and len(uv_rec.args) == 5
    uv_msg = uv_rec.getMessage()
    assert "demo-uv-tok" not in uv_msg and "demo-uv-key" not in uv_msg
    assert "token=REDACTED&key=REDACTED" in uv_msg

    # 4. configure_logging installs QueryCredentialRedactionFilter on app & root stderr handlers
    app_stream_handlers = [
        h for h in logging.getLogger("ironjarvis").handlers if isinstance(h, logging.StreamHandler)
    ]
    assert any(
        any(isinstance(f, core_logging.QueryCredentialRedactionFilter) for f in h.filters)
        for h in app_stream_handlers
    )


# =========================================================================== #
# 7. C11-C7 (P1): Strict PhoneDoor host_ok() and own_origin()
# =========================================================================== #


@pytest.mark.parametrize(
    "bad_host",
    [
        "[fd7a:115c:a1e0::1]evil.com",
        "[fd7a:115c:a1e0::1]:bad",
        "[fd7a:115c:a1e0::1]:0",
        "[fd7a:115c:a1e0::1]:99999",
        "[fd7a:115c:a1e0::1]:",
        "[100.64.0.1]:8789",
        "attacker@evil",
        "evil/path",
        "evil\\path",
        "bad host",
        "100.64.0.1:99999",
        "100.64.0.1:0",
        "100.64.0.1:notaport",
        "-badname",
        "badname-",
        ".ts.net",
        "foo..ts.net",
        "foo.ts.net:99999",
        "evil.example:8789",
    ],
)
def test_c11_c7_phone_door_rejects_malformed_hosts(bad_host: str) -> None:
    headers = {"host": bad_host}
    assert phone_door.host_ok(headers) is False, f"host_ok must reject {bad_host!r}"
    if bad_host != "evil.example:8789":
        assert phone_door.own_origin({"scheme": "http"}, headers) == "", (
            f"own_origin must not reflect malformed Host {bad_host!r}"
        )


@pytest.mark.parametrize(
    ("valid_host", "expected_origin"),
    [
        ("100.64.1.10:8789", "http://100.64.1.10:8789"),
        ("100.64.1.10:80", "http://100.64.1.10"),
        ("[fd7a:115c:a1e0::1]", "http://[fd7a:115c:a1e0::1]"),
        ("[fd7a:115c:a1e0::1]:8789", "http://[fd7a:115c:a1e0::1]:8789"),
        ("my-pc.tail1234.ts.net:8789", "http://my-pc.tail1234.ts.net:8789"),
        ("my-pc.tail1234.ts.net.", "http://my-pc.tail1234.ts.net"),
        ("my-pc:8789", "http://my-pc:8789"),
        ("my-pc", "http://my-pc"),
    ],
)
def test_c11_c7_phone_door_accepts_valid_tailscale_hosts(
    valid_host: str, expected_origin: str
) -> None:
    headers = {"host": valid_host}
    assert phone_door.host_ok(headers) is True
    assert phone_door.own_origin({"scheme": "http"}, headers) == expected_origin


# =========================================================================== #
# 8. C11-C8 (P1): Browser UNSUPPORTED_HOSTS URL parsing in Python & tabs.ts
# =========================================================================== #


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://chromewebstore.google.com/", "https:"),
        ("https://chromewebstore.google.com:443/", "https:"),
        ("https://chromewebstore.google.com:443/detail/foo", "https:"),
        ("https://chromewebstore.google.com:8443/detail/foo", "https:"),
        ("https://chromewebstore.google.com?hl=en", "https:"),
        ("https://chromewebstore.google.com#top", "https:"),
        ("https://chromewebstore.google.com./detail/foo", "https:"),
        ("http://chromewebstore.google.com/", "http:"),
        ("http://chromewebstore.google.com:80/detail", "http:"),
        ("https://microsoftedge.microsoft.com:443/addons", "https:"),
        ("https://chrome.google.com:443/webstore", "https:"),
        ("https://user@chromewebstore.google.com/", "https:"),
        ("  https://CHROMEWEBSTORE.GOOGLE.COM:443/  ", "https:"),
    ],
)
def test_c11_c8_unsupported_page_scheme_blocks_all_store_url_variants(
    url: str, expected: str
) -> None:
    assert browser_protocol.unsupported_page_scheme(url) == expected


@pytest.mark.parametrize(
    "allowed_url",
    [
        "https://chromewebstore.google.com.evil.example/",
        "https://evil.example/chromewebstore.google.com",
        "https://example.com:443/path?a=1#frag",
        "http://example.com/",
    ],
)
def test_c11_c8_unsupported_page_scheme_allows_lookalikes_and_normal_sites(
    allowed_url: str,
) -> None:
    assert browser_protocol.unsupported_page_scheme(allowed_url) == ""


# =========================================================================== #
# 9. C11-C9 (P2): PipeBackend POSIX start_new_session, killpg, & bounded queue
# =========================================================================== #


def test_c11_c9_pipe_backend_posix_process_group_and_safety_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mocks os.getpgrp, os.getpgid, os.getpid, and os.killpg up front so this
    runs 100% identically and safely on BOTH Windows and Linux CI runners."""

    class _FakeStdout:
        def read(self, _n: int = 4096) -> bytes:
            return b""

    class _FakePopen:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args
            self.kwargs = kwargs
            self.pid = 54321
            self.stdout = _FakeStdout()
            self.stdin = None
            self.returncode: int | None = None
            self.killed = 0

        def poll(self) -> int | None:
            return self.returncode

        def kill(self) -> None:
            self.killed += 1
            self.returncode = -9

    killpg_calls: list[tuple[int, int]] = []
    fake_sigterm = getattr(signal, "SIGTERM", 15)
    fake_sigkill = getattr(signal, "SIGKILL", 9)

    monkeypatch.setattr(term_backend, "_WINDOWS", False)
    monkeypatch.setattr(term_backend.os, "getpid", lambda: 1000, raising=False)
    monkeypatch.setattr(term_backend.os, "getpgrp", lambda: 1000, raising=False)
    monkeypatch.setattr(term_backend.os, "getpgid", lambda pid: 1000 if pid == 0 else pid, raising=False)
    monkeypatch.setattr(
        term_backend.os,
        "killpg",
        lambda pgid, sig: killpg_calls.append((pgid, sig)),
        raising=False,
    )
    monkeypatch.setattr(signal, "SIGTERM", fake_sigterm, raising=False)
    monkeypatch.setattr(signal, "SIGKILL", fake_sigkill, raising=False)
    monkeypatch.setattr(
        term_backend,
        "subprocess",
        types.SimpleNamespace(Popen=_FakePopen, PIPE=-1, STDOUT=-2),
    )

    b = PipeBackend()
    b.start(["sh"], "", None, 80, 24)
    assert b._proc is not None
    assert b._proc.kwargs.get("start_new_session") is True  # type: ignore[attr-defined]
    assert b._pgid == 54321

    # First kill tears down the whole process group and clears _pgid.
    b.kill()
    assert killpg_calls == [(54321, fake_sigterm), (54321, fake_sigkill)]
    assert b._pgid is None

    # Second kill must NEVER signal a potentially recycled PID.
    b.kill()
    assert len(killpg_calls) == 2

    # Safety guard: refuse killpg if pgid equals daemon's own pgrp.
    b2 = PipeBackend()
    b2._proc = _FakePopen(["sh"])  # type: ignore[assignment]
    b2._pgid = 1000
    b2.kill()
    assert len(killpg_calls) == 2

    # Safety guard: refuse killpg when neither os.getpgrp nor os.getpgid exists.
    with monkeypatch.context() as mc:
        mc.delattr(term_backend.os, "getpgrp", raising=False)
        mc.delattr(term_backend.os, "getpgid", raising=False)
        b3 = PipeBackend()
        b3._proc = _FakePopen(["sh"])  # type: ignore[assignment]
        b3._pgid = 54321
        b3.kill()
        assert len(killpg_calls) == 2


def test_c11_c9_pipe_backend_queue_is_bounded_and_drops_oldest() -> None:
    b = PipeBackend()
    assert b._queue.maxsize == term_backend._PIPE_QUEUE_MAX_CHUNKS > 0
    total = b._queue.maxsize + 250
    for i in range(total):
        b._enqueue_chunk(f"{i:04d}\n".encode("ascii"))
    assert b._queue.qsize() == b._queue.maxsize
    drained = b.read_nonblocking(max_bytes=10 * 1024 * 1024)
    lines = drained.decode("ascii").splitlines()
    assert len(lines) == b._queue.maxsize
    # Oldest 250 chunks dropped, newest chunk retained.
    assert lines[0] == "0250"
    assert lines[-1] == f"{total - 1:04d}"


@_POSIX_ONLY
def test_c11_c9_real_posix_pipe_backend_kills_grandchild(tmp_path: Path) -> None:
    tmp_pid_file = tmp_path / "grandchild.pid.tmp"
    pid_file = tmp_path / "grandchild.pid"
    b = PipeBackend()
    b.start(
        [
            "sh",
            "-c",
            (
                f"sleep 60 & echo $! > {shlex.quote(str(tmp_pid_file))} "
                f"&& mv {shlex.quote(str(tmp_pid_file))} {shlex.quote(str(pid_file))}; wait"
            ),
        ],
        str(tmp_path),
        None,
        80,
        24,
    )
    try:
        # Wait briefly for atomic grandchild PID file with valid digits.
        import time

        gc_pid: int | None = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if pid_file.exists():
                raw = pid_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    gc_pid = int(raw)
                    break
            time.sleep(0.02)
        assert gc_pid is not None, "grandchild pid file was not written with valid digits"
        os.kill(gc_pid, 0)  # grandchild is alive before kill()
        b.kill()
        deadline = time.monotonic() + 5.0
        dead = False
        while time.monotonic() < deadline:
            try:
                os.kill(gc_pid, 0)
            except ProcessLookupError:
                dead = True
                break
            time.sleep(0.02)
        assert dead, f"PipeBackend.kill() leaked POSIX grandchild pid {gc_pid}"
    finally:
        b.kill()


# =========================================================================== #
# 10. C11-C10 (P2): Terminal WS send timeout + clamped atomic resize
# =========================================================================== #


def test_c11_c10_resize_clamps_and_never_corrupts_session_on_backend_error() -> None:
    class _SpyBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.resizes: list[tuple[int, int]] = []
            self.fail_next = False

        def resize(self, cols: int, rows: int) -> None:
            if self.fail_next:
                raise RuntimeError("resize failed")
            self.resizes.append((cols, rows))

    be = _SpyBackend()
    sess = TerminalSession(backend=be, cols=120, rows=30)

    # Negative / zero / oversize values clamp cleanly.
    sess.resize(-1, 30)
    assert (sess.cols, sess.rows) == (1, 30)
    assert be.resizes[-1] == (1, 30)

    sess.resize(70000, 99999)
    assert (sess.cols, sess.rows) == (1000, 500)
    assert be.resizes[-1] == (1000, 500)

    sess.resize(0, 0)
    assert (sess.cols, sess.rows) == (1, 1)
    assert be.resizes[-1] == (1, 1)

    # Booleans are rejected without mutating state.
    with pytest.raises(ValueError):
        sess.resize(True, 30)  # type: ignore[arg-type]
    assert (sess.cols, sess.rows) == (1, 1)

    # Backend failure must NOT mutate session.cols / session.rows.
    sess.resize(120, 30)
    be.fail_next = True
    with pytest.raises(RuntimeError, match="resize failed"):
        sess.resize(80, 24)
    assert (sess.cols, sess.rows) == (120, 30)

    # Clamp helper direct checks (prevent struct.pack('HHHH') & c_short wrap).
    assert clamp_terminal_size(-50, 99999) == (1, 500)
    assert clamp_terminal_size(70000, 0) == (1000, 1)

    # PosixPtyBackend.resize must not crash on out-of-range dimensions.
    pb = PosixPtyBackend()
    pb.resize(-1, 30)
    pb.resize(70000, 99999)


@pytest.mark.asyncio
async def test_c11_c10_terminal_ws_send_bytes_timeout_closes_and_unsubscribes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(term_routes, "_TERMINAL_SEND_TIMEOUT_S", 0.05)

    class _PushingStub(FakeBackend):
        pushes_output = True

        def __init__(self) -> None:
            super().__init__()
            self._cb: Any = None
            self._on_eof: Any = None

        def set_output_handler(self, cb: Any, on_eof: Any = None) -> None:
            self._cb = cb
            self._on_eof = on_eof

        @property
        def output_finished(self) -> bool:
            return not self.is_alive()

        def emit_chunk(self, data: bytes) -> None:
            if self._cb is not None:
                self._cb(data)

    be = _PushingStub()
    sess = TerminalSession(backend=be, cols=80, rows=24)
    sess.start()

    app = create_app(str(tmp_path / "ws_home"))
    app.state.platform.terminals._sessions[sess.id] = sess

    ws_route = next(
        r for r in app.routes if getattr(r, "path", None) == "/terminals/{term_id}/ws"
    )

    class _StalledWS:
        def __init__(self, *, stall_on_replay: bool) -> None:
            self.headers: dict[str, str] = {}
            self.query_params: dict[str, str] = {}
            self.closed_codes: list[int | None] = []
            self.sent: list[bytes] = []
            self.stalled_hits = 0
            self._stall_on_replay = stall_on_replay

        async def accept(self) -> None:
            return None

        async def send_bytes(self, data: bytes) -> None:
            if self._stall_on_replay or b"stalled-output" in data:
                self.stalled_hits += 1
                await asyncio.Future()  # hangs forever until wait_for cancels it
            self.sent.append(data)

        async def receive(self) -> dict[str, Any]:
            await asyncio.Future()  # half-open client never sends disconnect

        async def close(self, code: int = 1000) -> None:
            self.closed_codes.append(code)

    # 1. Stall during live pump_output send_bytes -> times out, closes 1013, unsubscribes
    ws_live = _StalledWS(stall_on_replay=False)
    task = asyncio.create_task(ws_route.endpoint(ws_live, sess.id))
    # Let subscribe() + replay complete, then push output that stalls send_bytes.
    for _ in range(50):
        if len(sess._subscribers) == 1:
            break
        await asyncio.sleep(0.01)
    assert len(sess._subscribers) == 1
    be.emit_chunk(b"stalled-output")
    await asyncio.wait_for(task, timeout=2.0)
    assert ws_live.stalled_hits == 1
    assert 1013 in ws_live.closed_codes
    assert len(sess._subscribers) == 0, "stalled attach must release subscriber buffer"

    # 2. Stall during initial replay -> also times out, closes 1013, unsubscribes
    ws_replay = _StalledWS(stall_on_replay=True)
    await asyncio.wait_for(ws_route.endpoint(ws_replay, sess.id), timeout=2.0)
    assert ws_replay.stalled_hits == 1
    assert 1013 in ws_replay.closed_codes
    assert len(sess._subscribers) == 0

    # 3. When `out` finishes on the same tick as `recv_task`, terminal_ws breaks
    #    immediately instead of looping on further receive() frames.
    be_dead = _PushingStub()
    sess_dead = TerminalSession(backend=be_dead, cols=80, rows=24)
    sess_dead.start()
    sess_dead.kill()
    app.state.platform.terminals._sessions[sess_dead.id] = sess_dead

    class _ChattyWS:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}
            self.query_params: dict[str, str] = {}
            self.recv_calls = 0
            self.closed_codes: list[int | None] = []

        async def accept(self) -> None:
            return None

        async def send_bytes(self, _data: bytes) -> None:
            return None

        async def receive(self) -> dict[str, Any]:
            self.recv_calls += 1
            await asyncio.sleep(0)
            return {"type": "websocket.receive", "bytes": b"late-input\n"}

        async def close(self, code: int = 1000) -> None:
            self.closed_codes.append(code)

    ws_chatty = _ChattyWS()
    await asyncio.wait_for(ws_route.endpoint(ws_chatty, sess_dead.id), timeout=2.0)
    assert ws_chatty.recv_calls <= 2, f"loop did not exit when out finished: {ws_chatty.recv_calls}"
    assert len(sess_dead._subscribers) == 0


def test_c11_c10_terminal_ws_clamps_extreme_resize_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    backends: list[FakeBackend] = []

    class _ResizeTrackBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.resizes: list[tuple[int, int]] = []
            backends.append(self)

        def resize(self, cols: int, rows: int) -> None:
            self.resizes.append((cols, rows))

    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", _ResizeTrackBackend)
    app = create_app(str(tmp_path / "ws_resize"))
    with TestClient(app) as client:
        tid = client.post("/terminals", json={}).json()["id"]
        sess = app.state.platform.terminals.get(tid)
        assert sess is not None
        with client.websocket_connect(f"/terminals/{tid}/ws") as ws:
            ws.receive_bytes()  # REPLAY_END
            ws.send_text(json.dumps({"type": "resize", "cols": 70000, "rows": 99999}))
            ws.send_text(json.dumps({"type": "resize", "cols": -5, "rows": 0}))
            ws.send_bytes(b"ping\n")
            got = ws.receive_bytes()
            assert b"ping" in got
        assert (1000, 500) in backends[0].resizes
        assert (1, 1) in backends[0].resizes
        assert (sess.cols, sess.rows) == (1, 1)
        client.delete(f"/terminals/{tid}")


# =========================================================================== #
# 11. C11-C11 (P2): core/jsonish.py ignores backslash escapes outside strings
# =========================================================================== #


@pytest.mark.parametrize(
    ("text_in", "expected"),
    [
        ('{C:\\} {"cmd": "ls", "ok": true}', {"cmd": "ls", "ok": True}),
        (
            'Use {path\\} before running: {"action": "read", "file": "a.txt"}',
            {"action": "read", "file": "a.txt"},
        ),
        ('LaTeX \\{foo\\} then {"answer": 42}', {"answer": 42}),
        ('{"path": "C:\\\\dir\\\\", "q": "a\\"b"}', {"path": "C:\\dir\\", "q": 'a"b'}),
        ('prefix {"path": "C:\\\\dir\\\\"} suffix', {"path": "C:\\dir\\"}),
    ],
)
def test_c11_c11_jsonish_handles_backslashes_outside_strings(
    text_in: str, expected: dict[str, Any]
) -> None:
    assert jsonish.loads_object(text_in) == expected


def test_c11_c11_first_balanced_and_balanced_spans_track_escape_only_in_strings() -> None:
    sample = '{C:\\} {"cmd": "ls"}'
    assert jsonish.first_balanced(sample) == "{C:\\}"
    spans = jsonish.balanced_spans(sample)
    assert [sample[a:b] for a, b in spans] == ["{C:\\}", '{"cmd": "ls"}']

    quoted = '{"k": "escaped \\" } brace", "n": 1}'
    assert jsonish.first_balanced(quoted) == quoted
    assert jsonish.loads_object(quoted) == {"k": 'escaped " } brace', "n": 1}


# =========================================================================== #
# 12. C11-C12 (P2): core/db.py:make_engine URL.create preserves `?` in paths
# =========================================================================== #


def test_c11_c12_make_engine_preserves_question_mark_in_path_without_query_smuggling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Patch Path.mkdir to no-op so Windows can test POSIX-valid `?` paths in URL construction.
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **kw: None)
    for raw_path in (
        "/tmp/proj?foo=bar/ironjarvis.db",
        "/tmp/proj?mode=ro/ironjarvis.db",
    ):
        eng = core_db.make_engine(raw_path)
        try:
            assert eng.url.query == {}, f"query args smuggled from path: {eng.url.query}"
            assert eng.url.database == str(Path(raw_path))
        finally:
            eng.dispose()
    monkeypatch.undo()

    # Real temp SQLite file opens and executes SELECT 1 cleanly.
    real_db = tmp_path / "real_c11_c12.db"
    eng_real = core_db.make_engine(real_db)
    try:
        assert eng_real.url.query == {}
        with eng_real.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1
    finally:
        eng_real.dispose()

    # :memory: still works as an in-memory SQLite engine.
    eng_mem = core_db.make_engine(":memory:")
    try:
        assert eng_mem.url.database is None
        with eng_mem.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1
    finally:
        eng_mem.dispose()


@_POSIX_ONLY
def test_c11_c12_real_posix_question_mark_directory_opens_db(tmp_path: Path) -> None:
    qdir = tmp_path / "proj?mode=ro&foo=bar"
    db_file = qdir / "ironjarvis.db"
    eng = core_db.make_engine(db_file)
    try:
        assert eng.url.query == {}
        assert eng.url.database == str(db_file)
        with eng.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1
        assert db_file.is_file()
    finally:
        eng.dispose()
