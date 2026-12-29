"""Subscription CLI providers — run inference through a LOGGED-IN local CLI.

``claude`` (Claude Code, Max plan) and ``codex exec`` (Codex, ChatGPT plan) both
support headless print-mode: prompt in, answer out, billed to the FLAT-RATE
subscription the CLI is already logged into. This is the SANCTIONED way to use a
subscription programmatically — the CLI owns auth, model churn, and token
refresh; Iron Jarvis never sees or stores the credential. There is no in-app
account login: the app simply inherits the login you already performed in the
provider's own CLI.

The ``claude`` adapter (v1.300.0) speaks the CLI's NATIVE stream-json
protocol (``claude_native/``): the conversation is replayed turn by turn, tools
are real ``tool_use`` blocks offered through an inert MCP inventory (the app
still executes every tool — Iron Jarvis's own perceive→act loop, tool registry
and permission engine stay in charge), text streams as it is written, images
ride the user turn, and usage carries the cache buckets and the CLI's own
list-price cost. One fresh process per step, cancellable as a tree — except
inside an open turn scope (a coding reply with a finish check, v1.427.0 D4:
``claude_native/live.py``), where one process serves the reply's steps. The
``codex`` adapter here (:func:`make_codex_cli`) stays text-only; since IJ
harness phase 2 the ``codex-cli`` provider is :func:`make_codex_native`
(``codex_native/``: the user's own ``codex app-server``, real tool calls),
which falls back to this text-only path when the installed Codex lacks the
shapes it relies on.

IRON-PROXY ACCOUNTS (v1.301.0, ``iron_proxy/accounts.py``): when Iron-Proxy is
on and has a CLI account for the provider, each call runs AS the account it
picks (that account's ``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME``), reports a limit
(Iron-Proxy parks the account) or a success (usage), and retries with the next
account of the SAME provider only while nothing has reached the caller. Off,
not running, or no account: exactly as before. The claude model catalog
(``claude_models``' handshake) keeps reading the DEFAULT login.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from ...core import procs
from .base import LLMAdapter, LLMMessage, LLMResponse, ProviderError
from ..budget import run_budget
from ..cli_auth import cli_failure_message, note_cli_failure

log = logging.getLogger("ironjarvis.claude_native")


def _which_cli(binary: str) -> str | None:
    """Resolve a CLI binary like the AVAILABILITY probe does (v1.124.0).

    ``available()`` uses ``terminals.ai_clis._find`` (PATH + the per-user bin
    dirs a GUI-launched daemon's PATH misses: npm shims, pipx, cargo, ...). The
    adapters used bare ``shutil.which`` — so in the PACKAGED app a provider
    could report available and then error "not installed/on PATH" on the very
    first request, forcing a pointless failover. One resolver, one truth.
    """
    try:
        from ...terminals.ai_clis import _find

        return _find(binary)
    except Exception:  # noqa: BLE001 — degraded envs keep the plain probe
        return shutil.which(binary)


#: Hard wall-clock cap per CLI call — a wedged CLI must never hang a turn. A
#: tool-using step can legitimately take 10–20s, so this is generous.
_TIMEOUT_S = 240

#: Structured-output schema for one agent step: the model returns EITHER a
#: final `reply` (text) OR one `tool_call` — never both. This is what turns the
#: loop-owning CLI into a single-step primitive the app's own loop can drive.
_STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {
            "type": ["string", "null"],
            "description": "Your final answer text. null if you are calling a tool.",
        },
        "tool_call": {
            "type": ["object", "null"],
            "description": "The single tool to call, or null if you are answering.",
            "properties": {
                "name": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["name", "arguments"],
            "additionalProperties": True,
        },
    },
    "required": ["reply", "tool_call"],
    "additionalProperties": False,
}


def _spawn(
    argv: list[str], env: dict[str, str] | None = None, cwd: str | None = None
) -> "subprocess.Popen[str]":
    """Start the CLI with its own pipes — the caller owns the handle.

    Through ``core.procs.spawn`` (v1.333.0): its own kill-on-close Job on
    Windows (nothing the CLI started outlives the daemon, even after a
    crash), below-normal priority in the background lane, no console
    window. POSIX: its own session, so the tree kill's ``killpg`` reaches the
    CLI's helpers and nothing else. Always passes a daemon-credential-scrubbed
    copy of ``env`` (or ``os.environ`` when ``env is None``) so external AI
    CLIs never inherit ``IRONJARVIS_TOKEN`` / ``IRONJARVIS_MCP_TOKEN``.
    """
    from ..claude_models import scrub_daemon_env

    popen_kw: dict[str, Any] = {"env": scrub_daemon_env(env)}
    if cwd is not None:
        popen_kw["cwd"] = cwd
    return procs.spawn(  # argv list, no shell
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", **popen_kw,
    )


def _kill(proc: "subprocess.Popen[str]") -> None:
    """Kill the CLI AND its descendants — the ONE tree-kill (core/procs)."""
    procs.kill_tree(proc)


def _drain(
    proc: "subprocess.Popen[str]", stdin: str | None, timeout: float
) -> tuple[int, str, str]:
    """Blocking: feed stdin, wait at most ``timeout``, return the result.

    v1.287.0 (chat-01): ``subprocess.run(timeout=)`` was not a bound. On a
    timeout it killed only the direct child, then drained the pipes with NO
    timeout — an npm ``.cmd`` shim's node, or any helper the CLI started,
    held stdout open and the "240 s cap" waited for it (a 1 s cap measured
    8 s). Here the whole tree dies and the drain itself is bounded, then the
    TimeoutExpired propagates exactly as before (→ transient ProviderError).
    """
    try:
        try:
            out, err = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            try:
                proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001 — a wedged drain must still return
                pass
            raise
        return proc.returncode, out or "", err or ""
    finally:
        # The call is over: its job closes, and with it any helper the CLI
        # left running (v1.333.0).
        procs.release(proc)


def _run(
    argv: list[str], stdin: str | None = None, timeout: float | None = None
) -> tuple[int, str, str]:
    """Blocking subprocess run with a REAL wall-clock bound (see `_drain`)."""
    return _drain(_spawn(argv), stdin, _TIMEOUT_S if timeout is None else timeout)


async def run_cli(
    argv: list[str], stdin: str | None, *, timeout: float, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    """Run a CLI off the loop — and KILL it when the awaiting turn is cancelled.

    v1.287.0 (chat-01): the adapters awaited ``to_thread(subprocess.run)``.
    Stop / a closed tab / Retry cancelled only the AWAIT; the thread and the
    CLI ran on for up to the full cap, spending the user's plan and a pool
    thread (the v1.228.0 trap: a cancelled await does not cancel the thread).
    The spawn happens in the worker thread (nothing blocks the loop); the
    handle is published under a lock, so a cancel that lands before the spawn
    finishes is honoured by the thread itself. The CancelledError is always
    re-raised — the ledger's CANCELLED row depends on it.
    """
    lock = threading.Lock()
    box: dict[str, Any] = {"proc": None, "cancelled": False}

    def _work() -> tuple[int, str, str]:
        proc = _spawn(argv, env)
        with lock:
            box["proc"] = proc
            cancelled = box["cancelled"]
        if cancelled:
            _kill(proc)
            try:
                proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001 — reaping is best-effort
                pass
            procs.release(proc)
            return -1, "", ""
        return _drain(proc, stdin, timeout)

    try:
        return await asyncio.to_thread(_work)
    except asyncio.CancelledError:
        with lock:
            box["cancelled"] = True
            proc = box["proc"]
        if proc is not None:
            # Off the loop (taskkill is a process spawn), and shielded so a
            # second cancel cannot abandon the kill half-way.
            try:
                await asyncio.shield(asyncio.to_thread(_kill, proc))
            except asyncio.CancelledError:
                pass
        raise


def _runner_accepts_env(runner: Callable[..., Any]) -> bool:
    """True when an injected test runner accepts an ``env=`` keyword arg."""
    try:
        sig = inspect.signature(runner)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == "env":
            return True
    return False


async def _call(
    runner: Callable[..., tuple[int, str, str]] | None,
    argv: list[str],
    stdin: str,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """The adapters' one door to the CLI: the injected runner, else `run_cli`
    with the cap read at CALL time (tests shrink ``_TIMEOUT_S``). Always passes
    a daemon-credential-scrubbed ``env`` dict to real subprocesses (and to any
    injected runner whose signature accepts ``env``), while remaining compatible
    with legacy two-arg ``runner(argv, stdin)`` test doubles."""
    from ..claude_models import scrub_daemon_env

    scrubbed = scrub_daemon_env(env)
    if runner is not None:
        if _runner_accepts_env(runner):
            return await asyncio.to_thread(lambda: runner(argv, stdin, env=scrubbed))
        return await asyncio.to_thread(runner, argv, stdin)
    return await run_cli(argv, stdin, timeout=_TIMEOUT_S, env=scrubbed)


# --- Codex (`codex exec …`) — TEXT-ONLY -------------------------------------

def _flatten(system: str, messages: list[LLMMessage]) -> str:
    """One prompt string from the transcript (text-only CLIs take one prompt)."""
    parts: list[str] = []
    if system.strip():
        parts.append(f"[System instructions]\n{system.strip()}")
    for m in messages:
        who = "User" if m.role == "user" else ("Assistant" if m.role == "assistant" else m.role)
        if (m.content or "").strip():
            parts.append(f"{who}: {m.content.strip()}")
    parts.append("Assistant:")
    return "\n\n".join(parts)


class SubprocessCliAdapter(LLMAdapter):
    """A TEXT-ONLY provider backed by a local AI CLI's headless print mode."""

    def capabilities(self) -> dict[str, Any]:
        # CRITICAL for routing: this adapter (codex-cli) CANNOT call tools — it
        # returns final text only. The router MUST exclude it from any request
        # that carries tools, otherwise the agent loop silently stalls on an
        # empty tool_calls=[]. No vision either.
        return {"provider": self.provider, "model": self.model, "tool_use": False, "vision": False}

    def __init__(
        self,
        provider: str,
        binary: str,
        argv_builder: Callable[[str, str], list[str]],
        parse: Callable[[str], str],
        *,
        model: str = "subscription",
        runner: Callable[..., tuple[int, str, str]] | None = None,
        which: Callable[[str], str | None] = _which_cli,
        output_last_message_flag: str | None = None,
        reasoning_argv: Callable[[str], list[str]] | None = None,
        call_argv: Callable[[str, dict[str, str] | None, bool], list[str]] | None = None,
        failure_refusal: Callable[[str, str], Exception | None] | None = None,
    ) -> None:
        self.provider = provider
        #: Review fix: flags that depend on the RUN — ``call_argv(exe, env,
        #: probe)`` (env None = this app's own; ``probe`` False when a test
        #: double runs the CLI: then nothing else may be started either) —
        #: placed before the prompt marker. BLOCKING (it may read files or run
        #: a bounded check): called off the loop. It may raise a refusal, and
        #: then nothing runs.
        self._call_argv = call_argv
        #: Review fix: a failed run that this CLI's words mark as a REFUSAL
        #: (e.g. a Codex too old for the lock-down flags) is raised as that,
        #: never retried on another account and never re-run without them.
        self._failure_refusal = failure_refusal
        self.model = model
        self._binary = binary
        self._argv_builder = argv_builder
        self._parse = parse
        #: An injected 2-arg ``runner(argv, stdin)`` (test doubles) keeps the
        #: plain to_thread path; None = the real, cancel-killable `run_cli`.
        self._runner = runner
        self._which = which
        #: v1.263.0: how THIS CLI spells a reasoning level on its command line
        #: (codex: `-c model_reasoning_effort=<level>`), or None when it has no
        #: such flag — the level is then accepted and ignored, never guessed.
        self._reasoning_argv = reasoning_argv
        #: When set (e.g. codex's --output-last-message), the CLI writes its
        #: FINAL message to a temp file we read back — the DETERMINISTIC reply
        #: channel. Parsing stdout with heuristics is only the fallback: a CLI
        #: build whose stdout ends with a footer/next-steps block made the old
        #: last-block parse return THAT instead of the answer (live-hit
        #: 2026-07-20: a web question came back as a greeting).
        self._out_flag = output_last_message_flag

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted so callers can pass them
        # uniformly across adapters; IGNORED — subscription CLI backend, not
        # part of the openai-compat guided-decoding family this wave.
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        exe = await asyncio.to_thread(self._which, self._binary)
        if not exe:
            raise RuntimeError(
                f"{self.provider}: the '{self._binary}' CLI is not installed/on PATH"
            )
        from ...iron_proxy import accounts

        # v1.301.0: the Iron-Proxy account to run as (None = the default login,
        # exactly as before). Blocking HTTP: off the loop.
        lease = await asyncio.to_thread(accounts.lease, self.provider)
        if lease is None:
            return await self._complete_once(exe, system, messages, reasoning, None)
        tried: list[str] = []
        while True:
            started = time.monotonic()
            try:
                resp = await self._complete_once(exe, system, messages, reasoning, lease)
            except _AccountRefused as refused:
                # The CLI's own words go to Iron-Proxy's classifier; nothing has
                # reached the caller (a text CLI answers all at once).
                lease = await accounts.retry_lease(
                    lease, refused.error, {"text": refused.detail}, tried
                )
                continue
            await accounts.report_success_async(
                lease, None, int((time.monotonic() - started) * 1000), self.model
            )
            return resp

    async def _complete_once(
        self,
        exe: str,
        system: str,
        messages: list[LLMMessage],
        reasoning: str,
        lease: Any,
    ) -> LLMResponse:
        """One CLI run — as ``lease``'s account when given (its home on the
        child env; a failure raised as :class:`_AccountRefused` so the caller
        can report it), else exactly the v1.300.0 run."""
        from ..claude_models import scrub_daemon_env

        prompt = _flatten(system, messages)
        base_env = scrub_daemon_env()
        env = scrub_daemon_env(lease.apply(base_env)) if lease is not None else base_env
        argv = [exe] + self._argv_builder(prompt, self.model)
        if self._call_argv is not None:
            # Before the temp reply file: a refusal here leaves nothing behind.
            extra = await asyncio.to_thread(self._call_argv, exe, env, self._runner is None)
            argv = argv[:-1] + list(extra) + argv[-1:]
        if reasoning and self._reasoning_argv is not None:
            # Flags precede the positional prompt marker (the builder's last arg).
            argv = argv[:-1] + list(self._reasoning_argv(reasoning)) + argv[-1:]
        out_path: str | None = None
        if self._out_flag:
            def _make_out_file() -> str:
                fd, path = tempfile.mkstemp(prefix="ij-cli-reply-", suffix=".txt")
                os.close(fd)
                return path

            out_path = await asyncio.to_thread(_make_out_file)
            # Flags must precede the positional prompt (the builder's last arg).
            argv = argv[:-1] + [self._out_flag, out_path, argv[-1]]
        try:
            try:
                # The prompt rides STDIN (never argv): Windows caps a command
                # line at 32,767 chars, and an extracted-PDF prompt exceeds it.
                code, out, err = await _call(self._runner, argv, prompt, env)
            except subprocess.TimeoutExpired as exc:
                # A wedged CLI is a TRANSIENT failure (typed) — the router should
                # fail over to another provider, not surface it as a hard error.
                timed_out = ProviderError(
                    f"{self.provider}: CLI timed out after {_TIMEOUT_S}s", transient=True
                )
                # v1.358.0 (integrate): typed like the Claude transport's own
                # timeout (``kind``/``failed_provider``, failure_words reads
                # them), so chat says "Codex didn't answer in time", never an
                # anonymous "couldn't finish this answer".
                timed_out.kind = "timeout"  # type: ignore[attr-defined]
                timed_out.failed_provider = self.provider  # type: ignore[attr-defined]
                raise timed_out from exc
            if code != 0:
                if self._failure_refusal is not None:
                    refused = self._failure_refusal(err, out)
                    if refused is not None:
                        raise refused
                # v1.234.0: the CLI's own words, mapped to the remedy when it
                # is a sign-in refusal — and the shared probe hears about it.
                msg = cli_failure_message(self.provider, self._binary, code, out, err)
                if lease is not None:
                    # One account's refusal: Iron-Proxy parks THAT account; the
                    # shared probe (the whole provider) is not told.
                    raise _AccountRefused(RuntimeError(msg), cli_error_lines(err, out, prompt))
                note_cli_failure(self._binary, msg)
                raise RuntimeError(msg)
            text = ""
            if out_path is not None:
                try:
                    text = (
                        await asyncio.to_thread(
                            Path(out_path).read_text,
                            encoding="utf-8",
                            errors="replace",
                        )
                    ).strip()
                except OSError:
                    text = ""
            if not text:
                text = self._parse(out).strip()
        finally:
            if out_path is not None:
                try:
                    await asyncio.to_thread(os.unlink, out_path)
                except OSError:
                    pass
                except asyncio.CancelledError:
                    try:
                        os.unlink(out_path)
                    except OSError:
                        pass
                    raise
        if not text:
            raise RuntimeError(f"{self.provider}: CLI returned no output")
        return LLMResponse(text=text, tool_calls=[], usage={})


#: A line the CLI itself wrote as an error ("ERROR: ...", "error: ...",
#: optionally after a "[timestamp]" prefix).
_ERROR_LINE = re.compile(r"^(?:\[[^\]]*\]\s*)?(?:ERROR|error|Error)\s*:")


def cli_error_lines(err: str, out: str, prompt: str) -> str:
    """ONLY the CLI's own error words, for Iron-Proxy's classifier (v1.301.0).

    ``codex exec`` echoes the whole transcript — the USER'S PROMPT included —
    into stderr. Handing that to Iron-Proxy let a prompt that merely mentions
    "credit balance" or "billing" (ordinary words for this firm) park every
    account for a day — and the last line can be the MODEL'S OWN ANSWER
    ("…the billing statement shows a credit balance."). So: ONLY the lines that
    start ``ERROR:``/``error:``, never a line that occurs in the prompt. A
    failure with no such line reports nothing (it is raised as before)."""
    lines: list[str] = []
    for src in (err or "", out or ""):
        for raw in src.splitlines():
            line = raw.strip()
            if line and _ERROR_LINE.match(line) and line not in lines:
                lines.append(line)
    prompt = prompt or ""
    kept = [ln for ln in lines if ln not in prompt]
    return "\n".join(kept)[-4000:]


class _AccountRefused(Exception):
    """A failed CLI run as an Iron-Proxy account: ``error`` is what the caller
    raises when no retry happens; ``detail`` is the CLI's own words."""

    def __init__(self, error: Exception, detail: str) -> None:
        super().__init__(str(error))
        self.error = error
        self.detail = detail


def _codex_argv(_prompt: str, _model: str) -> list[str]:
    # --skip-git-repo-check: we run from no particular directory. "-" = read
    # the prompt from STDIN — a big office prompt (extracted PDFs, knowledge)
    # blew Windows' 32,767-char command line as a positional arg (live-hit
    # 2026-07-20: "The command line is too long"). Stdin has no such limit.
    # Review fix: `codex exec` is Codex's OWN agent loop, so it is locked down
    # on the command line (read-only sandbox, approvals never, every built-in
    # that acts off, ephemeral), which wins over the user's config.toml; the
    # user's MCP servers are switched off per call (`_codex_call_argv`).
    from .codex_native import protocol as codex_protocol

    return ["exec", "--skip-git-repo-check", *codex_protocol.exec_lockdown_argv(), "-"]


class CodexSettingsUnreadable(ProviderError):
    """Codex's settings file could not be read, so the extensions (MCP
    servers) it names cannot be switched off for a ``codex exec`` run: the
    run is REFUSED, by name, before Codex starts (never run unchecked). Not
    transient, never moved to another provider (``no_failover``): it is a
    fact about this PC's Codex, and moving the conversation elsewhere is the
    user's decision."""

    no_failover = True

    def __init__(self, path: Path, why: str) -> None:
        super().__init__(
            f"codex-cli: Iron Jarvis could not read Codex's settings file ({path}: {why}), "
            "so it cannot make sure the extensions named there stay switched off. "
            "Nothing was sent to Codex. Fix or remove that file, then try again.",
            transient=False,
        )


def _codex_home_of(env: "dict[str, str] | None") -> Path:
    """The Codex home a run with child environment ``env`` uses (None = this
    app's own environment): ``CODEX_HOME`` when set, else ``~/.codex``
    (Codex's own rule; an Iron-Proxy account sets or unsets it on the env)."""
    from .. import codex_models

    source = env if env is not None else os.environ
    override = (source.get("CODEX_HOME") or "").strip()
    return Path(override) if override else codex_models.cli_default_home()


def _codex_mcp_servers(env: "dict[str, str] | None") -> list[str]:
    """The MCP server names in the run's ``config.toml`` (none without the
    file). BLOCKING. Raises :class:`CodexSettingsUnreadable` when the file is
    there but cannot be read or parsed (Codex itself refuses such a file)."""
    import tomllib

    from .. import codex_models

    path = _codex_home_of(env) / codex_models.CONFIG_FILE
    try:
        if not path.exists():
            return []
        if path.stat().st_size > codex_models.MAX_CONFIG_BYTES:
            raise CodexSettingsUnreadable(path, "the file is too large to check")
        text = path.read_text(encoding="utf-8-sig")
    except CodexSettingsUnreadable:
        raise
    except (OSError, UnicodeDecodeError):
        raise CodexSettingsUnreadable(path, "it could not be opened") from None
    try:
        cfg = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        # tomllib's words name a line and column, never the file's contents.
        raise CodexSettingsUnreadable(path, f"it has a mistake: {exc}") from None
    servers = cfg.get("mcp_servers")
    if servers is None:
        return []
    if not isinstance(servers, dict):
        raise CodexSettingsUnreadable(path, "its list of extensions is not in the shape Codex reads")
    return [str(name) for name in servers]


class CodexTextModeRefused(ProviderError):
    """A ``codex exec`` run that could not be locked down (a Codex too old
    for the flags, or one that keeps an extension on): refused BY NAME,
    nothing run. Not transient, never moved to another provider."""

    no_failover = True

    def __init__(self, words: str) -> None:
        super().__init__(words, transient=False)


def _codex_failure_refusal(err: str, out: str) -> "Exception | None":
    from .codex_native import protocol as codex_protocol

    words = codex_protocol.exec_too_old(err, out)
    return CodexTextModeRefused(words) if words else None


#: The bound on one ``codex mcp list --json`` check (it starts no server).
_MCP_LIST_TIMEOUT_S = 20.0
#: A check's answer is kept this long for the same binary, home and settings
#: file (other settings layers can change without touching the file).
_MCP_CHECK_TTL_S = 600.0
_MCP_CHECKS: dict[tuple, tuple[float, str, Any]] = {}
_MCP_CHECKS_LOCK = threading.Lock()
#: :func:`_mcp_list_json`'s answer for a check that ran out of time.
_TIMED_OUT = object()


def _mcp_list_json(exe: str, env: "dict[str, str] | None", overrides: list[str]) -> Any:
    """BLOCKING, bounded: ``codex [overrides] mcp list --json`` through
    ``core/procs`` with the run's own environment, from the same empty
    folder. The rows, None when this Codex cannot answer (an old build with
    no ``--json``, an error, an unknown shape), :data:`_TIMED_OUT` on time."""
    from .codex_native.session import stable_workdir

    try:
        proc = _spawn([exe, *overrides, "mcp", "list", "--json"], env, cwd=stable_workdir())
        code, out, _err = _drain(proc, None, _MCP_LIST_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return _TIMED_OUT
    except OSError:
        return None
    if code != 0:
        return None
    text = out.strip()
    begin, finish = text.find("["), text.rfind("]")
    if begin < 0 or finish < begin:
        return None
    try:
        rows = json.loads(text[begin:finish + 1])
    except ValueError:
        return None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("name"), str)
                                             for r in rows):
        return None
    return rows


def _check_key(exe: str, env: "dict[str, str] | None") -> tuple:
    from .codex_native.session import exe_key

    home = _codex_home_of(env)
    try:
        st = (home / "config.toml").stat()
        stamp: Any = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    return (exe_key(exe), os.path.normcase(str(home)), stamp)


def _codex_mcp_off(exe: str, env: "dict[str, str] | None", probe: bool) -> list[str]:
    """The flags that switch off every MCP server this run's Codex would
    load. With ``probe``: Codex's OWN list (``codex mcp list --json``: every
    settings layer it merges, not only the user's file), then the same list
    asked again WITH the flags, which must read every server ``enabled:
    false`` — else the run is refused by name. A Codex that cannot answer the
    list (an old build): the user's settings file alone, unconfirmed. Kept per
    (binary, home, settings file) for :data:`_MCP_CHECK_TTL_S`."""
    from .codex_native import protocol as codex_protocol

    file_names = _codex_mcp_servers(env)
    if not probe:
        return codex_protocol.exec_mcp_off_argv(file_names)
    key = _check_key(exe, env)
    now = time.monotonic()
    with _MCP_CHECKS_LOCK:
        hit = _MCP_CHECKS.get(key)
    if hit is not None and now - hit[0] < _MCP_CHECK_TTL_S:
        kind, value = hit[1], hit[2]
    else:
        kind, value, keep = _run_mcp_check(exe, env, file_names)
        if keep:
            with _MCP_CHECKS_LOCK:
                _MCP_CHECKS[key] = (now, kind, value)
    if kind == "refuse":
        raise CodexTextModeRefused(value)
    if kind == "ok":
        return list(value)
    return codex_protocol.exec_mcp_off_argv(file_names)  # "file": unconfirmed


def _run_mcp_check(
    exe: str, env: "dict[str, str] | None", file_names: list[str]
) -> tuple[str, Any, bool]:
    """(kind, value, keep): ("ok", flags) | ("refuse", words) | ("file", None)."""
    from .codex_native import protocol as codex_protocol

    listed = _mcp_list_json(exe, env, [])
    if listed is _TIMED_OUT:
        return "file", None, False
    if listed is None:
        return "file", None, True
    names = list(dict.fromkeys([str(r["name"]) for r in listed] + list(file_names)))
    off = codex_protocol.exec_mcp_off_argv(names)
    if not names:
        return "ok", off, True
    again = _mcp_list_json(exe, env, off)
    if again is _TIMED_OUT or again is None:
        # The list answered before, so the flags themselves broke it: this
        # Codex cannot take them, and they cannot be confirmed.
        return "refuse", codex_protocol.exec_mcp_still_on(names[0]), again is None
    still_on = [str(r["name"]) for r in again if r.get("enabled") is not False]
    if still_on:
        return "refuse", codex_protocol.exec_mcp_still_on(still_on[0]), True
    return "ok", off, True


def _codex_call_argv(exe: str, env: "dict[str, str] | None", probe: bool = True) -> list[str]:
    """The per-call part of the ``codex exec`` lock-down (BLOCKING: run off
    the loop): every MCP server this run's Codex would load, switched off by
    name (:func:`_codex_mcp_off`), and ``-C`` the same empty private folder
    the app-server uses."""
    from .codex_native.session import stable_workdir

    return [*_codex_mcp_off(exe, env, probe), "-C", stable_workdir()]


def _codex_parse(stdout: str) -> str:
    """FALLBACK ONLY (--output-last-message is the real channel): strip
    banner/log lines and keep EVERYTHING that remains. This used to keep only
    the LAST blank-line block — a codex build whose stdout ends with a
    footer/next-steps block then returned THAT instead of the answer sitting
    right above it (live-hit 2026-07-20: 'What would you like help with?')."""
    lines = [
        ln for ln in stdout.splitlines()
        if not ln.startswith(("[", "OpenAI Codex", "--------"))
    ]
    return "\n".join(lines).strip()


def _codex_reasoning_argv(level: str) -> list[str]:
    """Codex's spelling of the reasoning level (v1.263.0): a config override
    on the command line — the same key `~/.codex/config.toml` takes."""
    from ..reasoning import ALL_LEVELS, normalize_level

    norm = normalize_level(level)
    if norm not in ALL_LEVELS:
        return []
    return ["-c", f"model_reasoning_effort={norm}"]


def make_codex_cli(*, mcp_probe: bool = False, **kw: Any) -> SubprocessCliAdapter:
    """The text-only ``codex exec`` adapter, locked down (review fix).
    ``mcp_probe``: name the servers to switch off from Codex's OWN list (every
    settings layer, confirmed off before the run) rather than the user's
    settings file alone — the native adapter's fallback, the one production
    caller, turns it on."""
    kw.setdefault("output_last_message_flag", "--output-last-message")
    kw.setdefault("reasoning_argv", _codex_reasoning_argv)

    def call_argv(exe: str, env: "dict[str, str] | None", may_spawn: bool) -> list[str]:
        return _codex_call_argv(exe, env, mcp_probe and may_spawn)

    kw.setdefault("call_argv", call_argv)
    kw.setdefault("failure_refusal", _codex_failure_refusal)
    return SubprocessCliAdapter(
        "codex-cli", "codex", _codex_argv, _codex_parse, **kw
    )


def make_codex_native(**kw: Any) -> LLMAdapter:
    """codex-cli over the user's own ``codex app-server`` (IJ harness phase 2,
    ``codex_native/``): real tool calls, streaming, usage and rate limits. It
    falls back to :func:`make_codex_cli`'s text-only path, said once, when the
    installed Codex lacks the shapes it relies on."""
    from .codex_native.adapter import CodexNativeAdapter

    return CodexNativeAdapter(**kw)


# --- Claude Code (`claude -p`) — the NATIVE stream-json client (v1.300.0) ----
#
# Rebuilt on the design of NousResearch's MIT-licensed claude-subscription-
# directsdk plugin (commit ef73726). The old adapter flattened the whole
# conversation into ONE prompt, emulated tools with a `--json-schema` "reply or
# ONE tool_call" step and a text catalog, never streamed, refused images, sent
# `--model` as a bare alias (dropping `[1m]`) and reported only input/output
# tokens. Now (see `claude_native/`): history is REPLAYED frame by frame,
# tools are NATIVE (an inert MCP inventory + the full schemas through
# CLAUDE_CODE_EXTRA_BODY — parallel calls in one step), text STREAMS, images
# ride the user frame, the model id keeps its `[1m]`, signed thinking is
# carried for verbatim replay, usage carries the cache buckets and the CLI's
# own list-price cost, and an admission relay holds every call to ONE upstream
# request. What stayed: the cancellable tree-kill discipline (v1.287.0), the
# sign-in mapping (v1.234.0), `--max-budget-usd` (v1.295.0) and `--effort`.

#: The smallest ``--max-budget-usd`` the Claude CLI accepts (it refuses
#: lower values); a remaining allowance under this arms no flag.
MIN_BUDGET_USD = 0.05

#: v1.300.0: the OUTER bound on one native claude call. The CLI streams, so
#: the real watchdog is the transport's IDLE timeout (no output for 180 s —
#: reset by every event, as the reference plugin does); this cap exists only so
#: a call that keeps trickling can never run forever. The old 240 s whole-call
#: cap (``_TIMEOUT_S``, still the Codex cap) cut off a long answer that was
#: still streaming. Read at CALL time: tests shrink it.
_CLAUDE_TOTAL_TIMEOUT_S = 3600.0

#: The model ids that mean "the CLI's own default" (used only when the
#: ``claude_models`` catalog is absent; it otherwise decides, and may name the
#: live default row so the relay does not cap it at 200K).
_PLACEHOLDER_MODELS = ("", "subscription", "default", "auto")

#: The effort levels the CLI's ``--effort`` takes (our vocabulary is
#: low/medium/high; anything else is accepted and ignored, never guessed).
_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _claude_model_arg(model: str | None) -> str | None:
    """The ``--model`` argument for an Iron Jarvis model id, or None (send no
    ``--model``: the CLI's own default).

    The mapping lives in ``providers/claude_models.native_model`` (the live
    picker + pinned catalog: which ids have a 1M route, which alias means
    what). It is imported lazily; ONLY when the module or the function is
    absent does a full id pass through unchanged (and a placeholder id send
    nothing). NEVER a bare family alias for a full id — collapsing
    ``claude-sonnet-5`` to ``sonnet`` lost its 1M route. A refusal from the
    catalog (``haiku[1m]``: a 200K model) is the user's error to see, so it is
    raised in its own words, never swallowed into a pass-through.
    """
    m = (model or "").strip()
    try:
        from ..claude_models import native_model
    except ImportError:  # the catalog module is not shipped: pass through
        return None if m.lower() in _PLACEHOLDER_MODELS else m
    try:
        mapped = native_model(m)
    except ValueError as exc:
        raise RuntimeError(f"claude-cli: {exc}") from exc
    return mapped.strip() if isinstance(mapped, str) and mapped.strip() else None


# --------------------------------------------------------------------------- #
# v1.368.0: another account's signed thinking, refused
# --------------------------------------------------------------------------- #
#: Anthropic's words for a thinking BLOCK it will not accept (another
#: account's signature, a block it did not sign): "Invalid `signature` in
#: `thinking` block", "`thinking` or `redacted_thinking` blocks in the latest
#: assistant message cannot be modified", "Invalid `data` in
#: `redacted_thinking` block". NOT any 400 that merely says "thinking" — "`max_tokens`
#: must be greater than `thinking.budget_tokens`", "`temperature` may only be
#: set to 1 when thinking is enabled", "a final `assistant` message must start
#: with a thinking block" are about the request, and sending it again without
#: the earlier thinking would only repeat the refusal and put a false note on
#: the receipt (v1.368.0 review).
_THINKING_REFUSAL = re.compile(
    r"\bsignature\b"
    r"|(?:\b|_)thinking`?\s+blocks?\b[^.]*\bcannot be modified\b"
    r"|\binvalid\b[^.]*(?:\b|_)thinking`?\s+block",
    re.IGNORECASE,
)


def refused_thinking(attempt: Any) -> bool:
    """Did the upstream refuse the request over a THINKING block (a 400 whose
    words name ``signature`` / ``thinking``)? Read off the relay's record of
    the one attempt (``transport.Attempt``)."""
    try:
        return bool(
            getattr(attempt, "relay_used", False)
            and getattr(attempt, "status", None) == 400
            and _THINKING_REFUSAL.search(str(getattr(attempt, "error_text", "") or ""))
        )
    except Exception:  # noqa: BLE001 — unknown is "no"
        return False


def _carrier_has_thinking(block: Any) -> bool:
    from .claude_native import CARRIER

    if not isinstance(block, dict) or block.get("type") != CARRIER:
        return False
    for native in block.get("messages") or []:
        for part in (native.get("content") if isinstance(native, dict) else None) or []:
            if isinstance(part, dict) and part.get("type") in ("thinking", "redacted_thinking"):
                return True
    return False


def carries_thinking(messages: list[LLMMessage]) -> bool:
    """Does any earlier assistant turn ride a native carrier WITH thinking?"""
    return any(
        _carrier_has_thinking(b)
        for m in messages or []
        if getattr(m, "role", "") == "assistant"
        for b in (getattr(m, "raw_blocks", None) or [])
    )


def without_native_blocks(messages: list[LLMMessage]) -> list[LLMMessage]:
    """The conversation with every native carrier dropped: each assistant turn
    is rebuilt from its text + tool calls (``frames`` does that for a turn
    with no carrier), so no other account's signed thinking is sent."""
    from dataclasses import replace

    from .claude_native import CARRIER

    out: list[LLMMessage] = []
    for m in messages or []:
        blocks = getattr(m, "raw_blocks", None) or []
        if m.role == "assistant" and blocks:
            kept = [b for b in blocks if not (isinstance(b, dict) and b.get("type") == CARRIER)]
            out.append(replace(m, raw_blocks=kept))
        else:
            out.append(m)
    return out


def note_thinking_dropped() -> None:
    """Tell the Build turn's account pin (when one is armed) that this call
    was sent again without the earlier thinking — its receipt says so."""
    try:
        from ...iron_proxy.pin import current

        pin = current()
        if pin is not None:
            pin.thinking_dropped = True
    except Exception:  # noqa: BLE001 — a note never breaks a call
        pass


class ClaudeCliAdapter(LLMAdapter):
    """Claude via the inherited `claude` CLI, spoken natively over stream-json:
    replayed history, native tool calls, streaming, images, token + cost
    accounting. Iron Jarvis still executes every tool."""

    provider = "claude-cli"
    #: v1.425.0 (C4): a tool's picture rides inside its ``tool_result``
    #: (``claude_native/frames._tool_result_images``, v1.371.0).
    takes_tool_pictures = True

    def capabilities(self) -> dict[str, Any]:
        # Native tool_use (many per step) AND inline images on the user frame.
        return {"provider": self.provider, "model": self.model, "tool_use": True, "vision": True}

    def __init__(
        self,
        *,
        model: str = "subscription",
        runner: Callable[..., tuple[int, str, str]] | None = None,
        which: Callable[[str], str | None] = _which_cli,
        idle_timeout_s: float | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.model = model
        #: An injected ``runner(argv, stdin) -> (code, stdout, stderr)`` is a
        #: TEST DOUBLE: every frame is handed over at once and its stdout is
        #: replayed through the same acknowledgment/assembly code. None = the
        #: real process (the only production path).
        self._runner = runner
        self._which = which
        self._idle_timeout_s = idle_timeout_s
        #: Tests only: an explicit child environment, which (their rule) skips
        #: the inherited-environment conflict guard. Production passes None.
        self._env = env

    def _native_call(
        self,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        reasoning: str,
        lease: Any = None,
    ):
        from .claude_native import frames as native_frames
        from .claude_native.transport import DEFAULT_IDLE_TIMEOUT_S, NativeCall

        exe = self._which("claude")
        if not exe:
            raise RuntimeError("claude-cli: the 'claude' CLI is not installed/on PATH")
        manifest, native_tools, names = native_frames.build_tools(tools or [])
        prompt, frames = native_frames.history_frames(system, messages, names)
        effort = reasoning if reasoning in _EFFORTS else ""
        # v1.295.0 (the job card): what is LEFT of a custom agent's monthly
        # dollar allowance caps ONE invocation — only when armed and at or
        # above the CLI's floor; 0 means "no ceiling", never "spend nothing".
        budget = run_budget()
        return NativeCall(
            exe=exe,
            model_arg=_claude_model_arg(self.model),
            system=prompt,
            frames=frames,
            manifest=manifest,
            body=native_frames.request_body(native_tools, effort=effort),
            names=names,
            effort=effort,
            budget_usd=budget if budget >= MIN_BUDGET_USD else 0.0,
            idle_timeout_s=self._idle_timeout_s or DEFAULT_IDLE_TIMEOUT_S,
            # Read at CALL time: tests shrink the module cap.
            total_timeout_s=_CLAUDE_TOTAL_TIMEOUT_S,
            base_env=self._env,
            # v1.301.0: the Iron-Proxy account (its CLAUDE_CONFIG_DIR), or the
            # default login when None.
            account_env=dict(lease.env_set) if lease is not None else None,
            account_unset=tuple(lease.env_unset) if lease is not None else (),
        )

    async def _frames(
        self, system: str, messages: list[LLMMessage], tools: list[dict[str, Any]], reasoning: str
    ) -> AsyncIterator[dict[str, Any]]:
        from ...iron_proxy import accounts
        from .claude_native import live, transport

        # v1.301.0: the Iron-Proxy account to run as (None = the default login,
        # exactly as before). Blocking HTTP: off the loop.
        lease = await asyncio.to_thread(accounts.lease, self.provider)
        tried: list[str] = []
        dropped = False
        while True:
            # Off the loop: frames copy every image's base64, and the model
            # catalog may read its disk cache on first use.
            call = await asyncio.to_thread(
                self._native_call, system, messages, tools, reasoning, lease
            )
            attempt = transport.Attempt()
            started = time.monotonic()
            # v1.427.0 (D4): inside an open turn scope (a coding reply with a
            # finish check) ONE `claude` serves the reply's steps — a call that
            # is exactly the kept process's next step continues it; anything
            # else replays to a new one (`claude_native/live.py`). Everywhere
            # else (plain chat, agents, schedules, a test runner, a budget
            # ceiling) `live.applies` is False and this is byte for byte today's
            # one-process-per-call path.
            if live.applies(call, self._runner):
                agen = live.run(call, attempt=attempt)
            else:
                agen = transport.run(call, runner=self._runner, attempt=attempt)
            try:
                try:
                    async for frame in agen:
                        if frame.get("type") == "final":
                            response = frame["response"]
                            if dropped:
                                response.extra["thinking_dropped"] = True
                            if lease is not None:
                                # v1.368.0: with what Anthropic said about the
                                # account (the relay's ratelimit headers).
                                await accounts.report_success_async(
                                    lease, response.usage,
                                    int((time.monotonic() - started) * 1000),
                                    call.model_arg or self.model,
                                    headers=response.extra.get("ratelimit_headers"),
                                )
                        yield frame
                    return
                except Exception as exc:
                    if not dropped and not attempt.emitted and refused_thinking(attempt) \
                            and carries_thinking(messages):
                        # v1.368.0: ANOTHER account's signed thinking (a
                        # conversation that moved between Claude accounts) is
                        # refused by this one. Sent again ONCE without the
                        # earlier replies' native blocks (rebuilt as plain
                        # text + tool calls), and the receipt says so.
                        dropped = True
                        messages = without_native_blocks(messages)
                        note_thinking_dropped()
                        log.info("claude-cli: the account refused earlier thinking; sent again without it")
                        continue
                    if lease is None:
                        raise
                    # A limit before any text: report it and run as the next
                    # account. After text: report it, then raise as before.
                    lease = await accounts.retry_lease(
                        lease, exc, attempt.limit_report(), tried, retry_ok=not attempt.emitted
                    )
            finally:
                # Walking away from the stream (Stop, a closed tab, an error in the
                # consumer) must kill the process — aclose() runs the teardown.
                await agen.aclose()

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted-ignored (subscription CLI).
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        final: LLMResponse | None = None
        agen = self._frames(system, messages, tools, reasoning)
        try:
            async for frame in agen:
                if frame.get("type") == "final":
                    final = frame["response"]
        finally:
            await agen.aclose()
        if final is None:  # pragma: no cover — the transport always ends in final or raises
            raise RuntimeError("claude-cli: the CLI ended without an answer")
        return final

    async def stream(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """Text deltas LIVE as the CLI streams them, then ``final`` — the same
        LLMResponse :meth:`complete` returns for the same run."""
        agen = self._frames(system, messages, tools, reasoning)
        try:
            async for frame in agen:
                yield frame
        finally:
            await agen.aclose()


def make_claude_cli(**kw: Any) -> ClaudeCliAdapter:
    return ClaudeCliAdapter(**kw)
