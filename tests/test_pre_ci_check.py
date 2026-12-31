"""Unit and integration tests for ``scripts/pre_ci_check.py``.

Verifies every stage of the local pre-CI gate (positive + falsifiable negative
cases), zero network/daemon/browser launches, graceful ``node_modules`` skip,
``--require-tsc`` failure mode, and clean exit on the live checkout.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "pre_ci_check.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("pre_ci_check", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pre_ci_check"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def pre_ci():
    return _load_mod()


# --------------------------------------------------------------------------- #
# Environment & trigger rules
# --------------------------------------------------------------------------- #


def test_subproc_env_pins_worktree_src_and_no_bytecode(pre_ci, tmp_path):
    env = pre_ci._subproc_env(tmp_path)
    expected_src = str(tmp_path / "src")
    assert env["PYTHONPATH"].split(os.pathsep)[0] == expected_src
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_medium_generator_and_dep_graph_diff_triggers(pre_ci):
    assert pre_ci.should_run_medium_generators("all", []) is True
    assert pre_ci.should_run_medium_generators("diff", ["docs/README.md"]) is False
    assert pre_ci.should_run_medium_generators("diff", ["src/iron_jarvis/foo.py"]) is True
    assert pre_ci.should_run_medium_generators("diff", ["desktop/main.js"]) is True
    assert (
        pre_ci.should_run_medium_generators("diff", ["dashboard/lib/builtinToolWords.ts"])
        is True
    )

    assert pre_ci.should_run_dep_graph("all", [], []) is True
    assert pre_ci.should_run_dep_graph("diff", ["docs/README.md"], ["hello"]) is False
    assert (
        pre_ci.should_run_dep_graph("diff", ["src/iron_jarvis/foo.py"], ["x = 1"])
        is False
    )
    assert (
        pre_ci.should_run_dep_graph(
            "diff", ["src/iron_jarvis/foo.py"], ["from ..core import ids"]
        )
        is True
    )
    assert (
        pre_ci.should_run_dep_graph(
            "diff", ["src/iron_jarvis/daemon/routes/x.py"], ['@app.get("/x")']
        )
        is True
    )
    assert pre_ci.should_run_dep_graph("diff", ["pyproject.toml"], []) is True
    assert pre_ci.should_run_dep_graph("diff", ["docs/DEPENDENCIES.md"], []) is True


# --------------------------------------------------------------------------- #
# Stage 1: iron-proxy, desktop/*.js, chrome hygiene, parity checks
# --------------------------------------------------------------------------- #


def _seed_mini_proxy_repo(root: Path, proxy_bytes: bytes, source_bytes: bytes | None = None, gitattrs: str = "desktop/vendor/iron-proxy/** -text\n") -> None:
    vdir = root / "desktop" / "vendor" / "iron-proxy"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "iron-proxy.mjs").write_bytes(proxy_bytes)
    if source_bytes is None:
        sha = hashlib.sha256(proxy_bytes).hexdigest()
        source_bytes = f"repo: example\nsha256: {sha}\n".encode("utf-8")
    (vdir / "SOURCE.txt").write_bytes(source_bytes)
    (root / ".gitattributes").write_bytes(gitattrs.encode("utf-8"))


def test_iron_proxy_bundle_passes_on_real_repo_and_catches_mutations(pre_ci, tmp_path):
    status, detail = pre_ci.check_iron_proxy_bundle(REPO_ROOT)
    assert status == "PASS", detail

    good_js = b'const sub = "adopt"; const method = "POST";\nif (sub === "adopt" && method === "POST") {}\n'
    good_repo = tmp_path / "good"
    _seed_mini_proxy_repo(good_repo, good_js)
    assert pre_ci.check_iron_proxy_bundle(good_repo)[0] == "PASS"

    # 1. CR byte in iron-proxy.mjs
    cr_repo = tmp_path / "cr_proxy"
    _seed_mini_proxy_repo(cr_repo, good_js.replace(b"\n", b"\r\n"))
    st, det = pre_ci.check_iron_proxy_bundle(cr_repo)
    assert st == "FAIL" and "CR byte" in det

    # 2. CR byte in SOURCE.txt
    cr_src_repo = tmp_path / "cr_src"
    sha = hashlib.sha256(good_js).hexdigest()
    _seed_mini_proxy_repo(cr_src_repo, good_js, source_bytes=f"sha256: {sha}\r\n".encode("utf-8"))
    st, det = pre_ci.check_iron_proxy_bundle(cr_src_repo)
    assert st == "FAIL" and "SOURCE.txt" in det

    # 3. SHA-256 mismatch
    bad_sha_repo = tmp_path / "bad_sha"
    _seed_mini_proxy_repo(bad_sha_repo, good_js, source_bytes=f"sha256: {'0' * 64}\n".encode("utf-8"))
    st, det = pre_ci.check_iron_proxy_bundle(bad_sha_repo)
    assert st == "FAIL" and "sha256 mismatch" in det

    # 4. Missing POST /iron/adopt handler
    no_adopt_repo = tmp_path / "no_adopt"
    _seed_mini_proxy_repo(no_adopt_repo, b"export const ok = true;\n")
    st, det = pre_ci.check_iron_proxy_bundle(no_adopt_repo)
    assert st == "FAIL" and "POST /iron/adopt" in det

    # 5. Missing .gitattributes -text pin
    no_ga_repo = tmp_path / "no_ga"
    _seed_mini_proxy_repo(no_ga_repo, good_js, gitattrs="*.bin binary\n")
    st, det = pre_ci.check_iron_proxy_bundle(no_ga_repo)
    assert st == "FAIL" and ".gitattributes" in det


def test_desktop_js_syntax_checks_all_ten_files_and_catches_syntax_error(pre_ci, tmp_path):
    st, det = pre_ci.check_desktop_js_syntax(REPO_ROOT)
    if shutil.which("node") is None:
        assert st == "SKIP"
    else:
        assert st == "PASS", det
        assert "10 desktop/*.js" in det

        bad_repo = tmp_path / "bad_js"
        (bad_repo / "desktop").mkdir(parents=True)
        (bad_repo / "desktop" / "broken.js").write_text("function oops( { return 1; }\n", encoding="utf-8")
        bad_st, bad_det = pre_ci.check_desktop_js_syntax(bad_repo)
        assert bad_st == "FAIL" and "broken.js" in bad_det


def test_chrome_addon_protocol_and_trust_words_pass_on_real_repo(pre_ci):
    assert pre_ci.check_chrome_addon_hygiene(REPO_ROOT)[0] == "PASS"
    assert pre_ci.check_browser_protocol_parity(REPO_ROOT)[0] == "PASS"
    assert pre_ci.check_trust_words_parity(REPO_ROOT)[0] == "PASS"


# --------------------------------------------------------------------------- #
# Stage 2: conditional tsc --noEmit
# --------------------------------------------------------------------------- #


def test_tsc_skips_gracefully_without_node_modules_and_fails_with_require_tsc(pre_ci, tmp_path):
    (tmp_path / "dashboard").mkdir()
    st_skip, det_skip = pre_ci.check_tsc_project(tmp_path, "dashboard", require_tsc=False)
    assert st_skip == "SKIP" and "no node_modules" in det_skip

    st_req, det_req = pre_ci.check_tsc_project(tmp_path, "dashboard", require_tsc=True)
    assert st_req == "FAIL" and "--require-tsc" in det_req


# --------------------------------------------------------------------------- #
# Stage 3: Static & Diff Hygiene (positive + negative)
# --------------------------------------------------------------------------- #


def test_h26_duplicate_defs_catches_duplicates_and_allows_overloads(pre_ci):
    src = (
        "from typing import overload\n"
        "@overload\n"
        "def f(x: int) -> int: ...\n"
        "@overload\n"
        "def f(x: str) -> str: ...\n"
        "def f(x):\n"
        "    return x\n"
        "def dup():\n"
        "    return 1\n"
        "def dup():\n"
        "    return 2\n"
        "class Foo:\n"
        "    pass\n"
        "class Foo:\n"
        "    pass\n"
    )
    got = pre_ci.find_duplicate_top_level_defs(src)
    assert got == {"dup": [8, 10], "Foo": [12, 14]}


def test_h37_load_map_catches_direct_calls_and_honors_allowlist(pre_ci):
    bad = "cmap = store.load_map(engine)\n"
    assert len(pre_ci.find_load_map_violations("memory/fabric.py", bad)) == 1
    # Allowed in _RECORDED_READERS
    assert pre_ci.find_load_map_violations("workmap/clients/store.py", bad) == []
    assert pre_ci.find_load_map_violations("workmap/clients/wall.py", bad) == []
    # Allowed when wrapped in map_for(
    wrapped = "cmap = wall.map_for(turn, store.load_map(engine))\n"
    assert pre_ci.find_load_map_violations("memory/fabric.py", wrapped) == []
    # Comments and def lines ignored
    commented = "# store.load_map(engine)\ndef load_map(engine):\n    pass\n"
    assert pre_ci.find_load_map_violations("memory/fabric.py", commented) == []


def test_bare_sleep_catches_test_and_async_src_and_allows_yield_zero(pre_ci):
    test_src = (
        "import asyncio, time\n"
        "def test_a():\n"
        "    time.sleep(0.1)\n"
        "async def test_b():\n"
        "    await asyncio.sleep(0)\n"
        "    await asyncio.sleep(0.0)\n"
        "    await asyncio.sleep(0.05)\n"
    )
    hits = pre_ci.find_bare_sleep_calls("tests/test_sample.py", test_src)
    assert len(hits) == 2
    assert any(":3:" in h and "time.sleep" in h for h in hits)
    assert any(":7:" in h and "asyncio.sleep" in h for h in hits)
    # Added-lines scoping
    assert pre_ci.find_bare_sleep_calls("tests/test_sample.py", test_src, added_lines={5, 6}) == []

    src_code = (
        "import time\n"
        "def sync_helper():\n"
        "    time.sleep(0.1)\n"
        "async def async_handler():\n"
        "    def to_thread_worker():\n"
        "        time.sleep(0.05)\n"
        "    time.sleep(0.2)\n"
    )
    src_hits = pre_ci.find_bare_sleep_calls("src/iron_jarvis/foo.py", src_code)
    assert len(src_hits) == 1 and ":7:" in src_hits[0]


def test_bare_isjunction_catches_direct_call_and_allows_getattr(pre_ci):
    code = (
        "import os\n"
        "safe = getattr(os.path, 'isjunction', None)\n"
        "if callable(safe):\n"
        "    safe('x')\n"
        "bad = os.path.isjunction('y')\n"
    )
    assert pre_ci.find_bare_isjunction_calls("src/iron_jarvis/x.py", code) == [5]
    assert pre_ci.find_bare_isjunction_calls("src/iron_jarvis/x.py", code, added_lines={2, 3, 4}) == []


def test_secret_literals_catches_constructed_shapes_and_passes_clean(pre_ci):
    # Assemble every fake credential from pieces at runtime so this test file
    # contains zero secret-shaped literals.
    fake_openai = "sk-" + "proj-" + "FakeExample0123456789Abcdef"
    fake_gh = "gh" + "p_" + "A" * 36
    fake_google = "AI" + "za" + "SyD" + "0123456789abcdefghijklmnopqrstuv"
    fake_aws = "AK" + "IA" + "0123456789ABCDEF"
    fake_mongo = "mongodb+srv://u:" + "pw@cluster0.ab12c.mongo" + "db.net/db"
    fake_pem = "-----BEGIN " + "RSA PRIVATE KEY-----"
    lines = [
        (1, "normal = 'hello world'"),
        (2, f"a = '{fake_openai}'"),
        (3, f"b = '{fake_gh}'"),
        (4, f"c = '{fake_google}'"),
        (5, f"d = '{fake_aws}'"),
        (6, f"e = '{fake_mongo}'"),
        (7, f"f = '{fake_pem}'"),
    ]
    hits = pre_ci.find_secret_literals_in_lines("tests/fake.py", lines)
    assert len(hits) == 6, hits
    assert all(":1:" not in h for h in hits)


def test_secret_literals_all_mode_catches_mongodb_uri_containing_s_in_git_repo(pre_ci, tmp_path):
    """Regression guard: POSIX ERE `[^\\s]` treated 's' as a negated literal,
    causing `git grep -E` to miss MongoDB Atlas URIs whose password or host
    contained 's' (e.g. `cluster0`). Python-side scanning catches them cleanly."""
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    repo = tmp_path / "mini_git"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    uri = "mongodb+srv://user:" + "secretpass@cluster0.ab12c.mongo" + "db.net/prod"
    (repo / "leak.py").write_text(f"DB = '{uri}'\n", encoding="utf-8")
    subprocess.run(["git", "add", "leak.py"], cwd=str(repo), check=True)

    st, det = pre_ci.check_secret_literals(repo, "all", [], {})
    assert st == "FAIL" and "leak.py:1" in det and "MongoDB Atlas" in det

    # Clean repo passes
    (repo / "leak.py").write_text("DB = 'sqlite:///local.db'\n", encoding="utf-8")
    st_ok, det_ok = pre_ci.check_secret_literals(repo, "all", [], {})
    assert st_ok == "PASS", det_ok


def test_spaced_dashes_catches_ui_copy_and_ignores_comments(pre_ci):
    ts = (
        "// comment — allowed\n"
        "/* block — allowed */\n"
        "export const OK = 'plain copy without dash aside';\n"
        "export const BAD_EM = 'Step one \u2014 step two';\n"
        "export const BAD_EN = 'Range \u2013 value';\n"
    )
    hits = pre_ci.find_spaced_dashes_in_ts("dashboard/components/Demo.tsx", ts)
    assert hits == [
        "dashboard/components/Demo.tsx:4",
        "dashboard/components/Demo.tsx:5",
    ]
    assert (
        pre_ci.find_spaced_dashes_in_ts(
            "dashboard/components/Demo.tsx", ts, added_lines={1, 2, 3}
        )
        == []
    )


def test_monolith_ratchet_catches_growth_and_passes_within_ceiling(pre_ci, tmp_path):
    # Live repo must pass its own ratchet
    st, det = pre_ci.check_monolith_ratchet(REPO_ROOT, "all", [])
    assert st == "PASS", det

    # Synthetic repo: exceeding ceiling fails; staying under ceiling passes
    mini = tmp_path / "ratchet"
    target = mini / "src" / "iron_jarvis" / "daemon" / "app.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x = 1\n" * 12, encoding="utf-8")
    caps = {"src/iron_jarvis/daemon/app.py": 10}
    st_bad, det_bad = pre_ci.check_monolith_ratchet(
        mini, "diff", ["src/iron_jarvis/daemon/app.py"], ceilings=caps
    )
    assert st_bad == "FAIL" and "exceeds ratchet ceiling 10" in det_bad

    # CRLF normalization: 8 lines with \r\n must count as 9 lines (not double)
    target.write_bytes(b"x = 1\r\n" * 8)
    st_ok, det_ok = pre_ci.check_monolith_ratchet(
        mini, "diff", ["src/iron_jarvis/daemon/app.py"], ceilings=caps
    )
    assert st_ok == "PASS", det_ok


def test_module_boundaries_catch_py_and_ts_upward_imports(pre_ci, tmp_path):
    # Live repo must have zero boundary violations
    st, det = pre_ci.check_module_boundaries(REPO_ROOT, "all", [])
    assert st == "PASS", det

    mini = tmp_path / "bounds"
    bad_py = mini / "src" / "iron_jarvis" / "kits" / "bad.py"
    bad_py.parent.mkdir(parents=True, exist_ok=True)
    bad_py.write_text("from ..daemon import chat_turn\n", encoding="utf-8")
    st_py, det_py = pre_ci.check_module_boundaries(
        mini, "diff", ["src/iron_jarvis/kits/bad.py"]
    )
    assert st_py == "FAIL" and "iron_jarvis.daemon.chat_turn" in det_py

    # Comment mentioning chat_turn is ignored
    bad_py.write_text("# never import chat_turn here\nfrom ..core import ids\n", encoding="utf-8")
    st_py_ok, det_py_ok = pre_ci.check_module_boundaries(
        mini, "diff", ["src/iron_jarvis/kits/bad.py"]
    )
    assert st_py_ok == "PASS", det_py_ok

    bad_ts = mini / "dashboard" / "components" / "plugins" / "Bad.tsx"
    bad_ts.parent.mkdir(parents=True, exist_ok=True)
    bad_ts.write_text("import { foo } from '@/app/chat/page';\n", encoding="utf-8")
    st_ts, det_ts = pre_ci.check_module_boundaries(
        mini, "diff", ["dashboard/components/plugins/Bad.tsx"]
    )
    assert st_ts == "FAIL" and "Bad.tsx:1:" in det_ts

    # Earlier valid import must NOT shift line numbers or false-positive on prose strings
    bad_ts.write_text(
        'import { useState } from "react";\n'
        'const msg = "moved from \'@/app/chat/page\'";\n'
        "export const ok = msg;\n",
        encoding="utf-8",
    )
    st_prose, det_prose = pre_ci.check_module_boundaries(
        mini, "diff", ["dashboard/components/plugins/Bad.tsx"]
    )
    assert st_prose == "PASS", det_prose

    bad_ts.write_text(
        'import { useState } from "react";\n'
        "const a = 1;\n"
        "import {\n"
        "  foo,\n"
        "} from '@/app/chat/page';\n",
        encoding="utf-8",
    )
    st_ml, det_ml = pre_ci.check_module_boundaries(
        mini, "diff", ["dashboard/components/plugins/Bad.tsx"]
    )
    assert st_ml == "FAIL" and "Bad.tsx:3:" in det_ml

    bad_ts.write_text(
        "const load = () => import('@/app/chat/page');\n",
        encoding="utf-8",
    )
    st_dyn, det_dyn = pre_ci.check_module_boundaries(
        mini, "diff", ["dashboard/components/plugins/Bad.tsx"]
    )
    assert st_dyn == "FAIL" and "Bad.tsx:1:" in det_dyn

    # Commented import is ignored
    bad_ts.write_text(
        "/* import { foo } from '@/app/chat/page'; */\nexport const ok = 1;\n",
        encoding="utf-8",
    )
    st_cmt, det_cmt = pre_ci.check_module_boundaries(
        mini, "diff", ["dashboard/components/plugins/Bad.tsx"]
    )
    assert st_cmt == "PASS", det_cmt


def test_cli_diff_smoke_exits_zero(pre_ci):
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--diff",
            "--base",
            "61b7191a9e71fe3c3bf2f1f2742342d031a249ca",
            "--skip-tsc",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    assert "Summary:" in proc.stdout and "0 failed" in proc.stdout
