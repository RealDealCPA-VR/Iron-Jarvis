"""OpenCode CLI as a provider — LOCAL MODELS ONLY.

Drives ``opencode run --format json`` headlessly and parses its JSONL event
stream back into an :class:`LLMResponse`.

The hard rule this adapter exists to enforce: **it refuses any model that is
not on the allowed-local list**, before spawning anything. OpenCode can reach
paid remote models (its hosted tier, or a passthrough alias on your own proxy),
and the user asked for local only — so an unrecognised model is an honest error,
never a "well, it probably works" call that quietly bills them. See
``providers/opencode.py`` for how locality is decided.

OPENCODE'S OWN TOOLS ARE OFF (v1.424.0, audit D5). ``opencode run`` keeps
every tool of OpenCode's on, and OpenCode's own default runs every one of them
without asking (``"*": "allow"``; an ``ask`` in ``opencode run`` is auto-
rejected, an ``allow`` just runs). As the model behind a CHAT turn or an agent
run that meant OpenCode could edit files and run commands Iron Jarvis never
saw: no card, no ledger row, no Undo. Here Iron Jarvis carries out every tool
itself (the router's prompted-tools wrap) or the turn is text-only, so the
call runs with EVERY OpenCode tool denied — and a tool OpenCode denies with
the pattern ``*`` is REMOVED from what the model is offered (measured, below).

MEASURED on this PC with the installed opencode 1.18.18, in scratch config /
data folders (``XDG_CONFIG_HOME`` and friends), with ``opencode debug agent
<name>`` (the agent's resolved rules and the tools it offers — no model call)
and ``opencode run --agent <name> -m nonexistent/none`` (whether ``run`` takes
the agent — no model call). Recorded in
``tests/fixtures/opencode_text_only_v14240.json``:

* ``OPENCODE_PERMISSION`` (JSON) is merged OVER the config's ``permission``
  (``hosted/opencode``'s merge model: a key the user already has keeps its
  PLACE, a new key is appended, the last matching rule wins). ``{"*":
  "deny"}`` alone LOST to a user's ``"*": "allow"`` followed by ``"bash":
  "allow"`` (bash stayed offered). So every key of the user's own global
  rules is named ``deny`` too (:func:`text_only_setup`, through
  ``hosted.opencode.user_rules``, the Code view's reader — the user's files
  are only ever read).
* An AGENT's own ``permission`` in the user's config is placed AFTER the
  config's (and the environment's) rules: ``agent.build.permission.bash =
  "allow"`` beat every deny above. So the call runs as an agent of Iron
  Jarvis's OWN, defined for that process only in ``OPENCODE_CONFIG_CONTENT``
  (merged into an inline config of the user's, never replacing it) and named
  with ``--agent``: its own all-``deny`` permission is the LAST rule for every
  tool. The name is FRESH per call (``iron-jarvis-text-<hex>``): a user agent
  of the same name (a ``.md`` agent file is merged BEFORE the inline config,
  in place) would put its own rules around ours.
* ``opencode run --agent <name>`` with an agent it cannot find prints
  ``agent "<name>" not found. Falling back to default agent`` on stderr and
  runs the user's default agent (tools on). v1.424.0 review: MEASURED with a
  stand-in model server (``tests/test_opencode_text_only_review_v14240.py``)
  — a user's ``agent.build.permission.bash = "allow"`` then RAN a bash call
  before any after-the-run check could see it. So the inline config also
  names Iron Jarvis's agent as ``default_agent``: OpenCode's own default-agent
  lookup THROWS when that agent is missing or a subagent (read from the
  1.18.18 program, and measured), so a fallback ends in an error before any
  model request — the user's own agent never runs. The warning, and any
  ``tool_use`` event that RAN, still makes a reply an honest ERROR here
  (:func:`fell_back`, :func:`tools_run`) — the last line, never the first.
* A call of a tool OpenCode does not offer is answered by OpenCode itself and
  runs NOTHING: a ``tool_use`` event with ``status: "error"`` and the AI
  SDK's ``Model tried to call unavailable tool …`` (measured). Such a refused
  call is not a tool that ran (:data:`REFUSED_CALL_ERRORS`).
* A reply OpenCode's model stopped at its OUTPUT limit ends in a
  ``step_finish`` whose ``reason`` is ``"length"`` (measured): it is
  ``finish_reason="max_tokens"`` here (:func:`finish_of`), so the chat offers
  Continue instead of showing half an answer as finished (v1.323.0).
* ``opencode run`` adds session rules after the agent's (``question``,
  ``plan_enter``, ``plan_exit``: all deny) and nothing that allows.

Build's Code view (``hosted/opencode``) is the OTHER way round on purpose —
the user picked the real tool there — and none of this reaches it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
from typing import Any, Callable

_OPENCODE_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|secret|auth)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _scrub_cli_detail(text: str, *, limit: int = 400) -> str:
    """Mask API keys, Bearer tokens, and URL query credentials in CLI stderr/
    stdout snippets before raising (C22-B10)."""
    raw = str(text or "").strip()[:2000]
    try:
        from ...detections.redact import mask as _redact_mask

        cleaned = str(_redact_mask(raw))
    except Exception:  # noqa: BLE001
        cleaned = ""
    cleaned = _OPENCODE_QUERY_SECRET_RE.sub(r"\1***", cleaned)
    return cleaned[:limit]

from .base import LLMAdapter, LLMMessage, LLMResponse, ProviderError
from .subprocess_cli import _run as _cli_run, run_cli

log = logging.getLogger(__name__)

#: OpenCode boots a server and may run a tool loop; give it room but never hang.
_TIMEOUT_S = 300.0

#: v1.424.0 (D5): OpenCode's own tools, every one named ``deny`` beside
#: ``"*"`` (the Code view's two lists, plus the tools ``opencode debug agent
#: build`` listed on 1.18.18 — ``write``, ``question`` — and the edit family's
#: other names and the plan switches). ``"*"`` already covers them; naming
#: each keeps a tool denied even where a rule of the user's sits after ``"*"``.
_EXTRA_TOOLS: tuple[str, ...] = (
    "write", "patch", "apply_patch", "multiedit", "question", "plan_enter", "plan_exit",
)

#: The agent each call runs as: Iron Jarvis's own, defined only in that
#: process's ``OPENCODE_CONFIG_CONTENT`` (``iron-jarvis-text-<8 hex>``).
AGENT_PREFIX = "iron-jarvis-text-"


def _agent_name() -> str:
    """A fresh agent name for one call (a seam: the fixture's regeneration
    fixes it)."""
    return AGENT_PREFIX + secrets.token_hex(4)


class TextOnlyRefused(RuntimeError):
    """Iron Jarvis could not make sure OpenCode's own tools are off for this
    call, so OpenCode was not started (fail closed)."""


def builtin_tools() -> tuple[str, ...]:
    """Every OpenCode tool Iron Jarvis knows by name (the Code view's lists +
    :data:`_EXTRA_TOOLS`), each once, in a stable order."""
    from ...hosted.opencode import ACTING_TOOLS, READ_ONLY_TOOLS

    return tuple(dict.fromkeys(READ_ONLY_TOOLS + ACTING_TOOLS + _EXTRA_TOOLS))


def deny_all(rules: dict[str, Any] | str, keys: Any = ()) -> dict[str, str]:
    """``{"*": "deny"}`` + every built-in tool + every key of the user's own
    rules (``rules``: ``hosted.opencode.user_rules``' answer — a whole-config
    string rule names no key) + ``keys`` (:func:`_rule_keys`), each ``deny``.
    Pure."""
    out: dict[str, str] = {"*": "deny"}
    for name in builtin_tools():
        out[name] = "deny"
    if isinstance(rules, dict):
        for key in rules:
            out[str(key)] = "deny"
    for key in keys or ():
        out[str(key)] = "deny"
    return out


def _rule_keys(folder: str, env: dict[str, str]) -> list[str]:
    """BLOCKING (read-only): every permission KEY any source of the user's
    names — each config file, ``OPENCODE_CONFIG_CONTENT``, an
    ``OPENCODE_PERMISSION`` already set, and the legacy ``tools`` map
    (v1.424.0 review). ``user_rules`` answers a single string once ANY source
    holds a whole-config rule (``"permission": "allow"``) and so names none of
    the OTHER sources' keys — a later ``"github_*": "allow"`` beside a
    ``"*"`` would then keep its place after the ``"*"`` deny. Never raises."""
    from ...hosted import opencode as hosted

    keys: list[str] = []

    def add(perm: Any) -> None:
        if isinstance(perm, dict):
            for key in perm:
                if str(key) not in keys:
                    keys.append(str(key))

    sources: list[Any] = []
    try:
        for path in hosted.config_files(folder, env):
            sources.append(hosted._read_json(path))
    except Exception:  # noqa: BLE001 — a key we cannot read is not one we name
        pass
    raw = str(env.get("OPENCODE_CONFIG_CONTENT") or "").strip()
    if raw:
        try:
            sources.append(json.loads(raw))
        except ValueError:
            pass
    for data in sources:
        if isinstance(data, dict):
            if isinstance(data.get("tools"), dict):
                add(hosted.legacy_tool_rules(data["tools"]))
            add(data.get("permission"))
    raw = str(env.get("OPENCODE_PERMISSION") or "").strip()
    if raw:
        try:
            add(json.loads(raw))
        except ValueError:
            pass
    return keys


def text_only_setup(environ: dict[str, str], folder: str) -> tuple[dict[str, str], str]:
    """BLOCKING (reads the user's OpenCode config files, read-only): ``(the
    child's environment, the agent to run as)`` for an ``opencode run`` whose
    own tools are ALL off (see the module docstring). ``folder`` is the
    folder OpenCode will run in (its project config files count too).

    Raises :class:`TextOnlyRefused` when the user's own
    ``OPENCODE_CONFIG_CONTENT`` is not a JSON object with an ``agent`` object
    (Iron Jarvis would have to drop it to add its agent): nothing starts."""
    from ...hosted.opencode import user_rules
    from ..claude_models import scrub_daemon_env

    env = scrub_daemon_env(environ)
    deny = deny_all(user_rules(folder, env), _rule_keys(folder, env))
    name = _agent_name()
    raw = str(env.get("OPENCODE_CONFIG_CONTENT") or "").strip()
    content: Any = {}
    if raw:
        try:
            content = json.loads(raw)
        except ValueError:
            content = None
    agents = content.get("agent", {}) if isinstance(content, dict) else None
    if not isinstance(content, dict) or not isinstance(agents, dict):
        raise TextOnlyRefused(
            "opencode-cli: your OPENCODE_CONFIG_CONTENT setting is not a config "
            "Iron Jarvis can add to, so it cannot make sure OpenCode's own tools "
            "stay off — OpenCode was not started. Fix or remove that setting."
        )
    agents = dict(agents)
    agents[name] = {
        "mode": "primary",
        "description": "Iron Jarvis: answer in text; Iron Jarvis runs every tool itself.",
        "permission": dict(deny),
    }
    content = dict(content)
    content["agent"] = agents
    # v1.424.0 review: should `--agent` ever not find this agent, OpenCode's
    # fallback is its DEFAULT agent — named here as this one, so the lookup
    # throws ("default agent … not found") before any model request instead
    # of running the user's own agent with its own allows (measured). It
    # replaces a ``default_agent`` of the user's for this one process only.
    content["default_agent"] = name
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(content, separators=(",", ":"))
    # One OPENCODE_PERMISSION: an object of the user's own already there is
    # read by `user_rules` (its keys are denied above) and replaced — every
    # rule here says deny, so nothing of theirs is loosened.
    env["OPENCODE_PERMISSION"] = json.dumps(deny, separators=(",", ":"))
    return env, name


def fell_back(out: str, err: str, agent: str) -> bool:
    """Did ``opencode run`` refuse Iron Jarvis's agent and fall back to the
    user's default one (its own tools on)? Its own warning: ``agent "<name>"
    not found. Falling back to default agent`` (or "is a subagent")."""
    needle = f'agent "{agent}"'
    return needle in (err or "") or needle in (out or "")


#: v1.424.0 review: how OpenCode 1.18.18 words a tool call it REFUSED before
#: running anything (the start of a ``tool_use`` event's ``state.error`` when
#: its ``status`` is ``"error"``). The first is the AI SDK's answer to a call
#: of a tool the model was not offered — MEASURED with Iron Jarvis's agent (no
#: tool offered) and a stand-in model that called ``bash`` anyway; the other
#: two are OpenCode's permission refusals (a deny rule; an ``ask`` that
#: ``opencode run`` rejects), read from the program. Each is raised before
#: the tool does anything.
REFUSED_CALL_ERRORS: tuple[str, ...] = (
    "Model tried to call unavailable tool",
    "The user has specified a rule which prevents you from using this specific tool call",
    "The user rejected permission to use this specific tool call",
)


def _refused(part: dict[str, Any]) -> bool:
    """Did OpenCode refuse this call before it ran (see
    :data:`REFUSED_CALL_ERRORS`)? Anything else — completed, running, an
    error of another kind — counts as RAN (fail closed)."""
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    if state.get("status") != "error":
        return False
    error = str(state.get("error") or "").lstrip()
    return any(error.startswith(words) for words in REFUSED_CALL_ERRORS)


def tools_run(stdout: str) -> list[str]:
    """The OpenCode tools a reply's JSON event stream says RAN (``tool_use``
    events), each once. ``invalid`` — OpenCode's answer to a call of a tool
    it does not offer — ran nothing and is left out, and so (v1.424.0 review)
    is any call OpenCode REFUSED before running it (:func:`_refused`): saying
    "OpenCode ran its own tools" about a call that ran nothing would be a
    false claim, and would throw the answer away."""
    names: list[str] = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        if not isinstance(evt, dict) or evt.get("type") != "tool_use":
            continue
        part = evt.get("part") if isinstance(evt.get("part"), dict) else {}
        if _refused(part):
            continue
        name = str(part.get("tool") or "?").strip() or "?"
        if name != "invalid" and name not in names:
            names.append(name)
    return names


def finish_of(stdout: str) -> str:
    """``"max_tokens"`` when the reply's LAST ``step_finish`` says OpenCode's
    model stopped at its output limit (``reason: "length"`` — the AI SDK's
    word, measured), else ``"stop"`` (v1.424.0 review). Never raises."""
    reason = ""
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        if not isinstance(evt, dict) or evt.get("type") != "step_finish":
            continue
        part = evt.get("part") if isinstance(evt.get("part"), dict) else {}
        reason = str(part.get("reason") or "")
    return "max_tokens" if reason == "length" else "stop"


def _run(
    argv: list[str], stdin: str | None = None, timeout: float = _TIMEOUT_S
) -> tuple[int, str, str]:
    """Blocking run with a REAL bound — the shared CLI runner (chat-01)."""
    return _cli_run(argv, stdin, timeout)


def _flatten(system: str, messages: list[LLMMessage]) -> str:
    """One prompt string — ``opencode run`` takes a single message."""
    parts: list[str] = []
    if system.strip():
        parts.append(system.strip())
    for m in messages:
        role = (getattr(m, "role", "") or "user").upper()
        content = (getattr(m, "content", "") or "").strip()
        if content:
            parts.append(f"{role}: {content}")
    return "\n\n".join(parts)


def parse_events(stdout: str) -> tuple[str, dict[str, int]]:
    """``(text, usage)`` from OpenCode's JSONL event stream.

    Text arrives as ``{"type":"text", "part":{"type":"text","text":...}}``
    events (several per reply); ``step_finish`` carries the token counts. A
    line that isn't JSON is skipped rather than poisoning the reply.
    """
    chunks: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    for line in stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        part = evt.get("part") or {}
        if evt.get("type") == "text" and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str):
                chunks.append(text)
        elif evt.get("type") == "step_finish":
            tokens = part.get("tokens") or {}
            try:
                usage["input_tokens"] += int(tokens.get("input") or 0)
                usage["output_tokens"] += int(tokens.get("output") or 0)
            except (TypeError, ValueError):
                pass
    return "".join(chunks).strip(), usage


class OpencodeCliAdapter(LLMAdapter):
    """Text-only provider backed by the local ``opencode`` CLI."""

    provider = "opencode-cli"

    def capabilities(self) -> dict[str, Any]:
        # OpenCode runs its OWN tool loop internally and hands back final text;
        # it never returns structured tool_calls to us. Declaring tool_use here
        # would let the router send it agent work that then stalls on an empty
        # tool-call list — the same trap the fleet adapter guards against.
        return {
            "provider": self.provider,
            "model": self.model,
            "tool_use": False,
            "vision": False,
        }

    def __init__(
        self,
        model: str = "",
        *,
        allowed: Callable[[], list[str]] | None = None,
        runner: Callable[..., tuple[int, str, str]] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self.model = model or ""
        self._allowed = allowed or (lambda: [])
        #: An injected ``runner(argv, stdin)`` (test doubles) keeps the plain
        #: to_thread path; None = the real, cancel-killable `run_cli` (chat-01).
        self._runner = runner
        self._which = which

    def _resolve_model(self) -> str:
        """The model to run, or raise an honest refusal.

        With no model requested we fall back to the FIRST allowed local model
        rather than OpenCode's configured default — that default may well be a
        paid one (the user's is ``spark/fleet``, but it could equally be
        ``spark/frontier``), and silently honouring it would break the promise
        this provider is built on.
        """
        allowed = list(self._allowed())
        if not allowed:
            raise RuntimeError(
                "opencode-cli: no LOCAL models are available. Point an OpenCode "
                "provider at a server on your own network (or set "
                "opencode_local_models) — remote/hosted OpenCode models are "
                "deliberately not offered here."
            )
        if not self.model:
            return allowed[0]
        if self.model not in allowed:
            raise RuntimeError(
                f"opencode-cli: refusing {self.model!r} — it is not one of your "
                f"local models ({', '.join(allowed)}). This provider is "
                "restricted to models served by your own hardware."
            )
        return self.model

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted so callers can pass them
        # uniformly across adapters; IGNORED — the CLI owns its own harness,
        # not part of the openai-compat guided-decoding family this wave.
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        from ..opencode import binary

        model = await asyncio.to_thread(self._resolve_model)  # refuses BEFORE anything is spawned
        exe = await asyncio.to_thread(binary, self._which)
        if not exe:
            raise RuntimeError("opencode-cli: the 'opencode' CLI is not installed/on PATH")
        prompt = _flatten(system, messages)
        if not prompt.strip():
            raise RuntimeError("opencode-cli: nothing to send")
        # The prompt rides STDIN, never argv: Windows caps a command line at
        # 32,767 chars (8,191 when the CLI resolves to an npm .cmd shim, which
        # spawns through cmd.exe), and one extracted PDF plus the identity/skills
        # system prompt clears that easily — the request then dies before the CLI
        # starts (raw OSError WinError 206, or "The command line is too long").
        # Same live-hit that moved the codex/claude adapters to stdin on
        # 2026-07-20; `opencode run` with no positional message reads its prompt
        # from piped stdin.
        # v1.424.0 (D5): OpenCode's own tools OFF — its permission rules and an
        # agent of Iron Jarvis's own, built from the user's config (read-only,
        # off the loop) for the folder the CLI runs in (it inherits ours).
        from ..claude_models import scrub_daemon_env

        env, agent = await asyncio.to_thread(text_only_setup, scrub_daemon_env(), os.getcwd())
        argv = [exe, "run", "--format", "json", "--agent", agent, "-m", model]
        try:
            if self._runner is not None:
                code, out, err = await asyncio.to_thread(
                    lambda: self._runner(argv, prompt, env=env)
                )
            else:
                # Stop / a closed tab kills the CLI tree, not just the await.
                code, out, err = await run_cli(argv, prompt, timeout=_TIMEOUT_S, env=env)
        except subprocess.TimeoutExpired as exc:
            timed_out = ProviderError(
                f"opencode-cli: CLI timed out after {_TIMEOUT_S:.0f}s", transient=True
            )
            # v1.358.0 (integrate): typed like the Claude transport's timeout,
            # so chat says "OpenCode didn't answer in time".
            timed_out.kind = "timeout"  # type: ignore[attr-defined]
            timed_out.failed_provider = "opencode-cli"  # type: ignore[attr-defined]
            raise timed_out from exc
        # v1.424.0 (D5): checked BEFORE the exit code — a run that fell back to
        # the user's own agent, or that ran a tool of OpenCode's, is said as
        # that whatever else went wrong. Its answer is never passed on.
        if fell_back(out, err, agent):
            raise RuntimeError(
                "opencode-cli: OpenCode did not take the tool-free setup Iron Jarvis "
                "gives it and ran your default agent instead, so its answer was not "
                "used (OpenCode's own tools may have run)."
            )
        ran = tools_run(out)
        if ran:
            raise RuntimeError(
                "opencode-cli: OpenCode ran its own tools ("
                + ", ".join(ran[:8])
                + ") outside Iron Jarvis, so its answer was not used."
            )
        if code != 0:
            detail = _scrub_cli_detail(err or out, limit=400)
            raise RuntimeError(f"opencode-cli: CLI exited {code}: {detail}")
        text, usage = parse_events(out)
        if not text:
            raise RuntimeError("opencode-cli: CLI returned no output")
        # v1.424.0 review: a reply cut at OpenCode's output limit says so.
        return LLMResponse(text=text, tool_calls=[], usage=usage, finish_reason=finish_of(out))


def make_opencode_cli(**kw: Any) -> OpencodeCliAdapter:
    return OpencodeCliAdapter(**kw)
