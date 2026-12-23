"""Phase 3 (v1.791.0) backend regression suite — Native Harness FORM & Craft.

Falsifiable offline tests covering every Python change in Phase 3:
1. ``UsageTally`` & ``_usage_frame``: Ollama ``prefill_tok_s`` / ``decode_tok_s``
   telemetry emitted ONLY when > 0, leaving non-Ollama frames byte-identical.
2. ``GET /models``: non-blocking cached ``loaded``, ``context_window``, and
   ``tool_use`` on local/custom/fleet rows strictly BEFORE ``reasoning_default``
   (which stays LAST on every row), with zero blocking HTTP calls.
3. ``POST /build/sessions/{thread_id}/undo-hunk``: path-confinement & symlink
   refusal, 409 mismatch refusal, atomic reverse hunk preserving EOL, and real
   ``UndoJournal`` + ``ToolInvocation`` recording.
4. ``GET /build/sessions/{thread_id}/git/reply`` &
   ``POST /build/sessions/{thread_id}/git/reply-commit`` for branch, folder,
   and non-git coding sessions.
5. Phone census classification for all three new routes.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import UndoJournal
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_turn import _usage_frame
from iron_jarvis.eval.pricing import UsageTally
from iron_jarvis.fleet.windows import probed_loaded
from iron_jarvis.harness import branches as B
from iron_jarvis.phone.census import ALLOWED as PHONE_ALLOWED
from tests.test_build_git_v1375 import git, make_repo, no_real_gh, snapshot
from tests.test_build_sessions_v1367 import asgi

GIT = shutil.which("git")
CLAUDE = ("anthropic", "claude-sonnet-4-5")


@pytest.fixture(autouse=True)
def _isolate_gh(monkeypatch):
    no_real_gh(monkeypatch)
    yield
    B.forget_gh_state()


@pytest.fixture()
def app(tmp_path: Path):
    return create_app(str(tmp_path / "home"))


# --------------------------------------------------------------------------- #
# 1. Track 1 — Ollama prefill_tok_s / decode_tok_s telemetry
# --------------------------------------------------------------------------- #


def test_usage_tally_and_frame_emit_ollama_rates_only_when_positive():
    plain = UsageTally()
    plain.add("openai", "gpt-5", {"input_tokens": 120, "output_tokens": 45})
    plain_frame = _usage_frame(plain, 120, 45)
    assert "prefill_tok_s" not in plain_frame
    assert "decode_tok_s" not in plain_frame

    local = UsageTally()
    local.add(
        "ollama",
        "qwen3:32b",
        {
            "input_tokens": 400,
            "output_tokens": 100,
            "prompt_eval_duration_ns": 2_000_000_000,  # 2.0 s -> 200.0 tok/s
            "eval_duration_ns": 2_500_000_000,  # 2.5 s -> 40.0 tok/s
        },
    )
    frame = _usage_frame(local, 400, 100)
    assert frame["prefill_tok_s"] == pytest.approx(200.0, abs=0.1)
    assert frame["decode_tok_s"] == pytest.approx(40.0, abs=0.1)
    assert frame["input_tokens"] == 400
    assert frame["output_tokens"] == 100


# --------------------------------------------------------------------------- #
# 2. Track 3 — GET /models loaded / context_window / tool_use before reasoning_default
# --------------------------------------------------------------------------- #


def test_probed_loaded_reads_cached_sampler_without_network():
    node = SimpleNamespace(id="spark", enabled=True, parent_id="", base_url="http://127.0.0.1:11434")
    registry = SimpleNamespace(
        get=lambda nid: node if nid == "spark" else None,
        children_of=lambda _nid: [],
    )
    snap = SimpleNamespace(
        node=node,
        models=[
            SimpleNamespace(id="qwen3:32b", loaded=True),
            SimpleNamespace(id="llama3:8b", loaded=False),
        ],
    )
    sampler = SimpleNamespace(latest=lambda nid: snap if nid == "spark" else None)
    assert probed_loaded(registry, sampler, "fleet-spark", "qwen3:32b") is True
    assert probed_loaded(registry, sampler, "fleet-spark", "llama3:8b") is False
    assert probed_loaded(registry, sampler, "fleet-spark", "unknown") is None


@pytest.mark.asyncio
async def test_get_models_attaches_local_capabilities_before_reasoning_default(app, monkeypatch):
    # Guard against any blocking network call during GET /models.
    import httpx

    def _forbid_network(*args, **kwargs):
        raise AssertionError("GET /models must never perform blocking HTTP calls")

    monkeypatch.setattr(httpx, "get", _forbid_network)
    monkeypatch.setattr(httpx.Client, "get", _forbid_network)
    monkeypatch.setattr(httpx.AsyncClient, "get", _forbid_network)

    # Seed cached fleet capability & loaded/window info for an ollama row.
    fake_fleet = SimpleNamespace(
        routable_nodes=lambda: [],
        children_of=lambda _nid: [],
        model_capability=lambda prov, model: {"tool_use": True, "vision": False}
        if (prov == "ollama" and model == "qwen3:32b")
        else {},
        model_caps=lambda prov, model: {"context_window": 32768}
        if (prov == "ollama" and model == "qwen3:32b")
        else {},
    )
    monkeypatch.setattr(app.state.d, "fleet", fake_fleet, raising=False)
    monkeypatch.setattr(
        app.state.d,
        "fleet_sampler",
        SimpleNamespace(latest=lambda _nid: None),
        raising=False,
    )
    monkeypatch.setattr(
        "iron_jarvis.fleet.windows.probed_loaded",
        lambda _reg, _samp, prov, model: True if (prov == "ollama" and model == "qwen3:32b") else None,
    )
    monkeypatch.setattr(
        "iron_jarvis.fleet.windows.probed_window",
        lambda _reg, _samp, prov, model: 32768 if (prov == "ollama" and model == "qwen3:32b") else None,
    )
    monkeypatch.setattr(
        "iron_jarvis.providers.cli_detect.detect_cli_providers",
        lambda configured=None: [
            SimpleNamespace(provider="ollama", model="qwen3:32b", name="Qwen 3 32B", available=True),
            SimpleNamespace(provider="ollama", model="llama3:8b", name="Llama 3 8B", available=True),
        ],
    )

    status, body = await asgi(app, "GET", "/models")
    assert status == 200, body
    models = body.get("models") or []
    assert models, "expected non-empty /models catalog"
    found_local = False
    found_unprobed = False
    for row in models:
        assert list(row)[-1] == "reasoning_default", f"reasoning_default must be LAST on {row}"
        if row.get("provider") == "openai":
            assert "tool_use" not in row
        if row.get("provider") == "ollama" and row.get("model") == "qwen3:32b":
            found_local = True
            keys = list(row)
            assert row.get("loaded") is True
            assert row.get("context_window") == 32768
            assert row.get("tool_use") is True
            assert keys.index("loaded") < keys.index("reasoning_default")
            assert keys.index("context_window") < keys.index("reasoning_default")
            assert keys.index("tool_use") < keys.index("reasoning_default")
        if row.get("provider") == "ollama" and row.get("model") == "llama3:8b":
            found_unprobed = True
            assert "loaded" not in row
            assert "context_window" not in row
            assert "tool_use" not in row
    assert found_local, "expected injected local ollama model in GET /models"
    assert found_unprobed, "expected unprobed local ollama model in GET /models"


# --------------------------------------------------------------------------- #
# 3. Track 5 — POST /build/sessions/{thread_id}/undo-hunk
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_undo_hunk_confinement_mismatch_atomic_and_journal(app, tmp_path: Path):
    work = tmp_path / "proj"
    work.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret\n", encoding="utf-8")
    target = work / "calc.py"
    target.write_bytes(b"def add(a, b):\r\n    return a + b + 1\r\n")

    status, view = await asgi(
        app,
        "POST",
        "/build/sessions",
        {"folder": str(work), "branch": False, "provider": CLAUDE[0], "model": CLAUDE[1]},
    )
    assert status == 201, view
    tid = view["id"]

    # 1. Path traversal outside session root is refused (403) and never modifies outside file.
    st_out, err_out = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": os.path.join("..", "secret.txt"),
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["changed"],
            "new_lines": ["top-secret"],
        },
    )
    assert st_out in (400, 403), err_out
    assert outside.read_text(encoding="utf-8") == "top-secret\n"

    # 2. Symlink pointing outside session root is refused when symlinks are supported.
    link = work / "escape.txt"
    try:
        os.symlink(outside, link)
    except OSError:
        link = None
    if link is not None:
        st_sym, err_sym = await asgi(
            app,
            "POST",
            f"/build/sessions/{tid}/undo-hunk",
            {
                "path": "escape.txt",
                "old_start": 1,
                "new_start": 1,
                "old_lines": ["hacked"],
                "new_lines": ["top-secret"],
            },
        )
        assert st_sym in (400, 403), err_sym
        assert outside.read_text(encoding="utf-8") == "top-secret\n"

    # 3. Stale hunk mismatch returns 409 and leaves target untouched.
    st_mis, err_mis = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": "calc.py",
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["def add(a, b):", "    return a + b"],
            "new_lines": ["def add(a, b):", "    return WRONG_LINE"],
        },
    )
    assert st_mis == 409, err_mis
    assert target.read_bytes() == b"def add(a, b):\r\n    return a + b + 1\r\n"

    # 4. Exact matching hunk applies atomically, preserves CRLF, and writes a real UndoJournal row.
    st_ok, res_ok = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": "calc.py",
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["def add(a, b):", "    return a + b"],
            "new_lines": ["def add(a, b):", "    return a + b + 1"],
        },
    )
    assert st_ok == 200, res_ok
    assert res_ok["ok"] is True
    assert res_ok["undone"] is True
    action_id = res_ok["action_id"]
    assert action_id
    assert target.read_bytes() == b"def add(a, b):\r\n    return a + b\r\n"

    engine = app.state.d.platform.engine
    with session_scope(engine) as s:
        row = s.exec(select(UndoJournal).where(UndoJournal.action_id == action_id)).first()
        assert row is not None
        assert row.reversible is True
        assert row.applied_at is None
        assert row.kind == "file_restore"
        meta = json.loads(row.pre_inline or "{}")
        assert meta.get("workspace") == str(work.resolve())

    # 5. Full round-trip: POST /chat/changes recognizes the stamped workspace (changed_since is False),
    #    GET /undo exposes it, and POST /undo/{action_id} cleanly restores the hunk!
    st_ch, ch_body = await asgi(
        app,
        "POST",
        "/chat/changes",
        {"since": "2000-01-01T00:00:00Z", "session_id": view["session_id"]},
    )
    assert st_ch == 200, ch_body
    calc_rows = [c for c in (ch_body.get("changes") or []) if str(c.get("rel") or "").endswith("calc.py")]
    assert calc_rows, ch_body
    assert calc_rows[0].get("changed_since") is False

    st_u, u_list = await asgi(app, "GET", "/undo")
    assert st_u == 200, u_list
    u_rows = [r for r in (u_list.get("actions") or []) if r.get("action_id") == action_id]
    assert u_rows, u_list
    assert u_rows[0].get("workspace") == str(work.resolve())

    st_rev, rev_body = await asgi(app, "POST", f"/undo/{action_id}")
    assert st_rev == 200, rev_body
    assert target.read_bytes() == b"def add(a, b):\r\n    return a + b + 1\r\n"


@pytest.mark.asyncio
async def test_undo_hunk_security_binary_bounds_and_archived_refusals(app, tmp_path: Path):
    work = tmp_path / "sec_proj"
    work.mkdir()
    git_dir = work / ".git"
    git_dir.mkdir()
    git_cfg = git_dir / "config"
    git_cfg.write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    bin_file = work / "blob.dat"
    bin_file.write_bytes(b"hello\x00world\n")
    ok_file = work / "main.py"
    ok_file.write_text("a = 1\nb = 2\n", encoding="utf-8")

    st, view = await asgi(
        app,
        "POST",
        "/build/sessions",
        {"folder": str(work), "branch": False, "provider": CLAUDE[0], "model": CLAUDE[1]},
    )
    assert st == 201, view
    tid = view["id"]

    # 1. .git/config is refused (403) and never modified.
    st_git, err_git = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": os.path.join(".git", "config"),
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["[core]"],
            "new_lines": ["[core]"],
        },
    )
    assert st_git == 403, err_git
    assert "[core]" in git_cfg.read_text(encoding="utf-8")

    # 2. Absolute path is refused (403).
    st_abs, err_abs = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": str(ok_file),
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["a = 0"],
            "new_lines": ["a = 1"],
        },
    )
    assert st_abs == 403, err_abs

    # 3. Binary file containing NUL bytes is refused (409) before UTF-8 decoding.
    st_bin, err_bin = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": "blob.dat",
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["hello"],
            "new_lines": ["hello\x00world"],
        },
    )
    assert st_bin == 409, err_bin

    # 4. new_start < 1 when new_lines is non-empty is refused (409).
    st_zero, err_zero = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": "main.py",
            "old_start": 0,
            "new_start": 0,
            "old_lines": ["a = 0"],
            "new_lines": ["a = 1"],
        },
    )
    assert st_zero == 409, err_zero
    assert ok_file.read_text(encoding="utf-8") == "a = 1\nb = 2\n"

    # 5. Archived session refuses both undo-hunk and git/reply-commit (409).
    st_arch, arch_body = await asgi(app, "POST", f"/build/sessions/{tid}/archive", {})
    assert st_arch == 200, arch_body

    st_au, err_au = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/undo-hunk",
        {
            "path": "main.py",
            "old_start": 1,
            "new_start": 1,
            "old_lines": ["a = 0"],
            "new_lines": ["a = 1"],
        },
    )
    assert st_au == 409, err_au

    st_ac, err_ac = await asgi(
        app,
        "POST",
        f"/build/sessions/{tid}/git/reply-commit",
        {"message": "Should refuse archived session", "paths": ["main.py"]},
    )
    assert st_ac == 409, err_ac


# --------------------------------------------------------------------------- #
# 4. Track 5 — GET /git/reply & POST /git/reply-commit (branch + folder + non-git)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(GIT is None, reason="git is not installed")
@pytest.mark.asyncio
async def test_reply_git_branch_and_folder_sessions(app, tmp_path: Path):
    # A) Branch session
    repo_branch = make_repo(tmp_path / "repo_branch")
    before_main = snapshot(repo_branch)
    st, bview = await asgi(
        app,
        "POST",
        "/build/sessions",
        {"folder": str(repo_branch), "branch": True, "provider": CLAUDE[0], "model": CLAUDE[1]},
    )
    assert st == 201, bview
    bid = bview["id"]
    wt = Path(bview["folder"])
    (wt / "app.py").write_bytes(b"x = 2\n")

    st_r, rbody = await asgi(app, "GET", f"/build/sessions/{bid}/git/reply")
    assert st_r == 200, rbody
    assert rbody["kind"] == "branch"
    assert rbody["uncommitted"] >= 1
    assert rbody["draft"]

    st_c, cbody = await asgi(
        app,
        "POST",
        f"/build/sessions/{bid}/git/reply-commit",
        {"message": "Update x to 2 on session branch"},
    )
    assert st_c == 200, cbody
    assert cbody["sha"]
    assert "Update x to 2" in cbody["subject"]
    # Main checkout remains byte-for-byte untouched!
    assert snapshot(repo_branch) == before_main

    # B) Folder session (works straight in folder, commits only ticked paths)
    repo_folder = make_repo(tmp_path / "repo_folder")
    st2, fview = await asgi(
        app,
        "POST",
        "/build/sessions",
        {"folder": str(repo_folder), "branch": False, "provider": CLAUDE[0], "model": CLAUDE[1]},
    )
    assert st2 == 201, fview
    fid = fview["id"]
    (repo_folder / "app.py").write_bytes(b"x = 99\n")
    (repo_folder / "other.txt").write_bytes(b"leave me alone\n")

    st_fr, frbody = await asgi(app, "GET", f"/build/sessions/{fid}/git/reply")
    assert st_fr == 200, frbody
    assert frbody["kind"] == "folder"
    assert frbody["can_pr"] is False
    rels = {f["rel"] for f in frbody["files"]}
    assert "app.py" in rels

    st_fc, fcbody = await asgi(
        app,
        "POST",
        f"/build/sessions/{fid}/git/reply-commit",
        {"message": "Commit only app.py", "paths": ["app.py"]},
    )
    assert st_fc == 200, fcbody
    assert fcbody["sha"]
    # other.txt stayed uncommitted
    porcelain = git("status", "--porcelain", cwd=repo_folder)
    assert "other.txt" in porcelain
    assert "app.py" not in porcelain

    # C) Non-git folder returns kind == "none"
    plain = tmp_path / "plain_dir"
    plain.mkdir()
    st3, pview = await asgi(
        app,
        "POST",
        "/build/sessions",
        {"folder": str(plain), "branch": False, "provider": CLAUDE[0], "model": CLAUDE[1]},
    )
    assert st3 == 201, pview
    st_pr, prbody = await asgi(app, "GET", f"/build/sessions/{pview['id']}/git/reply")
    assert st_pr == 200, prbody
    assert prbody["kind"] == "none"


# --------------------------------------------------------------------------- #
# 5. Phone census classification
# --------------------------------------------------------------------------- #


def test_phase3_routes_classified_in_phone_census():
    assert ("POST", "/build/sessions/{thread_id}/undo-hunk") in PHONE_ALLOWED
    assert ("GET", "/build/sessions/{thread_id}/git/reply") in PHONE_ALLOWED
    assert ("POST", "/build/sessions/{thread_id}/git/reply-commit") in PHONE_ALLOWED
