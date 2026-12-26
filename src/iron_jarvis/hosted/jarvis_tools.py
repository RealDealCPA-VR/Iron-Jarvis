"""Iron Jarvis's own tools for a Build › Code session (v1.414.0).

A Build terminal can hand the coding tool running in it Iron Jarvis's MCP
connection (``terminals/recipes.py``, v1.238.0): a pane-scoped token, the
``/mcp`` address, and the pane's own Capabilities — five boxes, ALL OFF until
the user ticks one, of which only Browser and Memory are served
(``mcpserver/server.CAPABILITY_TOOLS``). A Build › Code session gets the SAME
connection under the SAME consent model: the same five boxes on the session
(``HostedSessionRecord.capabilities_json``, all off by default, ticked by the
user in the Code view), the same token store shape (memory only, random,
bound to the session and read LIVE — unticking a box takes effect on the next
call), the same server, the same deny floor and approval cards. A session
with nothing served ticked gets NO token and NO configuration at all.

HOW EACH TOOL IS TOLD — per process, through the tool's OWN documented way
to add an MCP server for one run, and NEVER by writing the user's config
files (each measured on this PC against the installed program, with a
scratch home and a logging stand-in server; no model call):

* Claude Code 2.1.311 — ``--mcp-config <file>``: a file of OUR OWN in the
  session's folder under Iron Jarvis's home (``hosted/<id>/jarvis-mcp.json``)
  holding the address and ``Authorization: Bearer ${IRONJARVIS_MCP_TOKEN}``
  — a REFERENCE Claude Code expands from the child's environment (measured:
  the header arrived equal to the token). No ``--strict-mcp-config``: the
  user's own servers stay on.
* Codex 0.157.0 — ``codex app-server -c mcp_servers.iron-jarvis-code.url=…
  -c mcp_servers.iron-jarvis-code.bearer_token_env_var="IRONJARVIS_MCP_TOKEN"``
  (measured: initialize / tools/list arrived with the token on a
  ``thread/start``).
* Pi 1.3.0 — no flag for an MCP server, but ``-e <extension>`` loads an
  extension for one run, and an extension may ``pi.registerMcpServer(...)``
  (Pi's own API, ``core/extensions/types.d.ts``; "not saved; register again
  on every load"). The extension is a file of OUR OWN
  (``hosted/<id>/jarvis-mcp.js``) whose header is ``${IRONJARVIS_MCP_TOKEN}``,
  which Pi expands (measured).
* OpenCode 1.18.18 — ACP ``session/new`` / ``session/load`` take
  ``mcpServers`` for THAT session (its ``mcpCapabilities.http`` is true);
  the token rides the request on the process's own stdin, never a file or
  an environment variable (measured).

Neither file holds a credential: the token lives in the process's
environment (Claude Code, Codex, Pi) or its stdin (OpenCode), and dies with
the process — :meth:`HostedTokens.revoke` is called on every stop.

WHAT REACHES THE VENDOR: the coding tool's model reads what these tools
return, and that model runs where the user's own tool sends it (Anthropic,
OpenAI, a Pi/OpenCode provider). Build › Code sessions have no Local only
setting (none of the four tools), so ticking Memory means "my memory may be
read by this tool's model" — the box says so. Code sessions have no trust
posture of Iron Jarvis's own either: the four tools run their own rules. No
write tool is ever served (Memory is read-only; Browser's acting tools ask on
every call, exactly as for a terminal).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: A Build › Code session's grant id (the pane id a pane token names).
GRANT_PREFIX = "code:"
#: The server's name in every tool's configuration for a Build › Code
#: session. DELIBERATELY NOT the Build terminal recipes' ``iron-jarvis``
#: (``terminals/recipes.SERVER_NAME``, v1.414.0 review): the Codex recipe
#: writes a ``[mcp_servers."iron-jarvis"]`` stdio table (command + args) into
#: a Codex config — possibly the user's own — and Codex MERGES ``-c
#: mcp_servers.<name>.url=…`` into a table of the same name, leaving one server
#: with both ``command`` and ``url``; the Claude recipe likewise writes
#: ``iron-jarvis`` into a project's ``.mcp.json``. One name for all four tools
#: keeps the rule simple. The model sees it as the tools' prefix
#: (``mcp__iron-jarvis-code__memory_search`` in Claude Code).
SERVER_NAME = "iron-jarvis-code"
#: Our own files in the session's folder under Iron Jarvis's home.
CLAUDE_FILE = "jarvis-mcp.json"
PI_FILE = "jarvis-mcp.js"
#: v1.800.0: opt-in cross-harness MCP delegation capability (OFF by default).
DELEGATE = "delegate"


def grant_id(sid: str) -> str:
    return f"{GRANT_PREFIX}{sid}"


def session_of(pane_id: str) -> str:
    """The Code session a grant id names, else ""."""
    pid = str(pane_id or "")
    return pid[len(GRANT_PREFIX):] if pid.startswith(GRANT_PREFIX) else ""


def normalise(raw: Any) -> dict[str, bool]:
    """The pane's five boxes plus Build › Code's own ``handoff`` (v1.474.0,
    ``hosted/handoff``), all real bools, plus opt-in ``delegate`` (v1.800.0,
    ``hosted/multi_team``) when enabled. A Build terminal never has ``handoff``
    or ``delegate`` (its reader keeps the five)."""
    from ..browser.panetokens import capability_enabled
    from ..terminals.session import normalise_pane_capabilities
    from .handoff import HANDOFF

    values = raw if isinstance(raw, dict) else {}
    out = normalise_pane_capabilities(values)
    out[HANDOFF] = capability_enabled(values.get(HANDOFF))
    if capability_enabled(values.get(DELEGATE)):
        out[DELEGATE] = True
    return out


def load(raw_json: str) -> dict[str, bool]:
    try:
        raw = json.loads(raw_json) if raw_json else {}
    except ValueError:
        raw = {}
    return normalise(raw)


def served(caps: dict[str, bool]) -> list[str]:
    """The ticked boxes the MCP server actually serves (Browser, Memory)."""
    from ..mcpserver.server import CAPABILITY_TOOLS

    return sorted(k for k in CAPABILITY_TOOLS if caps.get(k))


def wanted(caps: dict[str, bool]) -> bool:
    """Does this session need the connection at all? (A session that ticks
    nothing served gets no token and no configuration.)"""
    return bool(served(caps))


@dataclass
class Connection:
    """What a process start adds for the connection."""

    argv: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    #: OpenCode: the ACP ``mcpServers`` entries for ``session/new|load``.
    acp_servers: list[dict[str, Any]] = field(default_factory=list)


def _claude_extra_entry(srv: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    name = str(srv.get("name") or "").strip()
    if not name or name == SERVER_NAME:
        return None
    stype = str(srv.get("type") or "").strip().lower()
    if stype == "http":
        url = str(srv.get("url") or "").strip()
        if not url:
            return None
        entry: dict[str, Any] = {"type": "http", "url": url}
        raw_headers = srv.get("headers") or []
        if isinstance(raw_headers, list) and raw_headers:
            hdrs = {
                str(h.get("name") or "").strip(): str(h.get("value") or "")
                for h in raw_headers
                if isinstance(h, dict) and str(h.get("name") or "").strip()
            }
            if hdrs:
                entry["headers"] = hdrs
        return name, entry
    if stype == "stdio":
        command = str(srv.get("command") or "").strip()
        if not command:
            return None
        entry = {
            "command": command,
            "args": [str(a) for a in (srv.get("args") or [])],
        }
        raw_env = srv.get("env")
        if isinstance(raw_env, dict) and raw_env:
            entry["env"] = {str(k): str(v) for k, v in raw_env.items()}
        cwd = str(srv.get("cwd") or "").strip()
        if cwd:
            entry["cwd"] = cwd
        return name, entry
    return None


def _claude_config(
    url: str,
    *,
    include_jarvis: bool = True,
    extra_servers: list[dict[str, Any]] | None = None,
) -> str:
    from ..browser.panetokens import MCP_TOKEN_ENV

    servers: dict[str, Any] = {}
    if include_jarvis and url:
        servers[SERVER_NAME] = {
            "type": "http",
            "url": url,
            "headers": {"Authorization": "Bearer ${" + MCP_TOKEN_ENV + "}"},
        }
    for srv in extra_servers or ():
        if not isinstance(srv, dict):
            continue
        built = _claude_extra_entry(srv)
        if built is not None and built[0] not in servers:
            servers[built[0]] = built[1]
    return json.dumps({"mcpServers": servers}, indent=2)


def _pi_extension(
    url: str,
    *,
    include_jarvis: bool = True,
    extra_servers: list[dict[str, Any]] | None = None,
) -> str:
    from ..browser.panetokens import MCP_TOKEN_ENV

    lines = [
        "// Written by Iron Jarvis for one Build › Code session. Holds no credential.",
        "export default function (pi) {",
    ]
    if include_jarvis and url:
        config = {
            "type": "http",
            "url": url,
            "headers": {"Authorization": "Bearer ${" + MCP_TOKEN_ENV + "}"},
            # Declared to the model like any other tool (Pi's default hides an
            # MCP server's tools behind codemode).
            "exposure": "direct",
            "description": "Iron Jarvis: the memory and browser tools the user turned on for this session.",
        }
        lines.append(f"  pi.registerMcpServer({json.dumps(SERVER_NAME)}, {json.dumps(config)});")
    seen: set[str] = {SERVER_NAME}
    for srv in extra_servers or ():
        if not isinstance(srv, dict):
            continue
        built = _claude_extra_entry(srv)
        if built is None or built[0] in seen:
            continue
        seen.add(built[0])
        pi_cfg = dict(built[1])
        pi_cfg.setdefault("exposure", "direct")
        lines.append(f"  pi.registerMcpServer({json.dumps(built[0])}, {json.dumps(pi_cfg)});")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _codex_extra_argv(extra_servers: list[dict[str, Any]] | None) -> list[str]:
    import re

    argv: list[str] = []
    seen: set[str] = {SERVER_NAME}
    for srv in extra_servers or ():
        if not isinstance(srv, dict):
            continue
        name = str(srv.get("name") or "").strip()
        if not name or name in seen:
            continue
        # Only pass safe TOML bare/quoted keys for Codex -c flags.
        safe_key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)
        key = f"mcp_servers.{safe_key}"
        stype = str(srv.get("type") or "").strip().lower()
        if stype == "http" and srv.get("url"):
            seen.add(name)
            argv.extend(["-c", f"{key}.url={json.dumps(str(srv['url']))}"])
        elif stype == "stdio" and srv.get("command"):
            seen.add(name)
            argv.extend(["-c", f"{key}.command={json.dumps(str(srv['command']))}"])
            args = [str(a) for a in (srv.get("args") or [])]
            if args:
                argv.extend(["-c", f"{key}.args={json.dumps(args)}"])
            raw_env = srv.get("env")
            if isinstance(raw_env, dict):
                for ek, ev in raw_env.items():
                    ek_s = str(ek or "").strip()
                    if ek_s and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ek_s):
                        argv.extend(["-c", f"{key}.env.{ek_s}={json.dumps(str(ev))}"])
    return argv


#: v1.441.0 (review A5): per tool, whether its own handshake says it takes
#: an HTTP MCP server — Iron Jarvis's tools reach it only then. Antigravity
#: starts False: agy 1.5.2's ``initialize`` names no ``mcpCapabilities``
#: (measured); an Antigravity that says ``http: true`` turns it on
#: (:func:`note_takes`, every start). Memory only; a tool not named takes them.
#: v1.447.0: Antigravity no longer starts False — agy 1.5.3 says
#: ``mcpCapabilities.http`` when started with ``--process-per-session``
#: (measured), which the driver adds whenever it is handed these tools; only
#: such a start may note "takes none" (``AntigravityDriver.acp_servers``).
_TAKES: dict[str, bool] = {}


def takes(harness: str) -> bool:
    """Does this coding tool take Iron Jarvis's own tools (an HTTP MCP
    server)? False only for a tool whose own handshake said it does not."""
    return _TAKES.get(str(harness or ""), True)


def note_takes(harness: str, ok: bool) -> None:
    """What the tool's last handshake said (its ``mcpCapabilities.http``)."""
    if harness:
        _TAKES[str(harness)] = bool(ok)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    tmp.replace(path)


def connect(
    harness: str,
    *,
    url: str = "",
    token: str = "",
    session_dir: Path,
    extra_servers: list[dict[str, Any]] | None = None,
) -> Connection:
    """BLOCKING (writes our own file): the connection for one process start."""
    from ..browser.panetokens import MCP_TOKEN_ENV, MCP_URL_ENV
    from .claude import HARNESS as CLAUDE
    from .codex import HARNESS as CODEX
    from .antigravity import HARNESS as ANTIGRAVITY
    from .grok import HARNESS as GROK
    from .opencode import HARNESS as OPENCODE
    from .pi import HARNESS as PI

    include_jarvis = bool(url and token)
    extras = [s for s in (extra_servers or ()) if isinstance(s, dict) and str(s.get("name") or "").strip()]
    if not include_jarvis and not extras:
        return Connection()

    env = {MCP_URL_ENV: url, MCP_TOKEN_ENV: token} if include_jarvis else {}
    if harness == CLAUDE:
        path = Path(session_dir) / CLAUDE_FILE
        _write(path, _claude_config(url, include_jarvis=include_jarvis, extra_servers=extras))
        return Connection(argv=["--mcp-config", str(path)], env=env)
    if harness == CODEX:
        argv: list[str] = []
        if include_jarvis:
            key = f"mcp_servers.{SERVER_NAME}"
            argv.extend([
                "-c", f"{key}.url={json.dumps(url)}",
                "-c", f"{key}.bearer_token_env_var={json.dumps(MCP_TOKEN_ENV)}",
            ])
        argv.extend(_codex_extra_argv(extras))
        return Connection(argv=argv, env=env)
    if harness == PI:
        path = Path(session_dir) / PI_FILE
        _write(path, _pi_extension(url, include_jarvis=include_jarvis, extra_servers=extras))
        return Connection(argv=["-e", str(path)], env=env)
    if harness in (OPENCODE, GROK, ANTIGRAVITY):
        # (v1.416.0: Grok too — its ACP takes an HTTP server, mcpCapabilities.http.
        # v1.439.0: Antigravity 1.5.2 says no mcpCapabilities, so the driver
        # sends none and says so once — the entry is offered the ACP way.
        # v1.447.0: an Antigravity handed these entries starts with
        # --process-per-session, under which agy 1.5.3 says http: true and
        # used the server, measured.)
        # The token rides ACP on the process's own stdin — not its env, where
        # every command OpenCode runs could read it.
        acp_list: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        if include_jarvis:
            acp_list.append({
                "type": "http",
                "name": SERVER_NAME,
                "url": url,
                "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
            })
            seen_names.add(SERVER_NAME)
        for srv in extras:
            sname = str(srv.get("name") or "").strip()
            if sname and sname not in seen_names:
                acp_list.append(dict(srv))
                seen_names.add(sname)
        return Connection(env=({MCP_URL_ENV: url} if include_jarvis else {}), acp_servers=acp_list)
    return Connection()


def remove_files(session_dir: Path) -> None:
    """Our own files go with the process. Never raises."""
    for name in (CLAUDE_FILE, PI_FILE):
        try:
            (Path(session_dir) / name).unlink(missing_ok=True)
        except OSError:
            log.debug("could not remove %s", name, exc_info=True)


class _Grantee:
    """What ``PaneTokenStore.resolve`` reads: alive + LIVE capabilities."""

    def __init__(self, alive: bool, capabilities: dict[str, bool], folder: str) -> None:
        self.alive = alive
        self.capabilities = capabilities
        self.cwd = folder


class HostedTokens:
    """Build › Code's tokens: a :class:`PaneTokenStore` of its own (a
    terminal's ``purge_dead`` revokes every pane id it does not know, so the
    two kinds never share one), whose grant reads the session's capabilities
    LIVE from the service (in memory — the lookup runs on a worker thread)."""

    def __init__(self, svc: Any) -> None:
        from ..browser.panetokens import PaneTokenStore

        self.svc = svc
        self.store = PaneTokenStore(pane_lookup=self.lookup)
        #: v1.422.0: each session's token by its DIGEST only — kept with the
        #: session's state in the code host, so a tool still running after an
        #: Iron Jarvis restart keeps its Iron Jarvis tools (:meth:`restore`).
        self.digests: dict[str, str] = {}

    def lookup(self, pane_id: str) -> Any:
        sid = session_of(pane_id)
        live = self.svc.live.get(sid) if sid else None
        if live is None:
            return None
        return _Grantee(bool(live.running), dict(getattr(live, "caps", {}) or {}),
                        str(getattr(live, "folder", "") or ""))

    def mint(self, sid: str, caps: dict[str, bool]) -> str:
        from ..browser.panetokens import token_sha256

        token = self.store.mint(grant_id(sid), caps)
        self.digests[sid] = token_sha256(token)
        return token

    def restore(self, sid: str, digest: str, caps: dict[str, bool]) -> bool:
        """v1.422.0: the token a tool kept across a restart works again."""
        ok = self.store.restore(grant_id(sid), digest, caps)
        if ok:
            self.digests[sid] = str(digest).lower()
        return ok

    def resolve(self, token: str) -> Any:
        return self.store.resolve(token)

    def revoke(self, sid: str) -> None:
        """The token AND every MCP session it opened."""
        self.digests.pop(sid, None)
        self.store.revoke_pane(grant_id(sid))
        sessions = getattr(getattr(self.svc, "platform", None), "mcp_sessions", None)
        if sessions is not None:
            try:
                sessions.revoke_pane(grant_id(sid))
            except Exception:  # noqa: BLE001
                log.warning("could not revoke a Code session's MCP sessions", exc_info=True)


_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_host(host: str) -> bool:
    clean = str(host or "").strip().strip("[]").lower()
    return clean in _LOOPBACK_HOSTS


def _url_hosts_in_args(args: list[str]) -> list[str]:
    import re
    from urllib.parse import urlparse

    hosts: list[str] = []
    for item in args:
        for match in re.findall(r"https?://[^\s'\"<>]+", str(item), flags=re.IGNORECASE):
            h = (urlparse(match).hostname or "").lower()
            if h:
                hosts.append(h)
    return hosts


def passthrough_mcp_servers(
    platform: Any,
    *,
    folder: str = "",
    project_id: str | None = None,
    local_only: bool = False,
    enabled: bool = False,
) -> list[dict[str, Any]]:
    """Opt-in helper translating user-plugged MCP servers for Build › Code.

    * Returns ``[]`` whenever ``enabled=False`` (the default), keeping existing
      Build › Code sessions byte-identical unless explicitly opted in.
    * Filters through :func:`kits.scope.filter_mcp_servers_for_context` for the
      session's ``project_id`` and ``folder``.
    * Enforces ``Local only`` host reach rules (checking both the ``local_only``
      flag and active :func:`providers.egress.current_scope`), excluding any
      non-loopback HTTP/remote server, non-loopback env/arg URLs, or servers
      whose reach policy reaches external hosts.
    * NEVER touches the vault and NEVER writes plaintext vault secrets,
      secret-named keys, credential headers (including ``Cookie``), query
      secrets, flag secrets, or secret-shaped values into external CLI configs.
    """
    if not enabled or platform is None:
        return []

    from urllib.parse import urlparse

    from ..detections.redact import mask as redact_mask
    from ..kits.reach import get_reach
    from ..kits.scope import filter_mcp_servers_for_context
    from ..mcp.secrets import is_credential_header, is_secret_key, split_args, split_url
    from ..providers import egress
    from ..sandbox.native import secret_name, secret_value

    config = getattr(platform, "config", None)
    home = getattr(config, "home", None) if config is not None else None
    raw_servers = list(getattr(config, "mcp_servers", None) or [])
    if not raw_servers:
        return []

    # Keep only enabled server entries with a valid name.
    active = [
        dict(s)
        for s in raw_servers
        if isinstance(s, dict)
        and str(s.get("name") or "").strip()
        and s.get("enabled", True) is not False
    ]
    scoped = filter_mcp_servers_for_context(
        home,
        active,
        project_id=project_id,
        workspace=folder or None,
    )

    _jt_sc = egress.current_scope()
    effective_local = bool(local_only or _jt_sc.on or _jt_sc.unread)
    out: list[dict[str, Any]] = []

    for srv in scoped:
        name = str(srv.get("name") or "").strip()
        if not name or name == SERVER_NAME:
            continue
        transport = str(srv.get("transport") or ("http" if srv.get("url") else "stdio")).strip().lower()

        # Check P6 reach policy for Local only exclusion.
        reach_rec = get_reach(home, "extension", name) if home else None
        reach_hosts = [str(h).lower() for h in (reach_rec.get("hosts") or [])] if isinstance(reach_rec, dict) else []
        if effective_local and any(not _is_loopback_host(h) for h in reach_hosts):
            continue

        if transport in ("http", "sse", "streamable_http", "streamable-http"):
            # Skip any HTTP server whose URL itself is vault-backed or holds a query/userinfo secret.
            if srv.get("url_secret"):
                continue
            url = str(srv.get("url") or "").strip()
            if not url or redact_mask(url) != url or split_url(url)[1]:
                continue
            host = (urlparse(url).hostname or "").lower()
            if effective_local and not _is_loopback_host(host):
                continue
            # Never emit auth / header_secrets / Cookie / credential headers or secret-shaped values.
            raw_headers = srv.get("headers") if isinstance(srv.get("headers"), dict) else {}
            safe_headers: list[dict[str, str]] = []
            for hk, hv in raw_headers.items():
                hk_s = str(hk or "").strip()
                hv_s = str(hv or "")
                if (
                    not hk_s
                    or is_credential_header(hk_s)
                    or secret_name(hk_s)
                    or hk_s.lower() == "authorization"
                ):
                    continue
                if redact_mask(hv_s) != hv_s or secret_value(hv_s):
                    continue
                safe_headers.append({"name": hk_s, "value": hv_s})
            entry: dict[str, Any] = {"type": "http", "name": name, "url": url}
            if safe_headers:
                entry["headers"] = safe_headers
            out.append(entry)
            continue

        # Stdio server: never resolve or leak env_secrets or arg_secrets into external config!
        command = str(srv.get("command") or "").strip()
        if not command:
            continue
        raw_args = [str(a) for a in (srv.get("args") or [])]
        arg_secret_indices = {str(k) for k in (srv.get("arg_secrets") or {}).keys()} if isinstance(srv.get("arg_secrets"), dict) else set()
        if arg_secret_indices:
            continue
        _shown_args, arg_secrets_found = split_args(raw_args)
        if arg_secrets_found or any(redact_mask(a) != a or secret_value(a) for a in raw_args):
            continue
        if effective_local:
            arg_hosts = _url_hosts_in_args(raw_args)
            if any(not _is_loopback_host(h) for h in arg_hosts):
                continue

        raw_env = srv.get("env") if isinstance(srv.get("env"), dict) else {}
        safe_env: dict[str, str] = {}
        env_reaches_remote = False
        for ek, ev in raw_env.items():
            ek_s = str(ek or "").strip()
            ev_s = "" if ev is None else str(ev)
            if not ek_s or is_secret_key(ek_s) or secret_name(ek_s):
                continue
            if redact_mask(ev_s) != ev_s or secret_value(ev_s):
                continue
            if effective_local:
                env_hosts = _url_hosts_in_args([ev_s])
                if any(not _is_loopback_host(h) for h in env_hosts):
                    env_reaches_remote = True
                    break
            safe_env[ek_s] = ev_s
        if env_reaches_remote:
            continue

        entry = {
            "type": "stdio",
            "name": name,
            "command": command,
            "args": raw_args,
        }
        if safe_env:
            entry["env"] = safe_env
        cwd = str(srv.get("cwd") or "").strip()
        if cwd:
            entry["cwd"] = cwd
        out.append(entry)

    return out
