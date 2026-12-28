"""Automagic CLI auto-attach, update manager & compatibility self-check (v1.801.0).

Tracks every installed Build › Code coding tool's binary fingerprint
``(path, mtime_ns, size)`` and cached ``--version`` output across all 6 tools
(``claude-code``, ``codex``, ``pi``, ``opencode``, ``grok``, ``antigravity``):

* **Auto-attach on disk upgrade.** Whenever a tool's binary changes on disk
  compared to the last seen fingerprint, immediately invalidates its cached
  command/model catalogs (no 10-minute TTL wait) and starts background re-probes,
  and stamps any warm ``LiveSession`` started on the older binary with
  ``cli_updated_from`` / ``cli_updated_to``.
* **Opt-in latest version check.** Never runs silently; only runs when
  ``check_latest=True`` AND Local only is off (``providers.egress.local_only_now``).
  Uses short bounded HTTP reads to official registries and degrades cleanly to
  ``latestVersion: ""`` when offline.
* **Lightweight compatibility self-check (doctor).** Checks that the binary
  exists, answers ``--version``, and advertises the protocol flag/subcommand
  Build › Code uses (``--output-format`` / ``stream-json``, ``app-server``,
  ``--mode`` / ``rpc``, ``acp``, ``agent`` / ``stdio``).
* **Visible terminal updates only.** Never installs or updates anything
  silently: ``spawn_update_terminal`` opens a visible Build terminal running
  the vendor's documented update command, honoring Emergency stop.

All subprocess calls go through ``core.procs.run`` off the event loop and are
injectable/disabled in tests via :data:`AUTO_VERSION_PROBE` and the probe seams.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..core import procs
from ..detections.redact import mask
from .events import clip

log = logging.getLogger(__name__)

#: Canonical Build › Code coding tool ids in display order.
ALL_TOOLS: tuple[str, ...] = (
    "claude-code",
    "codex",
    "pi",
    "opencode",
    "grok",
    "antigravity",
)
_ALL_TOOLS_SET: frozenset[str] = frozenset(ALL_TOOLS)

#: Subprocess timeout for ``--version`` and ``--help`` checks.
PROBE_TIMEOUT_S = 5.0
#: Network timeout for opt-in latest-version registry checks.
LATEST_TIMEOUT_S = 4.0
#: Maximum bytes read from a version registry response.
LATEST_MAX_BYTES = 64 * 1024
#: Short in-memory cache TTL for opt-in latest version lookups.
LATEST_CACHE_TTL_S = 300.0

#: Toggle for subprocess ``--version`` / ``--help`` probes (tests may turn off
#: or replace :data:`_version_probe` / :data:`_doctor_probe`).
AUTO_VERSION_PROBE = True
#: Toggle for opt-in registry network calls (tests may turn off or replace
#: :data:`_latest_fetcher`).
AUTO_NETWORK_CHECK = True

#: Injectable test seams (None = use the real bounded implementation).
_version_probe: Callable[[str, list[str]], str] | None = None
_doctor_probe: Callable[[str, list[str], str], tuple[bool, str]] | None = None
_latest_fetcher: Callable[[str, str], str] | None = None

_ON_WINDOWS = os.name == "nt"

_SEMVER_RX = re.compile(r"\bv?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\b")
_SEMVER_PARTS_RX = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?")

EMERGENCY_STOP_UPDATE_WORDS = (
    "Emergency stop is on, so starting a coding tool update is refused. "
    "Turn Emergency stop off on the Autonomy page first."
)


@dataclass(frozen=True)
class ToolSpec:
    id: str
    label: str
    cli_id: str
    npm_package: str
    doctor_help_args: tuple[str, ...]
    doctor_fallback_help_args: tuple[str, ...]
    doctor_expect_tokens: tuple[str, ...]
    doctor_mode_label: str


TOOL_SPECS: dict[str, ToolSpec] = {
    "claude-code": ToolSpec(
        id="claude-code",
        label="Claude Code",
        cli_id="claude",
        npm_package="@anthropic-ai/claude-code",
        doctor_help_args=("--help",),
        doctor_fallback_help_args=(),
        doctor_expect_tokens=("--output-format", "stream-json"),
        doctor_mode_label="--output-format stream-json",
    ),
    "codex": ToolSpec(
        id="codex",
        label="Codex",
        cli_id="codex",
        npm_package="@openai/codex",
        doctor_help_args=("app-server", "--help"),
        doctor_fallback_help_args=("--help",),
        doctor_expect_tokens=("app-server",),
        doctor_mode_label="app-server",
    ),
    "pi": ToolSpec(
        id="pi",
        label="Pi",
        cli_id="pi",
        npm_package="@mariozechner/pi-coding-agent",
        doctor_help_args=("--help",),
        doctor_fallback_help_args=(),
        doctor_expect_tokens=("--mode", "rpc"),
        doctor_mode_label="--mode rpc",
    ),
    "opencode": ToolSpec(
        id="opencode",
        label="OpenCode",
        cli_id="opencode",
        npm_package="opencode-ai",
        doctor_help_args=("--help",),
        doctor_fallback_help_args=(),
        doctor_expect_tokens=("acp",),
        doctor_mode_label="acp",
    ),
    "grok": ToolSpec(
        id="grok",
        label="Grok",
        cli_id="grok",
        npm_package="",
        doctor_help_args=("agent", "--help"),
        doctor_fallback_help_args=("--help",),
        doctor_expect_tokens=("stdio", "agent"),
        doctor_mode_label="agent stdio",
    ),
    "antigravity": ToolSpec(
        id="antigravity",
        label="Antigravity",
        cli_id="agy",
        npm_package="",
        doctor_help_args=("--help",),
        doctor_fallback_help_args=(),
        doctor_expect_tokens=("acp",),
        doctor_mode_label="acp",
    ),
}


class CliUpdateError(Exception):
    """Validation or safety refusal with an HTTP status and plain sentence."""

    def __init__(self, sentence: str, status: int = 400) -> None:
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_tool_id(tool_id: Any) -> str:
    """Normalise and validate *tool_id* against :data:`ALL_TOOLS`."""
    tid = str(tool_id or "").strip().lower()
    if tid not in _ALL_TOOLS_SET:
        raise CliUpdateError(
            'Choose a coding tool: "claude-code", "codex", "pi", "opencode", "grok" or "antigravity".',
            400,
        )
    return tid


def binary_path_of(argv0: list[str] | None) -> str:
    """Resolve the tracked file path for *argv0*.

    For a normal installed executable ``["/path/to/claude.exe"]`` returns that
    executable. For a two-element script runner ``[python, "/path/to/fake.py"]``
    (used by tests) returns the script path when it exists on disk so editing
    the script triggers a real fingerprint change.
    """
    if not argv0:
        return ""
    if len(argv0) >= 2:
        cand = Path(str(argv0[1]))
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            pass
    return str(argv0[0])


def fingerprint(argv0: list[str] | None) -> tuple[str, int, int] | None:
    """BLOCKING-light (one stat): ``(norm_path, mtime_ns, size)`` for *argv0*,
    or None when absent or unreadable."""
    raw = binary_path_of(argv0)
    if not raw:
        return None
    try:
        st = Path(raw).stat()
        norm = os.path.normcase(os.path.normpath(raw))
        return (norm, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def update_command_for(
    tool_id: str,
    *,
    installed: bool = True,
    binary_path: str = "",
    shell: str = "",
) -> str:
    """Return the vendor's documented update (or install) command for *tool_id*."""
    tid = str(tool_id or "").strip().lower()
    is_cmd = str(shell or "").strip().lower() == "cmd"
    if tid == "claude-code":
        if installed:
            return "claude update"
        if not _ON_WINDOWS:
            return "curl -fsSL https://claude.ai/install.sh | bash"
        if is_cmd:
            return "curl -fsSL https://claude.ai/install.cmd -o install.cmd && install.cmd && del install.cmd"
        return "irm https://claude.ai/install.ps1 | iex"
    if tid == "codex":
        low = binary_path.lower()
        is_npm = (
            any(part in low for part in ("node_modules", "\\npm\\", "/npm/"))
            or low.endswith((".cmd", ".ps1", ".js"))
        )
        if installed and is_npm:
            return "npm install -g @openai/codex@latest"
        if not _ON_WINDOWS:
            return "curl -fsSL https://chatgpt.com/codex/install.sh | sh"
        if is_cmd:
            return 'powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"'
        return "irm https://chatgpt.com/codex/install.ps1 | iex"
    if tid == "pi":
        return "npm install -g @mariozechner/pi-coding-agent@latest"
    if tid == "opencode":
        return "opencode upgrade" if installed else "npm install -g opencode-ai@latest"
    if tid == "grok":
        return "grok update"
    if tid == "antigravity":
        return "agy update"
    return ""


def parse_version(text: str) -> str:
    """Extract a clean version string from ``--version`` output (masked, clipped)."""
    cleaned = mask(str(text or "")).strip()
    if not cleaned:
        return ""
    m = _SEMVER_RX.search(cleaned)
    if m:
        return clip(m.group(1), 64)
    first = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    return clip(first, 64)


def _semver_key(version: str) -> tuple[int, int, int, int, str] | None:
    m = _SEMVER_PARTS_RX.match(str(version or "").strip())
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre = m.group(4) or ""
    # Final releases sort above pre-releases of the same major.minor.patch.
    return (major, minor, patch, 0 if pre else 1, pre)


def is_update_available(installed_version: str, latest_version: str) -> bool:
    """True only when both versions parse as semver and *latest* > *installed*."""
    cur = _semver_key(installed_version)
    lat = _semver_key(latest_version)
    if cur is None or lat is None:
        return False
    return lat > cur


def _probe_env(tool_id: str) -> dict[str, str]:
    from . import antigravity_catalog as ACC
    from .process import build_env

    try:
        env = build_env(None)
    except Exception:  # noqa: BLE001
        env = dict(os.environ)
    if tool_id == "claude-code":
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    elif tool_id == "antigravity":
        env.update(ACC.NO_UPDATE_ENV)
    elif tool_id == "opencode":
        env["OPENCODE_DISABLE_MODELS_FETCH"] = "1"
    return env


def _run_bounded(tool_id: str, argv: list[str], *, timeout: float = PROBE_TIMEOUT_S) -> tuple[int, str]:
    """BLOCKING: run a short bounded probe via ``core.procs.run``."""
    try:
        done = procs.run(argv, timeout=timeout, env=_probe_env(tool_id))
    except Exception:  # noqa: BLE001
        return -1, ""
    out = done.stdout if isinstance(done.stdout, (bytes, bytearray)) else str(done.stdout or "").encode("utf-8")
    err = done.stderr if isinstance(done.stderr, (bytes, bytearray)) else str(done.stderr or "").encode("utf-8")
    text = (out.decode("utf-8", "replace") + "\n" + err.decode("utf-8", "replace")).strip()
    return int(getattr(done, "returncode", 1) or 0), text


def _default_version_probe(tool_id: str, argv0: list[str]) -> str:
    if not AUTO_VERSION_PROBE or not argv0:
        return ""
    rc, text = _run_bounded(tool_id, [*argv0, "--version"])
    if rc != 0 and not text:
        return ""
    return parse_version(text)


def _default_doctor_probe(tool_id: str, argv0: list[str], installed_version: str) -> tuple[bool, str]:
    spec = TOOL_SPECS[tool_id]
    if not argv0:
        return False, f"{spec.label} is not installed on this PC."
    bpath = binary_path_of(argv0)
    try:
        exists = bool(bpath and Path(bpath).is_file())
    except OSError:
        exists = False
    if not exists:
        return False, f"{spec.label} was not found at its expected path on this PC."
    if not AUTO_VERSION_PROBE:
        ver_part = f" {installed_version}" if installed_version else ""
        return True, f"{spec.label}{ver_part} was found on this PC."

    ver_show = str(installed_version or "").strip()
    if not ver_show:
        ver_rc, ver_text = _run_bounded(tool_id, [*argv0, "--version"])
        ver_show = parse_version(ver_text)
        if ver_rc != 0 and not ver_show:
            return False, f"{spec.label} did not answer its version check cleanly."

    help_rc, help_text = _run_bounded(tool_id, [*argv0, *spec.doctor_help_args])
    if (help_rc != 0 or not help_text) and spec.doctor_fallback_help_args:
        help_rc, help_text = _run_bounded(tool_id, [*argv0, *spec.doctor_fallback_help_args])
    lowered = help_text.lower()
    if help_rc != 0 and not lowered:
        return False, f"{spec.label} did not answer its help check cleanly."
    if spec.doctor_expect_tokens and not any(tok.lower() in lowered for tok in spec.doctor_expect_tokens):
        return (
            False,
            f"{spec.label} answered, but its Build › Code mode ({spec.doctor_mode_label}) was not listed in its help output.",
        )
    if ver_show:
        return True, f"{spec.label} {ver_show} is ready for Build › Code."
    return True, f"{spec.label} is ready for Build › Code."


def _default_latest_fetcher(tool_id: str, npm_package: str) -> str:
    """BLOCKING: fetch latest version from npm dist-tags with short timeout.

    Uses ``/-/package/<quoted>/dist-tags`` with ``%2F``-encoded scope slashes
    so scoped packages (``@anthropic-ai/claude-code``, ``@openai/codex``,
    ``@mariozechner/pi-coding-agent``) and unscoped packages (``opencode-ai``)
    both succeed against npm's registry.

    C10-A14 (P2): Uses ``httpx.Client(timeout=..., follow_redirects=False,
    trust_env=False)`` with bounded streaming up to ``LATEST_MAX_BYTES``
    instead of ``urllib.request.urlopen``.
    """
    if not AUTO_NETWORK_CHECK or not npm_package:
        return ""
    import inspect

    import httpx

    quoted = urllib.parse.quote(npm_package, safe="@")
    url = f"https://registry.npmjs.org/-/package/{quoted}/dist-tags"
    headers = {"Accept": "application/json", "User-Agent": "Iron-Jarvis"}
    try:
        cls = httpx.Client
        real_cls = getattr(getattr(httpx, "_client", None), "Client", None)
        if real_cls is not None and cls is real_cls:
            client_cm = cls(timeout=LATEST_TIMEOUT_S, follow_redirects=False, trust_env=False)
        else:
            try:
                sig_params = inspect.signature(cls).parameters
                has_varkw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                )
                extra: dict[str, Any] = {}
                if has_varkw or "follow_redirects" in sig_params:
                    extra["follow_redirects"] = False
                if has_varkw or "trust_env" in sig_params:
                    extra["trust_env"] = False
                client_cm = cls(timeout=LATEST_TIMEOUT_S, **extra)
            except (TypeError, ValueError):
                client_cm = cls(timeout=LATEST_TIMEOUT_S)
        with client_cm as client:
            stream_fn = getattr(client, "stream", None)
            if callable(stream_fn):
                with stream_fn("GET", url, headers=headers) as resp:
                    if not (200 <= int(getattr(resp, "status_code", 0)) < 300):
                        return ""
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        need = LATEST_MAX_BYTES - len(buf)
                        if need <= 0:
                            break
                        buf.extend(chunk[:need])
                        if len(buf) >= LATEST_MAX_BYTES:
                            break
                    raw = bytes(buf)
            else:
                resp = client.get(url, headers=headers)
                if not (200 <= int(getattr(resp, "status_code", 0)) < 300):
                    return ""
                raw = bytes(getattr(resp, "content", b""))[:LATEST_MAX_BYTES]
        data = json.loads(raw.decode("utf-8", "replace"))
        if isinstance(data, dict):
            raw_ver = data.get("latest") if isinstance(data.get("latest"), str) else data.get("version")
            if isinstance(raw_ver, str):
                return parse_version(raw_ver)
    except Exception:  # noqa: BLE001 — offline or registry failure degrades quietly
        log.debug("latest version check for %s did not answer", tool_id, exc_info=True)
    return ""


def _probe_version(tool_id: str, argv0: list[str] | None) -> str:
    if not argv0:
        return ""
    fn = _version_probe or _default_version_probe
    try:
        return parse_version(fn(tool_id, list(argv0)))
    except Exception:  # noqa: BLE001
        return ""


def _probe_doctor(tool_id: str, argv0: list[str] | None, installed_version: str) -> tuple[bool, str]:
    spec = TOOL_SPECS[tool_id]
    if not argv0:
        return False, f"{spec.label} is not installed on this PC."
    fn = _doctor_probe or _default_doctor_probe
    try:
        ok, note = fn(tool_id, list(argv0), installed_version)
        return bool(ok), clip(mask(str(note or "")), 300)
    except Exception:  # noqa: BLE001
        return False, f"{spec.label} compatibility check did not finish."


def _fetch_latest(tool_id: str, npm_package: str) -> str:
    """Opt-in network lookup respecting Local only (``providers.egress``)."""
    if not npm_package:
        return ""
    try:
        from ..providers import egress as _egress

        if _egress.local_only_now():
            return ""
    except Exception:  # noqa: BLE001 — fail closed when Local-only cannot be read
        return ""
    fn = _latest_fetcher or _default_latest_fetcher
    try:
        return parse_version(fn(tool_id, npm_package))
    except Exception:  # noqa: BLE001
        return ""


class CliTracker:
    """Per-service in-memory binary fingerprint, version & doctor cache."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        #: tool_id -> last seen binary fingerprint (None if previously missing).
        self.fingerprints: dict[str, tuple[str, int, int] | None] = {}
        #: tool_id -> (fingerprint, version_str)
        self.versions: dict[str, tuple[tuple[str, int, int] | None, str]] = {}
        #: tool_id -> (fingerprint, ok, note)
        self.doctors: dict[str, tuple[tuple[str, int, int] | None, bool, str]] = {}
        #: tool_id -> (monotonic_at, latest_version)
        self.latest: dict[str, tuple[float, str]] = {}
        #: tool_id -> ISO UTC timestamp string
        self.checked_at: dict[str, str] = {}


def tracker_for(service: Any) -> CliTracker:
    tracker = getattr(service, "_cli_tracker", None)
    if tracker is None:
        tracker = CliTracker()
        service._cli_tracker = tracker
    return tracker


def cached_version_for(service: Any, tool_id: str, argv0: list[str] | None) -> str:
    """Fast memory-only read of the cached version for *argv0* (no subprocess)."""
    fp = fingerprint(argv0)
    if fp is None:
        return ""
    tracker = tracker_for(service)
    with tracker.lock:
        entry = tracker.versions.get(tool_id)
        if entry is not None and entry[0] == fp:
            return entry[1]
    return ""


def note_session_started(service: Any, live: Any, argv0: list[str] | None) -> None:
    """Stamp *live* with the binary fingerprint it launched with (no subprocess)."""
    fp = fingerprint(argv0)
    live.cli_fingerprint = fp
    live.cli_version = cached_version_for(service, live.harness, argv0)
    live.cli_updated_from = ""
    live.cli_updated_to = ""
    tracker = tracker_for(service)
    with tracker.lock:
        if live.harness not in tracker.fingerprints and fp is not None:
            tracker.fingerprints[live.harness] = fp


def invalidate_tool_catalog(service: Any, tool_id: str, argv0: list[str] | None) -> None:
    """BLOCKING-light: immediately invalidate *tool_id*'s command and model
    caches and kick off background re-probes (no 10-minute TTL wait)."""
    from . import antigravity as A
    from . import antigravity_agents as AGA
    from . import antigravity_catalog as ACC
    from . import claude as C
    from . import claude_catalog as CCAT
    from . import opencode_catalog as OCC
    from . import pi_catalog as PC
    from . import service as S

    # 1. Clear LAST_COMMANDS entries for this tool (including folder-scoped keys).
    prefix = f"{tool_id}@"
    for k in list(C.LAST_COMMANDS):
        if k == tool_id or k.startswith(prefix):
            C.LAST_COMMANDS.pop(k, None)

    # 2. Invalidate tool-specific catalog caches & trigger background re-probes.
    if tool_id == "claude-code":
        with CCAT._LOCK:
            CCAT._FAILED_AT.clear()
        folders: list[str] = [str(CCAT.no_folder_dir(service.home))]
        for lv in list(service.live.values()):
            if getattr(lv, "harness", "") == "claude-code" and getattr(lv, "folder", ""):
                f = str(lv.folder)
                if f not in folders:
                    folders.append(f)
        for folder in folders:
            CCAT.refresh_soon(service.home, lambda: S.binary_for("claude-code"), folder)

    elif tool_id == "pi":
        PC.invalidate_and_refresh(service._pi_catalog, service.home, argv0)

    elif tool_id == "opencode":
        with OCC._LOCK:
            OCC._FAILED_AT.pop(str(service._oc_read), None)
        doc = OCC.read_doc(service._oc_read)
        if doc:
            OCC.save(service._oc_read, doc.get("models") or [], watch=[], now=0.0)
        if argv0 is not None:
            OCC.refresh_soon(service._oc_read, service.home, argv0)

    elif tool_id == "antigravity":
        with ACC._LOCK:
            ACC._FAILED_AT.pop(str(service._agy_read), None)
        doc = ACC.read_doc(service._agy_read)
        if doc:
            ACC.save(service._agy_read, doc, fetched=True, watch=[], now=0.0)
        adoc = AGA.read_doc(service._agy_agents)
        if adoc:
            AGA.save(service._agy_agents, {**adoc, "fetched_at": 0.0, "watch": []})
        with AGA._LOCK:
            AGA._FAILED_AT.pop(str(service._agy_agents), None)
        if argv0 is not None:
            agy_home = A.default_home()
            ACC.refresh_soon(service._agy_read, service.home, argv0, agy_home, force=True)
            AGA.refresh_soon(service._agy_agents, service.home, argv0, agy_home.parent)


def _stamp_warm_sessions(
    service: Any,
    tool_id: str,
    current_fp: tuple[str, int, int] | None,
    *,
    old_version: str,
    new_version: str,
) -> bool:
    """Stamp any warm running LiveSession of *tool_id* whose started binary
    fingerprint differs from *current_fp*. Returns True if any session was stamped."""
    if current_fp is None:
        return False
    stamped = False
    for live in list(service.live.values()):
        if getattr(live, "harness", "") != tool_id or not getattr(live, "running", False):
            continue
        started_fp = getattr(live, "cli_fingerprint", None)
        if started_fp is None or started_fp == current_fp:
            continue
        from_ver = str(
            getattr(live, "cli_updated_from", "")
            or getattr(live, "cli_version", "")
            or old_version
            or "previous version"
        )
        to_ver = str(new_version or getattr(live, "cli_updated_to", "") or "updated version")
        live.cli_updated_from = from_ver
        live.cli_updated_to = to_ver
        stamped = True
    return stamped


def _inspect_one(
    service: Any,
    tool_id: str,
    *,
    force_invalidate: bool = False,
    check_latest: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """BLOCKING: inspect one coding tool, auto-attach on disk change, run
    cached/fresh doctor check, and optionally check latest upstream version."""
    from . import service as S

    spec = TOOL_SPECS[tool_id]
    tracker = tracker_for(service)
    argv0 = S.binary_for(tool_id)
    installed = argv0 is not None
    bin_path = binary_path_of(argv0) if installed else ""
    fp = fingerprint(argv0) if installed else None

    with tracker.lock:
        had_prev = tool_id in tracker.fingerprints
        prev_fp = tracker.fingerprints.get(tool_id)
        prev_ver_entry = tracker.versions.get(tool_id)
        old_version = prev_ver_entry[1] if prev_ver_entry is not None else ""
        cached_ver_ok = prev_ver_entry is not None and prev_ver_entry[0] == fp
        cached_doc = tracker.doctors.get(tool_id)
        cached_doc_ok = cached_doc is not None and cached_doc[0] == fp
        cached_latest = tracker.latest.get(tool_id)

    fp_changed = bool(had_prev and fp is not None and fp != prev_fp)
    if not had_prev and not fp_changed and fp is not None:
        # Also detect an upgrade against a warm session that started before the
        # first cli-status check ever ran.
        for live in list(service.live.values()):
            if (
                getattr(live, "harness", "") == tool_id
                and getattr(live, "running", False)
                and getattr(live, "cli_fingerprint", None) not in (None, fp)
            ):
                fp_changed = True
                if not old_version:
                    old_version = str(getattr(live, "cli_version", "") or "")
                break

    # Version probe (cached by fingerprint unless changed or forced).
    if not installed:
        installed_version = ""
    elif cached_ver_ok and not fp_changed and not force_invalidate:
        installed_version = old_version
    else:
        installed_version = _probe_version(tool_id, argv0)
    if tool_id == "grok" and installed_version:
        from . import grok as _G

        _G.note_version(installed_version)

    # Auto-attach: invalidate catalogs + re-probe on disk change or explicit refresh.
    did_refresh = False
    if fp_changed or force_invalidate:
        invalidate_tool_catalog(service, tool_id, argv0)
        did_refresh = True

    # Stamp any warm LiveSession running an older binary on disk.
    _stamp_warm_sessions(
        service,
        tool_id,
        fp,
        old_version=old_version,
        new_version=installed_version,
    )

    # Compatibility self-check (doctor).
    if cached_doc_ok and not fp_changed and not force_invalidate:
        doctor_ok, doctor_note = cached_doc[1], cached_doc[2]
    else:
        doctor_ok, doctor_note = _probe_doctor(tool_id, argv0, installed_version)

    # Opt-in latest version check (never runs silently; respects Local only).
    latest_version = ""
    if check_latest and spec.npm_package:
        now_m = time.monotonic()
        if (
            not force_invalidate
            and cached_latest is not None
            and cached_latest[1]
            and now_m - cached_latest[0] < LATEST_CACHE_TTL_S
        ):
            latest_version = cached_latest[1]
        else:
            latest_version = _fetch_latest(tool_id, spec.npm_package)
            with tracker.lock:
                if latest_version:
                    tracker.latest[tool_id] = (now_m, latest_version)
                elif force_invalidate:
                    tracker.latest.pop(tool_id, None)

    checked = _utc_now_iso()
    with tracker.lock:
        tracker.fingerprints[tool_id] = fp
        tracker.versions[tool_id] = (fp, installed_version)
        tracker.doctors[tool_id] = (fp, doctor_ok, doctor_note)
        tracker.checked_at[tool_id] = checked

    row = {
        "id": spec.id,
        "label": spec.label,
        "installed": installed,
        "binaryPath": bin_path,
        "installedVersion": installed_version,
        "latestVersion": latest_version,
        "updateAvailable": is_update_available(installed_version, latest_version),
        "updateCommand": update_command_for(spec.id, installed=installed, binary_path=bin_path),
        "fingerprintChanged": bool(fp_changed),
        "doctorOk": bool(doctor_ok),
        "doctorNote": doctor_note,
        "checkedAt": checked,
    }
    return did_refresh, row


def check_and_attach(
    service: Any,
    tool_id: str | None = None,
    *,
    force_invalidate: bool = False,
    check_latest: bool = False,
) -> tuple[list[str], list[dict[str, Any]]]:
    """BLOCKING: fingerprint one or all 6 coding tools, auto-attach on disk
    changes (invalidating caches and stamping warm sessions), run doctor
    checks, and optionally check upstream latest versions.

    Returns ``(refreshed_tool_ids, tool_rows)``.
    """
    targets = (validate_tool_id(tool_id),) if tool_id else ALL_TOOLS
    refreshed: list[str] = []
    rows: list[dict[str, Any]] = []
    for tid in targets:
        did_refresh, row = _inspect_one(
            service,
            tid,
            force_invalidate=force_invalidate,
            check_latest=check_latest,
        )
        if did_refresh:
            refreshed.append(tid)
        rows.append(row)
    return refreshed, rows


def cli_status(service: Any, *, check_latest: bool = False) -> dict[str, Any]:
    """BLOCKING: status payload for ``GET /build/app/cli-status``."""
    _refreshed, rows = check_and_attach(
        service,
        tool_id=None,
        force_invalidate=False,
        check_latest=check_latest,
    )
    return {"tools": rows}


def refresh_cli_status(
    service: Any,
    *,
    tool_id: str | None = None,
    check_latest: bool = False,
) -> dict[str, Any]:
    """BLOCKING: refresh payload for ``POST /build/app/cli-status/refresh``."""
    target = validate_tool_id(tool_id) if str(tool_id or "").strip() else None
    refreshed, _target_rows = check_and_attach(
        service,
        tool_id=target,
        force_invalidate=True,
        check_latest=check_latest,
    )
    if target is None:
        rows = _target_rows
    else:
        # Return the complete 6-tool list with the refreshed tool updated.
        by_id = {r["id"]: r for r in _target_rows}
        rows = []
        for tid in ALL_TOOLS:
            if tid in by_id:
                rows.append(by_id[tid])
            else:
                did_other, r = _inspect_one(service, tid, force_invalidate=False, check_latest=False)
                if did_other and tid not in refreshed:
                    refreshed.append(tid)
                rows.append(r)
    return {"ok": True, "refreshed": refreshed, "tools": rows}


def spawn_update_terminal(platform: Any, service: Any, tool_id: str) -> dict[str, Any]:
    """BLOCKING: open a visible Build terminal running the vendor's official
    update command for *tool_id*. Never installs or updates silently; refuses
    when Emergency stop is on."""
    from ..daemon.routes.terminals import _wait_for_shell_output, pane_row
    from . import handoff as HO
    from . import service as S

    tid = validate_tool_id(tool_id)
    if HO.emergency_stop_on(service):
        raise CliUpdateError(EMERGENCY_STOP_UPDATE_WORDS, 409)
    terminals = getattr(platform, "terminals", None)
    if terminals is None:
        raise CliUpdateError("Terminals are not available right now.", 503)

    spec = TOOL_SPECS[tid]
    argv0 = S.binary_for(tid)
    installed = argv0 is not None
    bin_path = binary_path_of(argv0) if installed else ""

    try:
        session = terminals.create(
            name=f"Update {spec.label}",
            agent_cli=None,
            setup_job=f"cli-update-{tid}",
        )
    except Exception as exc:  # noqa: BLE001
        raise CliUpdateError(
            f"Could not open a terminal to update {spec.label}. {mask(str(exc))}",
            409,
        ) from None

    start_autodrain = getattr(session, "start_autodrain", None)
    if callable(start_autodrain):
        start_autodrain()
    _wait_for_shell_output(session)

    shell_name = str(getattr(session, "shell", "") or "")
    command = update_command_for(tid, installed=installed, binary_path=bin_path, shell=shell_name)
    try:
        session.write(command + "\r")
    except Exception as exc:  # noqa: BLE001
        raise CliUpdateError(
            f"The terminal opened, but the update command could not be typed. {mask(str(exc))}",
            409,
        ) from None

    info_fn = getattr(session, "info", None)
    pane = pane_row(platform, info_fn()) if callable(info_fn) else {"id": str(session.id)}
    return {
        "ok": True,
        "terminal_id": str(session.id),
        "pane": pane,
        "command": command,
    }


__all__ = [
    "ALL_TOOLS",
    "AUTO_NETWORK_CHECK",
    "AUTO_VERSION_PROBE",
    "CliTracker",
    "CliUpdateError",
    "EMERGENCY_STOP_UPDATE_WORDS",
    "TOOL_SPECS",
    "ToolSpec",
    "binary_path_of",
    "cached_version_for",
    "check_and_attach",
    "cli_status",
    "fingerprint",
    "invalidate_tool_catalog",
    "is_update_available",
    "note_session_started",
    "parse_version",
    "refresh_cli_status",
    "spawn_update_terminal",
    "tracker_for",
    "update_command_for",
    "validate_tool_id",
]
