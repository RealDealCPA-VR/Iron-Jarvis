"""ONE Edge host for Iron Jarvis's own browsers (idea 07, phase 07-a).

Two browsers Iron Jarvis starts itself run on the installed Microsoft Edge
through Playwright: the coding sessions' agent browser
(``harness/page_browser``, an invisible Edge with a throwaway profile) and the
Jarvis browser (``browser/managed_backend``, Edge with its own kept profile
under ``<home>/jarvis-browser``). The PROCESS half of both lives here, lifted
out of ``harness/page_browser`` so it is written once:

* :func:`edge_executable`: the installed Edge (decision D-07.2: Edge, which is
  already on the PC; never a download of another browser);
* :func:`driver_status`: Playwright's driver and the program it runs on
  (Playwright's own ``node.exe`` in a source run, the desktop app's Electron
  in the packaged app, :data:`NODE_ENV`);
* :class:`EdgeProcesses`: the driver started and ADOPTED into a kill-on-close
  job BEFORE it is asked to launch anything (``procs.adopt``: every process
  Edge starts is born in the job), and the kill by job AND by the driver's
  whole tree (Edge's ``identity_helper.exe`` lives outside the job, measured
  in v1.376.0), once only;
* :class:`Host`: ONE thread with its own event loop per browser kind, so
  nothing Playwright does ever runs on the daemon's loop (the daemon awaits a
  future from it).

Playwright starts its driver itself (``asyncio.create_subprocess_exec`` inside
the playwright package), so that one spawn cannot go through ``core/procs``'
door; it is adopted into the job right after it starts and before it launches
anything. ``core/procs.ALLOWED_RAW_SPAWNS`` is unchanged: no file of ours
spawns anything here. Nothing here imports Playwright at module import.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
import re
import shutil
import signal
import sys
import threading
from contextvars import ContextVar
from typing import Any, Callable

from ..core import procs
from ..core.logging import get_logger

log = get_logger(__name__)

#: v1.376.0 review (item 8): the desktop app tells the daemon its own Electron
#: executable (desktop/main.js). When Playwright's bundled node.exe is NOT
#: there (the packaged app does not ship it, 88 MiB), the driver runs on
#: Electron's Node instead (``ELECTRON_RUN_AS_NODE=1``).
NODE_ENV = "IRONJARVIS_PLAYWRIGHT_NODE"

#: :func:`driver_status` kinds: what is missing, if anything.
DRIVER_OK = ""
DRIVER_NO_PLAYWRIGHT = "no_playwright"
DRIVER_NO_NODE = "no_node"


class NoJob(Exception):
    """Windows would not let Iron Jarvis hold the driver's processes in a
    kill-on-close job, so nothing was launched (the driver was stopped)."""


# --------------------------------------------------------------------------- #
# Edge, Playwright's driver
# --------------------------------------------------------------------------- #


_NON_WINDOWS_CHROMIUM_NAMES: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
)
_NON_WINDOWS_CHROMIUM_PLACES: tuple[str, ...] = (
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)


def _is_edge_candidate(path: str) -> bool:
    base = os.path.basename(path).lower()
    return "msedge" in base or "microsoft edge" in path.lower() or base.startswith("microsoft-edge")


def _is_chromium_candidate(path: str) -> bool:
    base = os.path.basename(path).lower()
    low = path.lower()
    return (
        "chrome" in base
        or "chromium" in base
        or "google chrome" in low
        or base.startswith(("google-chrome", "chromium"))
    )


def edge_executable() -> str:
    """The installed Chromium-family browser executable ("" when none is found).

    - On Windows (``sys.platform == "win32"``): Microsoft Edge ONLY (preserving
      decision D-07.2).
    - On Linux / macOS (P1-8): checks Microsoft Edge FIRST, then falls back to
      installed Google Chrome / Chromium from the doctor's candidate list and
      standard system locations.

    Reached by module path (``onboarding`` re-exports a FUNCTION named
    ``doctor``). BLOCKING (file checks)."""
    try:
        doctor = importlib.import_module("iron_jarvis.onboarding.doctor")
        candidates = list(doctor._browser_candidates())
    except Exception:  # noqa: BLE001
        candidates = [shutil.which("msedge") or ""]
    for path in candidates:
        if not path or not _is_edge_candidate(path):
            continue
        if os.path.isfile(path):
            return str(path)
    if sys.platform == "win32":
        return ""
    fallback: list[str] = list(candidates)
    for name in _NON_WINDOWS_CHROMIUM_NAMES:
        found = shutil.which(name)
        if found:
            fallback.append(found)
    fallback.extend(_NON_WINDOWS_CHROMIUM_PLACES)
    seen: set[str] = set()
    for path in fallback:
        if not path or path in seen or not _is_chromium_candidate(path):
            continue
        seen.add(path)
        if os.path.isfile(path):
            return str(path)
    return ""


def _bundled_driver() -> "tuple[str, str]":
    """Playwright's own (node, cli.js) paths. BLOCKING (an import)."""
    from playwright._impl._driver import compute_driver_executable  # noqa: PLC0415

    node, cli = compute_driver_executable()
    return str(node), str(cli)


def driver_status(bundled: "Callable[[], tuple[str, str]] | None" = None) -> "tuple[str, str]":
    """``(node, kind)``: the executable the driver runs on ("" for
    Playwright's own node.exe, else the app's Electron, :data:`NODE_ENV`) and
    what is missing (:data:`DRIVER_OK`, :data:`DRIVER_NO_PLAYWRIGHT`,
    :data:`DRIVER_NO_NODE`). ``bundled`` is the reader of Playwright's own
    paths (default :func:`_bundled_driver`). BLOCKING (file checks)."""
    read = bundled or _bundled_driver
    try:
        node, cli = read()
    except Exception:  # noqa: BLE001
        return "", DRIVER_NO_PLAYWRIGHT
    if not os.path.isfile(cli):
        return "", DRIVER_NO_PLAYWRIGHT
    if os.path.isfile(node):
        return "", DRIVER_OK
    electron = os.environ.get(NODE_ENV, "").strip()
    if electron and os.path.isfile(electron):
        return electron, DRIVER_OK
    return "", DRIVER_NO_NODE


#: The temp folder the NEXT Playwright driver started in this context gets
#: (:func:`driver_env_hook`); "" = the daemon's own.
_DRIVER_TEMP: ContextVar[str] = ContextVar("ij_page_driver_temp", default="")
#: The executable the NEXT driver runs on ("" = Playwright's own node.exe).
_DRIVER_NODE: ContextVar[str] = ContextVar("ij_page_driver_node", default="")
#: P1-8: on Linux/macOS, start Playwright's driver in its own POSIX session /
#: process group (``start_new_session=True``) so ``EdgeProcesses.kill`` signals
#: the entire browser process group and never orphans headless browsers.
_DRIVER_NEW_SESSION: ContextVar[bool] = ContextVar("ij_page_driver_new_session", default=False)


#: Display and desktop session variables preserved for browser child processes
#: on Linux/macOS (X11/Wayland/D-Bus) when their values are not secret-shaped.
_BROWSER_DISPLAY_SESSION_NAMES: frozenset[str] = frozenset({
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "DESKTOP_SESSION",
    "DBUS_SESSION_BUS_ADDRESS",
})

_BROWSER_KEEP_NAMES: frozenset[str] = frozenset({"PWD"})

_BROWSER_DROP_NAMES: frozenset[str] = frozenset({
    "ELECTRON_RUN_AS_NODE",
    "CHROME_CRASHPAD_PIPE_NAME",
    "VIRTUAL_ENV",
    "UV_RUN_RECURSION_DEPTH",
    "BAGGAGE",
})

_BROWSER_DROP_PREFIXES: tuple[str, ...] = (
    "IRONJARVIS_",
    "IRON_PROXY_",
    "ANTHROPIC_",
    "OPENAI_",
    "GEMINI_",
    "GOOGLE_",
    "AZURE_",
    "AWS_",
    "GH_",
    "GITHUB_",
    "HF_",
    "HUGGING_FACE_",
    "HUGGINGFACE_",
    "MISTRAL_",
    "COHERE_",
    "GROQ_",
    "XAI_",
    "PERPLEXITY_",
    "OPENROUTER_",
    "DEEPSEEK_",
    "TOGETHER_",
    "FIREWORKS_",
    "REPLICATE_",
    "STABILITY_",
    "ELEVENLABS_",
    "CLAUDE_CODE_",
    "CLAUDE_AGENT_SDK_",
    "SENTRY",
    "_PYI",
    "_MEIPASS",
    "PYINSTALLER_",
)

_BROWSER_SECRET_WORDS: tuple[str, ...] = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "PASSPHRASE",
    "CREDENTIAL",
    "SESSION",
    "COOKIE",
    "PRIVATE",
    "ASKPASS",
    "WEBHOOK",
    "JWT",
)

_BROWSER_AUTH_RX = re.compile(r"AUTH(?!OR(?:S|ED)?(?:_|$))")
_BROWSER_SECRET_PARTS: frozenset[str] = frozenset({"PAT", "DSN", "PASS", "PWD"})
_BROWSER_URL_USERINFO_RX = re.compile(
    r"""(?i)\b(?:([a-z][a-z0-9+.-]*://)[^/\s:?#"<>]*:[^/\s?#"<>]*@|((?:git\+)?https?://)[^/\s?#"<>]+@)"""
)


def _strip_url_creds(value: str) -> str:
    return _BROWSER_URL_USERINFO_RX.sub(lambda m: m.group(1) or m.group(2) or "", value)


def _browser_secret_name(name: str) -> bool:
    up = str(name or "").upper()
    if not up or up in _BROWSER_DROP_NAMES:
        return True
    if up in _BROWSER_KEEP_NAMES:
        return False
    if any(up.startswith(p) for p in _BROWSER_DROP_PREFIXES):
        return True
    if any(w in up for w in _BROWSER_SECRET_WORDS) or _BROWSER_AUTH_RX.search(up):
        return True
    return any(part in _BROWSER_SECRET_PARTS for part in re.split(r"[^A-Z0-9]+", up))


def browser_child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Scrubbed environment for Playwright driver and Edge child processes (C12-C3).

    Strips daemon/MCP bearer tokens (``IRONJARVIS_*``), Iron-Proxy env
    (``IRON_PROXY_*``), provider/cloud API keys, secret-named variables,
    active daemon token values, and URL credentials, while keeping display /
    XDG / D-Bus session variables and Playwright's own ``PW_*`` metadata so
    Edge/Chromium starts cleanly on every platform.
    """
    from ..detections.redact import mask

    source = os.environ if base is None else base
    active_tokens = [
        tok
        for k in ("IRONJARVIS_TOKEN", "IRONJARVIS_MCP_TOKEN")
        if (tok := (source.get(k) or os.environ.get(k) or "").strip()) and len(tok) >= 8
    ]
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in source.items():
        k = str(raw_k)
        up = k.upper()
        if not up:
            continue
        v = str(raw_v)
        if up in _BROWSER_DISPLAY_SESSION_NAMES:
            if any(tok in v for tok in active_tokens):
                continue
            if mask(v) != v:
                continue
            cleaned[k] = v
            continue
        if _browser_secret_name(k):
            continue
        if any(tok in v for tok in active_tokens):
            continue
        stripped = _strip_url_creds(v)
        if mask(stripped) != stripped:
            continue
        cleaned[k] = stripped
    return cleaned


def driver_env_hook() -> None:
    """v1.376.0 review: Playwright's driver makes a ``playwright-artifacts-*``
    folder in ITS temp folder for each browser. The driver's environment is
    Playwright's ``get_driver_env()`` (a copy of the daemon's), so it is
    wrapped ONCE to scrub daemon/proxy/provider secrets (C12-C3) and give the
    driver (and so Edge) the browser's own folder as TEMP/TMP while
    :data:`_DRIVER_TEMP` is set (only around a start here). Never mutate the
    daemon's ``os.environ``: other threads start children from it.

    P1-8: on Linux/macOS, also wraps Playwright's transport spawn hook so
    ``EdgeProcesses.start_driver`` passes ``start_new_session=True`` (C-level
    thread-safe ``setsid``) to isolate the browser tree in its own process
    group."""
    try:
        from playwright._impl import _transport  # noqa: PLC0415 — lazy
    except Exception:  # noqa: BLE001 — no Playwright: nothing starts anyway
        return
    current = _transport.get_driver_env
    if not getattr(current, "_ij_temp", False):
        current_exe = _transport.compute_driver_executable

        def get_driver_env() -> dict:
            env = browser_child_env(current())
            temp = _DRIVER_TEMP.get()
            if temp:
                env["TEMP"] = env["TMP"] = temp
            if _DRIVER_NODE.get():
                env["ELECTRON_RUN_AS_NODE"] = "1"  # the app's Electron, as Node
            return env

        def compute_driver_executable() -> "tuple[str, str]":
            node, cli = current_exe()
            override = _DRIVER_NODE.get()
            return (override, cli) if override else (node, cli)

        get_driver_env._ij_temp = True  # type: ignore[attr-defined]
        _transport.get_driver_env = get_driver_env
        _transport.compute_driver_executable = compute_driver_executable

    if sys.platform != "win32":
        spawn_attr = "create_subprocess_exec"
        orig_spawn = getattr(_transport.asyncio, spawn_attr, None)
        if callable(orig_spawn) and not getattr(orig_spawn, "_ij_pgroup", False):
            async def _isolated_spawn(*args: Any, **kwargs: Any) -> Any:
                if _DRIVER_NEW_SESSION.get() and "start_new_session" not in kwargs:
                    kwargs["start_new_session"] = True
                return await orig_spawn(*args, **kwargs)

            _isolated_spawn._ij_pgroup = True  # type: ignore[attr-defined]
            setattr(_transport.asyncio, spawn_attr, _isolated_spawn)


def _driver_pid(cm: Any) -> int:
    """The Playwright driver's pid (``node.exe``), read off the context
    manager's transport; 0 when the shape is not the one measured."""
    try:
        return int(cm._connection._transport._proc.pid)
    except Exception:  # noqa: BLE001
        return 0


def _tree_of(pid: int) -> list[int]:
    if not pid:
        return []
    try:
        import psutil

        root = psutil.Process(pid)
        return [root.pid, *(c.pid for c in root.children(recursive=True))]
    except Exception:  # noqa: BLE001
        return []


def _tree_procs(pid: int) -> list[Any]:
    """The driver and every process below it, as psutil objects (which
    refuse a pid that was reused since they were read). [] when unknown."""
    if not pid:
        return []
    try:
        import psutil

        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except Exception:  # noqa: BLE001
        return []


def _kill_pgid(pgid: int) -> None:
    """P1-8: kill an isolated POSIX process group (Linux/macOS), never our own."""
    if sys.platform == "win32" or not pgid:
        return
    killpg = getattr(os, "killpg", None)
    getpgrp = getattr(os, "getpgrp", None)
    if not callable(killpg) or not callable(getpgrp):
        return
    try:
        if pgid == getpgrp():
            return
    except OSError:
        return
    for sig_name in ("SIGTERM", "SIGKILL"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        with contextlib.suppress(OSError):
            killpg(pgid, sig)


def _kill_procs(rows: list[Any]) -> None:
    """The fallback with no job (off Windows, or a job that could not be
    made): kill each recorded process of THIS browser (psutil objects, which
    refuse a pid reused since they were recorded)."""
    for proc in rows:
        with contextlib.suppress(Exception):
            proc.kill()


# --------------------------------------------------------------------------- #
# the processes of one browser
# --------------------------------------------------------------------------- #


class EdgeProcesses:
    """The driver of one browser and everything it starts: started and
    adopted (:meth:`start_driver`), listed (:meth:`pids`) and killed once
    (:meth:`kill`). :meth:`kill` is thread-safe; everything else runs on the
    browser's own thread."""

    def __init__(self, *, background: bool = False) -> None:
        self.background = bool(background)
        self.cm: Any = None
        self.pw: Any = None
        self.job: Any = None
        self.driver = 0
        self.pgid = 0
        self.known: set[int] = set()
        #: The tree's processes as psutil objects (the no-job fallback kills
        #: through these: psutil refuses a pid that was reused since).
        self.procs: dict[int, Any] = {}
        #: Every process seen in the driver's tree (one of Edge's lives
        #: outside the job, measured).
        self.tree_seen: dict[int, Any] = {}
        self.killed = False
        self.kill_lock = threading.Lock()
        #: Called once, at the end of :meth:`kill`, after Edge is gone (the
        #: coding browser's Local only proxy port is let go there).
        self.after_kill: "Callable[[], None] | None" = None

    async def start_driver(self, *, temp: str, node: str) -> Any:
        """Start Playwright's driver with ``temp`` as its temp folder, on
        ``node`` ("" = Playwright's own), and ADOPT it into a kill-on-close
        job BEFORE it is asked to launch anything. Returns the Playwright
        object. Raises :class:`NoJob` on Windows when no job could hold it
        (the driver is stopped first: no Edge is ever started outside one)."""
        from playwright.async_api import async_playwright  # noqa: PLC0415 — lazy

        driver_env_hook()
        token = _DRIVER_TEMP.set(str(temp))
        node_token = _DRIVER_NODE.set(node)
        sess_token = _DRIVER_NEW_SESSION.set(sys.platform != "win32")
        try:
            self.cm = async_playwright()
            self.pw = await self.cm.start()
        finally:
            _DRIVER_NEW_SESSION.reset(sess_token)
            _DRIVER_NODE.reset(node_token)
            _DRIVER_TEMP.reset(token)
        self.driver = _driver_pid(self.cm)
        if self.driver:
            # BEFORE the driver is asked to launch anything: every process it
            # starts from here on is born in the job (procs.adopt).
            self.job = await asyncio.to_thread(procs.adopt, self.driver, background=self.background)
            self.known.add(self.driver)
            if sys.platform != "win32" and hasattr(os, "getpgid"):
                with contextlib.suppress(OSError):
                    pgid = os.getpgid(self.driver)
                    if pgid and pgid != os.getpgrp():
                        self.pgid = pgid
        if self.job is None and sys.platform == "win32":
            # v1.376.0 review DECISION: on Windows the job is what ends the
            # browser when the daemon is KILLED (no code of ours runs then).
            await self.stop_driver()
            raise NoJob()
        return self.pw

    async def stop_driver(self, timeout_s: float = 8.0) -> None:
        """The driver alone (nothing launched yet): Playwright's own stop,
        then its process if it is still there."""
        driver = _tree_procs(self.driver)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.cm.__aexit__(None, None, None), timeout_s)
        self.cm = self.pw = None
        await asyncio.to_thread(_kill_procs, driver)

    async def stop_playwright(self) -> None:
        """Playwright's own polite stop of the driver (after its browser
        context closed). Never raises."""
        if self.cm is not None:
            with contextlib.suppress(Exception):
                await self.cm.__aexit__(None, None, None)
        self.cm = self.pw = None

    def remember(self, pids: "list[int]") -> None:
        self.known.update(pids)
        try:
            import psutil

            for pid in pids:
                if pid not in self.procs:
                    with contextlib.suppress(Exception):
                        self.procs[pid] = psutil.Process(pid)
        except Exception:  # noqa: BLE001
            pass

    def note_tree(self) -> list[int]:
        rows = _tree_procs(self.driver)
        for proc in rows:
            self.tree_seen.setdefault(proc.pid, proc)
        return [proc.pid for proc in rows]

    def members(self) -> list[int]:
        if self.killed:
            return []
        job = self.job
        if job is not None:
            try:
                return list(job.member_pids())
            except Exception:  # noqa: BLE001
                return []
        return _tree_of(self.driver)

    def pids(self) -> list[int]:
        """The browser's processes: the job's members, every process the
        driver's tree holds and every one seen before."""
        if self.killed:
            return sorted(self.known | set(self.tree_seen))
        return sorted(set(self.members()) | self.known | set(self.note_tree()))

    def driver_running(self) -> bool:
        """False once the driver has gone (a test's shape with no psutil
        object for it reads as running)."""
        proc = self.procs.get(self.driver)
        if proc is None:
            return True
        try:
            return bool(proc.is_running())
        except Exception:  # noqa: BLE001
            return False

    def kill(self) -> list[int]:
        """Thread-safe, BLOCKING: end the driver, Edge and everything Edge
        started (the job), and every process of the driver's tree outside
        it, then release the job. Returns the pids it ended. Once only: a pid
        freed by the first kill may belong to someone else a moment later
        (the user's own Edge), so a second call does nothing."""
        with self.kill_lock:
            if self.killed:
                return []
            members = self.members()  # read BEFORE the flag: it empties the list
            # The driver's whole tree, read BEFORE the job ends it (Edge's
            # identity_helper.exe lives OUTSIDE the job, measured).
            self.note_tree()
            tree = list(self.tree_seen.values())
            self.killed = True
            if self.job is None:
                self.remember(members)
            pids = sorted(set(members) | self.known | {p.pid for p in tree})
            job = self.job
            try:
                if job is not None:
                    try:
                        job.terminate()
                    finally:
                        job.close()
                    self.job = None
                else:
                    if self.pgid:
                        _kill_pgid(self.pgid)
                    _kill_procs(list(self.procs.values()))
                inside = set(members)
                _kill_procs([p for p in tree if p.pid not in inside and p.pid != os.getpid()])
            finally:
                done = self.after_kill
                if done is not None:
                    with contextlib.suppress(Exception):
                        done()
            return pids


# --------------------------------------------------------------------------- #
# the browser thread
# --------------------------------------------------------------------------- #


class Host:
    """ONE thread with its own event loop (a Proactor loop on Windows, which
    starts subprocesses from any thread). The daemon's loop only awaits a
    future from it (:meth:`run`), so nothing here blocks the daemon's loop."""

    def __init__(self, name: str = "ij-agent-browser") -> None:
        self._name = name
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            ready = threading.Event()
            box: dict[str, Any] = {}

            def _run() -> None:
                loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                box["loop"] = loop
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    with contextlib.suppress(Exception):
                        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                        for t in pending:
                            t.cancel()
                        if pending:
                            loop.run_until_complete(asyncio.wait(pending, timeout=5))
                    with contextlib.suppress(Exception):
                        loop.close()

            thread = threading.Thread(target=_run, name=self._name, daemon=True)
            thread.start()
            ready.wait(10)
            self._loop, self._thread = box["loop"], thread
            return self._loop

    def on_thread(self) -> bool:
        return self._thread is not None and threading.current_thread() is self._thread

    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    async def run(self, coro: Any) -> Any:
        """Await ``coro`` on this thread from the daemon's loop. A cancel on
        the daemon's side cancels the task on the browser thread."""
        future = asyncio.run_coroutine_threadsafe(coro, self.loop())
        return await asyncio.wrap_future(future)

    def stop(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is None or thread is None:
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(loop.stop)
        if threading.current_thread() is not thread:
            thread.join(10)


__all__ = [
    "DRIVER_NO_NODE",
    "DRIVER_NO_PLAYWRIGHT",
    "DRIVER_OK",
    "EdgeProcesses",
    "Host",
    "NODE_ENV",
    "NoJob",
    "driver_env_hook",
    "driver_status",
    "edge_executable",
]
