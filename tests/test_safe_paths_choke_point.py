"""Permanent AST choke-point gate and unit test suite for ``core/safe_paths.py``
(Pattern 2: Centralized Safe Path / Lexical UNC / NTFS Junction Choke Point).

All tests run 100% offline with zero network/SMB I/O, zero ``sleep(``, zero
secret-shaped literals, CRLF-normalized source reads, and full Windows + Linux
portability.
"""

from __future__ import annotations

import ast
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core import safe_paths as SP

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "iron_jarvis"

#: Duplicate helper function names banned from being redefined outside
#: ``core/safe_paths.py``. (Re-exporting via ``from ..core.safe_paths import ...``
#: is permitted and encouraged for backward compatibility.)
BANNED_DUPLICATE_HELPER_DEFS: frozenset[str] = frozenset({
    "_is_link_or_junction",
    "is_link_or_junction",
    "_is_link_or_junc",
    "_is_reparse_or_link",
    "_is_symlink_or_junction",
    "_entry_is_link_or_junction",
    "_is_link_or_junction_cc",
    "_is_link_or_junction_entry",
    "_has_link_or_junction_ancestor",
    "has_link_or_junction_ancestor",
    "_has_link_or_junction_ancestor_cc",
    "_has_link_ancestor",
    "_has_ancestor_link_or_junction",
    "_network_spelling",
    "network_spelling",
    "_has_network_link",
    "_link_hop_network",
    "_is_network_folder",
    "_is_network_or_network_link",
    "_link_targets_network",
    "_link_reaches_network",
    "_is_unc_or_device_path",
    "is_unc_or_device_path",
    "_is_unc_or_device_spelling",
    "_strip_local_long_prefix",
    "_strip_local_win_prefix",
})

#: Strictly minimal documented allowlist for low-level reparse metadata parsers
#: outside ``core/safe_paths.py``.
REPARSE_METADATA_ALLOWLIST: frozenset[str] = frozenset({
    # Low-level dialog target inspector distinguishing same-file cloud/WOF/dedup
    # reparse tags alongside hard-link counts (H-15 / Leap 35-b).
    "desktop/acting.py",
    # Windows Store App Execution Alias binary reparse buffer parser
    # (IO_REPARSE_TAG_APPEXECLINK = 0x8000001B).
    "terminals/app_alias.py",
    # In-process C-function audit hook closure (deliberately zero module imports).
    "documents/data_sandbox.py",
    # Stage 2 wire migrates iron_proxy/service.py (owned by W2-A in Stage 1).
    "iron_proxy/service.py",
})


def _read_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _iter_prod_py_files() -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for p in sorted(SRC_ROOT.rglob("*.py")):
        rel = p.relative_to(SRC_ROOT).as_posix()
        if rel.startswith("harness_bench/tasks/"):
            continue
        out.append((rel, p))
    return out


def _find_bare_isjunction(source: str, filename: str = "<mem>") -> list[int]:
    tree = ast.parse(source, filename=filename)
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "isjunction":
            lines.append(node.lineno)
    return sorted(lines)


def _find_getattr_isjunction(source: str, filename: str = "<mem>") -> list[int]:
    tree = ast.parse(source, filename=filename)
    lines: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "isjunction"
        ):
            lines.append(node.lineno)
    return sorted(lines)


def _find_banned_helper_defs(source: str, filename: str = "<mem>") -> list[tuple[int, str]]:
    tree = ast.parse(source, filename=filename)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in BANNED_DUPLICATE_HELPER_DEFS:
                hits.append((node.lineno, node.name))
    return sorted(hits)


def _find_raw_reparse_checks(source: str, filename: str = "<mem>") -> list[int]:
    """Detect raw ``FILE_ATTRIBUTE_REPARSE_POINT`` / ``st_reparse_tag`` /
    ``IO_REPARSE_TAG_*`` / ``st_file_attributes & 0x400`` checks via AST."""
    tree = ast.parse(source, filename=filename)
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in (
            "FILE_ATTRIBUTE_REPARSE_POINT",
            "IO_REPARSE_TAG_MOUNT_POINT",
            "IO_REPARSE_TAG_SYMLINK",
            "st_reparse_tag",
        ):
            lines.add(node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in (
                "FILE_ATTRIBUTE_REPARSE_POINT",
                "IO_REPARSE_TAG_MOUNT_POINT",
                "IO_REPARSE_TAG_SYMLINK",
                "st_reparse_tag",
            ):
                lines.add(node.lineno)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitAnd):
            for side in (node.left, node.right):
                if isinstance(side, ast.Constant) and side.value == 0x400:
                    lines.add(node.lineno)
    return sorted(lines)


def _make_dir_link(link: Path, target: Path) -> bool:
    """Create a real NTFS junction on Windows or directory symlink on POSIX."""
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# 1. Permanent AST Choke-Point Lint Gates
# --------------------------------------------------------------------------- #


def test_ast_zero_bare_os_path_isjunction_anywhere_in_src() -> None:
    """Ban bare ``os.path.isjunction(`` everywhere in ``src/iron_jarvis/``
    (breaks on Linux CI; all callers must route through ``core.safe_paths``)."""
    offenders: list[str] = []
    for rel, path in _iter_prod_py_files():
        for lineno in _find_bare_isjunction(_read_lf(path), filename=rel):
            offenders.append(f"{rel}:{lineno}")
    assert offenders == [], f"Bare .isjunction references found: {offenders}"


def test_ast_zero_getattr_isjunction_outside_safe_paths() -> None:
    """Ban raw ``getattr(os.path, 'isjunction', ...)`` outside ``core/safe_paths.py``."""
    offenders: list[str] = []
    for rel, path in _iter_prod_py_files():
        if rel == "core/safe_paths.py":
            continue
        for lineno in _find_getattr_isjunction(_read_lf(path), filename=rel):
            offenders.append(f"{rel}:{lineno}")
    assert offenders == [], f"Raw getattr(..., 'isjunction') outside core/safe_paths.py: {offenders}"


def test_ast_zero_duplicate_safe_path_helper_defs_outside_safe_paths() -> None:
    """Ban new duplicate safe-path helper ``def``s outside ``core/safe_paths.py``."""
    offenders: list[str] = []
    for rel, path in _iter_prod_py_files():
        if rel == "core/safe_paths.py":
            continue
        for lineno, name in _find_banned_helper_defs(_read_lf(path), filename=rel):
            offenders.append(f"{rel}:{lineno} def {name}")
    assert offenders == [], f"Duplicate safe-path helper defs found: {offenders}"


def test_ast_zero_raw_reparse_bitmasks_outside_allowlist() -> None:
    """Ban raw Windows reparse attribute/tag bitmasks outside ``core/safe_paths.py``
    and the minimal documented low-level allowlist."""
    offenders: list[str] = []
    for rel, path in _iter_prod_py_files():
        if rel == "core/safe_paths.py" or rel in REPARSE_METADATA_ALLOWLIST:
            continue
        for lineno in _find_raw_reparse_checks(_read_lf(path), filename=rel):
            offenders.append(f"{rel}:{lineno}")
    assert offenders == [], f"Raw reparse checks outside allowlist: {offenders}"


def test_ast_lint_detectors_are_non_vacuous() -> None:
    """Falsifiability guard: prove every AST detector catches synthetic violations."""
    sample = (
        "import os, stat\n"
        "def _is_link_or_junction(p):\n"
        "    if os.path.isjunction(p): return True\n"
        "    fn = getattr(os.path, 'isjunction', None)\n"
        "    return bool(getattr(os.lstat(p), 'st_file_attributes', 0) & 0x400)\n"
        "def _network_spelling(s):\n"
        "    return s.startswith('\\\\\\\\')\n"
        "def _has_link_or_junction_ancestor(p):\n"
        "    return getattr(os.lstat(p), 'st_reparse_tag', 0) == stat.IO_REPARSE_TAG_MOUNT_POINT\n"
    )
    assert _find_bare_isjunction(sample) == [3]
    assert _find_getattr_isjunction(sample) == [4]
    assert _find_banned_helper_defs(sample) == [
        (2, "_is_link_or_junction"),
        (6, "_network_spelling"),
        (8, "_has_link_or_junction_ancestor"),
    ]
    assert set(_find_raw_reparse_checks(sample)) == {5, 9}


def test_safe_paths_stdlib_only_and_no_core_to_tools_inversion() -> None:
    """``core/safe_paths.py`` must import ONLY stdlib (+ sibling ``.pathcase``),
    ``core/fs_policy.py`` and ``core/auto_approve.py`` must not import
    ``tools.base._network_spelling``, and ``tools.base`` preserves backward-compat
    re-exports."""
    import sys

    stdlib = set(sys.stdlib_module_names)
    tree = ast.parse(_read_lf(SRC_ROOT / "core" / "safe_paths.py"), filename="core/safe_paths.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                assert top in stdlib, f"Non-stdlib import in core/safe_paths.py: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                assert node.level == 1 and node.module in (None, "pathcase"), (
                    f"Unexpected relative import in core/safe_paths.py: level={node.level} module={node.module}"
                )
            else:
                top = (node.module or "").split(".", 1)[0]
                assert top in stdlib, f"Non-stdlib import in core/safe_paths.py: {node.module}"

    for core_mod in ("core/fs_policy.py", "core/auto_approve.py"):
        src = _read_lf(SRC_ROOT / core_mod)
        assert "from ..tools.base import _network_spelling" not in src, core_mod

    from iron_jarvis.tools import base as tools_base

    assert tools_base._network_spelling is SP.is_network_spelling
    assert tools_base._walk_links_safe is SP.walk_links_safe
    assert tools_base._strip_local_long_prefix is SP.strip_local_long_prefix


# --------------------------------------------------------------------------- #
# 2. Lexical UNC / Device / NT Object Manager / NUL Checks (ZERO I/O)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw",
    [
        r"\\attacker.invalid\share\secret.txt",
        "//attacker.invalid/share/secret.txt",
        r"\/attacker.invalid\share\secret.txt",
        r"/\attacker.invalid/share/secret.txt",
        r"\\?\UNC\attacker.invalid\share\secret.txt",
        r"\\.\UNC\attacker.invalid\share\secret.txt",
        r"\??\UNC\attacker.invalid\share\secret.txt",
        "/??/UNC/attacker.invalid/share/secret.txt",
        r"\\.\pipe\evil",
        r"\\?\GLOBALROOT\Device\Mup\attacker.invalid\share",
        r"\\?\Volume{01234567-89ab-cdef-0123-456789abcdef}\secret.txt",
        r"\??",
        "/??",
        # C22-C6: repeated-slash NT Object Manager variants MUST be rejected
        r"\??\\C:\Users\secret.txt",
        "/??//C:/Users/secret.txt",
        "safe\x00evil.txt",
    ],
)
def test_lexical_unc_device_rejected_with_zero_io(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Filesystem I/O forbidden during lexical check")

    monkeypatch.setattr(os, "stat", _boom)
    monkeypatch.setattr(os, "lstat", _boom)
    monkeypatch.setattr(Path, "resolve", _boom)

    assert SP.is_unc_or_device_path(raw) is True
    assert SP.is_network_spelling(raw) is True
    reason = SP.network_spelling_reason(raw)
    assert "another computer" in reason and "session workspace" in reason


def test_local_long_drive_and_drive_relative_and_quotes() -> None:
    # Single-separator extended local drive prefixes:
    # rejected by strict is_unc_or_device_path(), allowed by is_network_spelling().
    for local_long in (r"\\?\C:\Users\work", r"\\.\C:\Users\work", r"\??\C:\Users\work", "/??/C:/Users/work"):
        assert SP.is_unc_or_device_path(local_long) is True
        assert SP.is_network_spelling(local_long) is False
        assert SP.strip_local_long_prefix(local_long) == r"C:\Users\work"

    # Benign local paths
    for ok in (r"C:\Users\work", "/usr/local/bin", "docs/report.pdf", ""):
        assert SP.is_unc_or_device_path(ok) is False
        assert SP.is_network_spelling(ok) is False
        assert SP.network_spelling_reason(ok) == ""

    # Drive-relative opt-in
    assert SP.is_unc_or_device_path("C:sub", reject_drive_relative=False) is False
    assert SP.is_unc_or_device_path("C:sub", reject_drive_relative=True) is True
    assert SP.is_unc_or_device_path("C:", reject_drive_relative=True) is True
    assert SP.is_unc_or_device_path(r"C:\sub", reject_drive_relative=True) is False

    # Quoted UNC opt-in
    assert SP.is_unc_or_device_path(r'"\\server\share"', strip_quotes=True) is True
    assert SP.is_unc_or_device_path("'//server/share'", strip_quotes=True) is True

    # CLI argument helper (records_tools C21-C12)
    assert SP.is_network_arg_spelling("--out=\\\\server\\share\\a.txt") is True
    assert SP.is_network_arg_spelling("file://server/share/a.txt") is True
    assert SP.is_network_arg_spelling("https://example.com/path?a=1") is False


# --------------------------------------------------------------------------- #
# 3. Symlink, NTFS Junction, OneDrive Cloud Placeholder & Portability Tests
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tag", [0x9000001A, 0x9000101A, 0x9000701A, 0x9000F01A])
def test_onedrive_cloud_placeholder_reparse_tags(
    tag: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SP.is_cloud_placeholder_tag(tag) is True
    assert SP.is_same_file_reparse_tag(tag) is True
    assert SP.is_name_surrogate_reparse_tag(tag) is False

    fake_st = SimpleNamespace(
        st_mode=stat.S_IFDIR | 0o755,
        st_file_attributes=0x410,
        st_reparse_tag=tag,
    )
    monkeypatch.setattr(os, "lstat", lambda _p, *a, **k: fake_st)

    # Default (allow_cloud_placeholders=True) permits OneDrive Files On-Demand placeholders.
    assert SP.is_link_or_junction("C:/OneDrive/Docs") is False
    assert SP.is_link_or_junction("C:/OneDrive/Docs", allow_cloud_placeholders=True) is False
    # Explicit strict mode rejects non-surrogate cloud placeholders.
    assert SP.is_link_or_junction("C:/OneDrive/Docs", allow_cloud_placeholders=False) is True


@pytest.mark.parametrize("tag", [0x9000001C, 0x80000013, 0x80000017])
def test_projfs_and_same_file_reparse_tags(
    tag: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SP.is_same_file_reparse_tag(tag) is True
    assert SP.is_name_surrogate_reparse_tag(tag) is False
    fake_st = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o644,
        st_file_attributes=0x400,
        st_reparse_tag=tag,
    )
    monkeypatch.setattr(os, "lstat", lambda _p, *a, **k: fake_st)
    assert SP.is_link_or_junction("C:/proj/file.txt") is False
    assert SP.is_link_or_junction("C:/proj/file.txt", allow_cloud_placeholders=True) is False
    assert SP.is_link_or_junction("C:/proj/file.txt", allow_cloud_placeholders=False) is True


@pytest.mark.parametrize("tag", [0x8000001B, 0xC0000004, 0x12345678, 0])
def test_unknown_and_zero_tag_reparse_points_fail_closed(
    tag: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unknown / redirecting non-surrogate reparse tags (AppExecLink 0x8000001B,
    HSM 0xC0000004, arbitrary unknown 0x12345678) and ``0x400`` with missing/zero
    ``st_reparse_tag`` MUST always fail closed, even under default
    ``allow_cloud_placeholders=True``."""
    assert SP.is_same_file_reparse_tag(tag) is False
    fake_st = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o644,
        st_file_attributes=0x400,
        st_reparse_tag=tag,
    )
    monkeypatch.setattr(os, "lstat", lambda _p, *a, **k: fake_st)
    assert SP.is_link_or_junction("C:/app/reparse.exe") is True
    assert SP.is_link_or_junction("C:/app/reparse.exe", allow_cloud_placeholders=True) is True
    assert SP.is_link_or_junction("C:/app/reparse.exe", allow_cloud_placeholders=False) is True


def test_migrated_callers_allow_onedrive_cloud_placeholders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression pin: migrated callers (maintenance, undo, etc.) must NOT
    falsely reject Windows OneDrive Files On-Demand cloud placeholders."""
    from iron_jarvis import maintenance as M
    from iron_jarvis.tools import undo as UNDO

    onedrive = tmp_path / "OneDrive"
    onedrive.mkdir()
    doc = onedrive / "tax_2025.pdf"
    doc.write_text("tax", encoding="utf-8")

    real_lstat = os.lstat

    def _mock_onedrive_lstat(p: Any, *a: Any, **k: Any) -> Any:
        st = real_lstat(p, *a, **k)
        if Path(str(p)) in (onedrive, doc):
            return SimpleNamespace(
                st_mode=st.st_mode,
                st_file_attributes=0x410,
                st_reparse_tag=0x9000101A,
            )
        return st

    monkeypatch.setattr(os, "lstat", _mock_onedrive_lstat)
    assert M._has_link_ancestor(doc) is False
    assert UNDO._raw_path_has_link(onedrive, str(doc)) is None


@pytest.mark.parametrize("tag", [0xA0000003, 0xA000000C, 0xA000001D])
def test_name_surrogate_reparse_tags_always_detected(
    tag: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SP.is_name_surrogate_reparse_tag(tag) is True
    fake_st = SimpleNamespace(
        st_mode=stat.S_IFDIR | 0o755,
        st_file_attributes=0x410,
        st_reparse_tag=tag,
    )
    monkeypatch.setattr(os, "lstat", lambda _p, *a, **k: fake_st)
    assert SP.is_link_or_junction("C:/repo/junc", allow_cloud_placeholders=True) is True
    assert SP.is_link_or_junction("C:/repo/junc", allow_cloud_placeholders=False) is True


def test_real_junction_or_symlink_and_linux_portability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "inside.txt").write_text("secret", encoding="utf-8")
    link = tmp_path / "dir_link"
    if not _make_dir_link(link, target):
        pytest.skip("OS refused creating directory junction/symlink")

    assert SP.is_link_or_junction(link) is True
    assert SP.is_link_or_junction(link, allow_cloud_placeholders=True) is True
    assert SP.is_link_or_junction(target) is False
    assert SP.is_link_or_junction(tmp_path / "does_not_exist") is False

    # DirEntry fast path matches Path check.
    with os.scandir(tmp_path) as it:
        by_name = {e.name: e for e in it}
    assert SP.entry_is_link_or_junction(by_name["dir_link"]) is True
    assert SP.entry_is_link_or_junction(by_name["target"]) is False

    # Linux portability: simulate missing os.path.isjunction cleanly.
    monkeypatch.setattr(os.path, "isjunction", None, raising=False)
    assert SP.is_junction(target) is False
    # Error handling options
    def _denied(_p: Any, *a: Any, **k: Any) -> Any:
        err = PermissionError(13, "Access is denied")
        err.winerror = 123  # type: ignore[attr-defined]
        raise err

    monkeypatch.setattr(os, "lstat", _denied)
    assert SP.is_link_or_junction(target, fail_closed=True) is True
    assert SP.is_link_or_junction(target, fail_closed=False) is False
    assert SP.is_link_or_junction(target, ignore_winerrors=frozenset({123})) is False
    with pytest.raises(PermissionError):
        SP.is_link_or_junction(target, raise_on_error=True)


# --------------------------------------------------------------------------- #
# 4. Top-Down Ancestor Walk, POSIX OS Exemptions, Network Link & Confinement
# --------------------------------------------------------------------------- #


def test_ancestor_walk_top_down_and_cache_and_junction_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    (outside / "nested").mkdir(parents=True)
    junc = tmp_path / "evil_junc"
    if not _make_dir_link(junc, outside):
        pytest.skip("OS refused creating directory junction/symlink")

    probed_lstat: list[str] = []
    probed_resolve: list[str] = []
    real_lstat = os.lstat
    real_resolve = Path.resolve

    def _spy_lstat(p: Any, *a: Any, **kw: Any) -> Any:
        probed_lstat.append(str(p))
        return real_lstat(p, *a, **kw)

    def _spy_resolve(self: Path, *a: Any, **kw: Any) -> Path:
        probed_resolve.append(str(self))
        return real_resolve(self, *a, **kw)

    monkeypatch.setattr(os, "lstat", _spy_lstat)
    monkeypatch.setattr(Path, "resolve", _spy_resolve)

    # Top-down walk rejects junc BEFORE lstat/resolve ever touches child `nested`.
    assert SP.has_link_or_junction_ancestor(junc / "nested") is True
    assert not any("nested" in p for p in probed_lstat), probed_lstat
    assert probed_resolve == []

    # Bounded walk rejects a junctioned root BEFORE calling Path.resolve().
    probed_lstat.clear()
    probed_resolve.clear()
    assert SP.has_link_or_junction_ancestor(junc / "nested", root=junc) is True
    assert probed_resolve == []

    # Per-scan _cache memoizes clean ancestors across calls.
    normal = tmp_path / "clean"
    normal.mkdir()
    a, b = normal / "a.txt", normal / "b.txt"
    a.write_text("1", encoding="utf-8")
    b.write_text("2", encoding="utf-8")
    cache: dict[str, bool] = {}
    probed_lstat.clear()
    assert SP.has_link_or_junction_ancestor(a, _cache=cache) is False
    first_count = len(probed_lstat)
    probed_lstat.clear()
    assert SP.has_link_or_junction_ancestor(b, _cache=cache) is False
    # Only `b.txt` itself should be lstat'd on the second pass.
    assert len(probed_lstat) == 1 and len(probed_lstat) < first_count


def test_posix_os_symlink_exemptions_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off Windows, ``/var``, ``/tmp``, ``/etc`` ancestors are exempted;
    on Windows, nothing is exempted."""
    from pathlib import PurePosixPath

    fake_links = {"/var", "/tmp", "/etc"}
    monkeypatch.setattr(SP, "is_link_or_junction", lambda p, **_k: str(p).replace("\\", "/") in fake_links)
    monkeypatch.setattr(SP, "_anchor_without_resolve", lambda raw: PurePosixPath(raw))

    monkeypatch.setattr(os, "name", "posix")
    for p in ("/var/folders/x/work/a.txt", "/tmp/pytest-1/a.txt", "/etc/app/conf.toml"):
        assert SP.has_link_or_junction_ancestor(p) is False, p

    # Real user symlink under /tmp is STILL rejected off Windows!
    fake_links.add("/tmp/pytest-1/evil_link")
    assert SP.has_link_or_junction_ancestor("/tmp/pytest-1/evil_link/secret.txt") is True

    # On Windows, /var / /tmp / /etc are NEVER exempted.
    monkeypatch.setattr(os, "name", "nt")
    assert SP.has_link_or_junction_ancestor("/var/folders/x/work/a.txt") is True


def test_has_network_link_multi_hop_and_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    j1 = tmp_path / "j1"
    j2 = tmp_path / "j2"
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"

    targets = {
        str(j2): str(j1),
        str(j1): r"\\attacker.invalid\share\loot",
        str(loop_a): str(loop_b),
        str(loop_b): str(loop_a),
    }
    real_islink = os.path.islink
    real_readlink = os.readlink
    lstat_seen: list[str] = []
    real_lstat = os.lstat

    monkeypatch.setattr(
        os.path, "islink", lambda p: True if str(p) in targets else real_islink(p)
    )
    monkeypatch.setattr(
        os, "readlink", lambda p: targets[str(p)] if str(p) in targets else real_readlink(p)
    )
    monkeypatch.setattr(
        os, "lstat", lambda p, *a, **k: (lstat_seen.append(str(p)), real_lstat(p, *a, **k))[1]
    )

    assert SP.has_network_link(j2 / "child_sentinel.txt") is True
    assert not any("child_sentinel" in s for s in lstat_seen)
    assert SP.has_network_link(loop_a / "file.txt", max_hops=4) is True
    assert SP.has_network_link(tmp_path / "plain.txt") is False


def test_resolve_confined_and_pathcase_within_parity(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    sub = root / "notes"
    sub.mkdir()
    f = sub / "ok.txt"
    f.write_text("hello", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top-secret", encoding="utf-8")

    # Confined child, benign internal `..` staying under root, and equal root
    assert SP.resolve_confined("notes/ok.txt", root) == f.resolve()
    assert SP.resolve_confined("notes/../notes/ok.txt", root, reject_links=True) == f.resolve()
    assert SP.has_link_or_junction_ancestor(root / "notes" / ".." / "notes" / "ok.txt", root=root) is False
    assert SP.has_link_or_junction_ancestor(root / ".." / "outside" / "secret.txt", root=root) is True
    assert SP.resolve_confined(".", root, allow_equal=True) == root.resolve()
    with pytest.raises(PermissionError):
        SP.resolve_confined(".", root, allow_equal=False)

    # Traversal escape, UNC, device, drive-relative all refused
    for bad in (
        "../outside/secret.txt",
        str(outside / "secret.txt"),
        r"\\attacker.invalid\share\x",
        "//attacker.invalid/share/x",
        r"\??\UNC\attacker.invalid\share\x",
        "C:relative.txt",
    ):
        with pytest.raises(PermissionError):
            SP.resolve_confined(bad, root)

    # Real junction escape refused even when inside root (including `evil_junc/../ok.txt`)
    junc = root / "escape_junc"
    if _make_dir_link(junc, outside):
        with pytest.raises(PermissionError):
            SP.resolve_confined("escape_junc/secret.txt", root)
        assert SP.has_link_or_junction_ancestor(root / "escape_junc" / ".." / "notes" / "ok.txt", root=root) is True
        with pytest.raises(PermissionError):
            SP.resolve_confined("escape_junc/../notes/ok.txt", root, reject_links=True)
        # Even a junction pointing inside root is refused when reject_links=True
        inner_junc = root / "inner_junc"
        if _make_dir_link(inner_junc, sub):
            assert SP.resolve_confined("inner_junc/ok.txt", root, reject_links=False) == f.resolve()
            with pytest.raises(PermissionError):
                SP.resolve_confined("inner_junc/ok.txt", root, reject_links=True)


def test_walk_links_safe_rejects_drive_relative_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "dr_link"
    real_islink = os.path.islink
    real_readlink = os.readlink
    monkeypatch.setattr(os.path, "islink", lambda p: True if str(p) == str(link) else real_islink(p))
    monkeypatch.setattr(os, "readlink", lambda p: "D:foo" if str(p) == str(link) else real_readlink(p))
    with pytest.raises(PermissionError, match="drive-relative"):
        SP.walk_links_safe(link / "sub.txt", label="dr_link/sub.txt")
