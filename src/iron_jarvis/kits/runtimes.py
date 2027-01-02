"""Managed portable Node.js and Python runtimes for Iron Jarvis (Track 3 M3.1).

Keeps self-contained portable runtimes inside Iron Jarvis's own runtime folder
(``%APPDATA%/Iron Jarvis/runtimes/<runtime>-<ver>/`` for packaged installs, or
``<home>/runtimes/<runtime>-<ver>/`` for custom ``--root`` / test homes) so
tools work cleanly on machines without system Node.js or Python:

* Never mutates the user's system ``PATH`` or Windows registry.
* Every download requires explicit approval (``approved=True``).
* Every download streams into a private ``.staging`` directory, verifies its
  SHA-256 against a pinned digest in :data:`PINNED_RUNTIMES`, and
  unconditionally deletes staging files on mismatch or any error.
* Rejects zip-slip / tar path traversal and symlink escapes during extraction.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import sys
import tarfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..core import pathcase, procs
from ..core.safe_paths import has_link_or_junction_ancestor, is_link_or_junction

#: Maximum archive size accepted when downloading a managed runtime (256 MiB).
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
#: Network download timeout in seconds.
DOWNLOAD_TIMEOUT_S = 180.0
#: Receipt filename stored inside each verified managed runtime directory.
RECEIPT_FILE = ".ironjarvis-runtime.json"
#: Supported runtime identifiers in display order.
SUPPORTED_RUNTIMES: tuple[str, ...] = ("node", "python")

_LABELS: dict[str, str] = {
    "node": "Node.js",
    "python": "Python",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RX = re.compile(r"(\d+\.\d+\.\d+)")
_SAFE_SEGMENT_RE = re.compile(r"^[a-z0-9._-]+$")

#: Binary alias map -> (canonical runtime id, binary name inside extra_bins or primary).
_BINARY_ALIASES: dict[str, tuple[str, str | None]] = {
    "node": ("node", None),
    "node.exe": ("node", None),
    "nodejs": ("node", None),
    "npx": ("node", "npx"),
    "npx.cmd": ("node", "npx"),
    "npm": ("node", "npm"),
    "npm.cmd": ("node", "npm"),
    "python": ("python", None),
    "python.exe": ("python", None),
    "python3": ("python", "python3"),
    "py": ("python", None),
}


@dataclass(frozen=True)
class RuntimeSpec:
    """Pinned release specification for one portable runtime artifact."""

    runtime: str
    label: str
    version: str
    platform_key: tuple[str, str]
    url: str
    archive_kind: str  # "zip" | "tar.gz"
    sha256: str
    rel_bin: str
    extra_bins: dict[str, str] = field(default_factory=dict)


class RuntimeInstallError(RuntimeError):
    """Structured failure raised by :func:`install_runtime`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)


#: Pinned official upstream release archives and SHA-256 digests.
#: Node.js v22.14.0 LTS from https://nodejs.org/dist/v22.14.0/SHASUMS256.txt
#: Python 3.12.9 from astral-sh/python-build-standalone release 20250212 SHA256SUMS
PINNED_RUNTIMES: dict[str, dict[tuple[str, str], RuntimeSpec]] = {
    "node": {
        ("windows", "amd64"): RuntimeSpec(
            runtime="node",
            label="Node.js",
            version="22.14.0",
            platform_key=("windows", "amd64"),
            url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-win-x64.zip",
            archive_kind="zip",
            sha256="55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217",
            rel_bin="node.exe",
            extra_bins={"npx": "npx.cmd", "npm": "npm.cmd"},
        ),
        ("windows", "arm64"): RuntimeSpec(
            runtime="node",
            label="Node.js",
            version="22.14.0",
            platform_key=("windows", "arm64"),
            url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-win-arm64.zip",
            archive_kind="zip",
            sha256="2d71f5f9b2fffa33baa108c07d74b0d24e0c3dd8f441d567772ae0e3dd4b1a22",
            rel_bin="node.exe",
            extra_bins={"npx": "npx.cmd", "npm": "npm.cmd"},
        ),
        ("linux", "amd64"): RuntimeSpec(
            runtime="node",
            label="Node.js",
            version="22.14.0",
            platform_key=("linux", "amd64"),
            url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-linux-x64.tar.gz",
            archive_kind="tar.gz",
            sha256="9d942932535988091034dc94cc5f42b6dc8784d6366df3a36c4c9ccb3996f0c2",
            rel_bin="bin/node",
            extra_bins={"npx": "bin/npx", "npm": "bin/npm"},
        ),
        ("linux", "arm64"): RuntimeSpec(
            runtime="node",
            label="Node.js",
            version="22.14.0",
            platform_key=("linux", "arm64"),
            url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-linux-arm64.tar.gz",
            archive_kind="tar.gz",
            sha256="8cf30ff7250f9463b53c18f89c6c606dfda70378215b2c905d0a9a8b08bd45e0",
            rel_bin="bin/node",
            extra_bins={"npx": "bin/npx", "npm": "bin/npm"},
        ),
        ("darwin", "arm64"): RuntimeSpec(
            runtime="node",
            label="Node.js",
            version="22.14.0",
            platform_key=("darwin", "arm64"),
            url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-darwin-arm64.tar.gz",
            archive_kind="tar.gz",
            sha256="e9404633bc02a5162c5c573b1e2490f5fb44648345d64a958b17e325729a5e42",
            rel_bin="bin/node",
            extra_bins={"npx": "bin/npx", "npm": "bin/npm"},
        ),
        ("darwin", "amd64"): RuntimeSpec(
            runtime="node",
            label="Node.js",
            version="22.14.0",
            platform_key=("darwin", "amd64"),
            url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-darwin-x64.tar.gz",
            archive_kind="tar.gz",
            sha256="6698587713ab565a94a360e091df9f6d91c8fadda6d00f0cf6526e9b40bed250",
            rel_bin="bin/node",
            extra_bins={"npx": "bin/npx", "npm": "bin/npm"},
        ),
    },
    "python": {
        ("windows", "amd64"): RuntimeSpec(
            runtime="python",
            label="Python",
            version="3.12.9",
            platform_key=("windows", "amd64"),
            url=(
                "https://github.com/astral-sh/python-build-standalone/releases/download/"
                "20250212/cpython-3.12.9%2B20250212-x86_64-pc-windows-msvc-install_only.tar.gz"
            ),
            archive_kind="tar.gz",
            sha256="0689c8f88dceef4d0c27393fdf595833e8acedf532fcf4e9edc1dc79152e3bb5",
            rel_bin="python.exe",
            extra_bins={"python3": "python.exe", "pip": "Scripts/pip.exe"},
        ),
        ("linux", "amd64"): RuntimeSpec(
            runtime="python",
            label="Python",
            version="3.12.9",
            platform_key=("linux", "amd64"),
            url=(
                "https://github.com/astral-sh/python-build-standalone/releases/download/"
                "20250212/cpython-3.12.9%2B20250212-x86_64-unknown-linux-gnu-install_only.tar.gz"
            ),
            archive_kind="tar.gz",
            sha256="c7ad8230866c03c60bdcff1eb85b7901bb02b8ebb046dacc50f63179127936bf",
            rel_bin="bin/python3",
            extra_bins={"python3": "bin/python3", "pip": "bin/pip3"},
        ),
        ("linux", "arm64"): RuntimeSpec(
            runtime="python",
            label="Python",
            version="3.12.9",
            platform_key=("linux", "arm64"),
            url=(
                "https://github.com/astral-sh/python-build-standalone/releases/download/"
                "20250212/cpython-3.12.9%2B20250212-aarch64-unknown-linux-gnu-install_only.tar.gz"
            ),
            archive_kind="tar.gz",
            sha256="c5349011e3d52e024575b2e5b16c9c5580ff09cdd83926c097cc523fa8e7e95c",
            rel_bin="bin/python3",
            extra_bins={"python3": "bin/python3", "pip": "bin/pip3"},
        ),
        ("darwin", "arm64"): RuntimeSpec(
            runtime="python",
            label="Python",
            version="3.12.9",
            platform_key=("darwin", "arm64"),
            url=(
                "https://github.com/astral-sh/python-build-standalone/releases/download/"
                "20250212/cpython-3.12.9%2B20250212-aarch64-apple-darwin-install_only.tar.gz"
            ),
            archive_kind="tar.gz",
            sha256="8df8d5b1135b91efbdf4548f4f634971570abea701f1b7f8e7e95eae2e091298",
            rel_bin="bin/python3",
            extra_bins={"python3": "bin/python3", "pip": "bin/pip3"},
        ),
        ("darwin", "amd64"): RuntimeSpec(
            runtime="python",
            label="Python",
            version="3.12.9",
            platform_key=("darwin", "amd64"),
            url=(
                "https://github.com/astral-sh/python-build-standalone/releases/download/"
                "20250212/cpython-3.12.9%2B20250212-x86_64-apple-darwin-install_only.tar.gz"
            ),
            archive_kind="tar.gz",
            sha256="bec81a130f364883d019dffa8d1db0ae8da6f15a4b4da022598eba1817743494",
            rel_bin="bin/python3",
            extra_bins={"python3": "bin/python3", "pip": "bin/pip3"},
        ),
    },
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def current_platform_key() -> tuple[str, str]:
    """Return normalized ``(os_name, arch)`` for the current machine."""
    if sys.platform.startswith("win"):
        os_key = "windows"
    elif sys.platform == "darwin":
        os_key = "darwin"
    else:
        os_key = "linux"

    mach = (platform.machine() or "").strip().lower()
    if mach in ("amd64", "x86_64", "x64"):
        arch_key = "amd64"
    elif mach in ("arm64", "aarch64"):
        arch_key = "arm64"
    else:
        arch_key = mach or "amd64"
    return (os_key, arch_key)


def runtimes_root(home: Path | str) -> Path:
    """Return the managed runtimes directory for ``home``.

    In packaged desktop installs where ``home`` ends with ``.ironjarvis`` (e.g.
    ``%APPDATA%/Iron Jarvis/.ironjarvis``), runtimes live beside it at
    ``%APPDATA%/Iron Jarvis/runtimes``. For test or custom ``--root`` homes,
    runtimes stay strictly inside ``<home>/runtimes`` so tests and scratch
    installs never touch the owner's live ``%APPDATA%``.
    """
    h = Path(home)
    if h.name == ".ironjarvis":
        return h.parent / "runtimes"
    return h / "runtimes"


def get_pinned_spec(
    runtime: str,
    *,
    platform_key: tuple[str, str] | None = None,
) -> RuntimeSpec | None:
    """Look up the pinned :class:`RuntimeSpec` for ``runtime`` on this platform."""
    rt = str(runtime or "").strip().lower()
    by_plat = PINNED_RUNTIMES.get(rt)
    if not by_plat:
        return None
    pk = platform_key or current_platform_key()
    return by_plat.get(pk)


def _runtime_dir(root: Path, runtime: str, version: str) -> Path:
    rt = str(runtime).strip().lower()
    ver = str(version).strip()
    if not _SAFE_SEGMENT_RE.fullmatch(rt) or not _SAFE_SEGMENT_RE.fullmatch(ver):
        raise RuntimeInstallError("invalid_spec", "The requested runtime version name is invalid.")
    return root / f"{rt}-{ver}"


def _is_windows_store_stub(path_str: str) -> bool:
    if os.name != "nt":
        return False
    low = str(path_str or "").replace("/", "\\").lower()
    return "\\windowsapps\\" in low


def _safe_child_file(root_dir: Path, rel_path: str) -> Path | None:
    """Resolve ``rel_path`` strictly inside ``root_dir``.

    Rejects symlinks/junctions on intermediate directories. Allows a final
    file entry that is a safe intra-tree relative symlink (such as macOS/Linux
    ``bin/python3 -> python3.12`` or ``bin/npx -> ../lib/...``) ONLY when its
    resolved target is a regular file strictly inside ``root_dir``.
    """
    if not rel_path or os.path.isabs(rel_path):
        return None
    parts = Path(rel_path).parts
    if not parts or any(p in ("..", "") for p in parts):
        return None
    try:
        root_res = root_dir.resolve()
    except OSError:
        return None
    cur = root_dir
    for seg in parts[:-1]:
        cur = cur / seg
        if is_link_or_junction(cur):
            return None
    cur = cur / parts[-1]
    try:
        cand_res = cur.resolve()
        if not cand_res.is_file():
            return None
        if not pathcase.within(cand_res, root_res):
            return None
        return cur
    except OSError:
        return None


def _read_receipt(install_dir: Path) -> dict[str, Any] | None:
    receipt_path = install_dir / RECEIPT_FILE
    if not receipt_path.is_file() or is_link_or_junction(receipt_path):
        return None
    try:
        raw = json.loads(receipt_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _find_managed_install(
    home: Path | str,
    runtime: str,
    *,
    platform_key: tuple[str, str] | None = None,
) -> tuple[Path | None, dict[str, Any] | None, Path | None]:
    """Locate an installed, receipt-verified managed runtime.

    Returns ``(install_dir, receipt, primary_binary_path)`` or ``(None, None, None)``.
    """
    rt = str(runtime or "").strip().lower()
    if rt not in SUPPORTED_RUNTIMES:
        return None, None, None
    root = runtimes_root(home)
    if not root.is_dir() or is_link_or_junction(root) or has_link_or_junction_ancestor(root):
        return None, None, None

    candidates: list[Path] = []
    pinned = get_pinned_spec(rt, platform_key=platform_key)
    if pinned is not None:
        pinned_dir = root / f"{rt}-{pinned.version}"
        if pinned_dir.is_dir():
            candidates.append(pinned_dir)
    try:
        for entry in sorted(root.iterdir(), reverse=True):
            if entry.is_dir() and entry.name.startswith(f"{rt}-") and entry not in candidates:
                candidates.append(entry)
    except OSError:
        pass

    for cand in candidates:
        if is_link_or_junction(cand):
            continue
        receipt = _read_receipt(cand)
        if not receipt or receipt.get("runtime") != rt or receipt.get("sha256_verified") is not True:
            continue
        rel_bin = str(receipt.get("rel_bin") or "").strip()
        if not rel_bin and pinned is not None:
            rel_bin = pinned.rel_bin
        bin_path = _safe_child_file(cand, rel_bin)
        if bin_path is not None:
            return cand, receipt, bin_path
    return None, None, None


def managed_runtime_dir(
    home: Path | str | None,
    runtime: str,
    *,
    platform_key: tuple[str, str] | None = None,
) -> tuple[Path | None, str]:
    """Return ``(install_dir, rel_bin)`` for a verified managed runtime, or ``(None, "")``."""
    if not home:
        return None, ""
    install_dir, receipt, _ = _find_managed_install(home, runtime, platform_key=platform_key)
    if install_dir is None or receipt is None:
        return None, ""
    return install_dir, str(receipt.get("rel_bin") or "")


def resolve_runtime_command(
    home: Path | str | None,
    runtime_or_binary: str,
    *,
    platform_key: tuple[str, str] | None = None,
) -> str | None:
    """Return the managed portable executable path for ``runtime_or_binary`` if installed.

    Accepts canonical runtime ids (``"node"``, ``"python"``) and launcher names
    (``"npx"``, ``"npm"``, ``"python3"``). Returns ``None`` when no verified
    managed runtime is installed, leaving callers free to fall back to system
    resolution without ever mutating ``os.environ["PATH"]``.
    """
    if not home:
        return None
    key = str(runtime_or_binary or "").strip().lower()
    mapped = _BINARY_ALIASES.get(key)
    if mapped is None:
        return None
    rt, extra_key = mapped
    install_dir, receipt, primary_bin = _find_managed_install(home, rt, platform_key=platform_key)
    if install_dir is None or receipt is None or primary_bin is None:
        return None
    if extra_key is None:
        return str(primary_bin)
    extra_bins = receipt.get("extra_bins")
    if isinstance(extra_bins, dict):
        rel = str(extra_bins.get(extra_key) or "").strip()
        if rel:
            found = _safe_child_file(install_dir, rel)
            if found is not None:
                return str(found)
    if extra_key == "python3":
        return str(primary_bin)
    return None


def _probe_binary_version(exe: str, *, timeout: float = 5.0) -> str:
    """Run ``<exe> --version`` bounded via ``core.procs`` and extract ``X.Y.Z``."""
    try:
        r = procs.run([exe, "--version"], timeout=timeout)
    except OSError:
        return ""
    if r.timed_out or r.returncode != 0:
        return ""
    combined = f"{procs.text(r.stdout)}\n{procs.text(r.stderr)}"
    match = _VERSION_RX.search(combined)
    return match.group(1) if match else ""


def _find_system_binary(runtime: str) -> str | None:
    names = ("node",) if runtime == "node" else ("python3", "python")
    for name in names:
        found = shutil.which(name)
        if found and not _is_windows_store_stub(found):
            return found
    return None


def detect_runtime(
    home: Path | str,
    runtime: str,
    *,
    platform_key: tuple[str, str] | None = None,
    probe_system_version: bool = True,
) -> dict[str, Any]:
    """Detect whether ``runtime`` is managed, available on system PATH, or missing.

    Performs zero network calls and never mutates ``PATH``.
    """
    rt = str(runtime or "").strip().lower()
    if rt not in SUPPORTED_RUNTIMES:
        raise ValueError(f"unsupported runtime '{runtime}'")
    label = _LABELS[rt]
    spec = get_pinned_spec(rt, platform_key=platform_key)
    pinned_ver = spec.version if spec is not None else ""

    install_dir, receipt, primary_bin = _find_managed_install(home, rt, platform_key=platform_key)
    if install_dir is not None and receipt is not None and primary_bin is not None:
        ver = str(receipt.get("version") or pinned_ver)
        return {
            "id": rt,
            "label": label,
            "status": "managed",
            "version": ver,
            "pinned_version": pinned_ver,
            "sha256_verified": True,
            "managed_path": str(primary_bin),
            "detail": "Kept inside Iron Jarvis; never changes your system PATH.",
        }

    sys_bin = _find_system_binary(rt)
    if sys_bin:
        ver = _probe_binary_version(sys_bin) if probe_system_version else ""
        return {
            "id": rt,
            "label": label,
            "status": "system",
            "version": ver,
            "pinned_version": pinned_ver,
            "sha256_verified": False,
            "managed_path": None,
            "detail": f"Using {label} already installed on this PC. A managed copy is optional.",
        }

    return {
        "id": rt,
        "label": label,
        "status": "missing",
        "version": "",
        "pinned_version": pinned_ver,
        "sha256_verified": False,
        "managed_path": None,
        "detail": (
            f"{label} is not installed yet. Install a managed copy ({pinned_ver}) "
            "kept inside Iron Jarvis without changing your system PATH."
            if pinned_ver
            else f"{label} is not installed on this PC."
        ),
    }


def list_runtimes(
    home: Path | str,
    *,
    platform_key: tuple[str, str] | None = None,
    probe_system_version: bool = True,
) -> list[dict[str, Any]]:
    """Return status entries for all supported managed runtimes (Node.js, Python)."""
    return [
        detect_runtime(
            home,
            rt,
            platform_key=platform_key,
            probe_system_version=probe_system_version,
        )
        for rt in SUPPORTED_RUNTIMES
    ]


def _default_download(url: str, dest: Path, max_bytes: int) -> str:
    """Stream ``url`` to ``dest`` via ``core.http`` while computing SHA-256; enforces HTTPS and size cap."""
    if not str(url).lower().startswith("https://"):
        raise RuntimeInstallError(
            "invalid_url",
            "Managed runtime downloads require an HTTPS address.",
        )
    from ..core import http as core_http

    hasher = hashlib.sha256()
    total = 0
    try:
        with core_http.client(timeout=DOWNLOAD_TIMEOUT_S, follow_redirects=True) as client:
            with client.stream(
                "GET",
                url,
                headers={"User-Agent": "Iron-Jarvis-Runtime-Installer/1.0"},
            ) as resp:
                resp.raise_for_status()
                with dest.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise RuntimeInstallError(
                                "archive_too_large",
                                "The downloaded runtime archive exceeded the maximum allowed size and was discarded.",
                            )
                        hasher.update(chunk)
                        fh.write(chunk)
    except RuntimeInstallError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RuntimeInstallError(
            "download_failed",
            f"Could not download the runtime archive ({type(exc).__name__}). Nothing was installed.",
        ) from None
    return hasher.hexdigest().lower()


def _hash_file_sha256(path: Path, max_bytes: int = MAX_ARCHIVE_BYTES) -> str:
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeInstallError(
                    "archive_too_large",
                    "The downloaded runtime archive exceeded the maximum allowed size and was discarded.",
                )
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _check_archive_member_path(dest_root: Path, member_name: str) -> Path:
    """Validate an archive member path against zip-slip / absolute / drive escapes."""
    clean = str(member_name or "").replace("\\", "/")
    if not clean or clean.startswith("/") or (len(clean) >= 2 and clean[1] == ":"):
        raise RuntimeInstallError(
            "unsafe_archive",
            "The downloaded runtime archive contained an unsafe file path and was discarded.",
        )
    parts = [p for p in clean.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise RuntimeInstallError(
            "unsafe_archive",
            "The downloaded runtime archive contained a directory traversal path and was discarded.",
        )
    dest_res = dest_root.resolve()
    target = (dest_root / Path(*parts)).resolve() if parts else dest_res
    if not (pathcase.same(target, dest_res) or pathcase.within(target, dest_res)):
        raise RuntimeInstallError(
            "unsafe_archive",
            "The downloaded runtime archive tried to write outside its folder and was discarded.",
        )
    return target


def _safe_extract_archive(archive_path: Path, archive_kind: str, extract_dir: Path) -> None:
    """Extract a ``zip`` or ``tar.gz`` archive safely inside ``extract_dir``."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    kind = str(archive_kind or "").strip().lower()
    if kind == "zip":
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    # Reject Unix symlinks packed inside ZIP external_attr.
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise RuntimeInstallError(
                            "unsafe_archive",
                            "The downloaded runtime archive contained a symlink and was discarded.",
                        )
                    target = _check_archive_member_path(extract_dir, info.filename)
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
        except RuntimeInstallError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RuntimeInstallError(
                "extract_failed",
                f"Could not unpack the runtime archive ({type(exc).__name__}). Nothing was installed.",
            ) from None
        return

    if kind in ("tar.gz", "tgz"):
        try:
            with tarfile.open(archive_path, "r:gz") as tf:
                dest_res = extract_dir.resolve()
                pending_links: list[tuple[Path, str, bool]] = []
                for member in tf.getmembers():
                    if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                        raise RuntimeInstallError(
                            "unsafe_archive",
                            "The downloaded runtime archive contained a special device entry and was discarded.",
                        )
                    target = _check_archive_member_path(extract_dir, member.name)
                    if member.issym() or member.islnk():
                        # Allow only safe internal relative links strictly inside extract_dir.
                        link_name = str(member.linkname or "").strip()
                        if (
                            not link_name
                            or link_name.startswith(("/", "\\"))
                            or os.path.isabs(link_name)
                            or (len(link_name) >= 2 and link_name[1] == ":")
                        ):
                            raise RuntimeInstallError(
                                "unsafe_archive",
                                "The downloaded runtime archive contained an unsafe link and was discarded.",
                            )
                        raw_target = (
                            target.parent / link_name
                            if member.issym()
                            else extract_dir / link_name
                        )
                        link_target = raw_target.resolve()
                        if not (pathcase.same(link_target, dest_res) or pathcase.within(link_target, dest_res)):
                            raise RuntimeInstallError(
                                "unsafe_archive",
                                "The downloaded runtime archive contained an escaping link and was discarded.",
                            )
                        pending_links.append((target, link_name, member.issym()))
                        continue
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    elif member.isfile():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        src = tf.extractfile(member)
                        if src is not None:
                            with src, target.open("wb") as dst:
                                shutil.copyfileobj(src, dst)
                            if os.name != "nt" and (member.mode & 0o111):
                                os.chmod(target, 0o755)

                # Materialize verified intra-tree links after regular files exist.
                for target, link_name, is_sym in pending_links:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    raw_target = (target.parent / link_name) if is_sym else (extract_dir / link_name)
                    link_target = raw_target.resolve()
                    if not (pathcase.same(link_target, dest_res) or pathcase.within(link_target, dest_res)):
                        raise RuntimeInstallError(
                            "unsafe_archive",
                            "The downloaded runtime archive contained an escaping link and was discarded.",
                        )
                    if target.exists() or target.is_symlink():
                        if target.is_dir() and not target.is_symlink():
                            continue
                        target.unlink()
                    if is_sym:
                        try:
                            link_os = link_name.replace("/", os.sep) if os.name == "nt" else link_name
                            os.symlink(link_os, target, target_is_directory=link_target.is_dir())
                        except OSError:
                            # Unprivileged Windows without Developer Mode: copy regular target safely.
                            if link_target.is_file():
                                shutil.copy2(link_target, target)
                    else:
                        if link_target.is_file():
                            try:
                                os.link(link_target, target)
                            except OSError:
                                shutil.copy2(link_target, target)

                # Final chain-escape check: every materialized link must still resolve inside dest_res.
                for target, _link_name, _is_sym in pending_links:
                    if target.exists() or target.is_symlink():
                        final_res = target.resolve()
                        if not (pathcase.same(final_res, dest_res) or pathcase.within(final_res, dest_res)):
                            raise RuntimeInstallError(
                                "unsafe_archive",
                                "The downloaded runtime archive contained an escaping link chain and was discarded.",
                            )
        except RuntimeInstallError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RuntimeInstallError(
                "extract_failed",
                f"Could not unpack the runtime archive ({type(exc).__name__}). Nothing was installed.",
            ) from None
        return

    raise RuntimeInstallError("unsupported_archive", f"Unsupported archive format '{archive_kind}'.")


def _flatten_single_root(extract_dir: Path, rel_bin: str) -> Path:
    """Return the root folder containing ``rel_bin`` (flattening a single wrapper dir)."""
    if _safe_child_file(extract_dir, rel_bin) is not None:
        return extract_dir
    entries = [e for e in extract_dir.iterdir() if e.is_dir() and not is_link_or_junction(e)]
    if len(entries) == 1 and _safe_child_file(entries[0], rel_bin) is not None:
        return entries[0]
    return extract_dir


def install_runtime(
    home: Path | str,
    runtime: str,
    *,
    approved: bool = False,
    downloader: Callable[[str, Path], None] | None = None,
    spec_override: RuntimeSpec | None = None,
    verify_exec: bool = True,
    platform_key: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Download, verify by pinned SHA-256, and install a managed portable runtime.

    Fail-closed rules:
    * ``approved`` must be strictly ``True``.
    * Staging archive and directory under ``<runtimes_root>/.staging/`` are
      ALWAYS deleted in ``finally``, including on SHA-256 mismatch or any error.
    * Never mutates ``os.environ["PATH"]`` or system settings.
    """
    if approved is not True:
        raise RuntimeInstallError(
            "approval_required",
            "Installing a managed runtime requires your explicit approval.",
        )

    rt = str(runtime or "").strip().lower()
    if rt not in SUPPORTED_RUNTIMES:
        raise RuntimeInstallError(
            "unsupported_runtime",
            f"Runtime '{runtime}' is not supported. Choose Node.js or Python.",
        )

    spec = spec_override or get_pinned_spec(rt, platform_key=platform_key)
    if spec is None:
        pk = platform_key or current_platform_key()
        raise RuntimeInstallError(
            "unsupported_platform",
            f"No pinned {_LABELS[rt]} archive is available for {pk[0]}/{pk[1]}.",
        )
    if spec.runtime != rt:
        raise RuntimeInstallError("invalid_spec", "The runtime specification did not match the requested runtime.")
    expected_sha = str(spec.sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(expected_sha):
        raise RuntimeInstallError(
            "invalid_sha256",
            f"The pinned SHA-256 for {spec.label} is invalid, so installation was refused.",
        )

    root = runtimes_root(home)
    root.mkdir(parents=True, exist_ok=True)
    target_dir = _runtime_dir(root, spec.runtime, spec.version)

    staging_parent = root / ".staging"
    staging_dir = staging_parent / f"{spec.runtime}-{secrets.token_hex(6)}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    archive_ext = ".zip" if spec.archive_kind == "zip" else ".tar.gz"
    archive_path = staging_dir / f"archive{archive_ext}"
    extract_dir = staging_dir / "extracted"

    try:
        if downloader is not None:
            try:
                downloader(spec.url, archive_path)
            except RuntimeInstallError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RuntimeInstallError(
                    "download_failed",
                    f"Could not download {spec.label} ({type(exc).__name__}). Nothing was installed.",
                ) from None
            if not archive_path.is_file():
                raise RuntimeInstallError(
                    "download_failed",
                    f"The {spec.label} download did not produce an archive. Nothing was installed.",
                )
            actual_sha = _hash_file_sha256(archive_path)
        else:
            actual_sha = _default_download(spec.url, archive_path, MAX_ARCHIVE_BYTES)

        if not hmac.compare_digest(actual_sha, expected_sha):
            raise RuntimeInstallError(
                "sha256_mismatch",
                f"The downloaded {spec.label} archive failed the pinned SHA-256 check, "
                "so the staging files were deleted and nothing was installed.",
            )

        _safe_extract_archive(archive_path, spec.archive_kind, extract_dir)
        payload_root = _flatten_single_root(extract_dir, spec.rel_bin)
        bin_path = _safe_child_file(payload_root, spec.rel_bin)
        if bin_path is None:
            raise RuntimeInstallError(
                "missing_binary",
                f"The unpacked {spec.label} archive did not contain the expected executable. "
                "Nothing was installed.",
            )

        detected_ver = spec.version
        if verify_exec:
            probed = _probe_binary_version(str(bin_path), timeout=15.0)
            if not probed:
                raise RuntimeInstallError(
                    "verify_failed",
                    f"The unpacked {spec.label} executable did not answer --version. Nothing was installed.",
                )
            detected_ver = probed

        receipt = {
            "runtime": spec.runtime,
            "label": spec.label,
            "version": detected_ver,
            "pinned_version": spec.version,
            "sha256": expected_sha,
            "sha256_verified": True,
            "rel_bin": spec.rel_bin,
            "extra_bins": dict(spec.extra_bins),
            "installed_at": _utc_now(),
        }
        (payload_root / RECEIPT_FILE).write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Atomic-style promotion into target_dir (backup old copy on reinstall).
        backup_dir: Path | None = None
        if target_dir.exists():
            backup_dir = staging_dir / "previous"
            shutil.move(str(target_dir), str(backup_dir))
        try:
            shutil.move(str(payload_root), str(target_dir))
        except Exception as exc:  # noqa: BLE001
            if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
                try:
                    shutil.move(str(backup_dir), str(target_dir))
                except OSError:
                    pass
            raise RuntimeInstallError(
                "install_move_failed",
                f"Could not place {spec.label} into Iron Jarvis's runtime folder ({type(exc).__name__}).",
            ) from None
    finally:
        # Unconditionally delete staging archive and working directory.
        shutil.rmtree(staging_dir, ignore_errors=True)
        try:
            if staging_parent.is_dir() and not any(staging_parent.iterdir()):
                staging_parent.rmdir()
        except OSError:
            pass

    return detect_runtime(home, spec.runtime, platform_key=platform_key)


def doctor_summary(home: Path | str | None) -> dict[str, Any]:
    """Read-only summary of managed/system Node.js & Python for ``onboarding/doctor.py``.

    Never touches the network and never mutates ``PATH``.
    """
    if not home:
        return {
            "ok": True,
            "detail": "Managed runtimes: no app folder set.",
            "fix": "",
            "runtimes": [],
        }
    items = list_runtimes(home, probe_system_version=False)
    ready_parts: list[str] = []
    missing_parts: list[str] = []
    for item in items:
        st = item["status"]
        ver = f" {item['version']}" if item.get("version") else ""
        if st == "managed":
            ready_parts.append(f"{item['label']}{ver} (managed)")
        elif st == "system":
            ready_parts.append(f"{item['label']}{ver} (system)")
        else:
            missing_parts.append(item["label"])
    if not missing_parts:
        return {
            "ok": True,
            "detail": "Tool runtimes ready: " + ", ".join(ready_parts) + ".",
            "fix": "",
            "runtimes": items,
        }
    ready_text = (f" Ready: {', '.join(ready_parts)}." if ready_parts else "")
    return {
        "ok": False,
        "detail": (
            f"Missing runtime(s) for custom tools: {', '.join(missing_parts)}.{ready_text}"
        ),
        "fix": (
            "Open the Extensions page to install a verified managed copy inside Iron Jarvis "
            "(never changes your system PATH)."
        ),
        "runtimes": items,
    }


__all__ = [
    "DOWNLOAD_TIMEOUT_S",
    "MAX_ARCHIVE_BYTES",
    "PINNED_RUNTIMES",
    "RECEIPT_FILE",
    "RuntimeInstallError",
    "RuntimeSpec",
    "SUPPORTED_RUNTIMES",
    "current_platform_key",
    "detect_runtime",
    "doctor_summary",
    "get_pinned_spec",
    "install_runtime",
    "list_runtimes",
    "managed_runtime_dir",
    "resolve_runtime_command",
    "runtimes_root",
]
