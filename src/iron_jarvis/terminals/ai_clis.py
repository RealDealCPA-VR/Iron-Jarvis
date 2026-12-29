"""Detect installed AI coding CLIs so a terminal pane can launch them.

The dashboard shows a "Launch" dropdown of the CLIs actually present on this
machine (Claude Code, Codex, Grok, opencode, …). Picking one types its launch
command into the shell — the user presses Enter to start it. Detection is a
PATH lookup (``shutil.which``) augmented with a few common per-user bin dirs
that GUI-launched processes sometimes miss.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

#: Snapshot of the stdlib ``shutil.which`` so :func:`_find` can bypass its
#: Windows CWD/UNC search in production while still honouring unit-test
#: monkeypatches of ``ai_clis.shutil.which`` (C19-C10).
_REAL_SHUTIL_WHICH = shutil.which

#: Control characters that must never reach a live ConPTY pane. A newline or
#: carriage return typed into a running CLI SUBMITS the prompt, so a path
#: carrying one would send half a message; the rest of C0 (plus DEL) either
#: moves the cursor or is swallowed by the TUI's line editor.
_CONTROL_CHARS = frozenset(chr(c) for c in range(0x20)) | {"\x7f"}

#: Known AI CLIs: ``command`` is the exact text typed into the shell (a trailing
#: space means "expects an argument"). Order = display order.
AI_CLIS: list[dict[str, str]] = [
    {"id": "claude", "label": "Claude Code", "command": "claude", "provider": "Anthropic", "url": "https://claude.com/claude-code"},
    {"id": "codex", "label": "Codex", "command": "codex", "provider": "OpenAI", "url": "https://developers.openai.com/codex/cli"},
    {"id": "grok", "label": "Grok CLI", "command": "grok", "provider": "xAI", "url": "https://github.com/superagent-ai/grok-cli"},
    {"id": "opencode", "label": "opencode", "command": "opencode", "provider": "opencode", "url": "https://opencode.ai"},
    {"id": "pi", "label": "Pi", "command": "pi", "provider": "Earendil", "url": "https://github.com/earendil-works/pi"},
    {"id": "agy", "label": "Antigravity", "command": "agy", "provider": "Google", "url": "https://github.com/google-antigravity/antigravity-cli"},
    {"id": "gemini", "label": "Gemini CLI", "command": "gemini", "provider": "Google", "url": "https://github.com/google-gemini/gemini-cli"},
    {"id": "cursor-agent", "label": "Cursor Agent", "command": "cursor-agent", "provider": "Cursor", "url": "https://cursor.com/cli"},
    {"id": "aider", "label": "Aider", "command": "aider", "provider": "Aider", "url": "https://aider.chat"},
    {"id": "crush", "label": "Crush", "command": "crush", "provider": "Charm", "url": "https://github.com/charmbracelet/crush"},
    {"id": "goose", "label": "Goose", "command": "goose", "provider": "Block", "url": "https://block.github.io/goose"},
    {"id": "qwen", "label": "Qwen Code", "command": "qwen", "provider": "Alibaba", "url": "https://github.com/QwenLM/qwen-code"},
    {"id": "llm", "label": "llm", "command": "llm ", "provider": "Datasette", "url": "https://llm.datasette.io"},
    {"id": "ollama", "label": "Ollama", "command": "ollama run ", "provider": "Ollama", "url": "https://ollama.com"},
]

#: The starter model the first-run "free & private" door downloads (v1.355.0,
#: G73). Small enough for an ordinary PC; the door names it in its words.
STARTER_MODEL = "llama3.2"

#: One-press SET-UP jobs (v1.355.0, G73): a catalog id that ``POST
#: /terminals/launch`` may start in a NEW pane, typed + Enter, exactly like a
#: Launch-menu CLI — but KEPT OUT of the Build Launch list (it is not a tool
#: you would launch twice) and out of :data:`AI_CLIS`, which the pane-state
#: classifier, the bell's CLI names and main.js all read as "the CLIs".
#:
#: Why a catalog entry and not a command the dashboard sends: the launch route
#: accepts ONLY catalog ids, so no request can type an arbitrary line into a
#: shell. ``agent_cli`` is the CLI the job runs (the pane is labelled and
#: classified as that CLI); ``command`` is the exact line, and
#: :func:`launch_line` gives it the program's full path when the daemon's own
#: PATH predates the program's install (Ollama installed while Iron Jarvis was
#: already running — the first-run door's own step 1).
#:
#: v1.356.0 (G60): an app that SIGNS IN on this PC is a set-up job too — the
#: Directory card's Sign in opens a pane running the pack's own program with
#: its sign-in argument (a device-code login: the pane shows a web address
#: and a code). One job per answer to the card's choice, because each signs
#: in a different way. ``app`` / ``choice`` name the catalog card and the
#: answer; :func:`launch_env` reads the settings the pane starts with from
#: that card, so the sign-in asks for exactly what the pack will use. These
#: rows are ``connectors.catalog.signin_launches()`` written out (this module
#: stays free of the connectors package at import); a test holds them equal.
#: ``agent_cli`` "" = not an AI CLI: the pane reads as a plain shell.
#: v1.449.0 (readiness Wave C, item 20): INSTALLING Claude Code or Codex is a
#: set-up job too — a Claude Pro / ChatGPT Plus subscriber without the
#: command-line tool used to be sent to a vendor page with a PowerShell
#: command to paste. The pane types each vendor's OWN documented installer
#: and the user watches it run; nothing is ever installed silently. Both are
#: the vendors' native installers, which need no Node.js (the npm packages
#: do). ``command`` is the PowerShell form; ``command_cmd`` the Command
#: Prompt form, typed instead when the pane's shell is cmd
#: (:func:`launch_line`). Sources, read 2026-11-07:
#:
#: * Claude Code — https://code.claude.com/docs/en/setup ("Install Claude
#:   Code", Native Install tab): Windows PowerShell ``irm
#:   https://claude.ai/install.ps1 | iex``; Windows CMD ``curl -fsSL
#:   https://claude.ai/install.cmd -o install.cmd && install.cmd && del
#:   install.cmd``. Git for Windows is optional. Sign in: run ``claude``.
#: * Codex — https://github.com/openai/codex (README, "Installing and
#:   running Codex CLI"): Windows PowerShell ``powershell -ExecutionPolicy
#:   ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"`` (inside an
#:   already-running PowerShell the inner ``irm … | iex`` is that same line);
#:   npm alternative ``npm install -g @openai/codex`` (needs Node.js). Sign
#:   in: run ``codex`` and choose "Sign in with ChatGPT".
#:
#: Keep these in step with the vendors' pages: a vendor that moves its
#: installer makes the pane print a download error, which the user sees.
CLAUDE_CODE_INSTALL = "claude-code-install"
CODEX_INSTALL = "codex-install"
#: The install jobs by the CLI they install (the Launch-catalog id of that
#: CLI), as the dashboard names them (lib/cliInstall.ts; pinned equal by
#: tests/test_cli_install_jobs_v14490.py).
INSTALL_JOBS: dict[str, str] = {"claude": CLAUDE_CODE_INSTALL, "codex": CODEX_INSTALL}

SETUP_LAUNCHES: list[dict[str, str]] = [
    {
        "id": "ollama-starter",
        "label": "Ollama starter model",
        "command": f"ollama pull {STARTER_MODEL}",
        "agent_cli": "ollama",
        "provider": "Ollama",
        "url": "https://ollama.com",
    },
    {
        "id": CLAUDE_CODE_INSTALL,
        "label": "Install Claude Code",
        "command": "irm https://claude.ai/install.ps1 | iex",
        "command_cmd": "curl -fsSL https://claude.ai/install.cmd -o install.cmd && install.cmd && del install.cmd",
        "command_sh": "curl -fsSL https://claude.ai/install.sh | bash",
        "agent_cli": "",
        "provider": "Anthropic",
        "url": "https://code.claude.com/docs/en/setup",
    },
    {
        "id": CODEX_INSTALL,
        "label": "Install Codex",
        "command": "irm https://chatgpt.com/codex/install.ps1 | iex",
        "command_cmd": 'powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"',
        "command_sh": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
        "agent_cli": "",
        "provider": "OpenAI",
        "url": "https://github.com/openai/codex",
    },
    {
        # v1.428.0: Microsoft 365 is LOCKED DOWN — one sign-in, and the line
        # the pane types is the SAVED pack's own (``connectors.service.
        # locked_signin``: the locked copy's path on this PC); this command
        # only names it.
        "id": "microsoft-365-signin",
        "label": "Microsoft sign-in",
        "command": "node <Microsoft 365 (Outlook, Calendar, OneDrive): Iron Jarvis's locked copy> --login",
        "agent_cli": "",
        "provider": "Microsoft",
        "url": "https://github.com/Softeria/ms-365-mcp-server",
        "app": "microsoft_365",
        "choice": "",
    },
]


def launch_env(entry: dict[str, str]) -> dict[str, str] | None:
    """The settings a set-up job's pane starts with on top of the daemon's own
    environment (v1.356.0, G60): an app sign-in's are its catalog card's
    (``connectors.catalog.signin_env`` — the pack's fixed settings plus the
    chosen answer); every other entry has none (None, byte-identical to
    before). Read lazily: this module is imported by light paths that must not
    pull in the connectors package. Raises ``LookupError`` when an app
    sign-in's card cannot be read — a sign-in with the WRONG settings would
    ask Microsoft for the wrong account kind, so the route refuses instead."""
    app = (entry.get("app") or "").strip()
    if not app:
        return None
    from ..connectors.catalog import get_connector, signin_env

    card = get_connector(app)
    if card is None or not card.signin_args:
        raise LookupError(f"no app named {app!r} signs in here")
    return signin_env(card, entry.get("choice", ""))


def launch_entry(cli_id: str) -> dict[str, str] | None:
    """The catalog entry ``POST /terminals/launch`` may start for ``cli_id``:
    a Launch-menu CLI (:data:`AI_CLIS`) or a set-up job
    (:data:`SETUP_LAUNCHES`), else None. Case and surrounding space ignored,
    as the route does."""
    wanted = (cli_id or "").strip().lower()
    for entry in (*AI_CLIS, *SETUP_LAUNCHES):
        if entry["id"] == wanted:
            return entry
    return None


def _installed_program(exe: str) -> str | None:
    """Where ``exe`` is installed when the daemon's PATH does not reach it:
    Ollama's per-user installer folder (the cli_detect rule — one place), else
    the per-user bin dirs :func:`_find` already knows."""
    if exe == "ollama":
        from ..providers.cli_detect import ollama_binary

        return ollama_binary()
    return _find(exe)


#: ONE name for "this is Windows" where a line typed into a pane differs by
#: system, so a test can read both systems' lines on any machine.
_ON_WINDOWS = os.name == "nt"


def launch_line(entry: dict[str, str], shell: str | None) -> str:
    """The exact line ``POST /terminals/launch`` types into a new pane for
    ``entry`` (the route adds Enter, unless the line ends in a space).

    A Launch-menu CLI's line is its catalog ``command``, unchanged — byte for
    byte what the route typed before v1.355.0. A set-up job's line is its
    ``command`` too, UNLESS its program is not on the daemon's PATH but is
    installed where its installer puts it: a shell started by the daemon
    inherits the daemon's environment, so a program installed after Iron
    Jarvis started is "not recognized" in the pane even though it is on the
    PC. Then the program is typed by its full path, quoted for ``shell`` by the
    sign-in pane's own quoting (``routes.iron_proxy.shell_line``). Never
    raises: anything unexpected types the catalog command as it is."""
    command = entry.get("command", "")
    if entry.get("id") not in {job["id"] for job in SETUP_LAUNCHES}:
        return command
    # v1.449.0 (item 20): an install job carries a Command Prompt form; a
    # cmd pane gets it, every other shell the PowerShell line. Decided by the
    # pane's shell NAME (terminals/shells: "pwsh", "powershell", "cmd").
    # Off Windows a pane's shell is bash, zsh or sh, and PowerShell's line
    # ("irm ... | iex") is "command not found" there: the vendors' own shell
    # installers (``command_sh``; both addresses answered on 2026-11-16).
    # Windows keeps its two forms, whatever the pane.
    if entry.get("command_sh") and not _ON_WINDOWS:
        return entry["command_sh"]
    if entry.get("command_cmd") and (shell or "").strip().lower() == "cmd":
        return entry["command_cmd"]
    try:
        argv = command.split()
        if not argv or _which_on_safe_path(argv[0]):
            return command
        path = _installed_program(argv[0])
        if not path:
            return command
        from ..daemon.routes.iron_proxy import shell_line

        return shell_line(shell or "", [path, *argv[1:]])
    except Exception:  # noqa: BLE001 — the plain command is always a fair answer
        return command


#: Per-CLI "run without permission prompts" LAUNCH FLAG for Creative Studio
#: autopilot. THE CANONICAL HOME (v1.175.0): the Studio's checkbox used to
#: DESCRIBE this in hand-written prose, and the prose went stale twice over —
#: it still promised Claude engaged auto-accept "via Shift+Tab after boot" (that
#: mechanism was replaced by the flag because Shift+Tab could never reach a
#: genuinely hands-off mode) and that Codex launched with ``--full-auto`` (codex
#: ≥0.4x REMOVED that flag; launching with it exited instantly). A user reading
#: the checkbox was told something milder than what actually ran.
#:
#: So the flag is DATA now, served on every CLI record by :func:`detect_ai_clis`
#: and rendered verbatim by the dashboard. There is one string, in one place,
#: and the UI cannot describe a flag other than the one that is passed.
#: ``routes/creative.py`` re-exports this as ``_AUTOPILOT_FLAGS``.
AUTOPILOT_FLAGS: dict[str, str] = {
    "codex": "--dangerously-bypass-approvals-and-sandbox",
    "claude": "--dangerously-skip-permissions",
}

#: How to pick a CLI's LAST conversation back up, in the same folder
#: (v1.245.0) — the one-click Resume a Build pane offers after Iron Jarvis
#: restarted. A pane's shell is a child of the daemon, so an update or a crash
#: ends the CLI running in it; the pane comes back as a fresh shell in the same
#: folder, and these continue the conversation from the CLI's OWN saved
#: history. Only CLIs whose continue command is known are listed: the rest get
#: no button rather than a guess.
RESUME_COMMANDS: dict[str, str] = {
    "claude": "claude --continue",
    "codex": "codex resume --last",
}


def image_reference(cli: str, path: str | os.PathLike[str]) -> str:
    """The exact text to type into a RUNNING ``cli`` pane so it reads ``path``.

    The launch-time counterpart of :data:`AUTOPILOT_FLAGS`: that says how to
    START a CLI, this says how to hand one an image once it is already running.

    A ConPTY pane is a byte stream — there is no image channel to paste into.
    Every supported CLI, however, reads images OFF DISK when given a path, and
    the daemon runs on the same machine as the CLI child process, so a path is
    genuinely shared. So the answer is always a path, quoted.

    Evidence, per CLI:

    * **Claude Code** reads an image from a path referenced in the prompt, and
      that is the ONLY method documented to work on every platform. Its
      clipboard paste on Windows is **Alt+V**, and plain Ctrl+V after
      ``Win+Shift+S`` is documented to do NOTHING on Windows native — which is
      exactly this user's platform. A bare quoted path is the safe answer.
    * **Codex CLI** accepts ``--image``/``-i`` with comma-separated paths at
      LAUNCH, and also reads a path referenced in the prompt. Inside an
      already-running interactive TUI you cannot add a launch flag, so the
      in-prompt path is the correct delivery for a live pane. **Do not "fix"
      this to ``-i``** — that string typed into a running Codex session is just
      prompt text with a stray flag in it.
    * **Every other CLI, and any UNKNOWN one**, degrades to the same plain
      quoted path. That degrade is deliberate, not a stub: a path in the prompt
      is the one delivery no CLI can misparse into an action.

    Why no ``@file`` mention or ``/add`` slash command for the CLIs that have
    them: both open an INTERACTIVE completion popup in a TUI, so the characters
    that follow land in a fuzzy-finder rather than in the prompt, and what ends
    up submitted depends on the CLI's version and the pane's width. This
    function's whole reason to exist is to avoid CLI- and platform-specific
    keystroke tricks.

    NEVER RAISES and never returns a bare unquoted fragment:

    * spaces are covered by the quotes (a Windows screenshot path lives under
      ``AppData\\Local\\Temp``-shaped dirs and routinely contains them);
    * a path containing ``"`` is single-quoted instead, and one containing both
      quote characters keeps double quotes with the inner ones backslashed;
    * control characters are STRIPPED — a newline in a path would submit the
      prompt mid-sentence (see :data:`_CONTROL_CHARS`);
    * an empty/whitespace-only path returns ``""`` (the empty string, not an
      empty pair of quotes), because there is nothing to reference and typing
      ``""`` into a pane is noise the caller cannot detect.

    ``cli`` is taken but deliberately does not change the result today — every
    CLI above lands on the same in-prompt path. It is a parameter rather than an
    assumption so that a CLI which later needs a different delivery changes HERE
    and at no call site; it is also never inspected, which is half of why this
    function cannot raise on an unknown, empty, or oddly-cased key.
    """
    if path is None:
        return ""
    if isinstance(path, str):
        raw: str = path
    else:
        try:
            raw = os.fspath(path)
        except Exception:  # a caller handed us something odd — degrade, don't raise
            raw = str(path)
    text = "".join(ch for ch in str(raw) if ch not in _CONTROL_CHARS).strip()
    if not text:
        return ""
    if '"' not in text:
        return f'"{text}"'
    if "'" not in text:
        return f"'{text}'"
    return '"' + text.replace('"', '\\"') + '"'


def _is_unc_or_device(raw: str) -> bool:
    """True when *raw* spells a UNC share or Windows device/NT path (including
    mixed-slash variants ``\\/host\\share`` or ``/\\host/share``; C18-C4)."""
    norm = str(raw or "").strip().strip('"').replace("/", "\\")
    return norm.startswith(("\\\\", "\\??\\"))


def _extra_bin_dirs() -> list[Path]:
    """Common per-user tool bin dirs that a GUI-launched daemon's PATH may miss
    (npm/pipx/cargo/bun/deno global installs)."""
    home = Path.home()
    dirs = [
        home / ".local" / "bin",
        home / "bin",
        home / ".cargo" / "bin",
        home / ".bun" / "bin",
        home / ".deno" / "bin",
        # Tool-home bin dirs: some CLIs install into their own dot-dir rather
        # than a shared PATH location. The Grok CLI (~/.grok/bin/grok.exe) is
        # the driving case — without this it detects as "Not installed".
        home / ".grok" / "bin",
        home / ".xai" / "bin",
    ]
    if os.name == "nt":
        appdata = (os.environ.get("APPDATA") or "").strip().strip('"')
        if appdata and not _is_unc_or_device(appdata):
            dirs.append(Path(appdata) / "npm")  # npm global shims (*.cmd)
        local = (os.environ.get("LOCALAPPDATA") or "").strip().strip('"')
        if local and not _is_unc_or_device(local):
            dirs.append(Path(local) / "Programs")
            # Pi's installer ships a bundled Node runtime and drops pi.cmd in
            # %LOCALAPPDATA%\pi-node\current, prepending it to the USER PATH —
            # which a GUI-launched daemon whose environment predates the
            # install never sees (same driving case as ~/.grok/bin above).
            dirs.append(Path(local) / "pi-node" / "current")
            # v1.439.0: Google's Antigravity installer puts agy.exe in
            # %LOCALAPPDATA%\agy\bin (its install.ps1) and adds it to the USER
            # PATH, which a daemon started before the install never sees.
            dirs.append(Path(local) / "agy" / "bin")
            # v1.455.0: OpenAI's native Codex installer (install.ps1 at
            # releases.openai.com/codex, read 2026-11-08) puts codex.exe in
            # %LOCALAPPDATA%\Programs\OpenAI\Codex\bin (a junction to its
            # current release) and adds THAT folder to the USER PATH — which a
            # daemon started before "Install Codex for me" never sees.
            dirs.append(Path(local) / "Programs" / "OpenAI" / "Codex" / "bin")
        # The same script lets $env:CODEX_INSTALL_DIR replace that folder.
        codex_dir = (os.environ.get("CODEX_INSTALL_DIR") or "").strip().strip('"')
        # A network spelling is never looked at (``is_dir`` on it would be an
        # SMB connection — the v1.379.0 rule; C18-C4 mixed-slash UNC guard).
        if codex_dir and not _is_unc_or_device(codex_dir):
            dirs.append(Path(codex_dir))
    return [d for d in dirs if not _is_unc_or_device(str(d)) and d.is_dir()]


def _find_on_safe_path(exe: str) -> str | None:
    """Walk explicit absolute local ``PATH`` directories without ever probing
    ``os.curdir`` (``.``), drive-relative paths, or UNC/device shares (C19-C10)."""
    if not exe or _is_unc_or_device(exe) or "/" in exe or "\\" in exe:
        return None
    if os.name == "nt":
        has_ext = bool(Path(exe).suffix)
        # Never include "" on Windows PATH: an extensionless POSIX `sh` shim
        # (such as npm's `codex` beside `codex.cmd`) cannot run directly on
        # Windows (WinError 193) and must not shadow a real `.cmd`/`.exe` later on PATH.
        exts = [""] if has_ext else [".exe", ".cmd", ".bat", ".com", ".ps1"]
    else:
        exts = [""]
    for raw_folder in (os.environ.get("PATH") or "").split(os.pathsep):
        folder = raw_folder.strip().strip('"')
        # Never search empty, relative (".", "bin", "C:rel", "\\foo"), or UNC/device
        # PATH entries (mirrors terminals/shells.py:_pwsh_candidates).
        if not folder or _is_unc_or_device(folder):
            continue
        if os.name == "nt":
            if not (
                len(folder) >= 3
                and folder[0].isalpha()
                and folder[1] == ":"
                and folder[2] in ("\\", "/")
            ):
                continue
        elif not os.path.isabs(folder):
            continue
        base = Path(folder)
        for ext in exts:
            cand = base / (exe + ext)
            try:
                if not cand.is_file():
                    continue
                if os.name != "nt" and not os.access(cand, os.X_OK):
                    continue
            except OSError:
                continue
            return str(cand)
    return None


def _which_on_safe_path(exe: str) -> str | None:
    """Resolve *exe* on explicit absolute local ``PATH`` entries (never probing
    ``os.curdir``, drive-relative, or UNC/device shares; C19-C10, C20-C14),
    preserving the unit-test monkeypatch seam on ``ai_clis.shutil.which``."""
    if not exe or _is_unc_or_device(exe):
        return None
    if shutil.which is not _REAL_SHUTIL_WHICH:
        found = shutil.which(exe)
        return found if found and not _is_unc_or_device(found) else None
    return _find_on_safe_path(exe)


def _find(command: str) -> str | None:
    """Resolve ``command`` to an executable path, or None. Tries explicit
    absolute local ``PATH`` entries first (never ``os.curdir`` or UNC shares
    on Windows; C19-C10), then a few well-known per-user bin dirs."""
    exe = command.strip().split()[0] if command.strip() else command
    if not exe or _is_unc_or_device(exe):
        return None
    found = _which_on_safe_path(exe)
    if found:
        return found
    # v1.411.0: on Windows a program file comes BEFORE an extensionless one.
    # npm puts a POSIX ``sh`` shim (``pi``) beside ``pi.cmd``; that shim is
    # not a Windows program, so starting it fails (WinError 193) and typing
    # it in a shell does nothing. ``.ps1`` runs only inside PowerShell.
    exts = [".exe", ".cmd", ".bat", ".com", ".ps1", ""] if os.name == "nt" else [""]
    for d in _extra_bin_dirs():
        for ext in exts:
            cand = d / (exe + ext)
            if cand.is_file():
                return str(cand)
    return None


def detect_ai_clis(*, probe: bool = True) -> list[dict[str, Any]]:
    """The full catalog, each tagged ``installed`` (+ resolved ``path``) and
    carrying its ``autopilot_flag`` ("" when that CLI has none), so the Studio's
    UI names the EXACT flag it will launch with instead of a prose copy that
    drifts (v1.175.0).

    **v1.238.0 adds ``version`` and ``recipe`` (D18).** The Launch menu has to be
    able to show the recipe state BEFORE the user launches — which method would
    be configured, and any limitation of the installed build — because a harness
    that silently launches without Jarvis capabilities is exactly the shape of
    failure the v1.218.0 lesson is about.

    Both fields are honest about how little is known:

    * ``version`` is the CLI's own ``--version`` line verbatim, or ``""``. It is
      never parsed, never compared, and ``""`` is an ordinary answer.
    * ``recipe`` is ``None`` for **every catalog entry that has no recipe**,
      which is most of them. That is not a failure state: a CLI with no recipe
      launches exactly as it does today, a typed command with no token and no
      configuration written. Only the three CLIs in
      :data:`iron_jarvis.terminals.recipes.RECIPES` carry a dict.

    Probing runs the CLI's own binary, so it happens only for a CLI that is BOTH
    installed AND has a recipe — at most three subprocesses, each bounded and
    memoised — and ``probe=False`` turns it off entirely for a caller that only
    wants the installed/path/flag columns. BLOCKING either way: the two callers
    are synchronous ``def`` FastAPI routes, which Starlette already runs in the
    threadpool.
    """
    from . import recipes as _recipes  # local: recipes imports `_find` from here

    out: list[dict[str, Any]] = []
    for cli in AI_CLIS:
        path = _find(cli["command"])
        row: dict[str, Any] = {
            **cli,
            "installed": path is not None,
            "path": path,
            "autopilot_flag": AUTOPILOT_FLAGS.get(cli["id"], ""),
            "resume_command": RESUME_COMMANDS.get(cli["id"], ""),
            "version": "",
            "recipe": None,
        }
        recipe = _recipes.recipe_for(cli["id"])
        if recipe is not None and path is not None and probe:
            result = recipe.inspect()
            row["version"] = result.version
            row["recipe"] = result.row()
        out.append(row)
    return out
