"""v1.625.0: a coding session's helpers get the whole brief, a working
``python3``, and a lead that names itself is told so.

The fix request of 2026-11-30 (Iron Jarvis 1.611.1, one coding session, a
glm-5.3-flash lead with one local worker, Inkling-2-Mini):

* three pieces failed because every step of the worker's plan saw only the
  first 300 characters of its 2,903-character brief, whitespace squashed
  (``decompose.execute_plan``) — the worker said "the strings were truncated
  in the brief", and it was right;
* four shell calls failed on ``python3`` (the Microsoft Store shortcut) on a
  PC whose ``python`` is a real Python 3.13;
* the lead asked for its own model as a helper and read "not on this
  session's team".
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from iron_jarvis.agents import decompose
from iron_jarvis.agents.decompose import PlanStep, execute_plan
from iron_jarvis.agents.runtime import AgentRuntime
from iron_jarvis.agents.types import get_agent_definition
from iron_jarvis.core.models import AgentRun, AgentState, AgentType
from iron_jarvis.harness import team as T
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse
from iron_jarvis.sandbox import git_bash as GB
from iron_jarvis.sandbox.native import bash_env_description

# The shape of the live brief: exact strings, indentation that matters, and
# the part that matters most well past character 300.
_OLD = '    <div id="results"></div>\n    <div id="quick"></div>'
_NEW_TAIL = '      <button class="btn sm" id="qaGo" style="margin-top:10px">Add</button>\n    </div>'
_BRIEF = (
    "Project folder: C:\\work\\demo. File: tracker.html. Perform exactly two edit_file calls "
    "with the EXACT strings below. No reading, no verification, no git.\n\n"
    f"EDIT 1: old_string (exact):\n{_OLD}\nnew_string (exact):\n{_OLD}\n"
    + "".join(
        f'      <input id="qa{i}" type="number" min="0" placeholder="Field {i}" '
        'style="width:100%;margin-top:8px;padding:10px;border-radius:10px">\n'
        for i in range(12)
    )
    + f"{_NEW_TAIL}\n\nEDIT 2: old_string (exact):\nfunction openCustom(name){{ return name; }}\n"
)


class _Scripted(LLMAdapter):
    def __init__(self, replies):
        self.provider, self.model = "native-x", "m1"
        self._replies = list(replies)
        self.calls: list = []

    def capabilities(self):
        return {"provider": self.provider, "model": self.model, "tool_use": True, "vision": False}

    async def complete(self, *, system, messages, tools):
        self.calls.append((system, list(messages), list(tools)))
        return LLMResponse(text=self._replies.pop(0), usage={"input_tokens": 2, "output_tokens": 3})


# --------------------------------------------------------------------------- #
# 1. Every step of a plan reads the whole brief, exactly
# --------------------------------------------------------------------------- #


async def test_each_step_reads_the_whole_brief_exactly(platform, orchestrator):
    assert len(_BRIEF) > 1500  # the bug cut at 300
    adapter = _Scripted(["applied edit 1", "applied edit 2"])
    platform.providers.register(adapter.provider, lambda model=None: adapter)
    session = await orchestrator.create_session(_BRIEF, AgentType.BUILDER, provider=adapter.provider)
    run = AgentRun(session_id=session.id, agent_type=AgentType.BUILDER, provider=session.provider,
                   model=session.model, state=AgentState.RUNNING)
    agent_def = get_agent_definition(AgentType.BUILDER)
    results = await execute_plan(
        AgentRuntime(platform), run, session, agent_def,
        [PlanStep(goal="Apply EDIT 1"), PlanStep(goal="Apply EDIT 2")],
        system_prompt="sys", tool_specs=platform.registry.specs(agent_def.tools),
        session_allow=set(), sink=None,
    )
    assert [r.attempted for r in results] == [True, True]
    assert len(adapter.calls) == 2
    for _system, messages, _tools in adapter.calls:
        prompt = messages[0].content
        # The exact strings, indentation and line breaks kept, end included.
        assert _OLD in prompt
        assert _NEW_TAIL in prompt
        assert "function openCustom(name){ return name; }" in prompt
        assert _BRIEF.strip("\n") in prompt


def test_a_huge_brief_is_bounded_and_says_where_it_was_cut():
    text = "x" * (decompose.MAX_TASK_IN_STEP_CHARS + 500)
    out = decompose.task_for_steps(text)
    assert out.startswith("x" * decompose.MAX_TASK_IN_STEP_CHARS)
    assert out.endswith("[... the task is cut here: 500 more characters]")
    # Short briefs: verbatim, nothing squashed.
    assert decompose.task_for_steps("a\n    b  c\n") == "a\n    b  c"


# --------------------------------------------------------------------------- #
# 2. The lead that names its own model is told it is itself
# --------------------------------------------------------------------------- #


def _turn() -> T.TeamTurn:
    return T.TeamTurn(team=T.SessionTeam(workers=("rtx6000ada-2",)), lead_label="GLM 5.3 Flash",
                      lead_model="glm-5.3-flash")


@pytest.mark.parametrize("who", ["custom:glm-5.3-flash", "glm-5.3-flash", "GLM 5.3 Flash"])
def test_the_lead_naming_itself_is_told_so(who):
    said = _turn().off_team(who)
    assert "is the model you, the team lead, run on" in said
    assert "custom:rtx6000ada-2" in said
    assert "not on this session's team" not in said


def test_another_model_off_the_team_keeps_its_words():
    said = _turn().off_team("custom:claude-opus-5-5")
    assert said.startswith("'custom:claude-opus-5-5' is not on this session's team.")
    assert "custom:rtx6000ada-2" in said
    # The worker itself is never refused.
    assert _turn().off_team("custom:rtx6000ada-2") == ""


# --------------------------------------------------------------------------- #
# 3. python3 runs the real python when Windows only has the Store's shortcut
# --------------------------------------------------------------------------- #


def _exe(folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (f"{name}.exe" if os.name == "nt" else name)
    target.write_text("")
    target.chmod(0o755)


def test_python3_stands_in_only_for_a_missing_or_store_python3(tmp_path, monkeypatch):
    monkeypatch.setattr(GB, "_PY3_CACHE", {})
    real = tmp_path / "Python313"
    store = tmp_path / "Microsoft" / "WindowsApps"
    _exe(real, "python")
    _exe(store, "python3")
    _exe(store, "python")
    if os.name != "nt":
        # The Store's folder is a Windows path shape; read it as one.
        monkeypatch.setattr(GB, "_store_shortcut",
                            lambda where: "microsoft" in str(where).lower() and "windowsapps" in str(where).lower())
    # Real python first, python3 only the Store's: python3 stands in.
    assert GB.python3_stands_in(os.pathsep.join([str(real), str(store)])) is True
    # No real python at all (only the Store's): nothing to stand in with.
    assert GB.python3_stands_in(str(store)) is False
    # A real python3 is left alone.
    real3 = tmp_path / "Real3"
    _exe(real3, "python3")
    assert GB.python3_stands_in(os.pathsep.join([str(real), str(real3)])) is False
    # python3 missing entirely, python real: stands in.
    assert GB.python3_stands_in(str(real)) is True
    assert GB.python3_stands_in("") is False


def test_invocation_sets_the_flag_only_when_python3_stands_in(monkeypatch):
    fake = GB.GitBash(path="bash.exe", version="GNU bash, version 5.2.37(1)-release",
                      source="git", path_dirs=(), sets_path=True)
    monkeypatch.setattr(GB, "python3_stands_in", lambda path: path == "with-python")
    _argv, env = GB.invocation(fake, "python3 -V", {"PATH": "with-python"})
    assert env[GB.PYTHON3_VAR] == "1"
    _argv, env = GB.invocation(fake, "python3 -V", {"PATH": "p"})
    assert GB.PYTHON3_VAR not in env


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows' bash")
def test_python3_runs_python_in_the_real_bash(tmp_path, monkeypatch):
    found = GB.find()
    if found is None:
        pytest.skip("no Git for Windows bash on this machine")
    monkeypatch.setattr(GB, "_PY3_CACHE", {})
    folder = str(Path(sys.executable).parent)
    if GB.shutil.which("python3", path=folder):
        pytest.skip("this Python's folder has a real python3")
    env = {k: v for k, v in os.environ.items() if k.upper() != "PATH"}
    env["PATH"] = folder + os.pathsep + os.environ.get("SystemRoot", r"C:\Windows") + r"\System32"
    argv, env = GB.invocation(found, "python3 - <<'EOF'\nprint(6 * 7)\nEOF", env)
    assert env.get(GB.PYTHON3_VAR) == "1"
    out = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "42"
    # The flag never reaches the command's own children.
    argv, env = GB.invocation(found, 'echo "[${IJ_BASH_PYTHON3-unset}]"', env)
    assert subprocess.run(argv, env=env, capture_output=True, text=True,
                          timeout=60).stdout.strip() == "[unset]"


def test_the_shell_words_say_python3_works_when_python_is_listed():
    assert "python3 runs a real Python here too." in bash_env_description(
        "GNU bash, version 5.2.37(1)-release", ("git", "python", "posix"), build=True
    )
    assert "python3" not in bash_env_description(
        "GNU bash, version 5.2.37(1)-release", ("git", "node", "posix"), build=True
    )
