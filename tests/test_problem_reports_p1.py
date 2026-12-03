"""Problem reports, Phase 1 (docs/PROBLEM-REPORTS-PLAN-2026-11-28.md).

Tell a real Iron Jarvis problem from everything else, and never offer a
"fix Iron Jarvis's own code" suggestion where it cannot run:

* a command that RAN and said no is the tool working (``COMMAND``), even
  when its output holds a traceback from Iron Jarvis's own code;
* "is not supported" / "unsupported … type" is a missing ability
  (``MISSING``), counted;
* an UNCLASSIFIED failure is a number (``last_unclassified``), never a
  suggestion;
* an installed app (Self-development off, or no checkout) gets no
  Maintainer suggestion, and the ones already waiting are left out of
  Improvements behind one line, not declined.

Next leaps 21-a (on purpose, build-out plan R3.32): the scan's suggestion is
now a fix to Iron Jarvis itself (``improve/self_fix``, ``self_fix_id``),
never a Maintainer task. It is made only with Self-development on (an
installed app with it off still gets nothing); with it on and no checkout it
IS made, and asks for the source folder or offers the masked report
(D-21.1). ``tests/test_next_leaps_21a_self_fix.py`` pins it in full.

Self-development availability is read through the REAL ``core/self_dev``
here (running from source, the walk up finds this checkout), never stubbed.
"""

from __future__ import annotations

import importlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import Session, ToolInvocation
from iron_jarvis.harness import failure_kind as FK
from iron_jarvis.improve.models import SelfFixRecord
from iron_jarvis.motivation.models import ProposalRecord
from iron_jarvis.platform import build_platform

collect = importlib.import_module("iron_jarvis.inbox.collect")

NOW = utcnow()

#: A traceback from Iron Jarvis's own code: a real fault when a TOOL raises it.
APP_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "C:/app/iron_jarvis/tools/web.py", line 12, in run\n'
    "KeyError: 'url'"
)


@pytest.fixture()
def platform(tmp_path):
    return build_platform(str(tmp_path))


def _fail(platform, tool: str, n: int, output: str, *, args: dict | None = None) -> None:
    """``n`` failed calls, each in an agent run of its own (21-a reads a
    run's own record: its Local only flag and trust)."""
    with session_scope(platform.engine) as db:
        for i in range(n):
            sid = f"{tool}-s{i}"
            db.add(Session(id=sid, task="t"))
            db.add(ToolInvocation(session_id=sid, agent_run_id="r", tool=tool, ok=False, output=output,
                                  args_json=json.dumps(args or {}), created_at=NOW - timedelta(minutes=i)))
        db.commit()


def _fixes(platform) -> list[SelfFixRecord]:
    with session_scope(platform.engine) as db:
        return list(db.exec(select(SelfFixRecord)))


def _proposals(platform) -> list[ProposalRecord]:
    with session_scope(platform.engine) as db:
        return list(db.exec(select(ProposalRecord)))


def _self_dev_on(platform) -> None:
    platform.config.self_dev_enabled = True


# --------------------------------------------------------------------------- #
# the classifier
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("output", [
    "exit 1\n[output]\nFAILED tests/test_x.py::test_y",
    "exit 2\n[output]\n" + APP_TRACE,  # the owner running Iron Jarvis's own tests
    "command timed out\n[output]\n...",
    "shell did not finish within 120 s — it was stopped",
])
def test_a_command_that_ran_and_said_no_is_the_command_not_the_tool(output):
    assert FK.classify("shell", {"command": "pytest"}, output) == FK.COMMAND
    assert FK.classify("process_start", {"command": "pytest"}, output) == FK.COMMAND


def test_a_tool_that_raises_from_iron_jarvis_is_still_a_real_fault():
    assert FK.classify("web_fetch", {}, APP_TRACE) == FK.HARNESS
    # Not a command result: the same traceback from a file tool is a fault.
    assert FK.classify("read_file", {}, "exit 1\n" + APP_TRACE) == FK.HARNESS
    # A shell line that is not the command's own result is not COMMAND.
    assert FK.classify("shell", {}, "This shell is Windows cmd.exe: ';' between commands.") == FK.MODEL


@pytest.mark.parametrize("output", [
    "function XLOOKUP is not supported by the checker",
    "SUBTOTAL(4, …) is not supported (9 = sum, 1 = average)",
    "unsupported image type '.heic' — use png or jpg",
    "unsupported binary file type: '.exe'",
])
def test_an_unsupported_option_is_a_missing_ability(output):
    assert FK.classify("excel_live_edit", {}, output) == FK.MISSING


@pytest.mark.parametrize(("tool", "output", "kind"), [
    ("read_file", "no such file: C:/x/y.ts", FK.MODEL),
    ("read_document", "FileNotFoundError: no such file: C:/x/y.pdf", FK.MODEL),
    ("read_file", "'C:/x' is a DIRECTORY, not a file — this tool reads one file at a time.", FK.MODEL),
    ("list_folder", "not a folder: C:/x/y", FK.MODEL),
    ("apply_patch", "apply_patch verification failed — nothing was changed. hunk 1", FK.MODEL),
    ("browser_click", "STALE_SNAPSHOT: No current snapshot for this tab.", FK.MODEL),
    ("grep", "bad regex: unbalanced parenthesis at position 3", FK.MODEL),
    ("grep", "no such file or folder: temp_bills.tsx", FK.MODEL),
    ("web_fetch", "stopped: suspected embedded imperative: 'You are now'", FK.POLICY),
    ("delegate", "the run was cancelled while the tool was running — its effect may have landed", FK.POLICY),
    ("web_fetch", "ReadTimeout: The read operation timed out", FK.ENVIRONMENT),
    ("web_fetch", "boom", FK.UNKNOWN),
])
def test_the_live_shapes_that_were_unclassified_now_have_a_kind(tool, output, kind):
    assert FK.classify(tool, {}, output) == kind


# --------------------------------------------------------------------------- #
# the daily scan
# --------------------------------------------------------------------------- #


def test_unclassified_failures_are_a_number_never_a_suggestion(platform):
    _self_dev_on(platform)
    _fail(platform, "web_fetch", 5, "boom")
    _fail(platform, "shell", 5, "exit 1\n[output]\nnope", args={"command": "npm test"})
    assert platform.improvement.scan_tool_failures(now=NOW) == []
    assert platform.improvement.last_unclassified == {"web_fetch": 5}
    assert _proposals(platform) == []


def test_a_missing_ability_and_a_real_fault_are_counted(platform):
    _self_dev_on(platform)
    _fail(platform, "excel_live_edit", 3, "function XLOOKUP is not supported by the checker")
    _fail(platform, "web_fetch", 3, APP_TRACE)
    out = platform.improvement.scan_tool_failures(now=NOW)
    assert sorted((c["tool"], c["failures"]) for c in out) == [("excel_live_edit", 3), ("web_fetch", 3)]
    assert all(c["self_fix_id"] and c["self_dev_available"] for c in out)
    # 21-a: fixes to Iron Jarvis itself, never Maintainer tasks.
    assert len(_fixes(platform)) == 2 and _proposals(platform) == []


def test_unfixed_model_mistakes_are_counted_but_never_a_fix_the_code_suggestion(platform):
    """The owner's 30 days: read_file 92, edit_file 32 … all a model's
    mistakes. Counted (the cluster), never a Maintainer task."""
    _self_dev_on(platform)
    _fail(platform, "read_file", 5, "no such file: C:/x/missing.ts", args={"path": "C:/x/missing.ts"})
    (cluster,) = platform.improvement.scan_tool_failures(now=NOW)
    assert (cluster["tool"], cluster["failures"], cluster["faults"]) == ("read_file", 5, 0)
    assert cluster["self_fix_id"] is None
    assert _proposals(platform) == [] and _fixes(platform) == []


def test_an_installed_app_never_gets_a_fix_its_own_code_suggestion(platform):
    assert platform.config.self_dev_enabled is False  # the default, every installed app
    _fail(platform, "web_fetch", 4, APP_TRACE)
    (cluster,) = platform.improvement.scan_tool_failures(now=NOW)
    assert cluster["failures"] == 4 and cluster["self_fix_id"] is None
    assert cluster["self_dev_available"] is False
    assert _proposals(platform) == [] and _fixes(platform) == []


def test_self_development_on_but_no_checkout_makes_the_fix_that_asks_for_the_folder(platform, monkeypatch):
    """An installed app with the setting on: there is no source to edit.
    21-a (on purpose): the fix to Iron Jarvis itself IS made, and its Fix it
    tonight asks for the source folder or offers the masked report."""
    from iron_jarvis.improve import self_fix

    _self_dev_on(platform)
    monkeypatch.setattr("iron_jarvis.core.self_dev.iron_jarvis_repo_root", lambda _c=None: None)
    _fail(platform, "web_fetch", 4, APP_TRACE)
    (cluster,) = platform.improvement.scan_tool_failures(now=NOW)
    assert cluster["self_fix_id"] and cluster["self_dev_available"] is False
    assert _proposals(platform) == []
    (it,) = [i for i in collect.collect(SimpleNamespace(platform=platform))["items"] if i["kind"] == "self_fix"]
    assert it["accept"]["blocked"] == self_fix.NO_FOLDER


# --------------------------------------------------------------------------- #
# Improvements
# --------------------------------------------------------------------------- #


def _waiting_maintainer_and_other(platform) -> None:
    intent = platform.intent
    # 21-a (on purpose): a maintainer task that is NOT the scan's old
    # "Find out why X keeps failing" task — those are hidden behind their own
    # line whatever Self-development says (tests/test_next_leaps_21a_self_fix.py).
    intent._create_proposal(goal_id=None, title="Make the chat list load faster", rationale="r",
                            agent_type="maintainer", task="fix it", risk="high", source="event")
    intent._create_proposal(goal_id=None, title="Tidy the downloads folder", rationale="r",
                            agent_type="builder", task="tidy", risk="low", source="event")


def test_waiting_maintainer_suggestions_are_hidden_behind_one_line_not_declined(platform):
    _waiting_maintainer_and_other(platform)
    got = collect.collect(SimpleNamespace(platform=platform))
    wants = [i["title"] for i in got["items"] if i["kind"] == collect.KIND_WANTS]
    assert wants == ["Tidy the downloads folder"]
    assert got["total"] == 1
    assert got["hidden"] == [{
        "kind": collect.KIND_WANTS, "count": 1,
        "words": "1 older suggestion to change Iron Jarvis's own code is hidden because "
                 "Self-development is off.",
    }]
    # Not declined: both still wait.
    assert sorted(p.status for p in _proposals(platform)) == ["pending", "pending"]


def test_turning_self_development_on_shows_them_again(platform):
    _waiting_maintainer_and_other(platform)
    _self_dev_on(platform)
    got = collect.collect(SimpleNamespace(platform=platform))
    wants = sorted(i["title"] for i in got["items"] if i["kind"] == collect.KIND_WANTS)
    assert wants == ["Make the chat list load faster", "Tidy the downloads folder"]
    assert got["hidden"] == [] and got["total"] == 2


def test_the_maintainer_pattern_matches_what_the_proposal_store_writes(platform):
    """The hiding reads the stored action by its text; a change to how it is
    written must change ``MAINTAINER_ACTION`` too."""
    _waiting_maintainer_and_other(platform)
    maint = [p for p in _proposals(platform) if "maintainer" in p.action_json]
    assert len(maint) == 1
    assert collect.MAINTAINER_ACTION.strip("%") in maint[0].action_json
