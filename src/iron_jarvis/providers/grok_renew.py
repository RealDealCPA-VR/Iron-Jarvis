"""Renew a Grok sign-in the way the Grok program does (v1.701.0, a USER BUG).

Grok's sign-in file (``auth.json`` in its home) holds a key that lasts SIX
HOURS and a renewal token beside it. The Grok program renews the key by
itself whenever it starts; Iron Jarvis only READ the file, so six hours after
Grok last ran every Grok reply was refused as "needs to sign in again" — on
an account that was signed in all along. On the owner's PC the adopted Grok
account had never served one call.

MEASURED (grok 1.0.106, the program's own log, ``logs/unified.jsonl``): a
short run of ``grok models`` on an expired key writes ``auth recovery: disk
token expired`` → ``oidc try_refresh_pure succeeded`` → ``auth update disk
written`` in about half a second, and leaves a live key in the file. It is
the same command the account manager uses as its sign-in check.

So an expired key with a renewal token beside it is renewed by ONE bounded
run of the Grok program in that home (:func:`renew`), and the file is read
again. Iron Jarvis never reads, sends or writes the renewal token itself.
Only a key that is still expired afterwards is a sign-in the user must do.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("ironjarvis.providers.grok_renew")

#: The whole run's limit. The measured renewal takes about half a second; a
#: Grok program that is updating itself can take longer.
RENEW_TIMEOUT_S = 25.0
#: A home whose renewal did not work is not tried again for this long, unless
#: its sign-in file changed meanwhile (a sign-in made anywhere changes it).
RETRY_AFTER_S = 60.0
#: The Grok program's own "list the models" command (it renews on the way).
RENEW_ARGS = ("models",)

LIVE, EXPIRED, NONE = "live", "expired", "none"


def _auth_file(home: Path) -> Path:
    return home / "auth.json"


def _entry(home: Path) -> dict[str, Any] | None:
    from . import cli_detect

    return cli_detect._grok_session_entry(cli_detect._read_json(_auth_file(home)))


def state(home: str | Path) -> str:
    """``live`` / ``expired`` / ``none`` for the sign-in kept in ``home``.
    BLOCKING (one small file read). Never raises."""
    from . import cli_detect

    try:
        entry = _entry(Path(home))
        if entry is None or not str(entry.get("key") or ""):
            return NONE
        expired = cli_detect.grok_session_expired({"expires_at": entry.get("expires_at")})
        return EXPIRED if expired else LIVE
    except Exception:  # noqa: BLE001 — an unreadable file is "no sign-in here"
        return NONE


def renewable(home: str | Path) -> bool:
    """True when ``home`` holds an EXPIRED key with a renewal token beside it:
    the one case the Grok program settles without the user. Never raises."""
    try:
        root = Path(home)
        if state(root) != EXPIRED:
            return False
        entry = _entry(root) or {}
        return bool(str(entry.get("refresh_token") or ""))
    except Exception:  # noqa: BLE001
        return False


def _mark(home: Path) -> int | None:
    try:
        return _auth_file(home).stat().st_mtime_ns
    except OSError:
        return None


def _key(home: Path) -> str:
    return os.path.normcase(os.path.abspath(str(home)))


def _child_env(home: Path) -> dict[str, str]:
    """A Build terminal's scrubbed environment (no token of the daemon's, no
    provider key) with THIS home applied — the account's own home, or no
    ``GROK_HOME`` at all when it is the Grok program's default one."""
    from ..iron_proxy import accounts, usage_read

    lease = accounts.make_lease(accounts.PROVIDERS["grok-cli"], "renew", "", str(home), [])
    return usage_read._env("grok", lease)


def _run_grok(exe: str, home: Path) -> None:
    """One bounded run of the Grok program in ``home``, in a private empty
    folder, through ``core/procs`` (a timeout ends the whole tree). Its output
    is not kept: the answer is the sign-in file."""
    from ..core import procs

    with tempfile.TemporaryDirectory(prefix="ij-grok-renew-") as cwd:
        procs.run([exe, *RENEW_ARGS], timeout=RENEW_TIMEOUT_S, env=_child_env(home), cwd=cwd)


#: What runs the Grok program. The test suite sets it to None
#: (``tests/conftest.py``): no test ever starts the real Grok program or
#: reaches xAI. A test of the renewal itself puts its own stand-in here.
_RUNNER: Callable[[str, Path], None] | None = _run_grok

_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
#: home -> (monotonic time, the sign-in file's mark) of a renewal that left
#: the key expired.
_failed: dict[str, tuple[float, int | None]] = {}


def _lock_for(key: str) -> threading.Lock:
    with _guard:
        return _locks.setdefault(key, threading.Lock())


def forget() -> None:
    """Drop what is remembered about failed renewals (tests, Re-detect)."""
    with _guard:
        _failed.clear()


def renew(home: str | Path | None = None) -> bool:
    """BLOCKING, bounded by :data:`RENEW_TIMEOUT_S`: make the sign-in kept in
    ``home`` (default: the Grok program's own home) live again when it only
    EXPIRED, by letting the Grok program renew it. True when the home holds a
    live key afterwards; False when there is no sign-in to renew, no Grok
    program, or the renewal did not work (then the user signs in).

    One run at a time per home: a second caller waits for the first and reads
    its result. Never raises; nothing of the sign-in is logged."""
    from . import cli_detect

    try:
        root = Path(home) if home else cli_detect.grok_home()
        now = state(root)
        if now == LIVE:
            return True
        if not renewable(root):
            return False
        runner = _RUNNER
        exe = cli_detect._grok_binary() if runner is not None else None
        if runner is None or not exe:
            return False
        key = _key(root)
        with _lock_for(key):
            if state(root) == LIVE:  # the caller before us renewed it
                return True
            failed = _failed.get(key)
            if (failed is not None and failed[1] == _mark(root)
                    and time.monotonic() - failed[0] < RETRY_AFTER_S):
                return False
            try:
                runner(exe, root)
            except Exception as exc:  # noqa: BLE001 — the file decides below
                log.info("renewing the Grok sign-in did not run: %s", type(exc).__name__)
            ok = state(root) == LIVE
            with _guard:
                if ok:
                    _failed.pop(key, None)
                else:
                    _failed[key] = (time.monotonic(), _mark(root))
            log.info("Grok sign-in renewal: %s", "renewed" if ok else "still expired")
            return ok
    except Exception as exc:  # noqa: BLE001 — a renewal never fails a reply by itself
        log.info("renewing the Grok sign-in failed: %s", type(exc).__name__)
        return False
