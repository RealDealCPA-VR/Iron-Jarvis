"""The intelligence plan, release 12: ONE BUILDER, AND NOTHING SENT CHANGES.

Release 12 moves plain chat's two hand-kept prompt copies (the POST lane,
``daemon/chat_turn.run_chat_turn``, and the stream lane,
``daemon/routes/chat.stream_chat_turn``) onto one builder. For every model
that is not MEASURED as holding little, what each lane sends must stay
byte for byte what it sent before: the system prompt, the block that rides
beside the newest message, the tool definitions and every message, on every
model call of the turn.

``fixtures/intel_12_prompt_goldens.json`` was CAPTURED FROM THE CODE BEFORE
THE BUILDER (the commit that adds this file, on top of release 10/5b), by
running this file with ``IJ_REGEN_INTEL12=1``. It holds, per lane and per
kind of turn (:data:`tests._fakes.prompt_lanes.KINDS`: plain chat, the demo
model, a follow-up in a chat, readers armed by the words, an armed tool with
a tool round, a "/" skill, an attached file, Local only, a model on the
owner's own machine, a project folder's instruction files, the browser
section, the page a message is about, a Build pane, coding sessions (Chat ›
Code: auto, a dialect, plan mode), the phone's low-trust turn, the Feature
lookup on, the browser sidebar's ceiling), every call's system prompt, tool
definitions and messages.

Regenerate ONLY for an intended change to what a chat sends, and say so in
the commit.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests._fakes.prompt_lanes import KINDS, capture

FIXTURE = Path(__file__).parent / "fixtures" / "intel_12_prompt_goldens.json"
REGEN = os.environ.get("IJ_REGEN_INTEL12") == "1"


async def test_every_kind_of_turn_sends_what_it_sent_before_the_one_builder(tmp_path, monkeypatch):
    got = await capture(tmp_path, monkeypatch)
    if REGEN:
        FIXTURE.write_text(json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                           encoding="utf-8", newline="\n")
        pytest.skip("fixture regenerated")
    golden = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(got) == set(golden)
    for key in sorted(golden):
        want, have = golden[key], got[key]
        assert have["errors"] == want["errors"], key
        assert len(have["calls"]) == len(want["calls"]), f"{key}: {len(have['calls'])} calls, was {len(want['calls'])}"
        for i, (w, h) in enumerate(zip(want["calls"], have["calls"])):
            assert h["system"] == w["system"], f"{key} call {i}: the system prompt changed"
            assert h["specs"] == w["specs"], f"{key} call {i}: the tool definitions changed"
            assert h["messages"] == w["messages"], f"{key} call {i}: the messages changed"
        assert have == want, key


def test_the_goldens_cover_every_kind_on_every_lane_it_runs_on():
    golden = json.loads(FIXTURE.read_text(encoding="utf-8"))
    want = {f"{lane}:{name}" for name, kind in KINDS.items() for lane in kind.get("lanes", ("post", "stream"))}
    assert set(golden) == want
    # Each kind really reached the model, and the turn did not fail.
    for key, got in golden.items():
        assert got["calls"], f"{key}: the model was never called"
        assert not got["errors"], f"{key}: {got['errors']}"


def _real_user_skill_names() -> set[str]:
    """The skill folders in the REAL user folder of the PC running this test
    (never the run's own): none may be in a golden."""
    real = Path(os.path.expanduser("~"))
    names: set[str] = set()
    for rel in (".claude/skills", ".codex/skills", ".agents/skills", ".grok/skills", ".pi/agent/skills"):
        folder = real / rel
        if folder.is_dir():
            names |= {p.name for p in folder.iterdir() if p.is_dir()}
    return names


def test_the_goldens_hold_nothing_of_the_pc_that_made_them():
    """The goldens are captured in a home of the run's own with an injected
    clock: no user folder, user name, host name, real date or skill of this
    PC is in them (the repository is public)."""
    import getpass
    import socket
    from datetime import date

    from tests._fakes.prompt_lanes import DAY

    text = FIXTURE.read_text(encoding="utf-8")
    assert DAY.date().isoformat() in text, "the injected date is the one in the goldens"
    real = Path(os.path.expanduser("~"))
    forbidden = {str(real), real.as_posix(), json.dumps(str(real))[1:-1], socket.gethostname()}
    if date.today() != DAY.date():
        forbidden.add(date.today().isoformat())
    user = getpass.getuser()
    if len(user) >= 3:
        forbidden.add(user)
    for word in sorted(w for w in forbidden if w):
        assert word not in text, f"the goldens hold {word!r} from this PC"
    # A real user folder of any PC (the app's own examples say "C:/Users/...").
    import re

    for rx in (r"[A-Za-z]:(\\|/)+Users(\\|/)+(?!\.\.\.)", r"/home/(?!\.\.\.)\w", r"/Users/(?!\.\.\.)\w"):
        found = re.search(rx, text)
        assert found is None, text[max(0, found.start() - 60): found.end() + 40]
    # No fact of this machine: its bash and that bash's version, the build
    # tools on its PATH, its Python build (the goldens say the pinned host,
    # ``prompt_lanes.pin_host``).
    import platform

    from iron_jarvis.sandbox import git_bash
    from iron_jarvis.sandbox.native import _bash_version_words, build_env_tools
    from tests._fakes.prompt_lanes import FAKE_BASH_VERSION, FAKE_BUILD_TOOLS

    found = git_bash.find()
    if found is not None:
        for word in (found.path, found.path.replace("\\", "/"), found.path.replace("\\", "\\\\")):
            assert word not in text, f"the goldens name this PC's bash {word!r}"
        if _bash_version_words(found.version) != _bash_version_words(FAKE_BASH_VERSION):
            assert _bash_version_words(found.version) not in text, "the goldens hold this PC's bash version"
    assert _bash_version_words(FAKE_BASH_VERSION) in text or "GNU bash" not in text
    real_tools = [t for t in build_env_tools() if t != "posix"]
    fake_tools = [t for t in FAKE_BUILD_TOOLS if t != "posix"]
    if real_tools != fake_tools:
        assert f"Found on it: {', '.join(real_tools)}." not in text, "the goldens list this PC's programs"
    assert platform.python_version() not in text, "the goldens hold this PC's Python version"
    # The user folder the prompt names is the run's own (never this PC's).
    assert "<HOME>" not in text and "<TMP>/user" in text
    # A skill in the real user folder, as a skill list or a path names it.
    for name in sorted(_real_user_skill_names()):
        # (In the JSON a Windows path's backslash is written twice.)
        for form in (f"- {name}:", f"/{name}/", "\\\\" + name + "\\\\", f"skills/{name}", f'"{name}"'):
            assert form not in text, f"the goldens list the user's own skill {name!r} ({form!r})"


class _OtherOs:
    """``os`` as a module that checks ``os.name`` reads it on another OS."""

    def __init__(self, real, name: str) -> None:
        self._real, self.name = real, name

    def __getattr__(self, item):
        return getattr(self._real, item)


async def test_the_goldens_do_not_depend_on_the_machine(tmp_path, monkeypatch):
    """The same goldens on any machine: with no program found on PATH, a
    minimal PATH, Git Bash hidden, another OS name for the modules that word
    the shell, another platform, CPU count and Python build. Every machine
    fact a prompt or a tool definition says is pinned at its probe
    (``prompt_lanes.pin_host``); a fact read anywhere else turns this red."""
    import os as _os
    import platform
    import shutil
    import sys

    if REGEN:
        pytest.skip("fixture being regenerated")
    from iron_jarvis.harness import command_env
    from iron_jarvis.sandbox import git_bash, native, shell_tool

    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv(git_bash.ENV_OVERRIDE, "")
    monkeypatch.setattr(git_bash, "_search", lambda: None)
    for mod in (native, shell_tool, command_env, git_bash):
        monkeypatch.setattr(mod, "os", _OtherOs(_os, "posix" if _os.name == "nt" else "nt"))
    monkeypatch.setattr(platform, "system", lambda: "Plan9")
    monkeypatch.setattr(platform, "release", lambda: "0")
    monkeypatch.setattr(platform, "version", lambda: "0")
    monkeypatch.setattr(platform, "machine", lambda: "mips")
    monkeypatch.setattr(platform, "node", lambda: "elsewhere")
    monkeypatch.setattr(_os, "cpu_count", lambda: 1)
    monkeypatch.setattr(sys, "version", "0.0.0 (elsewhere)")
    got = await capture(tmp_path, monkeypatch)
    golden = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for key in sorted(golden):
        for i, (w, h) in enumerate(zip(golden[key]["calls"], got[key]["calls"])):
            assert h["system"] == w["system"], f"{key} call {i}: the system prompt follows the machine"
            assert h["specs"] == w["specs"], f"{key} call {i}: a tool definition follows the machine"
            assert h["messages"] == w["messages"], f"{key} call {i}: the messages follow the machine"
    assert got == golden
