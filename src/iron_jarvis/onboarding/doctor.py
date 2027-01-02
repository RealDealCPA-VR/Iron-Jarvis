"""Self-diagnostic ("doctor") for Iron Jarvis.

A SAFE, read-only health check anyone can run from zero to confirm their machine
can get value out of Iron Jarvis. No check ever raises; each returns a human
``detail`` and an actionable ``fix`` hint. *Required* checks gate the overall
``ok`` (these are what the install itself needs); *recommended* checks — the web
dashboard and voice/browser tooling — only warn so a minimal Python+uv install
still reports healthy.
"""

from __future__ import annotations

import functools
import os
import shutil
import sys
from pathlib import Path

#: Minimum Python the platform supports (matches pyproject's requires-python).
MIN_PYTHON: tuple[int, int] = (3, 12)

REQUIRED = "required"
RECOMMENDED = "recommended"


def _result(
    name: str, ok: bool, detail: str, fix: str = "", level: str = REQUIRED
) -> dict:
    """One normalized check row: ``{name, ok, detail, fix, level}``."""
    return {"name": name, "ok": bool(ok), "detail": detail, "fix": fix, "level": level}


#: ONE name for "this is Windows" where the health check's WORDS differ by
#: system, so a test can read both systems' words on any machine (never by
#: changing ``os.name``, which breaks ``pathlib`` under the test).
_ON_WINDOWS = os.name == "nt"
#: 29-c: the same for "this is Linux" (the sealed room's fix names bubblewrap).
_ON_LINUX = sys.platform.startswith("linux")


def _which(*names: str) -> str | None:
    """First executable among ``names`` found on PATH, else None (read-only)."""
    for n in names:
        try:
            path = shutil.which(n)
        except Exception:  # noqa: BLE001 — never let a probe crash the doctor
            path = None
        if path:
            return path
    return None


def _find_browser() -> str | None:
    """Locate a Chromium-based browser (Chrome/Edge) without launching it.

    Checks PATH first (cross-platform), then well-known Windows/macOS install
    locations. Pure ``os.path.exists`` lookups — nothing is executed.
    """
    path = _which(
        "chrome",
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "msedge",
        *_LINUX_EDGE_NAMES,
    )
    if path:
        return path

    candidates: list[str] = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        base = os.environ.get(env)
        if not base:
            continue
        candidates += [
            os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
        ]
    candidates.append(
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    )
    candidates.append(
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
    )
    for c in candidates:
        try:
            if c and os.path.exists(c):
                return c
        except OSError:
            continue
    return None


def check_python() -> dict:
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    cur = f"{v.major}.{v.minor}.{v.micro}"
    need = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}"
    detail = (
        f"Python {cur} (>= {need} required)."
        if ok
        else f"Python {cur} is too old; Iron Jarvis needs >= {need}."
    )
    return _result(
        "python",
        ok,
        detail,
        fix=""
        if ok
        else f"Install Python {need}+ from https://python.org and recreate the venv.",
    )


def check_uv() -> dict:
    path = _which("uv")
    ok = path is not None
    return _result(
        "uv",
        ok,
        f"uv found at {path}."
        if ok
        else "uv (the Python package/runtime manager) is not on PATH.",
        fix=""
        if ok
        else (
            "Install uv: https://docs.astral.sh/uv/ "
            "(PowerShell: `irm https://astral.sh/uv/install.ps1 | iex`)."
            if _ON_WINDOWS
            else "Install uv: https://docs.astral.sh/uv/ "
            "(in a terminal: `curl -LsSf https://astral.sh/uv/install.sh | sh`)."
        ),
        # RECOMMENDED, not REQUIRED: uv is a source/dev tool (self-update, repair).
        # A packaged/frozen install ships its own runtime and runs fine without it,
        # so a missing uv must NOT make the app's self-diagnosis report "broken".
        level=RECOMMENDED,
    )


def check_git() -> dict:
    path = _which("git")
    ok = path is not None
    return _result(
        "git",
        ok,
        f"git found at {path}."
        if ok
        else "git is not on PATH — coding sessions then work in their folder directly, with "
        "no branch of their own (and git-native review is off).",
        fix=""
        if ok
        else "Install Git: https://git-scm.com/downloads (optional unless you "
        "want coding sessions on their own branch, or git-native review).",
        level=RECOMMENDED,
    )


def check_gh() -> dict:
    """v1.375.0 (IJ harness part 2, Phase 4): the GitHub CLI, which a Build
    session's Create PR uses (and its checks). Without it Create PR opens
    GitHub's own page instead. Presence only: whether it is signed in is a
    network call, asked when the user opens a branch's pull request."""
    path = _which("gh")
    ok = path is not None
    return _result(
        "gh",
        ok,
        f"GitHub CLI (gh) found at {path}."
        if ok
        else "The GitHub CLI (gh) is not on PATH — a coding session's Create PR opens "
        "GitHub's own page instead.",
        fix=""
        if ok
        else "Install the GitHub CLI: https://cli.github.com, then sign in with gh auth login "
        "(optional unless you want pull requests made from Build).",
        level=RECOMMENDED,
    )


def check_node() -> dict:
    path = _which("node")
    ok = path is not None
    return _result(
        "node",
        ok,
        f"node found at {path}."
        if ok
        else "Node.js not found — only needed to run the web dashboard.",
        fix=""
        if ok
        else "Install Node.js LTS: https://nodejs.org "
        "(the dashboard is optional; the CLI and Iron Jarvis work without it).",
        level=RECOMMENDED,
    )


def check_pnpm() -> dict:
    path = _which("pnpm")
    ok = path is not None
    return _result(
        "pnpm",
        ok,
        f"pnpm found at {path}."
        if ok
        else "pnpm not found — only needed to install/run the web dashboard.",
        fix=""
        if ok
        else "Install pnpm: https://pnpm.io/installation (or run `corepack enable`). "
        "Dashboard-only.",
        level=RECOMMENDED,
    )


#: Every place a Chrome or Edge could be on this machine, Chrome first. The same
#: names and folders :func:`_find_browser` walks, listed so a caller can ask for
#: ALL of them rather than the first.
_BROWSER_PATH_NAMES = (
    "chrome",
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "msedge",
)

#: Edge on Linux is not called ``msedge``: its package puts ``microsoft-edge``
#: (and ``microsoft-edge-stable``) on PATH and the program itself under
#: /opt/microsoft/msedge. Without these a Linux PC WITH Edge was told to
#: install Edge. Looked for off Windows only; Windows' list is as it was.
_LINUX_EDGE_NAMES: tuple[str, ...] = () if os.name == "nt" else ("microsoft-edge", "microsoft-edge-stable")
_LINUX_EDGE_PLACES: tuple[str, ...] = () if os.name == "nt" else ("/opt/microsoft/msedge/msedge",)


def _browser_candidates() -> list[str]:
    found: list[str] = []
    for name in (*_BROWSER_PATH_NAMES, *_LINUX_EDGE_NAMES):
        path = shutil.which(name)
        if path:
            found.append(path)
    found += list(_LINUX_EDGE_PLACES)
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        base = os.environ.get(env)
        if not base:
            continue
        found += [
            os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
        ]
    found += [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    return found


@functools.lru_cache(maxsize=1)
def installed_browsers() -> tuple[str, ...]:
    """The browsers INSTALLED on this PC, by name, Chrome first (v1.261.0).

    ``("Microsoft Edge",)`` on an Edge-only machine, ``("Google Chrome",
    "Microsoft Edge")`` with both, ``()`` with neither. Pure ``shutil.which`` +
    ``os.path.exists`` — nothing is launched — and CACHED for the process: the
    Browser card polls ``/browser/status`` every 5 s and must not walk PATH each
    time. The guided setup uses this to write its steps for the browser the user
    actually has instead of Chrome-with-Edge-in-parentheses (the 2026-09-14
    report: "I only get the instructions for Chrome, not Edge").
    """
    labels: list[str] = []
    for path in _browser_candidates():
        if not path or not os.path.exists(path):
            continue
        label = _browser_label(path)
        if label == "Chromium-based browser" or label in labels:
            continue
        labels.append(label)
    return tuple(sorted(labels, key=lambda name: (name != "Google Chrome", name)))


def _browser_label(path: str) -> str:
    """Name the browser a path points at — "Microsoft Edge" for msedge, "Google
    Chrome" for chrome — so the doctor line says which one this PC has instead of
    the generic "Chromium-based browser" (v1.259.0: on an Edge-only machine the
    generic word left the user unsure the add-on applied to them)."""
    lowered = (path or "").lower()
    base = os.path.basename(lowered)
    if "msedge" in base or "microsoft edge" in lowered or base.startswith("microsoft-edge"):
        return "Microsoft Edge"
    if "chrome" in base or "google chrome" in lowered:
        return "Google Chrome"
    return "Chromium-based browser"


def check_browser() -> dict:
    path = _find_browser()
    ok = path is not None
    return _result(
        "browser",
        ok,
        f"{_browser_label(path)} found ({path})."
        if ok
        else "No Chrome/Edge found — needed for the voice UI and browser automation.",
        fix=""
        if ok
        else "Install Google Chrome (https://google.com/chrome) or Microsoft Edge.",
        level=RECOMMENDED,
    )


def check_agent_browser() -> dict:
    """v1.376.0 (IJ harness part 2, Phase 5): the browser a Build session's
    agent drives — the installed Microsoft Edge, through Playwright's driver
    (bundled in the packaged app). Presence only: nothing is launched.
    A developer's row (``readiness.DEV_TOOLCHAIN_CHECKS``), like ``gh``."""
    from ..harness.page_browser import edge_executable, playwright_problem

    edge = edge_executable()
    problem = playwright_problem()
    ok = bool(edge) and not problem
    if ok:
        detail = f"The agent's browser in Build can start: Microsoft Edge found ({edge})."
        fix = ""
    elif not edge:
        detail = (
            "Microsoft Edge was not found — a coding session's agent cannot open your dev server "
            "in its own browser (page_open, page_click, page_type, page_read)."
        )
        fix = "Install Microsoft Edge: https://www.microsoft.com/edge"
    else:
        detail = problem
        fix = _reinstall_fix(
            "its browser driver",
            "Reinstall dependencies (`uv sync --extra dev --extra voice`); Playwright's driver is "
            "missing from this checkout.",
        )
    return _result("agent_browser", ok, detail, fix=fix, level=RECOMMENDED)


def check_pdf_classifier() -> dict:
    """The per-page scan router (v1.176.0) is a NATIVE extension.

    RECOMMENDED, not required: without it the document pipeline falls back to
    the v1.174.0 whole-document heuristic and still reads wholly-scanned files.
    What is lost is silent and specific — a native-text return with a SCANNED
    page stapled in reads as if that page were blank. A packaged build that
    dropped the extension would degrade exactly that way forever without a word,
    which is the pikepdf lesson; this check is how it says so instead.
    """
    from ..documents.pdf_classify import available

    ok = available()
    return _result(
        "pdf scan routing",
        ok,
        "Per-page PDF scan routing is available (mixed documents are detected)."
        if ok
        else "pdf-inspector is missing — scanned pages inside an otherwise "
        "text-based PDF will not be found (whole-file scans still are).",
        fix="" if ok else _reinstall_fix(
            "its reader for scanned pages",
            "Reinstall dependencies (`uv sync`); pdf-inspector is missing from this checkout.",
        ),
        level=RECOMMENDED,
    )


def check_guide_docs() -> dict:
    """The Guide's bundled reference docs are all present (v1.223.0).

    RECOMMENDED, not required: the app runs without them, but the built-in
    Iron Jarvis Guide then answers from the live catalogs alone and says so.
    In a packaged build a missing file means the .spec's ``ijdocs`` bundle
    drifted from ``guide.BUNDLED_DOCS`` — the silent-degradation shape this
    project keeps meeting (pikepdf, the pdf classifier), caught here instead.
    """
    from ..guide import BUNDLED_DOCS, doc_path

    missing = [Path(rel).name for _slug, rel, _title in BUNDLED_DOCS if not doc_path(rel).is_file()]
    ok = not missing
    return _result(
        "guide_docs",
        ok,
        f"all {len(BUNDLED_DOCS)} Guide reference docs present."
        if ok
        else f"Guide reference docs missing: {', '.join(missing)} — the Guide cannot answer from them.",
        fix=""
        if ok
        else "Reinstall the current release; if running from source, restore the files in the repo.",
        level=RECOMMENDED,
    )


# --------------------------------------------------------------------------- #
# The browser add-on (D25, D27) - where it is, and whether it was BUILT.
# --------------------------------------------------------------------------- #

#: Points the add-on lookup at an explicit folder, read PER CALL (the shape
#: ``browser.identity.EXTENSION_ID_ENV`` has). The desktop supervisor can name the
#: folder it installed, and a test can build a layout without freezing anything.
BROWSER_ADDON_ENV = "IRONJARVIS_BROWSER_ADDON_DIR"

#: The add-on folder inside a PACKAGED install, relative to the resources root.
#: electron-builder copies the built add-on there as an extraResource; the frozen
#: daemon sits beside it in ``<resources>/daemon``.
BROWSER_ADDON_RESOURCE_DIR = "browser-addon"

#: Other names that folder has been given, tried after the one above. A renamed
#: extraResource must not make the doctor say "no add-on shipped" while the folder
#: is sitting right there: the add-on is IDENTIFIED by its manifest
#: (:func:`_is_addon_dir`), not by the name chosen in ``desktop/package.json``.
_BROWSER_ADDON_ALIASES = ("browser_addon", "chrome-addon", "extension", "addon")

#: The bundles the add-on loads AT RUN TIME, which ``manifest.json`` does not name.
#:
#: There is no ``content_scripts`` block by design (plan section 6): the content
#: script is injected on demand by ``chrome.scripting.executeScript`` from
#: ``src/background/tabs.ts`` (``CONTENT_SCRIPT_FILE``), and the host-permission
#: setup page is opened by ``src/background/hostperms.ts`` (``SETUP_PAGE``). So a
#: check that read ONLY the manifest -- which is what this one did until v1.239.0 --
#: called a ``dist/`` holding ``background.js`` and the side panel "built and ready
#: to load" while every ``read_page`` failed with a bare injection error and the
#: site-access setup page could not open at all: the exact silent-blame case this
#: row exists to end.
#:
#: The SIDE PANEL is not in this tuple and must not be added: ``manifest.json``
#: names it at ``side_panel.default_path``, so :func:`_addon_build_missing` reads it
#: from the manifest the way Chrome does, and a second hard-coded copy here could
#: disagree with the shipped manifest in silence.
#:
#: Named HERE rather than read from those sources, because a PACKAGED install ships
#: ``manifest.json``, ``README.md`` and ``dist/**`` and no ``src/`` at all
#: (``desktop/package.json`` extraResources filter), so there is nothing on disk to
#: read. The build's own verifier
#: (``extensions/chrome/scripts/build.mjs::requiredFiles``) reads the two constants
#: with a regex, and ``test_browser_doctor_v1239`` reads them with the SAME regex and
#: asserts this tuple equals what it found -- so a rename on either side fails a test
#: here as well as the build, and the two lists cannot drift in silence.
BROWSER_ADDON_RUNTIME_FILES: tuple[str, ...] = (
    "dist/content.js",
    "dist/setup.html",
    # v1.272.0: the microphone grant page (src/mic/mic.html) — a side panel
    # cannot show the browser's microphone prompt, this page can.
    "dist/mic.html",
)


def _is_addon_dir(path: Path) -> bool:
    """Whether *path* looks like the add-on: a folder holding a ``manifest.json``."""
    try:
        return path.is_dir() and (path / "manifest.json").is_file()
    except OSError:
        return False


def browser_addon_dir() -> Path | None:
    """The folder a user points Chrome's *Load unpacked* at, or ``None``.

    ONE resolver for both layouts, because the doctor is what a user runs when the
    add-on will not load and "which folder?" is half the question:

    * the env override, when it names a real add-on folder;
    * **packaged**: beside the frozen daemon under Electron's ``resources`` --
      ``<resources>/browser-addon``, then the aliases, then any immediate child of
      ``resources`` carrying a ``manifest.json``;
    * **dev**: ``<repo>/extensions/chrome``.

    Returns the folder even when its build output is missing. "Present but
    unbuilt" is the failure this ship exists to catch -- ``extensions/chrome/dist``
    is gitignored, so a release that skipped the extension build ships a folder
    Chrome refuses -- and only a check that FOUND the folder can report it.
    """
    override = (os.environ.get(BROWSER_ADDON_ENV) or "").strip()
    if override:
        candidate = Path(override)
        if _is_addon_dir(candidate):
            return candidate

    if getattr(sys, "frozen", False):
        try:
            resources = Path(sys.executable).resolve().parent.parent
        except OSError:  # pragma: no cover - defensive
            return None
        for name in (BROWSER_ADDON_RESOURCE_DIR, *_BROWSER_ADDON_ALIASES):
            candidate = resources / name
            if _is_addon_dir(candidate):
                return candidate
        try:
            children = sorted(resources.iterdir())
        except OSError:
            children = []
        for child in children:
            if _is_addon_dir(child):
                return child
        return None

    candidate = Path(__file__).resolve().parents[3] / "extensions" / "chrome"
    return candidate if _is_addon_dir(candidate) else None


def _addon_manifest(folder: Path) -> dict:
    """The add-on's ``manifest.json`` as a dict, or ``{}``. Never raises."""
    import json

    try:
        loaded = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _addon_build_missing(folder: Path) -> list[str]:
    """The files ``manifest.json`` points at that are NOT on disk.

    Read OUT of the manifest rather than listed here: the manifest is what Chrome
    loads, so a build that renamed ``background.js`` is caught by the same read
    Chrome performs, and a second hard-coded list could not disagree with it
    silently. An unreadable manifest reports itself as the missing file.

    The manifest is not the WHOLE list, though, and believing it was is what made
    this check green on an add-on that could not read a page:
    :data:`BROWSER_ADDON_RUNTIME_FILES` carries the bundles the background script
    loads at run time, which no manifest field names.
    """
    manifest = _addon_manifest(folder)
    if not manifest:
        return ["manifest.json"]
    wanted: list[str] = []
    background = manifest.get("background")
    if isinstance(background, dict) and background.get("service_worker"):
        wanted.append(str(background["service_worker"]))
    # ``side_panel.default_path``, NOT ``action.default_popup``: the popup was retired
    # in v1.242.0 (D32 -- Chrome ignores ``openPanelOnActionClick`` while a popup is
    # declared), and a check still reading the old field would find nothing, check
    # nothing, and report a panel-less add-on as ready to load. ``action`` is still in
    # the manifest, carrying ``default_title`` and (v1.400.6) ``default_icon`` --
    # read below with the icons -- and no page, so reading it for the panel would
    # find no file at all and this row would quietly stop covering the surface the
    # user clicks.
    panel = manifest.get("side_panel")
    if isinstance(panel, dict) and panel.get("default_path"):
        wanted.append(str(panel["default_path"]))
    for entry in manifest.get("content_scripts") or []:
        if isinstance(entry, dict):
            wanted += [str(js) for js in (entry.get("js") or [])]
    # v1.400.6: the icons (the app's "iU" tile). Chrome refuses the whole unpacked
    # folder when the manifest names an icon that is missing ("Could not load icon"),
    # so each is checked like the service worker, from both fields that name one.
    action = manifest.get("action")
    for icons in (manifest.get("icons"), action.get("default_icon") if isinstance(action, dict) else None):
        # A dict of size -> file, or (``default_icon`` only) one file for every size.
        files = icons.values() if isinstance(icons, dict) else [icons] if isinstance(icons, str) else []
        wanted += [f for f in files if isinstance(f, str) and f and f not in wanted]
    wanted += [name for name in BROWSER_ADDON_RUNTIME_FILES if name not in wanted]
    missing: list[str] = []
    for rel in wanted:
        try:
            if not (folder / rel).is_file():
                missing.append(rel)
        except OSError:  # pragma: no cover - defensive
            missing.append(rel)
    return missing


def _addon_manifest_id(folder: Path) -> tuple[str, str]:
    """``(derived id, problem)`` for the manifest's ``key``. Never raises.

    The id Chrome will actually compute for this folder (D27A). The check compares
    it with the id the daemon's origin allowlist admits, because those two parting
    is a total and silent failure: the real add-on loads, connects, and is refused
    at ``/browser/ws`` with 1008 while the card waits to pair forever.
    """
    from ..browser.identity import extension_id_from_spki_b64

    manifest = _addon_manifest(folder)
    if not manifest:
        return "", "its manifest could not be read"
    key = str(manifest.get("key") or "")
    if not key:
        return "", "its manifest carries no 'key', so Chrome would give it a random id"
    try:
        return extension_id_from_spki_b64(key), ""
    except Exception as exc:  # noqa: BLE001 - a doctor check never raises
        return "", f"its manifest key is not a usable public key ({exc})"


def check_browser_addon() -> dict:
    """The browser add-on ships, is BUILT, and carries the pinned id (D25, D27A).

    RECOMMENDED, never REQUIRED: Iron Jarvis runs fine with no browser attached,
    and a machine that has never loaded the add-on is not broken. Named
    ``browser_addon`` because ``check_browser`` already answers a different
    question -- is a Chromium browser installed at all.

    What is silently LOST when this fails is specific. ``extensions/chrome/dist``
    is gitignored and produced by the release, so a build that skipped that stage
    ships a folder whose ``manifest.json`` points at a service worker that is not
    there: Chrome refuses to register it, the user sees an add-on error rather
    than an Iron Jarvis one, and nothing in this app says a word. A manifest
    ``key`` that has drifted from ``browser.identity`` is worse than an absent
    one -- the add-on loads, connects, and is refused at ``/browser/ws`` with 1008
    by the origin allowlist, leaving the card on "Waiting to pair" with no
    explanation anywhere.
    """
    from ..browser.identity import (
        EXTENSION_ID_ENV,
        PINNED_EXTENSION_ID,
        pinned_extension_id,
    )

    expected = pinned_extension_id()
    # The pinned id is CONFIGURABLE (``EXTENSION_ID_ENV``), and an override left in
    # the environment by an earlier experiment narrows the origin allowlist to an
    # add-on the user is no longer running -- every connection refused with 1008
    # and nothing anywhere naming the reason. So when the id in force is not the
    # built-in one, every sentence below says where it came from.
    source = f" (from {EXTENSION_ID_ENV})" if expected != PINNED_EXTENSION_ID else ""
    folder = browser_addon_dir()
    if folder is None:
        return _result(
            "browser_addon",
            False,
            "the browser add-on folder is not in this install - Load unpacked has "
            "nothing to point at, so no browser can be paired.",
            fix="Reinstall the current release; from source the folder is extensions/chrome.",
            level=RECOMMENDED,
        )

    missing = _addon_build_missing(folder)
    if missing:
        return _result(
            "browser_addon",
            False,
            f"the browser add-on at {folder} is not built: {', '.join(missing)} "
            "missing - Chrome refuses to load it, so pairing can never start.",
            fix="Reinstall the current release; from source, run `pnpm install && pnpm build` "
            "in extensions/chrome.",
            level=RECOMMENDED,
        )

    derived, problem = _addon_manifest_id(folder)
    if problem:
        return _result(
            "browser_addon",
            False,
            f"the browser add-on at {folder} is built, but {problem} - the daemon "
            f"admits only {expected}{source} at /browser/ws, so it would be refused.",
            fix="Reinstall the current release; the add-on's manifest key must be the one in "
            "iron_jarvis/browser/identity.py.",
            level=RECOMMENDED,
        )
    if derived != expected:
        return _result(
            "browser_addon",
            False,
            f"the browser add-on at {folder} loads as {derived}, but the daemon admits "
            f"only {expected}{source} at /browser/ws - it would be refused with no message, "
            "and the card would wait to pair forever.",
            fix="Reinstall the current release; if you loaded your own build, set "
            "IRONJARVIS_BROWSER_EXTENSION_ID to its id.",
            level=RECOMMENDED,
        )
    return _result(
        "browser_addon",
        True,
        f"browser add-on built and ready to load from {folder} (id {expected}{source}).",
        level=RECOMMENDED,
    )


_LIVE_EXCEL_OK: dict = {}


def check_live_excel() -> dict:
    """Jarvis can work in a workbook that is open in Excel (v1.466.0).

    RECOMMENDED, and only where Excel is installed. It really asks the child
    process (``documents/excel_live``) what is open: "the module imports" is
    the claim a packaged build can satisfy while the Windows bridge is
    missing (the pikepdf lesson). A good answer is remembered for the
    process; it never starts Excel."""
    import sys as _sys

    name = "live_excel"
    if _sys.platform != "win32":
        return _result(name, True, "Working in an open Excel workbook is for Windows only.", level=RECOMMENDED)
    try:
        import winreg

        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Excel.Application"))
    except OSError:
        return _result(name, True, "Excel is not installed on this PC (it is only needed to work in an open workbook).", level=RECOMMENDED)
    if _LIVE_EXCEL_OK.get("ok"):
        return _result(name, True, _LIVE_EXCEL_OK["words"], level=RECOMMENDED)
    import os as _os

    from ..documents.excel_live import OFF_ENV, _ask_worker

    if _os.environ.get(OFF_ENV) == "off":
        return _result(name, True, "Working in an open Excel workbook is turned off here.", level=RECOMMENDED)

    out = _ask_worker({"op": "look"}, 20)
    if out.get("ok"):
        words = "Jarvis can work in a workbook that is open in Excel."
        _LIVE_EXCEL_OK.update(ok=True, words=words)
        return _result(name, True, words, level=RECOMMENDED)
    return _result(
        name, False,
        f"Jarvis cannot reach Excel on this PC ({out.get('error') or 'no answer'}).",
        fix="Close any dialog box that is open in Excel and try again. If this is the packaged app and "
        "it keeps failing, its Windows bridge is missing from the build.",
        level=RECOMMENDED,
    )


_LIVE_WORD_OK: dict = {}


def check_live_word() -> dict:
    """Jarvis can work in a document that is open in Word (idea 32-a).

    RECOMMENDED, and only where Word is installed. It really asks the Office
    child (``documents/office_live``) what is in front in Word, names only: "the
    module imports" is the claim a packaged build can satisfy while the Windows
    bridge is missing. A good answer is remembered for the process; it never
    starts Word."""
    import sys as _sys

    name = "live_word"
    if _sys.platform != "win32":
        return _result(name, True, "Working in an open Word document is for Windows only.", level=RECOMMENDED)
    try:
        import winreg

        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Word.Application"))
    except OSError:
        return _result(name, True, "Word is not installed on this PC (it is only needed to work in an open document).", level=RECOMMENDED)
    if _LIVE_WORD_OK.get("ok"):
        return _result(name, True, _LIVE_WORD_OK["words"], level=RECOMMENDED)
    import os as _os

    from ..documents.office_live import OFF_ENV, _ask_worker

    if _os.environ.get(OFF_ENV) == "off":
        return _result(name, True, "Working in an open Word document is turned off here.", level=RECOMMENDED)
    out = _ask_worker({"op": "now", "apps": ["word"]}, 20)
    if out.get("ok"):
        words = "Jarvis can work in a document that is open in Word."
        _LIVE_WORD_OK.update(ok=True, words=words)
        return _result(name, True, words, level=RECOMMENDED)
    return _result(
        name, False,
        f"Jarvis cannot reach Word on this PC ({out.get('error') or 'no answer'}).",
        fix="Close any dialog box that is open in Word and try again. If this is the packaged app and "
        "it keeps failing, its Windows bridge is missing from the build.",
        level=RECOMMENDED,
    )


_LIVE_SLIDES_OK: dict = {}


def check_live_powerpoint() -> dict:
    """Jarvis can work in a deck that is open in PowerPoint (idea 32-b).

    RECOMMENDED, and only where PowerPoint is installed. It really asks the
    Office child whether PowerPoint is running, names only, so a packaged
    build missing the Windows bridge, or a child that cannot dispatch to
    PowerPoint, shows here. A good answer is remembered for the process; it
    never starts PowerPoint."""
    import sys as _sys

    name = "live_powerpoint"
    if _sys.platform != "win32":
        return _result(name, True, "Working in an open PowerPoint deck is for Windows only.", level=RECOMMENDED)
    try:
        import winreg

        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "PowerPoint.Application"))
    except OSError:
        return _result(name, True, "PowerPoint is not installed on this PC (it is only needed to work in an open deck).",
                       level=RECOMMENDED)
    if _LIVE_SLIDES_OK.get("ok"):
        return _result(name, True, _LIVE_SLIDES_OK["words"], level=RECOMMENDED)
    import os as _os

    from ..documents.office_live import OFF_ENV, _ask_worker

    if _os.environ.get(OFF_ENV) == "off":
        return _result(name, True, "Working in an open PowerPoint deck is turned off here.", level=RECOMMENDED)
    out = _ask_worker({"op": "now", "app": "powerpoint", "apps": ["powerpoint"]}, 20)
    if out.get("ok"):
        words = "Jarvis can work in a deck that is open in PowerPoint."
        _LIVE_SLIDES_OK.update(ok=True, words=words)
        return _result(name, True, words, level=RECOMMENDED)
    return _result(
        name, False,
        f"Jarvis cannot reach PowerPoint on this PC ({out.get('error') or 'no answer'}).",
        fix="Close any dialog box that is open in PowerPoint and try again. If this is the packaged app and "
        "it keeps failing, its Windows bridge is missing from the build.",
        level=RECOMMENDED,
    )


_DESKTOP_READ_OK: dict = {}


def check_desktop_read() -> dict:
    """Jarvis can read other programs' windows on this PC (next leaps 35-a).

    RECOMMENDED. It really asks the desktop child (``desktop/client``) to load
    Windows UI Automation, which proves the packaged app carries the code
    comtypes makes for it at BUILD time (``packaging/ironjarvis.spec``). It
    reads no window. A good answer is remembered for the process."""
    import sys as _sys

    name = "desktop_read"
    if _sys.platform != "win32":
        return _result(name, True, "Reading other programs' windows is for Windows only.", level=RECOMMENDED)
    if _DESKTOP_READ_OK.get("ok"):
        return _result(name, True, _DESKTOP_READ_OK["words"], level=RECOMMENDED)
    import os as _os

    from ..desktop.client import OFF_ENV, READY_S, ask_blocking

    if _os.environ.get(OFF_ENV) == "off":
        return _result(name, True, "Reading other programs' windows is turned off here.", level=RECOMMENDED)
    out = ask_blocking({"op": "ready"}, READY_S)
    if out.get("ok"):
        words = "Jarvis can read the windows of programs you allow."
        _DESKTOP_READ_OK.update(ok=True, words=words)
        return _result(name, True, words, level=RECOMMENDED)
    return _result(
        name, False,
        f"Jarvis cannot read other programs' windows on this PC ({out.get('error') or 'no answer'}).",
        fix="If this is the packaged app and it keeps failing, its Windows UI Automation code is missing "
        "from the build.",
        level=RECOMMENDED,
    )


def check_local_ocr() -> dict:
    """Scanned pages can be read ON THIS PC (C-05).

    RECOMMENDED, not required: without it a scan is readable only by a
    vision-capable model, which is the pre-C-05 behaviour — and with no vision
    model connected, not readable at all. It IMPORTS the bindings and actually
    reads a rendered test line (``local_ocr.self_test``), because "the module
    imports" is exactly the claim a packaged build can satisfy while the native
    part is missing — the pikepdf lesson, checked instead of assumed.
    """
    from ..documents.local_ocr import self_test

    result = self_test()
    ok = bool(result.get("ok"))
    langs = ", ".join(result.get("languages") or []) or "none"
    if not ok and not _ON_WINDOWS:
        # Off Windows there is nothing to switch on: the reader this check is
        # about is Windows' own. The words say so, and what works instead.
        return _result(
            "local_ocr",
            False,
            "Scans are not read on this computer without a model: the built-in reader "
            "is part of Windows. Scanned pages need a vision-capable model instead.",
            fix="Choose a model that can read images in Settings. There is nothing to install.",
            level=RECOMMENDED,
        )
    return _result(
        "local_ocr",
        ok,
        f"Scans are read on this PC (Windows OCR, languages: {langs})."
        if ok
        else f"Windows OCR is not usable here ({result.get('detail') or 'unknown'}) — "
        "scanned forms need a vision-capable model instead.",
        fix=""
        if ok
        else "Add the OCR language in Settings → Time & language → Language & region "
        "→ (your language) → Language options → Optical character recognition. "
        "If this is the packaged app, the winrt bindings are missing from the build.",
        level=RECOMMENDED,
    )


#: The audio worker's one answer for this process (``check_phone_voice_notes``),
#: and when a check last did not finish (``missed_at``).
_VOICE_CHECK: dict = {}
#: How long a check that did not finish is said again without a new child:
#: the doctor runs on every Overview open, and each try may wait a minute.
_VOICE_MISS_KEEP_S = 300.0


def _voice_clock() -> float:
    """The clock the kept miss is timed on (a test moves it)."""
    import time

    return time.monotonic()


def check_phone_voice_notes() -> dict:
    """A voice note from the phone can be decoded on this PC (10-a).

    RECOMMENDED: without it a voice note from Telegram, Slack or email is
    kept but not turned into words (photos and files still work). It runs
    the REAL audio worker child (``comm/voice_note._ask_worker``, the frozen
    exe's own ``audio-worker``) on the one-second clip that ships with the
    app, decoded with PyAV only: "the module imports" is the claim a frozen
    build can satisfy while a native library is missing (the pikepdf lesson).
    """
    from ..comm import voice_note

    # One child per daemon: the answer cannot change until the app is
    # reinstalled (and so restarted), and the doctor runs on page opens. Only
    # an ANSWER is kept: a child that did not answer in time (a busy PC: the
    # frozen exe took over 30 s to start while other work ran) is asked again
    # on a later look, never kept as "can't be decoded". The miss itself is
    # said again for _VOICE_MISS_KEEP_S without a new child, so a busy PC
    # does not wait up to a minute on every Overview open.
    out = _VOICE_CHECK.get("out")
    if out is None:
        unfinished = _result(
            "phone_voice_notes", False,
            "The check for voice notes from your phone did not finish within a minute (the "
            "PC may be busy). It runs again in a few minutes.",
            level=RECOMMENDED,
        )
        missed = _VOICE_CHECK.get("missed_at")
        if missed is not None and _voice_clock() - missed < _VOICE_MISS_KEEP_S:
            return unfinished
        out = voice_note._ask_worker({"op": "check"}, timeout=60.0)
        if out is None:
            _VOICE_CHECK["missed_at"] = _voice_clock()
            return unfinished
        _VOICE_CHECK["out"] = out
    seconds = out.get("seconds")
    if isinstance(seconds, (int, float)) and seconds > 0.5 and out.get("decoder") == "pyav":
        return _result("phone_voice_notes", True,
                       "Voice notes from your phone can be decoded on this PC.", level=RECOMMENDED)
    why = str(out.get("error") or "the audio decoder's answer was not understood")[:200]
    return _result(
        "phone_voice_notes", False,
        f"Voice notes from your phone can't be decoded on this PC ({why}). They are kept, "
        "not turned into words; photos and files still work.",
        fix="If this is the packaged app, its audio decoder is missing from the build. From a "
        "source checkout: uv sync --extra voice.",
        level=RECOMMENDED,
    )


def check_search_model() -> dict:
    """The search model that comes with Iron Jarvis loads and reads text on
    this PC (next leaps 16-b).

    RECOMMENDED: without it search by meaning can still use a model the
    owner runs (Ollama, a model server), and matches words until then. It
    runs the REAL probe child (``memory/builtin_embedder.run_probe``: the
    frozen exe's own ``meaning-probe``, through ``core/procs``, bounded at a
    minute) on the bundled folder, after its files' SHA-256 are checked:
    "the folder is there" is the claim a frozen build can satisfy while the
    model's runtime is missing (the pikepdf lesson). One answer per app
    version is kept; a check that did not finish is asked again in a few
    minutes. A source run without the folder is not a fault."""
    from ..memory.builtin_embedder import doctor_row

    row = doctor_row()
    return _result("search_model", bool(row.get("ok")), str(row.get("detail") or ""),
                   fix=str(row.get("fix") or ""), level=RECOMMENDED)


def check_legacy_office() -> dict:
    """Old .xls and .doc files (C-10).

    RECOMMENDED, not required, and the two halves differ on purpose: .xls is
    read by a pure-Python library that ships with the app, so it either works
    everywhere or the install is broken; .doc needs Microsoft Word on this PC,
    because only Word converts its own 1997 format faithfully. Saying which of
    the two is available is the difference between "it just opens" and a job
    stopping on a file the user cannot tell apart from any other."""
    from ..documents.legacy import word_available, xls_available

    xls_ok = xls_available()
    word_ok = word_available()
    if xls_ok and word_ok:
        detail = "Old .xls files open directly, and .doc files open through Microsoft Word."
    elif xls_ok and not _ON_WINDOWS:
        detail = (
            "Old .xls files open directly. .doc files are opened through Microsoft Word "
            "on Windows, which this system does not have — save those as .docx to use them."
        )
    elif xls_ok:
        detail = (
            "Old .xls files open directly. .doc files need Microsoft Word, which "
            "is not installed here — save those as .docx to use them."
        )
    else:
        detail = "Old .xls files cannot be read: the xlrd reader is missing from this install."
    return _result(
        "old Office files",
        xls_ok and word_ok,
        detail,
        fix=""
        if xls_ok and word_ok
        else (
            _xls_missing_fix()
            if not xls_ok
            else (
                "Install Microsoft Word, or save .doc files as .docx before using them."
                if _ON_WINDOWS
                else "Save .doc files as .docx before using them."
            )
        ),
        level=RECOMMENDED,
    )


def _reinstall_fix(missing: str, dev_fix: str) -> str:
    """v1.455.0 (Wave E): the frozen-aware fix of ``_xls_missing_fix``, for any
    part a build can lose. The packaged app's user is never told to run
    ``uv sync`` (a developer's fix for a source checkout): a frozen build
    missing a part is a broken build, and the fix is a reinstall."""
    if getattr(sys, "frozen", False):
        return (
            f"This copy of Iron Jarvis is missing {missing}. Reinstall it from the "
            "Updates page or the installer."
        )
    return dev_fix


def _xls_missing_fix() -> str:
    """v1.449.0 (readiness Wave C, item 26): the packaged app's user is never
    told to run ``uv sync`` — that is a developer's fix for a source
    checkout. A frozen build that lacks its .xls reader is a broken build:
    the fix is a reinstall, in plain words."""
    if getattr(sys, "frozen", False):
        return (
            "This copy of Iron Jarvis is missing its .xls reader. Reinstall it "
            "from the Updates page or the installer."
        )
    return "Reinstall dependencies (`uv sync`); xlrd is missing from this checkout."


def check_graphics_memory() -> dict:
    """The model library reads graphics memory from ``nvidia-smi`` (next
    leaps 43-a). RECOMMENDED: without it the library judges fit by the PC's
    memory and says so. It RUNS the program through ``core/procs``, bounded,
    the way the library does, because a child process is exactly what a
    packaged build can break while the source run works."""
    from ..fleet import hardware as HW

    exe = HW.nvidia_smi_path()
    if not exe:
        return _result(
            "graphics_memory",
            True,
            "No NVIDIA card's memory to read on this PC (no nvidia-smi), so the model library judges "
            "which models fit by the PC's memory.",
            level=RECOMMENDED,
        )
    cards = HW.gpus()
    if not cards:
        return _result(
            "graphics_memory",
            False,
            "nvidia-smi is on this PC but did not say how much graphics memory there is, so the model "
            "library judges which models fit by the PC's memory.",
            fix="Update the NVIDIA driver, then run this check again. If this is the packaged app and it "
            "keeps failing, its child process is being stopped.",
            level=RECOMMENDED,
        )
    # In GB as Windows and the card's box say them (a 24 GB card is 24, not 26).
    words = ", ".join(f"{c.name} ({HW.fmt_room(c.total)})" if c.total else c.name for c in cards)
    return _result("graphics_memory", True, f"Graphics memory is read for the model library: {words}.",
                   level=RECOMMENDED)


#: 29-c (review): the fix when bubblewrap is installed but this PC does not
#: let it make a room (the row above says what the PC answered).
BWRAP_BLOCKED_FIX = (
    "bubblewrap is installed, but this PC does not let it make a room: some Linux versions limit what it may "
    "do. Whoever looks after this PC can allow it, or install Docker or Podman (optional: only night tasks "
    "use it)."
)


#: 29-d: the fixes on Windows (Iron Jarvis's own small Linux; it never turns
#: a Windows feature on itself).
WSL_FIX = (
    "In Settings › Agents & automation › Night shift, press Set up the sealed room (it downloads a small Linux "
    "after your yes), or install Docker Desktop or Podman (optional: only night tasks use it)."
)
WSL_FIX_OFF = (
    "Turn on Windows' own Linux layer as Microsoft's page says (https://learn.microsoft.com/windows/wsl/install), "
    "then press Set up the sealed room in Settings › Agents & automation › Night shift; or install Docker "
    "Desktop or Podman (optional: only night tasks use it)."
)


def check_sealed_room() -> dict:
    """29-a (R3.9): can night tasks run in a SEALED ROOM on this PC — Docker
    or Podman found on PATH and answering with Linux containers
    (``sandbox/room.status``: one bounded ``info`` call, remembered a
    minute). A developer's row (``readiness.DEV_TOOLCHAIN_CHECKS``): never
    asked by the first-run card. Without it night tasks still run, "not
    sealed"."""
    from ..sandbox.room import status

    st = status()
    if st.ready and st.engine is not None:
        # 29-c / 29-d: a room with no image says, in the same row, what it is.
        extra = f" {st.public().get('note', '')}" if st.public().get("note") else ""
        return _result("sealed_room", True,
                       f"Sealed room: ready ({st.engine.label}). Night tasks can run their commands in it.{extra}",
                       level=RECOMMENDED)
    fix = "Install Docker Desktop or Podman with Linux containers (optional: only night tasks use it)."
    from ..sandbox import room_wsl as RW

    if RW.on_windows() and RW.NAMES:
        # 29-d: on Windows, Iron Jarvis's own small Linux is the other way.
        fix = WSL_FIX_OFF if RW.NO_WSL in st.reason else WSL_FIX
    elif _ON_LINUX:
        from ..sandbox.room import bwrap_status

        bw = bwrap_status()
        if bw.engine is not None and bw.engine.name == "bwrap":
            from ..sandbox.room_bwrap import fix_words

            # 29-c (review): installed, but this PC does not let it make a
            # room; or Iron Jarvis runs as the administrator, or its own
            # folder is inside a system folder (each said as what to do).
            fix = fix_words(bw.reason) or BWRAP_BLOCKED_FIX
        else:
            fix = ("Install the package bubblewrap (nothing else to set up), or Docker or Podman (optional: "
                   "only night tasks use it).")
    return _result(
        "sealed_room", False,
        f"Sealed room: not available on this PC: night tasks run as before. {st.reason}".strip(),
        fix=fix,
        level=RECOMMENDED,
    )


def check_fence() -> dict:
    """29-f (R5.23): does the FENCE work on this PC (Windows only) — its
    measured trial (``sandbox/fence.status``: a few small fenced programs,
    once per run of the app, remembered). A developer's row
    (``readiness.DEV_TOOLCHAIN_CHECKS``: it starts processes). Without it
    night tasks the sealed room cannot hold run as before."""
    if not _ON_WINDOWS:
        return _result("fence", True, "Fence for night tasks: used only on Windows.", level=RECOMMENDED)
    from ..sandbox.fence import status

    st = status()
    if st.get("ready"):
        return _result("fence", True, "Fence for night tasks: works on this PC (its check held on every step).",
                       level=RECOMMENDED)
    why = str(st.get("reason") or "its check did not finish").strip().rstrip(".")
    return _result("fence", False, f"Fence for night tasks: does not work on this PC: {why}. Night tasks the "
                   "sealed room cannot hold run as before.", level=RECOMMENDED)


#: Ordered list of every check callable — callers may render this directly.
CHECKS = [
    check_python,
    check_uv,
    check_git,
    check_gh,
    check_node,
    check_pnpm,
    check_browser,
    check_agent_browser,
    check_pdf_classifier,
    check_local_ocr,
    check_phone_voice_notes,
    check_search_model,
    check_live_excel,
    check_live_word,
    check_live_powerpoint,
    check_desktop_read,
    check_legacy_office,
    check_guide_docs,
    check_browser_addon,
    check_graphics_memory,
    check_sealed_room,
    check_fence,
]


def runtime_checks(platform, *, probe: bool = True) -> list[dict]:
    """Live health of a RUNNING install — the failure modes a daily driver hits
    (no model connected, lost secrets key, a corrupt DB) that the machine-prereq
    checks above can't see. Each is read-only and never raises. Only meaningful
    with a built platform, so the offline CLI ``doctor`` (no platform) skips these.

    ``probe=False`` (v1.344.0, the self-care readers ``app_health`` /
    ``run_doctor``): NO network call and NO process start — the custom
    endpoint's gateway check (an ``httpx.get`` of the user's own gateway) is
    skipped, and the CLI sign-in verdicts are read exactly as ``/health``
    reads them (``cli_auth.cached_verdicts``: signed-in from the cache, never
    a probe for it). The Settings doctor keeps ``probe=True`` byte for byte.
    """
    if not probe:
        from ..providers.cli_auth import cached_verdicts

        with cached_verdicts():
            return _runtime_checks(platform, probe=False)
    return _runtime_checks(platform, probe=True)


def _runtime_checks(platform, *, probe: bool) -> list[dict]:
    checks: list[dict] = []

    # A usable model is connected (else every session silently runs on mock).
    try:
        health = platform.providers.health()
        live = [p["provider"] for p in health if p.get("available") and p.get("class") != "mock"]
        ok = bool(live)
        checks.append(
            _result(
                "provider",
                ok,
                f"connected: {', '.join(live)}" if ok else "no real model connected — sessions fall back to mock",
                fix="" if ok else "Connect a provider (API key or account login) on the Connections page.",
                # Recommended, not required: mock works offline (demo/first-run), so a
                # missing paid model is a warning, not an "install is broken".
                level=RECOMMENDED,
            )
        )
        # The mock-trap: a real provider exists but the default still points at mock.
        default_provider = getattr(platform.config, "default_provider", "mock")
        if ok and default_provider == "mock":
            checks.append(
                _result(
                    "default_model",
                    False,
                    "default provider is still 'mock' while a real provider is connected",
                    fix="Set your connected provider as the default on the Connections page.",
                    level=RECOMMENDED,
                )
            )
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("provider", False, f"provider health failed: {exc}", level=RECOMMENDED))

    # Subscription CLIs (v1.234.0): installed is not signed in. A logged-out
    # `claude` used to read "connected" everywhere and refuse the first turn.
    try:
        from ..providers.cli_auth import CLI_BINARIES, SIGN_IN_FIX

        status_fn = getattr(platform.providers, "cli_login_status", None)
        if callable(status_fn):
            for prov, binary in CLI_BINARIES.items():
                st = status_fn(prov) or {}
                if not st.get("installed"):
                    continue
                signed = st.get("signed_in")
                ok = signed is not False
                # Readiness 12A (G33): the program by the name a person knows
                # it ("Claude Code", never "claude CLI"), and the fix is the
                # one Sign in press (cli_auth.SIGN_IN_FIX), never a terminal.
                shown = "Claude Code" if binary == "claude" else "Codex"
                if signed:
                    detail = f"{shown} is installed and signed in"
                elif ok:
                    detail = f"{shown} is installed; whether it is signed in isn't known yet"
                else:
                    detail = f"{shown} is installed but not signed in, so it can't answer yet"
                checks.append(
                    _result(
                        f"{prov}_login",
                        ok,
                        detail,
                        fix="" if ok else SIGN_IN_FIX[binary],
                        level=RECOMMENDED,
                    )
                )
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("cli_login", False, f"CLI sign-in check failed: {exc}", level=RECOMMENDED))

    # The secrets key actually decrypts stored credentials (catches a key-less restore).
    try:
        valid = platform.secrets.key_valid()
        checks.append(
            _result(
                "secrets_key",
                valid,
                "secrets key decrypts stored credentials" if valid else "secrets key cannot decrypt stored credentials (lost/mismatched key)",
                fix="" if valid else "Restore <home>/secrets/.secrets.key from a backup, or reconnect your providers to re-store credentials.",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("secrets_key", False, f"secrets check failed: {exc}", level=RECOMMENDED))

    # Database integrity (a corrupt SQLite is unrecoverable from inside the UI).
    try:
        from sqlalchemy import text

        with platform.engine.connect() as conn:
            integ = conn.execute(text("PRAGMA integrity_check")).scalar()
        ok = integ == "ok"
        checks.append(
            _result(
                "database",
                ok,
                "database integrity ok" if ok else f"database integrity check failed: {integ}",
                fix="" if ok else "Run POST /diagnostics/repair {action:'prune_events'} or restore from a backup.",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("database", False, f"integrity check failed: {exc}"))

    # Free disk on the state home (a full disk silently breaks the DB, backups,
    # and every artifact/session write — often with no obvious in-app error).
    try:
        home = platform.config.home
        free_gb = shutil.disk_usage(str(home)).free / (1024**3)
        if free_gb < 1.0:
            ok, level = False, REQUIRED
        elif free_gb < 5.0:
            ok, level = False, RECOMMENDED
        else:
            ok, level = True, RECOMMENDED
        checks.append(
            _result(
                "disk_space",
                ok,
                f"{free_gb:.1f} GB free on the state home"
                if ok
                else f"only {free_gb:.1f} GB free on the state home — writes may start failing",
                fix="" if ok else "Free up disk space (clear old backups/sessions) or move the state home to a larger drive.",
                level=level,
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("disk_space", False, f"disk-space check failed: {exc}", level=RECOMMENDED))

    # Every configured MCP server actually STARTED (v1.229.0, audit U4). A
    # server skipped at boot left one WARNING in daemon.log; the Tools page
    # said "0 tools" and the Overview said nominal. The load record now keeps
    # the reason, and `npx` (what most catalog servers launch with) is resolved
    # the way the Build page resolves CLIs — PATH first, then the per-user bin
    # dirs a GUI-launched daemon never sees (`%LOCALAPPDATA%\pi-node\current`,
    # beside the node that check found).
    try:
        checks.append(check_mcp(platform))
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("mcp", False, f"mcp check failed: {exc}", level=RECOMMENDED))

    # The scheduler runs on the LOCAL zone (v1.231.0, audit AE12). When tzlocal
    # cannot name the Windows zone the daemon used to abort at build_platform;
    # now the scheduler falls back to UTC and says so here — a "0 3 * * *"
    # nightly on that box fires at 03:00 UTC, which the user must know.
    try:
        note = getattr(getattr(platform, "scheduler", None), "timezone_note", "") or ""
        checks.append(
            _result(
                "scheduler_timezone",
                not note,
                "schedules run on the local time zone."
                if not note
                else f"local time zone could not be resolved ({note}) — schedules run on UTC.",
                fix=""
                if not note
                else "Pick a standard zone in Windows Settings > Time & language, or set the TZ environment variable (e.g. America/New_York), then restart.",
                level=RECOMMENDED,
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("scheduler_timezone", False, f"time-zone check failed: {exc}", level=RECOMMENDED)
        )

    # The browser bridge (v1.239.0, D25): the service the platform built, the
    # routes actually being served, the access setting, and the pairing/connection
    # state. Not paired is not broken, so those are reported with ok true.
    try:
        checks.append(check_browser_bridge(platform))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("browser_bridge", False, f"browser check failed: {exc}", level=RECOMMENDED)
        )

    # Next leaps 07-a: the Jarvis browser (Edge, Playwright's driver, the page
    # reader, its kept profile folder). Off is not broken: ok true.
    try:
        checks.append(check_jarvis_browser(platform))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("jarvis_browser", False, f"Jarvis browser check failed: {exc}", level=RECOMMENDED)
        )

    # The connected apps' bridge (v1.538.0, fourth review group 29).
    try:
        checks.append(check_connector_bridge(platform.config.home))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("connector_bridge", False, f"bridge check failed: {exc}", level=RECOMMENDED)
        )

    # Track 3 (M3.1): managed portable Node.js & Python runtimes inside Iron Jarvis.
    try:
        checks.append(check_managed_runtimes(platform.config.home))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("managed_runtimes", False, f"managed runtimes check failed: {exc}", level=RECOMMENDED)
        )

    # Next leaps 37-a: the natural voice, once its files are here.
    try:
        checks.append(check_natural_voice(platform, probe=probe))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("natural_voice", False, f"natural voice check failed: {exc}", level=RECOMMENDED)
        )

    # Next leaps 37-c: Hold to talk's keyboard hook, in this build and as the
    # desktop app last reported it.
    try:
        checks.append(check_hold_to_talk(platform))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("hold_to_talk", False, f"Hold to talk check failed: {exc}", level=RECOMMENDED)
        )

    # The second copy of the backups (v1.249.0, R-05): only when one is set up.
    # An unplugged drive is named here — and on Settings → Maintenance — instead
    # of each backup quietly skipping the copy it was asked to make.
    try:
        from ..maintenance import mirror_status

        ms = mirror_status(platform.config.home, platform.config)
        if ms["configured"]:
            last = ms.get("last") or {}
            if ms["missing"]:
                checks.append(
                    _result(
                        "backup_mirror",
                        False,
                        f"the backup copy folder {ms['dir']} is missing — is the drive plugged in?",
                        fix="Plug the drive back in, or pick another folder under Settings → Maintenance.",
                        level=RECOMMENDED,
                    )
                )
            elif last and not last.get("ok"):
                checks.append(
                    _result(
                        "backup_mirror",
                        False,
                        f"the last backup copy to {ms['dir']} failed: {last.get('error')}",
                        fix="Check the folder, then press Back up now under Settings → Maintenance.",
                        level=RECOMMENDED,
                    )
                )
            else:
                when = f" (last copy {last['at']})" if last.get("at") else " (no copy yet — the next backup makes one)"
                checks.append(
                    _result("backup_mirror", True, f"backups are also copied to {ms['dir']}{when}", level=RECOMMENDED)
                )
    except Exception as exc:  # noqa: BLE001
        checks.append(_result("backup_mirror", False, f"backup copy check failed: {exc}", level=RECOMMENDED))

    # The custom endpoint's configured model actually EXISTS on that gateway.
    # A renamed gateway alias otherwise 400s every request routed there with a
    # cryptic provider error (live-hit 2026-07-31: model 'brain' after the
    # gateway's list became fleet/vision/frontier). A NETWORK CALL: skipped
    # under ``probe=False`` (the self-care readers, v1.344.0).
    try:
        base = (getattr(platform.config, "custom_base_url", "") or "").strip()
        model = (getattr(platform.config, "custom_model", "") or "").strip()
        if base and model and probe:
            import httpx

            from ..core import http as _http

            # The gateway-key fix: THE one helper (the custom slot's saved
            # key, as its chat calls send it), never a second vault read.
            headers: dict[str, str] = {}
            try:
                headers = dict(platform.fleet.headers_for_url(base) or {})
            except Exception:  # noqa: BLE001 — ask without a key
                headers = {}
            r = _http.get(
                base.rstrip("/") + "/models",
                headers=headers,
                timeout=httpx.Timeout(5.0),
                trust_env=False,
            )
            if r.status_code == 200:
                ids = [
                    str(m.get("id"))
                    for m in (r.json().get("data") or [])
                    if isinstance(m, dict) and m.get("id")
                ]
                ok = model in ids
                checks.append(
                    _result(
                        "custom_endpoint_model",
                        ok,
                        f"endpoint model '{model}' is served by the gateway"
                        if ok
                        else (
                            f"endpoint model '{model}' is NOT on the gateway — "
                            f"it serves: {', '.join(ids[:6]) or 'nothing'}"
                        ),
                        fix=""
                        if ok
                        else "Pick one of the served models for the custom endpoint on the Connections page.",
                        level=RECOMMENDED,
                    )
                )
            # non-200/unreachable: the provider-connected check owns that story.
    except Exception:  # noqa: BLE001 — a network hiccup must not fail the doctor
        pass

    # Every model the config POINTS AT can actually be reached (v1.256.0, R-03).
    try:
        checks.append(check_model_targets(platform))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _result("model_targets", False, f"model reachability check failed: {exc}", level=RECOMMENDED)
        )

    return checks


#: The natural voice's last answer: ``{"key": (files' sizes and times), "ok",
#: "detail", "at"}``. A pass is kept until the files change; a miss is asked
#: again after _NATURAL_VOICE_MISS_S.
_NATURAL_VOICE: dict = {}
_NATURAL_VOICE_MISS_S = 300.0


def check_natural_voice(platform, *, probe: bool = True) -> dict:
    """The natural voice starts and speaks one word on this PC (next leaps
    37-a). RECOMMENDED, and not a fault before it is downloaded: replies are
    then read by this computer's own voice. With its files here it runs the
    REAL worker child (``voice_speak.SpeakService.check_blocking``: the
    frozen exe's own ``tts-worker``, through ``core/procs``, bounded) on one
    word, after the files' hashes are checked: "the files are there" is the
    claim a frozen build can satisfy while the runtime is missing (the
    pikepdf lesson). ``probe=False`` starts no process."""
    import time as _time

    from .. import voice_model as _vm
    from .. import voice_speak as _vs

    name = "natural_voice"
    home = platform.config.home
    where = _vm.folder(home)
    if not _vm.present(where):
        return _result(name, True, "The natural voice is not downloaded; this computer's own voice reads "
                       "replies (Settings, Voice).", level=RECOMMENDED)
    if not probe:
        return _result(name, True, "The natural voice is downloaded.", level=RECOMMENDED)
    try:
        key = tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(where.iterdir()))
    except OSError:
        key = ()
    last = _NATURAL_VOICE
    if last.get("key") == key and (last.get("ok") or _time.monotonic() - last.get("at", 0.0) < _NATURAL_VOICE_MISS_S):
        ok, detail = bool(last["ok"]), str(last["detail"])
    else:
        if not _vm.verify(where):
            ok, detail = False, "the files do not match the ones their publisher released"
        else:
            ok, detail = _vs.service_for(home).check_blocking()
        _NATURAL_VOICE.clear()
        _NATURAL_VOICE.update({"key": key, "ok": ok, "detail": detail, "at": _time.monotonic()})
    if ok:
        return _result(name, True, "The natural voice is ready on this PC.", level=RECOMMENDED)
    return _result(
        name, False,
        f"The natural voice could not start ({detail[:200]}); this computer's own voice reads replies.",
        fix="Remove the natural voice in Settings, Voice, and download it again.",
        level=RECOMMENDED,
    )


#: Next leaps 37-c: the file the desktop app writes in the state home each
#: time Hold to talk's hook changes state (desktop/main.js
#: ``writeHoldReport``): ``{on, live, why, detail, at}``.
HOLD_REPORT_FILE = "hold-to-talk.json"
#: The keyboard hook's native file inside an installed app, under
#: ``resources/app.asar.unpacked`` (desktop/package.json ``asarUnpack``;
#: desktop/afterPack.js fails a build without it).
HOLD_HOOK_PARTS = ("app.asar.unpacked", "node_modules", "uiohook-napi", "prebuilds")
HOLD_HOOK_FILE = "uiohook-napi.node"


def hold_hook_file(executable: str | None = None, machine: str | None = None) -> Path | None:
    """Where an INSTALLED app keeps the keyboard hook's native file for this
    PC (``resources/app.asar.unpacked/node_modules/uiohook-napi/prebuilds/
    <system>-<arch>/uiohook-napi.node``, beside ``resources/daemon`` where the
    frozen daemon runs), or None when running from source. Pure but for
    ``sys``."""
    import platform as _platform

    if executable is None:
        if not getattr(sys, "frozen", False):
            return None
        executable = sys.executable
    resources = Path(executable).resolve().parent.parent
    system = "win32" if sys.platform.startswith("win") else "darwin" if sys.platform == "darwin" else "linux"
    m = (machine or _platform.machine() or "").lower()
    arch = "arm64" if m in ("arm64", "aarch64") else "x64"
    return resources.joinpath(*HOLD_HOOK_PARTS, f"{system}-{arch}", HOLD_HOOK_FILE)


def check_hold_to_talk(platform, *, executable: str | None = None) -> dict:
    """Hold to talk (next leaps 37-c). RECOMMENDED: the talk key pressed twice
    works without it. In an installed app the hook's native file must be in
    the build whether or not it is on ("the files are there" is checked by the
    build too, desktop/afterPack.js); while it is on, the desktop app's own
    last report (``HOLD_REPORT_FILE``) says whether the hook really started.
    Reads two small things; never starts anything and never loads the hook."""
    import json as _json

    name = "hold_to_talk"
    on = getattr(platform.config, "talk_hold", False) is True
    hook = hold_hook_file(executable)
    missing = hook is not None and not hook.is_file()
    if missing:
        return _result(
            name, False,
            f"the part Hold to talk needs is missing from this installation ({hook}), so holding the "
            "talk key cannot work; pressing it twice still does.",
            fix="Reinstall Iron Jarvis.",
            level=RECOMMENDED,
        )
    if not on:
        where = "this installation has the part it needs" if hook is not None else "running from source"
        return _result(name, True, f"Hold to talk is off, so the keyboard is not watched ({where}).",
                       level=RECOMMENDED)
    try:
        report = _json.loads((Path(platform.config.home) / HOLD_REPORT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = None
    if not isinstance(report, dict) or report.get("on") is not True:
        return _result(name, True, "Hold to talk is on; the desktop app has not said yet whether it started "
                       "(it picks the setting up within about 15 seconds).", level=RECOMMENDED)
    if report.get("live") is True:
        return _result(name, True, "Hold to talk is on: the desktop app watches the keyboard for the talk key "
                       "only.", level=RECOMMENDED)
    if report.get("why") == "no-key":
        return _result(name, False, "Hold to talk is on, but no talk key is on, so there is no key to hold.",
                       fix="Pick a talk key in Settings, System, Desktop app.", level=RECOMMENDED)
    detail = str(report.get("detail") or "")[:200]
    if report.get("why") == "unsupported":
        # A Linux Wayland session, or a Linux desktop with no X display: the
        # desktop app never loads the hook there (desktop/main.js
        # keyHookUnsupported, which sends why in `detail`); restarting
        # changes nothing.
        return _result(
            name, False,
            "Hold to talk is on, but it does not work on this desktop"
            + (f" ({detail})" if detail else " (a Wayland session)")
            + "; pressing the talk key twice still works.",
            fix="Sign in to an X11 session to hold the talk key, or turn Hold to talk off.",
            level=RECOMMENDED,
        )
    return _result(
        name, False,
        "Hold to talk is on, but it could not start on this PC" + (f" ({detail})" if detail else "")
        + "; pressing the talk key twice still works.",
        fix="Restart Iron Jarvis. If this stays, reinstall it.",
        level=RECOMMENDED,
    )


def check_managed_runtimes(home: Path | str | None = None) -> dict:
    """Track 3 (M3.1): report managed or system Node.js and Python availability
    for custom tools without making any network calls or touching system PATH."""
    from ..kits.runtimes import doctor_summary

    target_home = home
    if target_home is None:
        from ..core.config import default_home

        target_home = default_home()
    summary = doctor_summary(target_home)
    return _result(
        "managed_runtimes",
        bool(summary.get("ok")),
        str(summary.get("detail") or ""),
        fix=str(summary.get("fix") or ""),
        level=RECOMMENDED,
    )


def check_connector_bridge(home) -> dict:
    """Whether a CHECKED copy of the connected apps' bridge is installed
    (v1.538.0, fourth review group 29). ``mcpserver/apps.ensure_bridge`` puts
    it in ``<home>/bridge/`` and writes ``bridge-id.txt`` only after the copy
    answered ``--check``, so the id file is the proof. Reads two small files;
    never starts the program. RECOMMENDED: without it, connected apps still
    work, through the main program, until an update or Quit."""
    from ..mcpserver import apps as _apps

    name = "connector_bridge"
    folder = Path(home) / "bridge"
    shipped_dir = _apps.shipped_bridge_dir()
    installed = _apps.installed_bridge(home) is not None
    shipped_id = _apps._read_id(Path(shipped_dir) / _apps.BRIDGE_ID_FILE) if shipped_dir else ""
    if not installed:
        if not shipped_dir:
            return _result(
                name, True,
                "running from source: connected apps (Claude desktop, Claude Code, Codex) start "
                "Iron Jarvis's main program; there is no separate bridge program.",
                level=RECOMMENDED,
            )
        return _result(
            name, False,
            f"no checked copy of the bridge program is in {folder}, so connected apps (Claude "
            "desktop, Claude Code, Codex) start Iron Jarvis's main program and lose their "
            "connection during an update or Quit.",
            fix="Restart Iron Jarvis. If this stays, reinstall Iron Jarvis.",
            level=RECOMMENDED,
        )
    if shipped_id and shipped_id != _apps._read_id(folder / _apps.BRIDGE_ID_FILE):
        return _result(
            name, False,
            f"the bridge program in {folder} is from an older version; this version's copy has "
            "not been checked yet. Connected apps keep using the older copy, which still works.",
            fix="Restart Iron Jarvis.",
            level=RECOMMENDED,
        )
    return _result(
        name, True,
        f"connected apps (Claude desktop, Claude Code, Codex) reach Iron Jarvis through a "
        f"checked copy of the bridge program in {folder}; an update or Quit does not stop it.",
        level=RECOMMENDED,
    )


def check_model_targets(platform) -> dict:
    """The models the config points at are ones this install can reach (R-03).

    THE SILENT SETTING THIS CATCHES. Measured on the live install before this
    shipped: ``routing_model`` was ``ollama:qwen3.6:27b`` while
    ``ollama_base_url`` was empty and nothing answered on Ollama's port — and
    ``ProviderManager.available`` is explicit that a local provider is
    "available only once a base_url is configured". So the cheap router the user
    had chosen could never run, no screen said so, and the doctor never looked.
    A setting the app accepts and then cannot honour is worse than one it
    refuses, because the user believes it took.

    Reads only what the app already believes: ``providers.health()`` for what is
    reachable and ``routing.parse_pm`` for the ``provider:model`` strings, so this
    cannot form a second opinion about either. RECOMMENDED — an unreachable
    router degrades routing, it does not break the install. The app never
    substitutes silently (it refuses and names itself), which is exactly why the
    warning has to arrive here instead.
    """
    from ..providers.routing import parse_pm

    cfg = platform.config
    try:
        health = {
            str(row.get("provider")): bool(row.get("available"))
            for row in (platform.providers.health() or [])
        }
    except Exception as exc:  # noqa: BLE001 — never raise out of a check
        return _result("model_targets", False, f"provider health unavailable: {exc}", level=RECOMMENDED)

    #: (label, configured value) for every "point at a model" setting. A blank
    #: one is not configured and so is not a problem.
    targets: list[tuple[str, str]] = [
        ("the cheap router", str(getattr(cfg, "routing_model", "") or "").strip()),
    ]
    default_provider = str(getattr(cfg, "default_provider", "") or "").strip()
    if default_provider and default_provider not in ("auto", "mock"):
        targets.append(("the default model", default_provider))

    problems: list[str] = []
    fixes: list[str] = []
    for label, value in targets:
        if not value:
            continue
        parsed = parse_pm(value)
        if parsed is None:
            problems.append(f"{label} ({value!r}) is not a provider:model setting")
            continue
        provider, model = parsed
        if provider not in health:
            problems.append(f"{label} points at {provider!r}, which this install does not know")
            fixes.append(f"Pick a connected provider for {label} on the Connections page.")
            continue
        if health[provider]:
            continue
        # Reachable-vs-configured: name WHICH, because the fix differs.
        why = "no address is configured for it"
        url_attr = {"ollama": "ollama_base_url", "custom": "custom_base_url"}.get(provider)
        if url_attr is not None:
            configured = str(getattr(cfg, url_attr, "") or "").strip()
            why = "no address is configured for it" if not configured else "it is not answering"
        named = f"{provider}:{model}" if model else provider
        problems.append(f"{label} is {named}, which cannot be reached — {why}")
        fixes.append(
            f"Set an address for {provider} under Settings, or choose a connected provider for {label}."
            if why.startswith("no address")
            else f"Start {provider} (or fix its address), then re-check."
        )

    ok = not problems
    return _result(
        "model_targets",
        ok,
        "every configured model can be reached."
        if ok
        else "; ".join(problems)
        + ". Iron Jarvis refuses rather than quietly using a different model,"
        " so this setting is doing nothing until it is fixed",
        fix="" if ok else " ".join(dict.fromkeys(fixes)),
        level=RECOMMENDED,
    )


def _find_npx() -> str | None:
    """``npx`` on PATH, else beside a known node / in the per-user bin dirs."""
    from ..terminals.ai_clis import _find

    return _find("npx")


def check_jarvis_browser(platform) -> dict:
    """Next leaps 07-a: can the Jarvis browser start on this install? Reads
    only (Edge's path, Playwright's driver and its node, the page reader file
    the add-on build ships, the kept profile's folder); it never starts Edge.
    Off (the default) is reported ok: someone who never turns it on is not
    told about a part they do not use."""
    from ..browser import edge_host as EH
    from ..browser.managed_backend import folder_of, reader_path

    name = "jarvis_browser"
    runtime = getattr(platform, "jarvis_browser", None)
    access = runtime.access() if runtime is not None else "off"
    if runtime is None or access == "off":
        return _result(name, True, "The Jarvis browser is off.", level=RECOMMENDED)
    missing: list[str] = []
    if not EH.edge_executable():
        missing.append("Microsoft Edge")
    _node, kind = EH.driver_status()
    if kind != EH.DRIVER_OK:
        missing.append("Playwright's browser driver")
    if reader_path() is None:
        missing.append("its page reader (browser-addon/dist/managed-content.js)")
    import os as _os

    folder = folder_of(platform.config.home)
    where = folder if folder.exists() else folder.parent
    if not _os.access(where, _os.W_OK):
        missing.append(f"a folder it can write ({folder})")
    if missing:
        return _result(
            name, False,
            "The Jarvis browser cannot start: " + ", ".join(missing) + " missing.",
            fix="Install Microsoft Edge, or reinstall Iron Jarvis if this is the installed app.",
            level=RECOMMENDED,
        )
    return _result(name, True, "The Jarvis browser can start on this PC (Microsoft Edge).", level=RECOMMENDED)


def check_mcp(platform) -> dict:
    """Each configured MCP server's last load result, plus the ``npx`` launcher
    when any server needs it. RECOMMENDED: a pack that did not start costs the
    agents its tools, not the install."""
    from ..mcp.tools import STATE_STARTING, load_status, pack_enabled

    servers = [
        s for s in (getattr(platform.config, "mcp_servers", None) or []) if isinstance(s, dict)
    ]
    if not servers:
        return _result("mcp", True, "no MCP servers configured.", level=RECOMMENDED)
    # v1.356.0 integrate (G78): a pack the user switched off is not checked
    # and not counted as started - it is named apart.
    off = sum(1 for s in servers if not pack_enabled(s))
    servers = [s for s in servers if pack_enabled(s)]
    off_words = f" ({off} switched off)" if off else ""
    if not servers:
        return _result(
            "mcp", True, f"all {off} MCP server{'s' if off != 1 else ''} switched off.", level=RECOMMENDED
        )
    problems: list[str] = []
    needs_npx = [str(s.get("name") or "mcp") for s in servers if str(s.get("command") or "").lower() in ("npx", "npx.cmd")]
    if needs_npx and _find_npx() is None:
        problems.append(f"npx not found (needed by {', '.join(needs_npx)})")
    # The registry is the ground truth of what agents can USE; the load record
    # is the reason. A server that was attempted and holds no live tools is
    # not started even when its record is clean (a probe, or a server that
    # advertised nothing) — the record alone was fooled once.
    registry = getattr(platform, "registry", None)
    live_names = getattr(registry, "mcp_names", None) if registry is not None else None
    starting: list[str] = []
    for s in servers:
        name = str(s.get("name") or "mcp")
        status = load_status(name)
        # v1.311.0: packs load in the background after boot; one that has
        # not answered yet is STARTING, not broken.
        if status and status.get("state") == STATE_STARTING:
            starting.append(name)
            continue
        if status and status.get("last_error"):
            problems.append(f"{name} didn't start: {status['last_error']}")
        elif status and callable(live_names):
            try:
                live = len(live_names(name))
            except Exception:  # noqa: BLE001 — a doctor check never raises
                live = None
            if live == 0:
                problems.append(f"{name} didn't start: no tools loaded (attempted, none registered)")
    ok = not problems
    return _result(
        "mcp",
        ok,
        (
            f"still starting: {', '.join(starting)}."
            if starting
            else f"all {len(servers)} MCP server{'s' if len(servers) != 1 else ''} started{off_words}."
        )
        if ok
        else "; ".join(problems),
        fix=""
        if ok
        else "Open Tools → Connected extensions and press Retry on the extension; if npx is missing, install Node.js LTS (https://nodejs.org) and restart Iron Jarvis.",
        level=RECOMMENDED,
    )



def check_browser_bridge(platform) -> dict:
    """The live half of the browser diagnostics (D25). RECOMMENDED, never raises.

    Covers what only a running install can answer -- the service the platform
    built, the routes that are actually being served, the ``browser_access``
    setting, the pairing record and the live socket -- and leaves the on-disk
    add-on and the pinned id to :func:`check_browser_addon`, which needs no
    platform and so also runs from the offline CLI doctor.

    **Not connected is not broken.** ``browser_access`` ships ``off`` and most
    installs never pair a browser, so those states are REPORTED in the detail with
    ``ok`` true. A doctor that flagged them would be crying wolf on every fresh
    install, and a user who learns to ignore a row learns to ignore the row that
    matters. What DOES fail here is a bridge that cannot work at all: no runtime on
    the platform (every ``browser_*`` tool is missing and the card is dead), routes
    that were never registered (the add-on's socket has nowhere to connect), or a
    paired browser whose transport is holding an unretired fault -- the one case
    where the user believes they have a working browser and does not.

    **Unknown is not a negative.** A fact this check cannot READ (an unreadable
    config store, a transport that raises) is reported as unknown and NOT ok, never
    as the falsy default of the variable it failed to fill. Saying "no browser is
    connected" on the strength of an exception is a claim about the user's browser
    that nothing in this process supports, and a green row over it hides the only
    failure the user could still act on.
    """
    from ..daemon.routes.browser import SERVED_PATHS, WS_PATH, served_paths

    # getattr, but for a platform that is still BUILDING: a half-constructed
    # object can raise out of a property, and `getattr(..., None)` only swallows
    # AttributeError. The doctor is what a user runs when something is already
    # wrong, so it is the last place allowed to raise.
    try:
        runtime = getattr(platform, "browser", None)
    except Exception:  # noqa: BLE001 - a doctor check never raises
        runtime = None
    if runtime is None:
        return _result(
            "browser_bridge",
            False,
            "the browser service did not initialise - every browser tool is missing "
            "and the Your browser card cannot pair anything.",
            fix="Restart Iron Jarvis; if it persists, reinstall the current release "
            "(check daemon.log for the boot error).",
            level=RECOMMENDED,
        )

    facts: list[str] = []

    # Asked ABOUT THIS PLATFORM, not about the process: ``served_paths`` records
    # what it registered on the platform it registered for, so a second app built
    # anywhere in this process cannot make this row describe the wrong route table.
    unserved = sorted(set(SERVED_PATHS) - served_paths(platform))
    if unserved:
        return _result(
            "browser_bridge",
            False,
            "the browser routes are not being served in this process "
            f"({', '.join(unserved)}) - the add-on has nowhere to connect.",
            fix="Restart Iron Jarvis; if it persists, reinstall the current release.",
            level=RECOMMENDED,
        )
    facts.append(f"the pairing socket is served at {WS_PATH}")

    # What could not be READ AT ALL, as opposed to what read as "no". The two are
    # not the same row and this check used to conflate them: an unreadable fact left
    # its variable at its falsy default, so a runtime whose every question raised
    # rendered GREEN and asserted "no browser is connected" -- a claim about the
    # user's browser derived from an exception. A fact nobody could read is not a
    # negative fact; it is a bridge whose state is unknown, which is the one thing
    # this row must never report with confidence.
    unreadable: list[str] = []

    try:
        access = str(runtime.access() or "off").strip()
    except Exception as exc:  # noqa: BLE001 - a doctor check never raises
        access = ""
        unreadable.append("the browser_access setting")
        facts.append(f"the browser_access setting could not be read ({exc})")
    if access == "off":
        facts.append("browser access is off, so Jarvis will not speak to a browser")
    elif access:
        facts.append(f"browser access is {access}")

    paired = None
    try:
        store = getattr(runtime, "pairing", None)
        paired = bool(store is not None and store.paired())
    except Exception as exc:  # noqa: BLE001
        unreadable.append("the pairing record")
        facts.append(f"the pairing record could not be read ({exc})")
    if paired is True:
        facts.append("a browser is paired")
    elif paired is False:
        facts.append("no browser is paired yet")

    # ``None``, not ``{}``: the pairing branch above already distinguishes "could
    # not read" from False by leaving its variable None, and the connection branch
    # has to do the same or it says something it does not know.
    view: dict | None = None
    try:
        view = dict(runtime.backend.status())
    except Exception as exc:  # noqa: BLE001
        unreadable.append("the transport's state")
        facts.append(f"the transport could not report its state ({exc})")
    connected = bool(view.get("connected")) if view is not None else None
    if connected is True:
        facts.append("a browser is connected")
    elif connected is False:
        facts.append("no browser is connected")
    last_error = str((view or {}).get("last_error") or "").strip()

    if unreadable:
        # No remedy would be worse than a wrong one: the user is looking at a row
        # that cannot say whether their browser works, and the honest instruction is
        # the same one the missing-runtime row gives. Naming WHAT could not be read
        # keeps the fix pointed at this failure rather than at browsers in general.
        return _result(
            "browser_bridge",
            False,
            "; ".join(facts) + " - so this row cannot say whether your browser works.",
            fix=f"Restart Iron Jarvis; if it persists, reinstall the current release "
            f"({', '.join(unreadable)} could not be read - daemon.log has the error).",
            level=RECOMMENDED,
        )

    if paired and not connected and last_error:
        return _result(
            "browser_bridge",
            False,
            "; ".join(facts) + f" - last problem: {last_error}",
            fix="Open Chrome with the add-on loaded; if it does not reconnect, press "
            "Forget on the Your browser card and pair again.",
            level=RECOMMENDED,
        )
    if last_error:
        facts.append(f"last problem: {last_error}")
    return _result("browser_bridge", True, "; ".join(facts) + ".", level=RECOMMENDED)


def doctor(platform=None) -> dict:
    """Run every check and summarize readiness.

    Returns ``{"ok": bool, "checks": [{name, ok, detail, fix, level}, ...]}``.
    ``ok`` is True iff every *required* check passes; recommended checks only
    warn. When a built ``platform`` is passed, live runtime checks (provider
    connected, secrets key valid, DB integrity) are appended. Never raises.
    """
    checks: list[dict] = []
    for fn in CHECKS:
        try:
            checks.append(fn())
        except Exception as exc:  # noqa: BLE001 — diagnostics must never crash
            name = getattr(fn, "__name__", "check").replace("check_", "")
            checks.append(
                _result(
                    name,
                    False,
                    f"check '{name}' failed to run: {exc}",
                    fix="This is a bug in the doctor check; please report it.",
                    level=RECOMMENDED,
                )
            )
    if platform is not None:
        try:
            checks.extend(runtime_checks(platform))
        except Exception:  # noqa: BLE001 — never let runtime checks crash the doctor
            pass
    ok = all(c["ok"] for c in checks if c.get("level") == REQUIRED)
    return {"ok": ok, "checks": checks}
