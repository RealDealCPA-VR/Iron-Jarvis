"""What each chat lane SENDS a model, for every kind of turn (the
intelligence plan, release 12).

Both real lanes (``chat_turn.run_chat_turn``, the POST lane, and
``chat_stream.stream_chat_turn``, the stream lane) are driven with the same
turn; only the model is a stand-in, on the router's ``complete`` and
``stream``, recording every call exactly as it was sent: the system prompt,
the tool definitions (as JSON), every message (role, content, name, tool
call id, tool calls, ``stable_chars``) and the routing hints. The date is an
injected clock. Nothing here sleeps or reaches a real model or port.

:func:`capture` runs a list of :data:`KINDS` and returns, per
``"<lane>:<kind>"``, the calls with the run's folders replaced by
placeholders. ``tests/test_intel_12_prompt_goldens.py`` compares that with
the goldens captured from the code BEFORE the one builder existed;
``tests/test_intel_12_one_builder.py`` compares the two lanes with each other.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult

LANES = ("post", "stream")
WHO = ("anthropic", "claude-sonnet-4-5")
LOCAL = ("ollama", "qwen3:8b")
#: The injected clock: a fixed day far from any real run (``core/today``).
DAY = datetime(2031, 2, 3, 9, 30)
#: Every place a prompt may read the user's own folders or settings from:
#: each points into the run's own folder, so nothing of the PC that runs the
#: test (its skills, its Claude Code or Codex settings, its profile) can
#: reach a golden.
_USER_ENV = (
    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GROK_HOME", "GEMINI_HOME", "OPENCODE_CONFIG_DIR",
    "IRONJARVIS_OPENCODE_CONFIG_DIR", "IRON_PROXY_DATA_DIR",
)


class Model:
    """A scripted model: a move is a list of ToolCalls or a text; past the
    script, and on a call sent no tools, it answers "Done."."""

    def __init__(self, moves: list, who: tuple[str, str]) -> None:
        self.moves = list(moves)
        self.calls: list[dict[str, Any]] = []
        self.who = who

    def _next(self, system, messages, tools, kw) -> LLMResponse:
        self.calls.append({
            "system": system,
            "specs": [json.dumps(t, sort_keys=True, default=str) for t in (tools or [])],
            "messages": [
                {
                    "role": m.role, "content": m.content, "name": getattr(m, "name", None),
                    "tool_call_id": getattr(m, "tool_call_id", None),
                    "tool_calls": [[c.id, c.name, c.arguments] for c in (getattr(m, "tool_calls", None) or [])],
                    "stable_chars": int(getattr(m, "stable_chars", 0) or 0),
                    "images": len(getattr(m, "images", None) or []),
                }
                for m in messages
            ],
            "task_class": str(kw.get("task_class") or ""),
        })
        move = self.moves.pop(0) if (self.moves and tools) else "Done."
        usage = {"input_tokens": 3, "output_tokens": 1}
        if isinstance(move, str):
            return LLMResponse(text=move, usage=usage)
        return LLMResponse(text="", tool_calls=list(move), usage=usage)

    async def stream(self, *, provider=None, model=None, system="", messages=(), tools=None, **kw):
        resp = self._next(system, messages, tools, kw)
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp, "provider": self.who[0], "model": self.who[1]}

    async def complete(self, *, provider=None, model=None, system="", messages=(), tools=None, **kw):
        return RouteResult(self._next(system, messages, tools, kw), self.who[0], self.who[1])


def _frames(chunks: list[str]) -> list[tuple[str, dict]]:
    out = []
    for chunk in chunks:
        for block in chunk.split("\n\n"):
            event, data = "", []
            for line in block.splitlines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
            if event:
                out.append((event, json.loads("".join(data)) if data else {}))
    return out


# --------------------------------------------------------------------------- #
# The world a turn runs in
# --------------------------------------------------------------------------- #
class World(SimpleNamespace):
    platform: Any
    home: Path
    ws: Path
    tmp: Path


def _browser(world: World) -> None:
    """A paired browser, connected, with one tab open (no round trip)."""
    world.platform.browser = SimpleNamespace(
        connected=True,
        backend=SimpleNamespace(active_tab={"title": "Quarterly report - Docs", "url": "https://docs.example.org/q3"}),
        access=lambda: "interactive",
    )


def _skill(world: World) -> None:
    skill = world.home / "skills" / "planted" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(
        "---\nname: planted\ndescription: a planted skill\n---\nStep one: read the request. "
        "Step two: answer in three bullet points. $ARGUMENTS\n",
        encoding="utf-8",
        newline="\n",
    )
    world.platform.skills.repopulate(world.platform.config.home)


def _project_rules(world: World) -> None:
    (world.ws / "AGENTS.md").write_text("Use tabs. Never touch vendor/.\n", encoding="utf-8", newline="\n")
    (world.ws / "CLAUDE.md").write_text("Run the tests before you finish.\n", encoding="utf-8", newline="\n")


def _project(world: World) -> None:
    """A project (the Projects page) bound to the folder, with instructions
    and a brief; the folder carries its own AGENTS.md / CLAUDE.md."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import Project

    _project_rules(world)
    with session_scope(world.platform.engine) as db:
        db.add(Project(id="project-r12", name="Bakery books", root=str(world.ws),
                       brief="The bakery's monthly books.", instructions="Answer in plain words."))
        db.commit()


def _text_only(world: World) -> None:
    """A provider whose model cannot call tools, picked by name."""
    from iron_jarvis.providers.adapters.mock import MockLLMAdapter

    class _Words(MockLLMAdapter):
        provider = "wordsonly"

        def capabilities(self):  # noqa: D401
            return {**super().capabilities(), "tool_use": False}

    world.platform.providers.register("wordsonly", lambda model=None: _Words())


def _lookup_on(world: World) -> None:
    cfg = world.platform.config
    cfg.capability_search = cfg.capability_look_first = cfg.capability_route = True


def _attach(world: World) -> None:
    uploads = world.home / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / "ledger.txt").write_text("ZQXFILEMARK first line\nsecond line of the ledger\n" * 5, encoding="utf-8", newline="\n")


def _profile(world: World) -> None:
    """Who Iron Jarvis works for: the identity spine leads every prompt."""
    from iron_jarvis.profile import ProfileStore

    ProfileStore(world.platform.engine).save({"about": "I keep the books for a bakery."})


def _history(*texts: str) -> list[dict[str, str]]:
    out = []
    for i, text in enumerate(texts):
        out.append({"role": "user" if i % 2 == 0 else "assistant", "content": text})
    return out


#: Every kind of turn whose request must not change for a model that is not
#: measured as holding little. ``lanes`` defaults to both. ``call`` are the
#: lane's keyword arguments; ``stream_only`` ones go to the stream lane alone.
KINDS: dict[str, dict[str, Any]] = {
    "plain_demo": {"text": "what is a closure in python?", "who": None},
    "plain": {"text": "what is a closure in python?"},
    "follow_up": {
        "history": _history("hello there, good morning", "Good morning! How can I help?",
                            "what is a closure in python?", "A function that keeps its scope.",
                            "and a generator?"),
        "body": {"thread_id": "t-follow"},
    },
    "auto_readers": {
        "text": "list the files in this folder and read a.py", "body": {"auto_tools": True}, "workspace": True,
    },
    "armed_read": {
        "text": "fix the bug in a.py", "body": {"tools": ["read_file"]}, "workspace": True,
        "moves": lambda: [[ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})]],
    },
    "skill": {"text": "plan my week", "body": {"skill": "planted"}, "setup": [_skill]},
    "attachment": {"text": "summarize the attached file please", "body": {"attachments": ["ledger.txt"]},
                   "setup": [_attach]},
    "local_only": {"text": "what is a closure in python?", "who": LOCAL, "body": {"local_only": True}},
    "local_model": {"text": "list the files in this folder", "who": LOCAL, "body": {"auto_tools": True},
                    "workspace": True},
    "project_folder": {"text": "what are the rules here?", "workspace": True, "setup": [_project_rules]},
    "project": {"text": "what are the rules here?", "setup": [_project],
                "body": {"project_id": "project-r12"}},
    "browser": {"text": "what page do I have open?", "setup": [_browser]},
    "page": {"text": "explain this page", "body": {"page_context": {
        "title": "Billing", "path": "/billing", "text": "Open invoice 42, due Friday."}}},
    "build_pane": {"text": "what is in this folder?", "workspace": True, "body": {"pane_id": "pane-1"}},
    "code_auto": {"text": "fix the bug in a.py", "workspace": True,
                  "call": {"harness": "auto", "session_id": "build:t-code", "round_budget": 4,
                           "stay_in_chat": True}},
    "code_claude": {"text": "fix the bug in a.py", "workspace": True, "setup": [_project_rules],
                    "call": {"harness": "claude", "session_id": "build:t-code2", "round_budget": 4,
                             "stay_in_chat": True}},
    "code_plan": {"text": "plan the refactor of a.py", "workspace": True,
                  "call": {"harness": "generic", "session_id": "build:t-plan", "plan_mode": True,
                           "round_budget": 4, "stay_in_chat": True}},
    "text_only": {"text": "what page do I have open?", "who": ("wordsonly", "w1"),
                  "setup": [_browser, _text_only]},
    "phone": {"text": "what is on my plate today?", "call": {"trust": "low", "trust_reason": "phone"}},
    "lookup_on": {"text": "what can you do with my spreadsheets?", "setup": [_lookup_on],
                  "body": {"auto_tools": True}},
    "sidebar": {"text": "summarize this tab", "lanes": ("stream",), "setup": [_browser],
                "stream_only": {"tool_ceiling": frozenset({"browser_get_active_tab", "browser_read_page"}),
                                "arm_family": frozenset({"browser_get_active_tab", "browser_read_page"})}},
}


def isolate(tmp: Path, monkeypatch: Any) -> Path:
    """A home of the run's own, empty of anything this PC holds, and the
    injected clock. Returns the fake user folder."""
    from iron_jarvis.core import today as _today

    user = tmp / "user"
    user.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    for name in _USER_ENV:
        monkeypatch.setenv(name, str(user / name.lower()))
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(user / ".codex"))
    monkeypatch.setattr(_today, "now", lambda: DAY)
    pin_host(monkeypatch)
    return user


#: The host a capture describes, the same on every machine: a Windows PC
#: with Git for Windows' bash and a few build tools on its PATH.
FAKE_BASH_VERSION = "GNU bash, version 5.2.0(1)-release (x86_64-pc-msys)"
FAKE_BUILD_TOOLS = ("git", "node", "npm", "python", "uv", "posix")
FAKE_SYSTEM = "Windows"


def _replace_everywhere(monkeypatch: Any, module: Any, name: str, new: Any) -> None:
    """Swap ``module.name`` and every loaded module's own reference to the
    same function (a ``from x import name`` keeps its own)."""
    import sys

    old = getattr(module, name)
    for mod in list(sys.modules.values()):
        try:
            if mod is not None and getattr(mod, name, None) is old:
                monkeypatch.setattr(mod, name, new)
        except Exception:  # noqa: BLE001 — an odd module is not ours
            continue


def pin_host(monkeypatch: Any) -> None:
    """Every fact of the machine a prompt or a tool definition says, pinned
    to :data:`FAKE_BASH_VERSION`, :data:`FAKE_BUILD_TOOLS` and
    :data:`FAKE_SYSTEM`, at the probe that reads it (never PATH): which
    bash a bash-written command runs in and its version (``git_bash.find``),
    which build tools are on PATH (``native.build_env_tools``), the OS the
    shell words describe (``runtime_description``, ``scrubbed_env_description``,
    ``build_env_description``, ``host_os_line``, ``command_env``'s bash words
    and helper facts). The real wording code runs; only its inputs are fixed."""
    from iron_jarvis.harness import command_env as CE
    from iron_jarvis.sandbox import git_bash as GB
    from iron_jarvis.sandbox import native as NV
    from iron_jarvis.sandbox import shell_tool as ST

    fake = GB.GitBash(path="C:/Program Files/Git/bin/bash.exe", version=FAKE_BASH_VERSION,
                      source="standard", path_dirs=(), sets_path=True)
    orig = {
        "scrubbed": NV.scrubbed_env_description, "build_desc": NV.build_env_description,
        "host": NV.host_os_line, "runtime": ST.runtime_description,
        "bash_runtime": ST.bash_runtime_description, "helper": CE.helper_command_facts,
    }
    _replace_everywhere(monkeypatch, GB, "find", lambda: fake)
    _replace_everywhere(monkeypatch, NV, "build_env_tools", lambda env=None: FAKE_BUILD_TOOLS)
    _replace_everywhere(monkeypatch, NV, "scrubbed_env_description",
                        lambda os_name=None: orig["scrubbed"]("nt"))
    _replace_everywhere(monkeypatch, NV, "build_env_description",
                        lambda tools, os_name=None: orig["build_desc"](tools, "nt"))
    _replace_everywhere(monkeypatch, NV, "host_os_line",
                        lambda system=None, *, bash=False: orig["host"](FAKE_SYSTEM, bash=bash))
    _replace_everywhere(monkeypatch, ST, "runtime_description",
                        lambda os_name=None, *, build_tools=None: orig["runtime"]("nt", build_tools=build_tools))
    _replace_everywhere(
        monkeypatch, CE, "bash_shell_description",
        lambda build, *, background="": orig["bash_runtime"](
            fake, build_tools=FAKE_BUILD_TOOLS if build else None, background=background),
    )
    _replace_everywhere(monkeypatch, CE, "build_shell_description",
                        lambda os_name=None: orig["runtime"]("nt", build_tools=FAKE_BUILD_TOOLS))
    _replace_everywhere(monkeypatch, CE, "helper_command_facts", lambda os_name=None: orig["helper"]("nt"))
    _replace_everywhere(monkeypatch, CE, "bash_identity", lambda: f"bash: {FAKE_BASH_VERSION}")


def _world(tmp: Path, monkeypatch: Any) -> World:
    isolate(tmp, monkeypatch)
    platform = build_platform(str(tmp / "home"))
    ws = tmp / "ws"
    ws.mkdir(exist_ok=True)
    (ws / ".git").mkdir(exist_ok=True)
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    h = ws / ".ironjarvis" / "harness"
    h.mkdir(parents=True, exist_ok=True)
    (h / "finish.toml").write_text("enabled = false\n", encoding="utf-8", newline="\n")
    world = World(platform=platform, home=Path(platform.config.home), ws=ws, tmp=tmp)
    _profile(world)
    return world


def body_for(kind: dict[str, Any], world: World) -> ChatBody:
    who = kind.get("who", WHO)
    msgs = kind.get("history") or [{"role": "user", "content": kind["text"]}]
    kw: dict[str, Any] = dict(kind.get("body") or {})
    if kind.get("workspace"):
        kw["workspace_dir"] = str(world.ws)
    if who is not None:
        kw["provider"], kw["model"] = who
    kw.setdefault("approval_mode", "yolo")
    return ChatBody(messages=[ChatMessageBody(**m) for m in msgs], **kw)


async def run_kind(world: World, monkeypatch: Any, name: str, lane: str,
                   patch: "Callable[[Any], None] | None" = None) -> dict[str, Any]:
    kind = KINDS[name]
    for setup in kind.get("setup") or []:
        setup(world)
    if patch is not None:
        patch(world)
    who = kind.get("who", WHO) or ("mock", "mock")
    model = Model(kind.get("moves", list)(), who)
    monkeypatch.setattr(world.platform.router, "stream", model.stream)
    monkeypatch.setattr(world.platform.router, "complete", model.complete)
    b = body_for(kind, world)
    call = dict(kind.get("call") or {})
    if lane == "stream":
        call.update(kind.get("stream_only") or {})
        gen = await stream_chat_turn(world.platform, BUILTIN_PERSONAS, b, **call)
        frames = _frames([c async for c in gen])
        errors = [d for e, d in frames if e == "error"]
        done = ([d for e, d in frames if e == "done"] or [{}])[0]
    else:
        done = await run_chat_turn(world.platform, BUILTIN_PERSONAS, b, **call)
        errors = []
    return {"calls": model.calls, "reply": done.get("reply"), "errors": errors}


_TMP_PATH = re.compile(r"<TMP>[^\s\"'`,;:()<>|]*")


def normalise(value: Any, world_tmp: Path) -> Any:
    subs: list[tuple[str, str]] = []
    for root, mark in ((world_tmp, "<TMP>"), (Path.home(), "<HOME>")):
        for form in dict.fromkeys((root, root.resolve())):
            subs += [(str(form), mark), (form.as_posix(), mark)]
            subs += [(json.dumps(str(form))[1:-1], mark)]

    def walk(v: Any) -> Any:
        if isinstance(v, str):
            for raw, mark in subs:
                v = v.replace(raw, mark)
            # A path under the run's folder is written with "/" on every OS.
            return _TMP_PATH.sub(lambda m: m.group(0).replace("\\", "/"), v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, tuple):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v

    return json.loads(json.dumps(walk(value), default=str))


async def capture(tmp_path: Path, monkeypatch: Any, names: "list[str] | None" = None,
                  patch: "Callable[[Any], None] | None" = None) -> dict[str, Any]:
    """Every kind (or *names*) on each of its lanes, each in a fresh home."""
    out: dict[str, Any] = {}
    for name in names or list(KINDS):
        for lane in KINDS[name].get("lanes", LANES):
            tmp = tmp_path / f"{lane}-{name}"
            tmp.mkdir(parents=True, exist_ok=True)
            world = _world(tmp, monkeypatch)
            got = await run_kind(world, monkeypatch, name, lane, patch)
            out[f"{lane}:{name}"] = normalise(got, tmp)
    return out


__all__ = ["KINDS", "LANES", "LOCAL", "WHO", "Model", "World", "body_for", "capture", "normalise", "run_kind"]
