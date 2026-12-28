"""Iron-Proxy routes (v1.301.0): shared subscription accounts on Connections.

The dashboard talks to THESE routes; only the daemon talks to Iron-Proxy. The
Iron-Proxy control token (from ``<data_dir>/proxy.json``) never leaves the
daemon: no response here carries it, and no error sentence can (they are built
from Iron-Proxy's own message/hint, never from request headers).

Shapes:

* ``GET /iron-proxy`` → ``{status, accounts, discovered, providers_used_by_jarvis,
  account_groups}`` (v1.393.0: the user's account groups, from Iron Jarvis's config)
  (v1.424.0: plus ``claude_setup: {on, words}`` — the Claude group's line about
  the owner's setup on the other accounts — only when a Claude account other
  than this PC's own login is listed)
  (``status`` = ``service.status()``; accounts/discovered ``[]`` and the reason
  in ``status.error`` when Iron-Proxy is off or not running). ``discover_error``
  is added only when the login scan itself failed. ``?discover=0`` (v1.302.0,
  the Build Launch menu's light read) skips the login scan — which makes
  Iron-Proxy run every vendor CLI's own status command — and answers
  ``discovered: []`` with ``discover_skipped: true``; everything else is the
  same.
* ``POST /iron-proxy/enable`` / ``POST /iron-proxy/disable`` → the same body as
  ``GET /iron-proxy`` after starting/stopping (the flag is persisted).
* ``POST /iron-proxy/accounts`` ``{provider, title}`` → 201 account.
* ``POST /iron-proxy/accounts/adopt`` ``{provider, home, title?}`` → 201 account.
* ``PATCH /iron-proxy/accounts/{id}`` ``{enabled?, title?}`` (PARTIAL) → account.
* ``DELETE /iron-proxy/accounts/{id}`` → ``{ok: true, words, trash}`` (v1.510.0:
  the account's folder is moved to Iron Jarvis's trash first; 409 while a
  coding session or terminal runs on it, or when the folder cannot be moved).
* ``POST /iron-proxy/accounts/reorder`` ``{provider, ids}`` → ``{ok: true}``.
* ``POST /iron-proxy/accounts/{id}/unpark`` → ``{ok: true}``.
* ``POST /iron-proxy/accounts/{id}/signin`` → ``{terminal_id, name}`` — a Build
  pane whose shell runs the account's login command with that account's env.
* ``POST /iron-proxy/accounts/{id}/signout`` → ``{ok: true}``.
* ``POST /iron-proxy/accounts/{id}/check`` → the account row (v1.303.3) — a
  manual "Check again": Iron-Proxy re-checks that account's sign-in now.
* ``POST /iron-proxy/accounts/{id}/open`` ``{cli?}`` → ``{terminal_id, name}``
  (v1.302.0) — a NEW Build pane on that account with its CLI started (claude
  for anthropic, codex for openai, grok for xai); ``/terminals/launch``'s own
  internals.

Every account route answers 409 with ONE plain sentence when Iron-Proxy is off
or not running; an Iron-Proxy error passes its ``hint`` (else its message)
through as ``detail``.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ...core.failures import plain_failure
from ...iron_proxy.client import IronProxyError
from ...iron_proxy.service import JARVIS_TO_PROXY

#: Which Iron Jarvis provider runs as each Iron-Proxy provider's accounts.
PROVIDERS_USED_BY_JARVIS = {proxy: ij for ij, proxy in JARVIS_TO_PROXY.items()}

#: cmd.exe metacharacters: an argument carrying any of them (or a space/separator)
#: is quoted, or the shell would act on it.
_CMD_META = set(' \t&|<>^%()",;')
#: Plain unquoted argument safe across every shell (shared with routes/terminals).
_PLAIN_ARG = re.compile(r"^[A-Za-z0-9_./:=@+-]+$")
#: PowerShell single-quote delimiters (ASCII apostrophe plus Unicode smart quotes
#: that PowerShell's parser also treats as single-quote terminators).
_PWSH_SINGLE_QUOTES = ("'", "\u2018", "\u2019", "\u201a", "\u201b")

#: Host variables Iron-Proxy copies from ITS OWN process into a login command's
#: env (``adapters/cli/runner.ts`` ``baseEnv``), plus the three it forces for
#: headless runs. A sign-in pane keeps the SHELL's values for all of these: the
#: proxy's PATH is not the pane's, and ``CI=1``/``NO_COLOR`` would turn an
#: interactive login non-interactive.
_HOST_ENV = frozenset(
    k.upper()
    for k in (
        "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "TEMP", "TMP", "TMPDIR", "SYSTEMROOT", "COMSPEC", "PATHEXT", "LANG", "LC_ALL",
        "TERM", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "SHELL", "NO_COLOR",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "FORCE_COLOR", "CI",
    )
)

#: API-key variables Iron-Proxy strips from every vendor-CLI spawn
#: (``adapters/cli/specs.ts`` ``COMMON_STRIP``) so the SUBSCRIPTION is used. A
#: sign-in pane strips them too, or the CLI would sign in with a key instead.
_STRIP_ENV = frozenset(
    {
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY",
        "GOOGLE_API_KEY", "XAI_API_KEY", "GROK_API_KEY",
    }
)

def _said(exc: IronProxyError) -> str:
    """Iron-Proxy's sentence for a route answer, with its CLI / tray-switcher
    instructions ("iron-proxy profiles list", "open the switcher") rewritten
    into what an Iron Jarvis user can do (``accounts.plain_hint``)."""
    text = exc.sentence
    try:
        from ...iron_proxy.accounts import plain_hint

        return plain_hint(text) or text
    except Exception:  # noqa: BLE001 — a rewrite never loses the sentence
        return text


_OFF = "Iron-Proxy is off; turn it on in Connections first."
_NOT_RUNNING = "Iron-Proxy is not running right now."


class IronProxyAccountCreate(BaseModel):
    provider: str
    title: str


class IronProxyAdopt(BaseModel):
    provider: str
    home: str
    title: str | None = None


class IronProxyAccountPatch(BaseModel):
    enabled: bool | None = None
    title: str | None = None


class IronProxyReorder(BaseModel):
    provider: str
    ids: list[str]


class IronProxyOpen(BaseModel):
    #: The catalog CLI to start (v1.302.0); default = the account's own CLI.
    cli: str | None = None


# --------------------------------------------------------------------------- #
# Views
# --------------------------------------------------------------------------- #
def _state_view(state: dict[str, Any] | None) -> dict[str, Any]:
    st = state if isinstance(state, dict) else {}
    out: dict[str, Any] = {"status": str(st.get("status") or "unknown"),
                           "served": int(st.get("served") or 0)}
    if st.get("parkedUntil"):
        out["parkedUntil"] = st["parkedUntil"]
    reason = st.get("parkedReason")
    if isinstance(reason, dict) and reason.get("kind"):
        out["parkedReason"] = {"kind": reason["kind"]}
        if reason.get("message"):
            out["parkedReason"]["message"] = reason["message"]
    if st.get("lastUsedAt"):
        out["lastUsedAt"] = st["lastUsedAt"]
    # v1.439.0: the window NEAREST its limit, as the account lists word it
    # ({percent, window, window_mins, resets_at}) — the card says "N% of the
    # 7-day window used". Only a number the vendor sent; none = no key.
    from ...harness.build_accounts import peak_usage

    window = peak_usage(st)
    if window is not None:
        out["window"] = window
    return out


def _usage_view(report: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(report, dict):
        return None
    windows = report.get("windows") if isinstance(report.get("windows"), dict) else {}

    def _req(w: str) -> int:
        win = windows.get(w)
        return int(win.get("requests") or 0) if isinstance(win, dict) else 0

    out: dict[str, Any] = {
        "requests_5h": _req("5h"),
        "requests_7d": _req("7d"),
        "parks_7d": int(report.get("parks7d") or 0),
    }
    est = report.get("estimate")
    if isinstance(est, dict) and est.get("minutesLeft") is not None:
        out["minutes_left"] = est["minutesLeft"]
    return out


def _account_view(
    profile: dict[str, Any],
    state: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
    svc: Any = None,
) -> dict[str, Any]:
    cli = profile.get("cli") if isinstance(profile.get("cli"), dict) else {}
    out: dict[str, Any] = {
        "id": profile.get("id"),
        "title": profile.get("title"),
        "provider": profile.get("provider"),
        "lane": profile.get("lane"),
        "order": profile.get("order"),
        "enabled": bool(profile.get("enabled", True)),
        "state": _state_view(state),
        "home": cli.get("home"),
        "home_adopted": bool(cli.get("adopted")),
    }
    u = _usage_view(usage)
    if u is not None:
        out["usage"] = u
    # v1.439.0: "Check usage now" — when this account's usage was last read
    # from its own CLI, and whether it can be (a Claude Code / Codex login
    # that is on and signed in). In memory; never a call.
    from ...harness import build_accounts as _ba
    from ...iron_proxy import usage_read as _ur

    out["usage_read"] = _ur.last_read(str(profile.get("id") or ""))
    # Review: the time the shown number was read (a failed read read none).
    out["usage_read_at"] = _ur.last_ok_at(str(profile.get("id") or ""))
    vendor = _ba.VENDOR_OF_PROXY.get(str(profile.get("provider") or ""))
    row = {"vendor": vendor, **_ba.status_of(profile, state)}
    out["can_refresh"] = (profile.get("lane") or "cli") == "cli" and _ur.can_refresh(row, svc)
    return out


def _discovered_view(items: Any, profiles: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """This PC's existing CLI logins. ``adopted_profile_id`` is Iron-Proxy's
    ``adoptedProfileId`` when it reports one, else the id of an account whose
    CLI home IS that login's home (so the card never offers "Use this PC's
    login" twice)."""
    by_home: dict[tuple[str, str], str] = {}
    for p in profiles or []:
        cli = p.get("cli") if isinstance(p, dict) and isinstance(p.get("cli"), dict) else {}
        if cli.get("home") and p.get("id"):
            by_home[(str(p.get("provider")), _home_key(cli["home"]))] = str(p["id"])
    out: list[dict[str, Any]] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        adopted = it.get("adoptedProfileId") or by_home.get(
            (str(it.get("provider")), _home_key(it.get("home") or ""))
        )
        row: dict[str, Any] = {
            "provider": it.get("provider"),
            "home": it.get("home"),
            "signed_in": it.get("status") == "ok",
            "adopted_profile_id": adopted or None,
        }
        if it.get("suggestedTitle"):
            row["title"] = it["suggestedTitle"]
        out.append(row)
    return out


def _signin_panes(d) -> set[str]:
    """Profile ids of the sign-in panes open right now (v1.303.3). Never
    raises; reads the live sessions, never their output."""
    try:
        terminals = d.platform.terminals
        sessions = list(getattr(terminals, "_sessions", {}).values())
    except Exception:  # noqa: BLE001 — no terminals, no panes
        return set()
    out: set[str] = set()
    for s in sessions:
        try:
            # A pane whose login was already confirmed is no longer "signing
            # in": keeping it here would re-arm that account after a later
            # 401 for as long as the pane stays open (review finding).
            if getattr(s, "signin_for", None) and s.alive and not getattr(s, "signed_in", False):
                out.add(str(s.signin_for))
        except Exception:  # noqa: BLE001
            continue
    return out


def _home_key(home: str) -> str:
    """Compare CLI homes the way the filesystem does (case-insensitive and
    separator-agnostic on Windows)."""
    key = os.path.normpath(str(home)) if home else ""
    return key.lower() if os.name == "nt" else key


def _sorted_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(accounts, key=lambda a: (str(a.get("provider")), a.get("order") or 0))


# --------------------------------------------------------------------------- #
# Removing an account (v1.510.0, second review A1, decision E2)
# --------------------------------------------------------------------------- #
# The account manager's ``deleteProfile`` removes the account's home folder
# (``<data dir>/cli-homes/<provider>/<id>``) recursively — its sign-in and every
# conversation kept on it — and its HTTP route takes no "keep the files". So
# Iron Jarvis MOVES that folder into its own trash first (the same rule as the
# bundle: only a folder strictly inside ``cli-homes``, never an adopted home,
# never a home another account also uses) and only then asks for the delete,
# which then finds nothing to remove. A move that fails deletes nothing.

#: Where a removed account's folder goes: ``<home>/trash/<stamp>/accounts/<provider>/<id>``.
_ACCOUNTS_TRASH = "accounts"

_IN_USE = (
    'Nothing was removed: a file in the folder of "{name}" is in use. '
    "Close any terminal or program using that account, then try again."
)
_NOT_MOVED = (
    'Nothing was removed: the folder of "{name}" could not be moved to Iron Jarvis\'s trash.'
)
_THROUGH_LINK = (
    'Nothing was removed: the folder of "{name}" is reached through a link, '
    "so Iron Jarvis will not move or delete it."
)
#: How long the trash keeps a folder: it has no clock of its own, and
#: ``maintenance.purge_trash`` deletes only cleared media, never a set-aside
#: account folder, so the folder stays until the user deletes it themselves.
_TRASH_KEEPS = "They stay there until you delete that folder yourself."


class _RemoveRefused(Exception):
    def __init__(self, sentence: str, status: int = 409) -> None:
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _move_folder(src: str, dst: str) -> None:
    """ONE rename: all or nothing, never a copy-then-delete. On Windows it
    fails while a file inside is open; a link or junction is moved as the
    link, never followed."""
    os.rename(src, dst)


def _other_drive(exc: OSError) -> bool:
    """A rename refused because the two folders are on different drives."""
    import errno

    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def _copy_folder(src: str, dst: str) -> None:
    """A whole COPY into the trash, for a folder on another drive than Iron
    Jarvis's home (a rename cannot cross drives). The original stays where it
    is: the account manager's own delete removes it afterwards, and only
    after this copy is complete. A link inside is copied as the link, never
    followed. A copy that fails part-way is removed and raises."""
    try:
        shutil.copytree(src, dst, symlinks=True)
    except BaseException:
        shutil.rmtree(dst, ignore_errors=True)
        raise


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _strictly_inside(parent: str, child: str) -> bool:
    """The bundle's ``isStrictlyInside``: ``child`` is below ``parent`` (not
    equal), compared as the filesystem does."""
    try:
        rel = os.path.relpath(_norm(child), _norm(parent))
    except ValueError:  # another drive
        return False
    return rel not in ("", ".") and rel != ".." and not rel.startswith(".." + os.sep) and not os.path.isabs(rel)


def _inside_or_same(parent: str, child: str) -> bool:
    return _norm(parent) == _norm(child) or _strictly_inside(parent, child)


def _plan_home(prof: dict[str, Any], profiles: list[Any], data_dir: str) -> tuple[str, str]:
    """``(what, home)`` for the account's folder: ``move`` (Iron Jarvis moves
    it), or ``adopted`` / ``shared`` / ``outside`` / ``none`` (left where it
    is — the account manager leaves it too). Raises :class:`_RemoveRefused`
    when the folder is reached through a link out of ``cli-homes``."""
    cli = prof.get("cli") if isinstance(prof.get("cli"), dict) else {}
    home = str(cli.get("home") or "")
    if not home:
        return "none", ""
    if cli.get("adopted"):
        return "adopted", home
    if not os.path.isabs(home):  # the account manager runs with its data dir as cwd
        home = os.path.join(data_dir, home)
    cli_homes = os.path.join(data_dir, "cli-homes")
    if not _strictly_inside(cli_homes, home):
        return "outside", home
    for other in profiles:
        if not isinstance(other, dict) or other.get("id") == prof.get("id"):
            continue
        ocli = other.get("cli") if isinstance(other.get("cli"), dict) else {}
        ohome = str(ocli.get("home") or "")
        if ohome and (_norm(ohome) == _norm(home) or _strictly_inside(home, ohome)):
            return "shared", home
    if not os.path.lexists(home):
        return "none", home
    # Never through a link: every folder between cli-homes and the home must
    # really be inside cli-homes (the home itself is moved as the link).
    if not _inside_or_same(os.path.realpath(cli_homes), os.path.realpath(os.path.dirname(home))):
        name = str(prof.get("title") or prof.get("id") or "")
        raise _RemoveRefused(_THROUGH_LINK.format(name=name))
    return "move", home


def _home_to_trash(ij_home: str, prof: dict[str, Any], home: str) -> str:
    """MOVE the account's folder to ``<ij_home>/trash/<stamp>/accounts/<provider>/<id>``
    and answer where it went. BLOCKING. Raises :class:`_RemoveRefused` (nothing
    moved) when it cannot be moved."""
    from ...maintenance import TRASH_DIRNAME, trash_stamp

    name = str(prof.get("title") or prof.get("id") or "")

    def _safe(text: Any) -> str:
        return "".join(ch for ch in str(text or "") if ch.isalnum() or ch in "-_") or "account"

    dest = (
        Path(ij_home) / TRASH_DIRNAME / trash_stamp() / _ACCOUNTS_TRASH
        / _safe(prof.get("provider")) / _safe(prof.get("id"))
    )
    if dest.exists():
        dest = dest.with_name(f"{dest.name}-{os.getpid()}-{len(list(dest.parent.iterdir()))}")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            _move_folder(home, str(dest))
        except OSError as exc:
            if not _other_drive(exc):
                raise
            # Lead review: on another drive a rename is refused every time,
            # and the account could then never be removed. Keep a full copy
            # instead; the account manager deletes the original.
            _copy_folder(home, str(dest))
    except PermissionError as exc:
        raise _RemoveRefused(plain_failure(_IN_USE.format(name=name), exc)) from None
    except OSError as exc:
        raise _RemoveRefused(plain_failure(_NOT_MOVED.format(name=name), exc)) from None
    return str(dest)


def _home_back(dest: str, home: str) -> bool:
    """Undo the move after the account manager refused the delete. BLOCKING."""
    if os.path.lexists(home):
        # The folder was COPIED to the trash (another drive) and the original
        # is still in place: nothing to put back. The copy is left in the
        # trash rather than deleted.
        return True
    try:
        _move_folder(dest, home)
        return True
    except OSError:
        return False


def _removed_words(name: str, what: str, dest: str) -> str:
    head = f'Removed "{name}".'
    if what == "move":
        return f"{head} Its sign-in and conversations were moved to {dest}. {_TRASH_KEEPS}"
    if what == "adopted":
        return f"{head} Its folder is this PC's own login, so its sign-in and conversations stay where they are."
    if what == "shared":
        return f"{head} Another account uses the same folder, so its sign-in and conversations stay where they are."
    if what == "outside":
        return f"{head} Its folder was not made by Iron-Proxy, so it was left where it is."
    return head


def _names(kind: str, titles: list[str]) -> str:
    quoted = [f'"{t}"' for t in titles]
    if len(quoted) == 1:
        return f"the {kind} {quoted[0]}"
    return f"the {kind}s " + ", ".join(quoted[:-1]) + f" and {quoted[-1]}"


def _in_use_by(d: Any, account_id: str) -> str:
    """What runs on the account right now, in words ("" = nothing): coding
    sessions whose tool is running or starting (the Code view's live map) and
    open terminals on it (Build panes, sign-in panes, panes still coming
    back). BLOCKING (a pane's liveness asks its process); never raises."""
    sessions: list[str] = []
    try:
        hosted = getattr(d.platform, "hosted", None)
        lives = list(getattr(hosted, "live", {}).values()) if hosted is not None else []
    except Exception:  # noqa: BLE001 — no Code view, no sessions
        lives = []
    for live in lives:
        try:
            if str(getattr(live, "account", "") or "") != account_id:
                continue
            if live.running or getattr(live, "starting", False):
                sessions.append(str(getattr(live, "title", "") or "untitled"))
        except Exception:  # noqa: BLE001
            continue
    panes: list[str] = []
    try:
        terminals = d.platform.terminals
        open_panes = list(terminals.sessions())
        restoring = list(getattr(terminals, "_restoring", {}).values())
    except Exception:  # noqa: BLE001 — no terminals, no panes
        open_panes, restoring = [], []
    for s in open_panes:
        try:
            on_it = str(getattr(s, "signin_for", "") or "") == account_id or any(
                isinstance(a, dict) and str(a.get("id") or "") == account_id
                for a in (getattr(s, "accounts", None) or {}).values()
            )
            if on_it and s.alive:
                panes.append(str(getattr(s, "pane_name", "") or "untitled"))
        except Exception:  # noqa: BLE001
            continue
    for entry in restoring:
        try:
            accounts = entry.get("accounts") if isinstance(entry, dict) else None
            if any(
                isinstance(a, dict) and str(a.get("id") or "") == account_id
                for a in (accounts or {}).values()
            ):
                panes.append(str(entry.get("name") or "untitled"))
        except Exception:  # noqa: BLE001
            continue
    parts = []
    if sessions:
        parts.append(_names("coding session", sessions))
    if panes:
        parts.append(_names("terminal", panes))
    return " and ".join(parts)


# --------------------------------------------------------------------------- #
# Sign-in pane helpers
# --------------------------------------------------------------------------- #
def _signin_env(login_env: dict[str, Any], base: dict[str, str] | None = None) -> dict[str, str]:
    """The pane's environment: the SHELL's base (what the backend would have
    used — CLAUDE.md ``_with_pane_env``), minus the API-key variables, plus the
    account's own variables from the login command (``CLAUDE_CONFIG_DIR``,
    ``CODEX_HOME``, ``GROK_HOME``, its ``cli.env``) — never the proxy's host
    variables."""
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key.upper() in _STRIP_ENV:
            env.pop(key, None)
    for key, value in (login_env or {}).items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if key.upper() in _HOST_ENV or key.upper() in _STRIP_ENV:
            continue
        env[key] = value
    return env


def _command_line(shell: str, binary: str, args: list[str], env: dict[str, str]) -> str:
    """The login command as a line for THIS pane's shell. The binary is
    resolved against the pane's PATH when it can be, so the line does not
    depend on the shell's own lookup."""
    path = env.get("PATH", env.get("Path"))
    resolved = shutil.which(binary, path=path) if path is not None else shutil.which(binary)
    exe = resolved or binary
    return shell_line(shell, [exe, *[str(a) for a in args]])


def _validate_pty_token(value: str) -> str:
    """Reject control characters (CR, LF, NUL, C0/C1 controls, Unicode line
    separators) before formatting a token typed into a live interactive PTY (C8-C4)."""
    for ch in value:
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F or ch in ("\u2028", "\u2029"):
            raise ValueError(
                f"PTY command argument contains unsafe control character U+{code:04X}."
            )
    return value


def _quote_pwsh_arg(a: str) -> str:
    q = a
    for ch in _PWSH_SINGLE_QUOTES:
        if ch in q:
            q = q.replace(ch, ch + ch)
    return "'" + q + "'"


def _quote_cmd_segment(seg: str) -> str:
    s = re.sub(r'(\\*)"', r'\1\1""', seg)
    s = re.sub(r'(\\+)$', r'\1\1', s)
    return '"' + s + '"'


def _quote_cmd_arg(a: str, *, force_quote: bool = False, escape_percent: bool = True) -> str:
    """Quote one argument for interactive ``cmd.exe`` stdin/PTY (C8-C4).

    Wrapping ``%VAR%`` inside ``"..."`` does NOT prevent environment expansion
    in ``cmd.exe``; whenever ``escape_percent`` is true (any command line with
    two or more ``%`` characters, or trailing args via ``_shell_args``), emit
    each ``%`` outside quotes as ``^%`` to prevent Phase-1 variable expansion
    while preserving exact ``CommandLineToArgvW`` argument boundaries and
    literal ``echo`` output."""
    if not a:
        return '""'
    if not escape_percent or "%" not in a:
        if force_quote or (_CMD_META & set(a)):
            return _quote_cmd_segment(a)
        return a
    parts = a.split("%")
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx > 0:
            out.append("^%")
        if part:
            if _CMD_META & set(part):
                out.append(_quote_cmd_segment(part))
            else:
                out.append(part)
    return "".join(out)


def _shell_basename(shell: str) -> str:
    """Lowercase executable basename of *shell* across POSIX and Windows paths (C10-C10)."""
    raw = (shell or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    return raw.replace("\\", "/").rsplit("/", 1)[-1].lower()


def quote_shell_arg(shell: str, arg: Any, *, plain_unquoted: bool = False) -> str:
    """Shared single-token PTY quoter for ``shell_line`` and ``_shell_args`` (C8-C4).

    Always rejects CR/LF/NUL/control characters first so embedded newlines can
    never terminate the PTY input line and inject a second shell command."""
    a = _validate_pty_token(str(arg))
    if plain_unquoted and a and _PLAIN_ARG.match(a):
        return a
    base = _shell_basename(shell)
    if base in ("pwsh", "powershell", "pwsh.exe", "powershell.exe"):
        return _quote_pwsh_arg(a)
    if base in ("cmd", "cmd.exe"):
        return _quote_cmd_arg(a, force_quote=plain_unquoted)
    return shlex.quote(a)


def shell_line(shell: str, argv: list[str]) -> str:
    """``argv`` as ONE line typed into a pane running ``shell``, every token
    validated against PTY control-character injection and quoted for that shell:
    PowerShell (``& 'a' 'b'``, quotes doubled), cmd (``"…"`` around metachars
    with ``%`` broken outside quotes as ``^%`` so ``%VAR%`` never expands), and
    POSIX (``shlex``). The sign-in pane's quoting, shared (v1.303.2: the Build
    pane's "start fresh with a handoff" types its ``claude`` line with it)."""
    clean = [_validate_pty_token(str(a)) for a in argv]
    base = _shell_basename(shell)
    if base in ("pwsh", "powershell", "pwsh.exe", "powershell.exe"):
        return "& " + " ".join(_quote_pwsh_arg(a) for a in clean)
    if base in ("cmd", "cmd.exe"):
        escape_percent = sum(a.count("%") for a in clean) >= 2
        return " ".join(_quote_cmd_arg(a, escape_percent=escape_percent) for a in clean)
    return shlex.join(clean)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
async def open_account_signin(d: Any, svc: Any, client: Any, account_id: str) -> dict[str, Any]:
    """THE sign-in pane of one Iron-Proxy account (v1.438.0: lifted out of
    ``POST /iron-proxy/accounts/{id}/signin`` so chat's ``account_add`` opens
    the same one). A Build terminal named ``Sign in: <title>`` whose shell runs
    the account's login command AS that account; the user signs in there, in
    their own browser — Iron Jarvis never handles the login. Answers
    ``{terminal_id, name}``. Raises ``HTTPException`` (404 no such account,
    400 not a subscription account, 502 no login command, 429 the terminal
    cap) or :class:`IronProxyError` (the caller words it)."""
    profiles = await asyncio.to_thread(client.profiles)
    prof = next(
        (p for p in (profiles or []) if isinstance(p, dict) and p.get("id") == account_id),
        None,
    )
    if prof is None:
        raise HTTPException(status_code=404, detail="Iron-Proxy has no account with that id.")
    if prof.get("lane") != "cli":
        raise HTTPException(
            status_code=400,
            detail="Only a subscription (CLI) account signs in from a terminal; "
            "API-key accounts are managed in Iron-Proxy.",
        )
    cmd = await asyncio.to_thread(client.login_command, account_id)
    binary = str((cmd or {}).get("binary") or "").strip()
    if not binary:
        raise HTTPException(status_code=502, detail="Iron-Proxy gave no login command.")
    args = [str(a) for a in ((cmd or {}).get("args") or [])]
    env = _signin_env((cmd or {}).get("env") or {})
    name = f"Sign in: {prof.get('title') or account_id}"
    # A sign-in is now IN PROGRESS: the card's reads re-check this account
    # for the next few minutes (and while its pane stays open).
    svc.note_signin_started(account_id)
    try:
        session = await asyncio.to_thread(
            d.platform.terminals.create, None, None, 100, 30, env=env, name=name
        )
    except RuntimeError as exc:  # the session cap
        raise HTTPException(status_code=429, detail=plain_failure("Too many terminals are open. Close one and try again.", exc)) from None
    # Nobody is attached until the dashboard opens Build: keep the output
    # (the sign-in URL/code) in the pane's tail so the attach replays it.
    session.start_autodrain()
    # v1.303.3: the pane knows which account it signs in, so the activity
    # step can see the CLI's own "Login successful" and have Iron-Proxy
    # re-check that account at once (``terminals.signin_watch``).
    session.signin_for = str(account_id)
    session.signin_provider = str(prof.get("provider") or "")
    line = _command_line(getattr(session, "shell", ""), binary, args, env)
    await asyncio.to_thread(session.write, line + "\r")
    return {"terminal_id": session.id, "name": session.pane_name or name}


def register(app: FastAPI, d) -> None:
    """Attach the Iron-Proxy routes; ``d`` is the create_app deps object."""

    def _svc():
        svc = getattr(d.platform, "iron_proxy", None)
        if svc is None:
            raise HTTPException(status_code=404, detail="Iron-Proxy is not part of this build.")
        return svc

    async def _client(svc):
        if not svc.enabled:
            raise HTTPException(status_code=409, detail=_OFF)
        client = await asyncio.to_thread(svc.client)
        if client is None:
            err = svc.status().get("error")
            raise HTTPException(status_code=409, detail=err or _NOT_RUNNING)
        return client

    def _fail(exc: IronProxyError) -> HTTPException:
        """An Iron-Proxy error as an HTTP error the dashboard can show. A 401
        from Iron-Proxy is OUR token being refused, not the user's: it must
        never reach the dashboard as a 401 (that reads as the daemon's own
        sign-in failing)."""
        if exc.code == "UNREACHABLE":
            return HTTPException(status_code=409, detail=_NOT_RUNNING)
        status = exc.status or 502
        if status == 401:
            if exc.details.get("profileId"):
                return HTTPException(status_code=409, detail=_said(exc))
            # The client already re-read proxy.json once (a restarted proxy).
            return HTTPException(
                status_code=409,
                detail="Iron-Proxy refused Iron Jarvis's access token; "
                "turn Iron-Proxy off and on again.",
            )
        if status < 400 or status >= 500:
            status = 502
        return HTTPException(status_code=status, detail=_said(exc))

    async def _call(fn, *args, **kwargs):
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except IronProxyError as exc:
            raise _fail(exc) from None

    async def _changed(svc) -> None:
        """An account changed: refresh the snapshot provider availability
        reads, so a just-added (or removed) account counts at once."""
        await asyncio.to_thread(svc.refresh_accounts)

    def _groups() -> dict[str, list[str]]:
        # v1.393.0 (the long-jobs plan's Phase 4): the user's account groups
        # (Iron Jarvis's own config — never Iron-Proxy's), so the card's
        # Group choice shows them; it saves through PUT /settings/values.
        raw = getattr(getattr(d.platform, "config", None), "account_groups", None)
        if not isinstance(raw, dict):
            return {}
        return {str(k): [str(i) for i in v] for k, v in raw.items() if isinstance(v, list)}

    async def _view(svc, discover: bool = True) -> dict[str, Any]:
        body: dict[str, Any] = {
            "status": svc.status(),
            "accounts": [],
            "discovered": [],
            "providers_used_by_jarvis": dict(PROVIDERS_USED_BY_JARVIS),
            "account_groups": _groups(),
        }
        if not svc.enabled:
            return body
        running = await asyncio.to_thread(svc.check)
        client = await asyncio.to_thread(svc.client) if running else None
        if client is None:
            body["status"] = svc.status()
            return body
        async def _no_scan() -> list[Any]:
            return []

        profiles, states, usage, discovered = await asyncio.gather(
            asyncio.to_thread(client.profiles),
            asyncio.to_thread(client.states),
            asyncio.to_thread(client.usage),
            asyncio.to_thread(client.discover, 20.0) if discover else _no_scan(),
            return_exceptions=True,
        )
        for got in (profiles, states):
            if isinstance(got, BaseException):
                if isinstance(got, IronProxyError) and got.code == "UNREACHABLE":
                    await asyncio.to_thread(svc.check)
                st = svc.status()
                if st["running"] and not st.get("error"):
                    st["error"] = (
                        _said(got) if isinstance(got, IronProxyError)
                        else "Iron-Proxy could not list its accounts."
                    )
                body["status"] = st
                return body
        # v1.303.3 (a LIVE bug): an account added signed-out stayed "Needs
        # sign-in" forever after its login landed — nothing asked Iron-Proxy
        # to look again. An account with a sign-in IN PROGRESS (its sign-in
        # pane open, or Sign in pressed in the last 3 minutes) is re-checked
        # here, throttled per account, off the loop and WITHOUT waiting (the
        # card polls every second during a sign-in; the answer lands in the
        # next read). Every other account only on "Check again": Iron-Proxy's
        # re-check reads the local credentials, and would flip an account a
        # real 401 just signed out back to ready.
        states_map = dict(states) if isinstance(states, dict) else {}

        def _recheck() -> dict[str, Any]:
            return svc.recheck_signed_out(
                profiles, states_map, wait_s=0.0, open_panes=_signin_panes(d)
            )

        fresh = await asyncio.to_thread(_recheck)
        states_map.update(fresh)
        # The SAME read refreshes the snapshot provider availability reads.
        svc.note_accounts(profiles, states_map)
        usage_map: dict[str, Any] = {}
        if isinstance(usage, list):
            usage_map = {u.get("profileId"): u for u in usage if isinstance(u, dict)}
        body["accounts"] = _sorted_accounts(
            [
                _account_view(p, states_map.get(p.get("id")), usage_map.get(p.get("id")), svc)
                for p in (profiles if isinstance(profiles, list) else [])
                if isinstance(p, dict)
            ]
        )
        # v1.424.0 (audit D4): one plain line for the Claude group — whether a
        # Claude account other than this PC's own login starts with the owner's
        # MCP servers, skills and commands. Only when there is such an account
        # (off the loop: it reads the owner's files; read-only).
        from ...iron_proxy import claude_setup as _cs
        from ...iron_proxy.accounts import is_default_home as _is_default

        if any(
            a.get("provider") == _cs.PROVIDER and a.get("home")
            and not _is_default(_cs.HOME_VAR, str(a.get("home")))
            for a in body["accounts"]
        ):
            body["claude_setup"] = await asyncio.to_thread(_cs.card_line, getattr(svc, "config", None))
        # v1.427.3 (a USER BUG): Claude accounts signed in to ONE Claude account
        # share one usage limit — the card says so (``shared_logins``: lists of
        # account ids, only when there is such a pair; off the loop, it reads
        # each home's ``.claude.json`` — only two ids from it, never kept).
        claude_homes = [
            (str(a.get("id")), str(a.get("home")))
            for a in body["accounts"]
            if a.get("provider") == _cs.PROVIDER and a.get("id") and a.get("home")
        ]
        if len(claude_homes) > 1:
            from ...iron_proxy import claude_identity as _ci

            shared = await asyncio.to_thread(_ci.shared_groups, claude_homes)
            if shared:
                body["shared_logins"] = shared
        if isinstance(discovered, BaseException):
            body["discover_error"] = (
                _said(discovered) if isinstance(discovered, IronProxyError)
                else "Iron-Proxy could not look for existing logins."
            )
        else:
            body["discovered"] = _discovered_view(
                discovered, [p for p in profiles if isinstance(p, dict)]
            )
        if not discover:
            body["discover_skipped"] = True
        body["status"] = svc.status()
        if not body["status"]["running"]:
            # The accounts above were just listed, so Iron-Proxy answered. A
            # read that could not reach it (the usage, the login scan) drops
            # the service's cached address (the client's `on_unreachable`),
            # and this answer then said "not running" over a full account
            # list. Look once more (a file read and one health probe) before
            # saying so; an Iron-Proxy that really stopped is still said.
            if await asyncio.to_thread(svc.check):
                body["status"] = svc.status()
        return body

    @app.get("/iron-proxy")
    async def iron_proxy_view(discover: bool = True) -> dict[str, Any]:
        """Iron-Proxy on Connections: ``status`` (enabled/running/owned/url/
        version/error/bundled — never the token), ``accounts`` (grouped by
        provider in failover order, each with its state chip data and usage),
        ``discovered`` (this PC's existing CLI logins not yet an account) and
        ``providers_used_by_jarvis`` (which Iron Jarvis provider runs as each
        Iron-Proxy provider's accounts). ``?discover=0``: no login scan
        (``discovered: []``, ``discover_skipped: true``) — the light read."""
        return await _view(_svc(), discover=discover)

    @app.post("/iron-proxy/enable")
    async def iron_proxy_enable() -> dict[str, Any]:
        """Turn Iron-Proxy on: persist the switch, then reuse a running
        Iron-Proxy or start the bundled one. Answers like ``GET /iron-proxy``;
        a start that failed is ``status.error`` in one sentence."""
        svc = _svc()
        # Redesign S2: through the one writer (ledger + Undo); it calls
        # svc.set_enabled + svc.start, exactly as this route did.
        from .settings import config_writer

        await asyncio.to_thread(
            config_writer(d).apply, {"iron_proxy_enabled": True}, actor="connections"
        )
        return await _view(svc)

    @app.post("/iron-proxy/disable")
    async def iron_proxy_disable() -> dict[str, Any]:
        """Turn Iron-Proxy off: persist the switch and stop the Iron-Proxy that
        Iron Jarvis started (one the user started keeps running). CLI calls go
        back to the default login."""
        svc = _svc()
        from .settings import config_writer

        await asyncio.to_thread(
            config_writer(d).apply, {"iron_proxy_enabled": False}, actor="connections"
        )
        return await _view(svc)

    @app.post("/iron-proxy/accounts", status_code=201)
    async def iron_proxy_add_account(body: IronProxyAccountCreate) -> dict[str, Any]:
        """Add a subscription (CLI-lane) account; sign it in next."""
        svc = _svc()
        client = await _client(svc)
        prof = await _call(client.create_profile, body.provider, body.title, "cli")
        await _changed(svc)
        return _account_view(prof)

    @app.post("/iron-proxy/accounts/adopt", status_code=201)
    async def iron_proxy_adopt(body: IronProxyAdopt) -> dict[str, Any]:
        """Use a login this PC already has (a vendor CLI's own home) as an account."""
        svc = _svc()
        client = await _client(svc)
        prof = await _call(client.adopt, body.provider, body.home, body.title or None)
        await _changed(svc)
        return _account_view(prof)

    @app.post("/iron-proxy/accounts/reorder")
    async def iron_proxy_reorder(body: IronProxyReorder) -> dict[str, Any]:
        """Set one provider's failover order (first id runs first)."""
        svc = _svc()
        client = await _client(svc)
        await _call(client.reorder, body.provider, body.ids)
        await _changed(svc)
        return {"ok": True}

    @app.patch("/iron-proxy/accounts/{account_id}")
    async def iron_proxy_patch_account(
        account_id: str, body: IronProxyAccountPatch
    ) -> dict[str, Any]:
        """PARTIAL update: only the fields sent change (``enabled``, ``title``)."""
        patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        if not patch:
            raise HTTPException(status_code=400, detail="Send enabled or title to change.")
        if "title" in patch and not str(patch["title"]).strip():
            raise HTTPException(status_code=400, detail="An account needs a title.")
        svc = _svc()
        client = await _client(svc)
        prof = await _call(client.update_profile, account_id, **patch)
        await _changed(svc)
        return _account_view(prof)

    @app.delete("/iron-proxy/accounts/{account_id}")
    async def iron_proxy_delete_account(account_id: str) -> dict[str, Any]:
        """Remove an account from Iron-Proxy. v1.510.0 (second review A1,
        decision E2): its folder — sign-in and conversations — is MOVED to
        Iron Jarvis's trash BEFORE the account manager is asked to delete the
        profile (whose delete would remove it for good); refused while a
        coding session or a terminal runs on it, and refused with nothing
        removed when the folder cannot be moved. Answers ``{ok, words,
        trash}`` (``trash`` = where the folder went, "" when it stayed)."""
        svc = _svc()
        client = await _client(svc)
        profiles = await _call(client.profiles)
        profiles = [p for p in (profiles or []) if isinstance(p, dict)]
        prof = next((p for p in profiles if p.get("id") == account_id), None)
        if prof is None:
            raise HTTPException(status_code=404, detail="Iron-Proxy has no account with that id.")
        name = str(prof.get("title") or account_id)
        busy = await asyncio.to_thread(_in_use_by, d, account_id)
        if busy:
            raise HTTPException(
                status_code=409,
                detail=f'The account "{name}" is in use by {busy}. '
                "Close it first, then remove the account.",
            )
        data_dir = str(svc.data_dir())
        try:
            what, home = await asyncio.to_thread(_plan_home, prof, profiles, data_dir)
            dest = ""
            if what == "move":
                dest = await asyncio.to_thread(
                    _home_to_trash, str(d.platform.config.home), prof, home
                )
        except _RemoveRefused as refused:
            raise HTTPException(status_code=refused.status, detail=refused.sentence) from None
        try:
            await asyncio.to_thread(client.delete_profile, account_id)
        except IronProxyError as exc:
            err = _fail(exc)
            if dest and not await asyncio.to_thread(_home_back, dest, home):
                err.detail = (
                    f"{err.detail} The account was not removed, and its folder could not be "
                    f"put back: it is at {dest}."
                )
            raise err from None
        await _changed(svc)
        return {"ok": True, "words": _removed_words(name, what, dest), "trash": dest}

    @app.post("/iron-proxy/accounts/{account_id}/unpark")
    async def iron_proxy_unpark(account_id: str) -> dict[str, Any]:
        """Make a parked account usable again now."""
        svc = _svc()
        client = await _client(svc)
        await _call(client.unpark, account_id)
        await _changed(svc)
        return {"ok": True}

    @app.post("/iron-proxy/accounts/{account_id}/signout")
    async def iron_proxy_signout(account_id: str) -> dict[str, Any]:
        """Sign an account out (its vendor CLI's own logout)."""
        svc = _svc()
        client = await _client(svc)
        await _call(client.logout, account_id)
        await _changed(svc)
        return {"ok": True}

    @app.post("/iron-proxy/accounts/{account_id}/check")
    async def iron_proxy_check(account_id: str) -> dict[str, Any]:
        """"Check again" (v1.303.3): Iron-Proxy re-checks this account's
        sign-in NOW (its vendor CLI's own status command — seconds), and the
        answer is the account row with the new state. Bypasses the 10 s
        throttle of the automatic re-check; shares one already in flight."""
        from ...iron_proxy.service import REFRESH_TIMEOUT_S

        svc = _svc()
        client = await _client(svc)
        fut = svc.request_refresh(account_id, force=True)
        if fut is None:
            raise HTTPException(status_code=409, detail=_NOT_RUNNING)
        try:
            state = await asyncio.to_thread(fut.result, REFRESH_TIMEOUT_S + 5)
        except IronProxyError as exc:
            raise _fail(exc) from None
        except Exception:  # noqa: BLE001 — a timeout or a dead worker is one sentence
            raise HTTPException(
                status_code=409,
                detail="Iron-Proxy did not finish checking that account; try again shortly.",
            ) from None
        profiles = await _call(client.profiles)
        prof = next(
            (p for p in (profiles or []) if isinstance(p, dict) and p.get("id") == account_id),
            None,
        )
        if prof is None:
            raise HTTPException(status_code=404, detail="Iron-Proxy has no account with that id.")
        await _changed(svc)
        return _account_view(prof, state)

    @app.post("/iron-proxy/accounts/{account_id}/signin")
    async def iron_proxy_signin(account_id: str) -> dict[str, Any]:
        """Open a Build pane named ``Sign in: <title>`` whose shell runs the
        account's login command AS that account (its home variable set, API-key
        variables cleared). Answers ``{terminal_id, name}``; the dashboard opens
        Build focused on it. The body is :func:`open_account_signin` (chat's
        ``account_add`` opens the same pane)."""
        svc = _svc()
        client = await _client(svc)
        try:
            return await open_account_signin(d, svc, client, account_id)
        except IronProxyError as exc:
            raise _fail(exc) from None

    @app.post("/iron-proxy/accounts/{account_id}/open")
    async def iron_proxy_open(
        account_id: str, body: IronProxyOpen | None = None
    ) -> dict[str, Any]:
        """Open a NEW Build pane on this account with its CLI started in it
        (v1.302.0) — the card's "Open in Build". Answers ``{terminal_id,
        name}``; the dashboard opens Build focused on it. An account that
        cannot be used right now is a 409 sentence and no pane."""
        from ...terminals.pane_accounts import CLI_PROVIDER, PROVIDER_CLI
        from ..schemas import TerminalLaunch
        from .terminals import launch_pane

        svc = _svc()
        client = await _client(svc)
        profiles = await _call(client.profiles)
        prof = next(
            (p for p in (profiles or []) if isinstance(p, dict) and p.get("id") == account_id),
            None,
        )
        if prof is None:
            raise HTTPException(status_code=404, detail="Iron-Proxy has no account with that id.")
        if prof.get("lane") != "cli":
            raise HTTPException(
                status_code=400,
                detail="Only a subscription (CLI) account opens in Build; "
                "API-key accounts are managed in Iron-Proxy.",
            )
        provider = str(prof.get("provider") or "")
        cli = ((body.cli if body is not None else None) or "").strip().lower()
        cli = cli or PROVIDER_CLI.get(provider, "")
        if not cli:
            raise HTTPException(
                status_code=400, detail=f"Build has no CLI for {provider} accounts yet."
            )
        if CLI_PROVIDER.get(cli) != provider:
            raise HTTPException(
                status_code=400,
                detail=f'"{cli}" does not run as a {provider} account.',
            )
        session = await asyncio.to_thread(
            launch_pane, d.platform, TerminalLaunch(cli=cli, account=account_id)
        )
        return {"terminal_id": session.id, "name": session.pane_name}
