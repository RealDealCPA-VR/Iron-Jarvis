"""Sign-in truth for the subscription CLIs (v1.234.0).

THE LIVE REPORT. A user's chat turn failed with::

    claude-cli: CLI exited 1: {"type":"result","subtype":"success","is_error":
    true,...,"result":"Not logged in · Please run /login",...

Two defects stacked. (1) Newer Claude Code builds exit 1 when signed out AND
print the result JSON to stdout; the adapter honoured the exit code before it
parsed anything, so the user saw 400 characters of JSON instead of the one
sentence inside it. (2) ``available("claude-cli")`` meant "the binary is on
disk" — so Connections, the switcher and /health all read connected, and a
keyless ``anthropic`` inherited a CLI that could not answer. The user found
out on their first message.

This module is the ONE place that knows what "signed in" means for a CLI:

* :func:`cli_failure_message` turns a failed CLI run (exit code, stdout,
  stderr) into the sentence the user can act on — the result JSON is parsed
  FIRST, and a sign-in refusal becomes the exact remedy for that CLI.
* :class:`CliAuthProbe` asks the CLI itself (``claude auth status``,
  ``codex login status``), caches the verdict, refreshes it OFF the event
  loop, and lets an adapter that just hit a sign-in refusal mark the CLI
  signed out at once (so the next availability check is honest without
  waiting for the cache to expire).

Inconclusive is not signed-out: an older CLI without the status subcommand,
a timeout, or an unparseable answer yields ``None`` and the provider stays
available — the run then decides, exactly like the router's pre-probe. Only
a CLI that SAID it is signed out turns the row amber.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Iterator

from . import subscription_clis as _SUBS

#: Provider id -> the CLI binary it runs through.
#: v1.426.0 (E5): read from THE table (``providers/subscription_clis``) —
#: the CLIs whose sign-in is PROBED.
CLI_BINARIES: dict[str, str] = dict(_SUBS.PROBED_BINARIES)

#: The remedy, per CLI, in the words the user needs (the Handbook and the
#: Connections row say the same thing — one source).
#:
#: Readiness 12A (G33): the ONE press, never a typed terminal recipe. The app
#: has had a Sign in button beside each of them since v1.353.0 (Settings ›
#: Connections, ``failure_words.ACCOUNTS_PLACE``: a Build terminal opens with
#: the CLI started in it), yet this sentence still said "Open a terminal, run
#: `claude`, then `/login`" — after Rescan (inside a green note), on the
#: welcome card, in Jarvis's own health answers and in the use-model refusal.
#: A surface with a press beside it shows the press; a surface with none (the
#: phone, a model's answer) says where the press is, in these words.
SIGN_IN_FIX: dict[str, str] = {
    "claude": (
        "Claude Code isn't signed in. Press Sign in beside Claude Code in "
        "Settings › Connections."
    ),
    "codex": (
        "Codex isn't signed in. Press Sign in beside Codex in "
        "Settings › Connections."
    ),
    # v1.420.0 (C6.8): Grok has the same press now (a Build terminal opens
    # with the Grok CLI started in it), so its words stop saying "run `grok
    # login`". NOT in :data:`CLI_BINARIES`: nothing here probes Grok's
    # sign-in — it reads its on-disk session (``cli_detect.grok_session``).
    "grok": (
        "Grok CLI isn't signed in. Press Sign in beside Grok CLI in "
        "Settings › Connections."
    ),
}

#: v1.420.0 (C6.8): every CLI whose sign-in refusal carries a
#: :data:`SIGN_IN_FIX` sentence — :data:`CLI_BINARIES` (probed) plus Grok
#: (read off its session file, never probed). ``failure_words`` reads a
#: refusal's CLI off this.
SIGN_IN_BINARIES: dict[str, str] = dict(_SUBS.SIGN_IN_BINARIES)

#: Phrases a CLI uses to say "you are not signed in". Matched case-insensitively
#: against the CLI's own words. Deliberately narrow: a token count or an id
#: never contains these, and an API error ("overloaded") must NOT be
#: relabelled as a sign-in problem.
_SIGN_IN_PATTERNS = (
    r"not logged in",
    r"please run /login",
    r"login required",
    r"not signed in",
    r"run `?codex login`?",
    r"please (?:log|sign) ?in",
    r"authentication required",
    # v1.414.0 (fix): a login that EXPIRED and could not be renewed — the
    # live Claude Code text was "Failed to authenticate: OAuth session expired
    # and could not be refreshed"; Codex says "Your access token could not be
    # refreshed". Retry cannot fix either; signing in again does.
    r"oauth (?:session|token) (?:has )?(?:expired|been revoked|revoked)",
    r"(?:token|session)\b[^.\n]{0,40}\bcould not be refreshed",
)
_SIGN_IN_RE = re.compile("|".join(_SIGN_IN_PATTERNS), re.IGNORECASE)

#: Wall clock for one status probe. The CLIs are Node/Rust processes that
#: answer in ~1 s; a wedged one must not hold a thread for long.
PROBE_TIMEOUT_S = 12.0


def is_sign_in_refusal(text: str) -> bool:
    """True when *text* (a CLI's own words) says the user is not signed in —
    or carries this module's own remedy (:data:`SIGN_IN_FIX`), which every
    sign-in refusal an adapter raises puts in its message (readiness 12A:
    the remedy no longer says "run `codex login`", the phrase that used to
    make the Codex adapter's own refusal recognisable here)."""
    if not text:
        return False
    if _SIGN_IN_RE.search(text) is not None:
        return True
    return any(fix in text for fix in SIGN_IN_FIX.values())


def _result_text(stdout: str) -> tuple[str | None, bool]:
    """``(result, is_error)`` from a ``--output-format json`` payload, or
    ``(None, False)`` when stdout is not that shape."""
    raw = (stdout or "").strip()
    if not raw.startswith("{"):
        return None, False
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001 — not JSON after all
        return None, False
    if not isinstance(data, dict):
        return None, False
    result = data.get("result")
    return (str(result).strip() if result is not None else ""), bool(data.get("is_error"))


def cli_failure_message(
    provider: str, binary: str, code: int, stdout: str, stderr: str
) -> str:
    """The sentence for a CLI run that failed (non-zero exit or ``is_error``).

    Order matters and is the fix for the live report: the result JSON is
    read FIRST, so a CLI that both exits 1 and prints ``{"is_error": true,
    "result": "Not logged in · Please run /login"}`` yields the sentence,
    not the dump. A recognised sign-in refusal becomes :data:`SIGN_IN_FIX`
    for that CLI, with the CLI's own words kept in parentheses so the
    original phrasing is never lost from a log.
    """
    result, is_error = _result_text(stdout)
    if result is not None and (is_error or code != 0):
        detail = result or "CLI error"
    else:
        detail = (stderr or stdout or "").strip()
    detail = detail[:400]
    if is_sign_in_refusal(detail):
        fix = SIGN_IN_FIX.get(binary, f"{binary} isn't signed in — sign in via its own CLI.")
        return f"{provider}: {fix} (the CLI said: {detail[:120]})"
    if result is not None and (is_error or code != 0):
        return f"{provider}: {detail}"
    return f"{provider}: CLI exited {code}: {detail}"


@dataclass
class CliAuthStatus:
    """One probe verdict. ``signed_in`` is ``None`` when inconclusive."""

    binary: str
    installed: bool
    signed_in: bool | None
    detail: str = ""
    checked_at: float = 0.0

    def as_dict(self) -> dict:
        return {
            "installed": self.installed,
            "signed_in": self.signed_in,
            "detail": self.detail,
        }


def _run_probe(argv: list[str], base: "dict[str, str] | None" = None) -> tuple[int, str, str]:
    # `core.procs.run` (v1.333.0): a timeout kills the probe's whole tree (an
    # npm .cmd shim's node held the pipe past `subprocess.run`'s kill) and
    # still raises TimeoutExpired for the caller below. ``base`` (next leaps
    # 23-e): the environment the CLI will run with (an account's home, say)
    # instead of the daemon's own.
    import os

    from ..core import procs
    from ..core.claude_markers import drop_claude_session_markers
    from .claude_models import scrub_daemon_env

    # v1.368.0: a daemon started from inside a Claude Code session must not
    # hand that session's markers (its messaging token among them) to the
    # status probe — the same leak v1.303.1 closed for panes and child_env.
    # Also strip daemon-only auth tokens (C6-B7).
    env = drop_claude_session_markers(scrub_daemon_env(os.environ if base is None else base))
    res = procs.run(argv, timeout=PROBE_TIMEOUT_S, env=env).check_timeout()  # argv list, no shell
    return res.returncode, procs.text(res.stdout, "utf-8"), procs.text(res.stderr, "utf-8")


def _which(binary: str) -> str | None:
    try:
        from ..terminals.ai_clis import _find

        return _find(binary)
    except Exception:  # noqa: BLE001 — degraded env keeps the plain probe
        import shutil

        return shutil.which(binary)


def parse_claude_status(code: int, stdout: str, stderr: str) -> tuple[bool | None, str]:
    """``claude auth status`` prints JSON with ``loggedIn``. Anything else
    (an older CLI printing usage, a crash) is inconclusive."""
    raw = (stdout or "").strip()
    start = raw.find("{")
    if start >= 0:
        try:
            data = json.loads(raw[start:])
            if isinstance(data, dict) and "loggedIn" in data:
                ok = bool(data.get("loggedIn"))
                method = str(data.get("authMethod") or "")
                return ok, (f"signed in via {method}" if ok and method else ("signed in" if ok else "not signed in"))
        except Exception:  # noqa: BLE001
            pass
    text = f"{stdout}\n{stderr}"
    if is_sign_in_refusal(text):
        return False, "not signed in"
    return None, "status unknown"


def parse_codex_status(code: int, stdout: str, stderr: str) -> tuple[bool | None, str]:
    """``codex login status`` prints ``Logged in using ChatGPT`` (exit 0) or
    ``Not logged in`` (non-zero)."""
    text = f"{stdout}\n{stderr}".strip()
    if re.search(r"\blogged in\b", text, re.IGNORECASE) and not is_sign_in_refusal(text):
        return True, text.splitlines()[0][:80] if text else "signed in"
    if is_sign_in_refusal(text):
        return False, "not signed in"
    return None, "status unknown"


#: binary -> (argv after the exe, parser)
_PROBES: dict[str, tuple[list[str], Callable[[int, str, str], tuple[bool | None, str]]]] = {
    "claude": (["auth", "status"], parse_claude_status),
    "codex": (["login", "status"], parse_codex_status),
}


#: How long a sign-in verdict is trusted before the ROUTING path refreshes
#: it (v1.333.0: was 120 s). Each refresh launches the vendor's Node CLI; a
#: sign-in changes rarely, a refused request flips the verdict at once
#: (``mark_signed_out``) and Re-detect refreshes on demand.
VERDICT_TTL_S = 900.0

#: How long a STATUS view trusts a verdict that is NOT "signed in" (signed
#: out, or unknown) before it re-checks (v1.333.0 review). The sign-in doors
#: promise "this turns green by itself once you're signed in" while the user
#: finishes a `/login` in a Build pane, and nothing else re-asks then (the
#: router never asks about a CLI the user has not picked). The old 120 s.
#: v1.445.0: the slow path only — the Sign in pane itself re-checks the
#: moment the CLI says it is signed in (``terminals.signin_watch.
#: watch_default_login``), and the door's "I've signed in — check now"
#: re-probes through ``POST /providers/rescan``.
UNSIGNED_RECHECK_S = 120.0

#: Set while a STATUS view (``ProviderManager.health()``: /health,
#: /diagnostics, the doctor, the checklist) reads verdicts (v1.333.0). A
#: status view never refreshes a SIGNED-IN verdict: the desktop watchdog and
#: the dashboard poll /health every few seconds, and with a refresh behind
#: every stale read that was ~1,100-1,400 Node CLI launches a day. A verdict
#: that is not "signed in" is still re-checked every ``UNSIGNED_RECHECK_S``.
_CACHED_ONLY: ContextVar[bool] = ContextVar("ij_cli_auth_cached_only", default=False)


@contextlib.contextmanager
def cached_verdicts() -> Iterator[None]:
    """Inside this block :meth:`CliAuthProbe.verdict` serves a signed-in
    verdict from the cache without ever probing; signed out or unknown is
    re-checked at most every ``UNSIGNED_RECHECK_S`` (``None`` = unknown)."""
    token = _CACHED_ONLY.set(True)
    try:
        yield
    finally:
        _CACHED_ONLY.reset(token)


#: v1.395.0 (the long-jobs plan's Phase 6): set while the MODEL TEAM's router
#: reads whether a member's provider is there (``agents/model_team.
#: route_role``). Routing picks among CACHED answers only — it never starts a
#: ``claude auth status`` (or any CLI) of its own, not even in the background:
#: an unknown verdict stays unknown (the run then decides, as it always has).
_NO_PROBE: ContextVar[bool] = ContextVar("ij_cli_auth_no_probe", default=False)


@contextlib.contextmanager
def never_probe() -> Iterator[None]:
    """Inside this block :meth:`CliAuthProbe.verdict` answers from the cache
    and NEVER starts a refresh (``None`` when nothing is cached)."""
    token = _NO_PROBE.set(True)
    try:
        yield
    finally:
        _NO_PROBE.reset(token)


class CliAuthProbe:
    """Cached, off-loop sign-in verdicts for the subscription CLIs.

    ``verdict(binary)`` NEVER blocks: it returns the cached answer (``None``
    before the first probe lands) and, when the cache is stale, starts ONE
    background refresh. ``refresh(binary)`` blocks — for the rescan route
    (threadpool) and the boot warm-up thread. ``mark_signed_out`` is the
    adapter's feedback: a sign-in refusal on a real call is better evidence
    than any cache, so it flips the verdict immediately.
    """

    def __init__(
        self,
        *,
        runner: Callable[[list[str]], tuple[int, str, str]] | None = None,
        which: Callable[[str], str | None] | None = None,
        ttl_s: float = VERDICT_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        env_runner: Callable[[list[str], dict[str, str]], tuple[int, str, str]] | None = None,
    ) -> None:
        self._runner = runner or _run_probe
        #: :meth:`read_in`'s runner: ``(argv, environment)``.
        self._env_runner = env_runner or _run_probe
        self._which = which or _which
        self.ttl_s = ttl_s
        self._clock = clock
        self._cache: dict[str, CliAuthStatus] = {}
        self._lock = threading.Lock()
        self._inflight: set[str] = set()

    # --- blocking ---------------------------------------------------------
    def _probe(self, binary: str, run: Callable[[list[str]], tuple[int, str, str]]) -> CliAuthStatus:
        exe = self._which(binary)
        now = self._clock()
        if not exe:
            return CliAuthStatus(binary, False, None, "not installed", now)
        probe = _PROBES.get(binary)
        if probe is None:
            return CliAuthStatus(binary, True, None, "no status probe for this CLI", now)
        args, parse = probe
        try:
            code, out, err = run([exe] + args)
            signed, detail = parse(code, out, err)
        except subprocess.TimeoutExpired:
            signed, detail = None, "status probe timed out"
        except Exception as exc:  # noqa: BLE001 — a probe never raises into a caller
            signed, detail = None, f"status probe failed: {type(exc).__name__}"
        return CliAuthStatus(binary, True, signed, detail, self._clock())

    def refresh(self, binary: str) -> CliAuthStatus:
        st = self._probe(binary, self._runner)
        with self._lock:
            self._cache[binary] = st
            self._inflight.discard(binary)
        return st

    def read_in(self, binary: str, env: dict[str, str], *, keep: bool = False) -> CliAuthStatus:
        """BLOCKING (one CLI run, at most :data:`PROBE_TIMEOUT_S`, through
        ``core.procs``): the CLI's own status read NOW with ``env`` — the
        environment it will run with (one of the user's accounts' home, say)
        — never from the cache (next leaps 23-e: the night's start). ``keep``:
        ``env`` is this PC's own login as :meth:`refresh` reads it, so the
        reading also becomes the cached verdict. Never raises."""
        st = self._probe(binary, lambda argv: self._env_runner(argv, dict(env)))
        if keep:
            with self._lock:
                self._cache[binary] = st
        return st

    def refresh_all(self) -> dict[str, CliAuthStatus]:
        return {b: self.refresh(b) for b in _PROBES}

    # --- non-blocking -----------------------------------------------------
    def status(self, binary: str) -> CliAuthStatus | None:
        """The cached verdict (maybe stale), never a probe."""
        with self._lock:
            return self._cache.get(binary)

    def verdict(self, binary: str) -> bool | None:
        """``True``/``False``/``None`` (unknown), and a background refresh
        when nothing is cached or the cache is older than ``ttl_s`` — except
        inside :func:`cached_verdicts`, where a status view never refreshes a
        signed-in verdict and re-checks any other after ``UNSIGNED_RECHECK_S``."""
        with self._lock:
            st = self._cache.get(binary)
            if _NO_PROBE.get():
                # v1.395.0: the team router — the cache, and nothing started.
                return None if st is None else st.signed_in
            ttl = self.ttl_s
            if _CACHED_ONLY.get():
                if st is not None and st.signed_in is True:
                    return True
                ttl = min(ttl, UNSIGNED_RECHECK_S)
            stale = st is None or (self._clock() - st.checked_at) > ttl
            should_start = stale and binary not in self._inflight
            if should_start:
                self._inflight.add(binary)
        if should_start:
            self._start(binary)
        return None if st is None else st.signed_in

    def warm(self, binaries: tuple[str, ...] = tuple(_PROBES)) -> None:
        """Kick off one refresh per CLI on a thread; returns at once."""
        for b in binaries:
            with self._lock:
                if b in self._inflight:
                    continue
                self._inflight.add(b)
            self._start(b)

    def mark_signed_out(self, binary: str, detail: str = "not signed in") -> None:
        with self._lock:
            self._cache[binary] = CliAuthStatus(binary, True, False, detail[:120], self._clock())

    def _start(self, binary: str) -> None:
        t = threading.Thread(target=self.refresh, args=(binary,), name=f"cli-auth-{binary}", daemon=True)
        try:
            t.start()
        except RuntimeError:
            with self._lock:
                self._inflight.discard(binary)


#: The process-wide probe. The manager and the adapters share it so a
#: refusal seen by an adapter is the verdict the manager reports next.
DEFAULT_PROBE = CliAuthProbe()


def note_cli_failure(binary: str, message: str) -> None:
    """Adapter feedback: a sign-in refusal on a real call marks the CLI
    signed out on the shared probe. Never raises."""
    try:
        if is_sign_in_refusal(message):
            DEFAULT_PROBE.mark_signed_out(binary, "not signed in (a request was refused)")
    except Exception:  # noqa: BLE001
        pass
