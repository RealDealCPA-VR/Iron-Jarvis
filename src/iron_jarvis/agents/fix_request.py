"""COPY AS A FIX REQUEST (v1.423.0, Wave 3 lane B, the owner's decision of
2026-11-01): a report of the problems Iron Jarvis's OWN machinery ran into in
the coding sessions and their model team, shaped so the owner can paste it to
the coding agent that works on THIS repository.

The owner: "This will be the specifics I can feed back to the agent working on
the app … structured so that sending it to a coding agent for a fix is a
simple copy and paste of the issues experienced." The reader of the report is
a coding agent working on Iron Jarvis itself — never on the user's project —
so every problem here is a defect (or a likely defect) in the harness: a
command shape the shell could not run, a tool a worker kept calling wrong, a
helper that could not start or failed, a router that found nobody, a reply cut
off at its output limit, a team review that never ran. Bugs in the user's own
code are not Iron Jarvis's to fix and are left out.

TWO HALVES:

* :func:`gather` — BLOCKING (SQLite reads only, bounded), never raises: what
  the app's own records say for a window (default :data:`DEFAULT_DAYS`, any
  of :data:`MIN_DAYS`–:data:`MAX_DAYS`) and, optionally, ONE coding session
  (its ``build:<id>`` calls, its attempts' ``build:<id>~try<n>`` calls and the
  runs of its helpers). A source that cannot be read is NAMED in the report
  (``Could not read: …``), never a 500 and never a silent "nothing found".
* :func:`render` — PURE, deterministic: the Markdown (pinned by a fixture).

WHERE EACH PROBLEM IS READ FROM (one source per incident, so one failure is
never counted three times):

* ``ToolInvocation`` rows with ``ok = 0`` whose session is a coding session
  (``build:<id>``, ``build:<id>~try<n>``), a coding session's HELPER run
  (``harness/helpers.HELPER_ORIGIN`` — its ``options.build_session`` names
  the session) or an objective's TEAMMATE (``agents/team.
  MISSION_MEMBER_ORIGIN``). GROUPED by (who — the lead, or the member's name —
  + its provider and model, tool, the error's SHAPE: the error with quoted
  text, paths, ids and numbers normalised), with "N of M calls of this tool
  failed" (M = every call of that tool by that who in the window).
  A ``delegate`` / ``spawn_agent`` row is read only when NO run started (the
  team router found no one → ``router_refused``; any other refusal →
  ``helper_not_started``): a helper that started and then failed is read off
  its own Session row instead. A call Iron Jarvis made ITSELF is named as
  its own (``called_as`` "finish check" / "project check" → "Iron Jarvis's
  finish check", its module first under "Where in Iron Jarvis"), and the
  name the model used is said beside the tool ("shell (as Bash)").
* Helper / teammate ``Session`` rows that ended FAILED (``summary`` and
  ``failure_detail``): ran out of steps, a context window too small for the
  piece (``runtime.context_too_small_result``), or any other failure (a
  provider that dropped mid-answer is one: the helper's row holds its words,
  so ``provider.failed`` events are NOT read — they would count it again).
* ``autonomy.nudged`` events of kind ``text_tool_call`` (``core/nudges``): a
  model wrote a tool call as text and had to be told to call it for real.
* A coding session's REPLY LINES (``ChatThreadRecord`` with surface "build",
  ``harness/sessions.LINE_KEYS``): a reply that ended on an error (a
  provider failure in team work; one that kept retrying and gave up says
  "Iron Jarvis tried N times" — ``harness/patience.tried_words``), a reply
  cut off at its output limit (``route.cut_off``, ``truncated``), and the
  finish check's team review that failed, did not run, or ran past its time
  limit (``finish.review``). v1.423.0 review: the reply line is the team
  review's ONE record — its synthetic ``delegate`` row (``called_as`` "team
  review") and its review-only helper run (``options.review_only``) are not
  read, or one review that failed was two problems.
* v1.423.0 (Wave 3 lane D): the REVIEWERS' FINDINGS (``agents/
  team_findings.TeamFinding``, only those the lead was ASKED to answer) —
  the team's way of working, never the user's code (:func:`_gather_findings`):
  a finding the lead said did not apply (the reviewer was wrong), one left
  open after a reply that ended as its answer, one said fixed and never
  confirmed, and the same kind of finding (:data:`FINDING_KINDS`) against
  one member in two or more sessions. A finding CONFIRMED fixed is the
  system working, never a problem. A finding belongs to the reply whose
  line's time window holds it (its own ``turn`` is the model team's key, not
  the line's): low trust and fail closed read it exactly as a lead's call.

THE RULE FOR WHAT IS LEFT OUT (the user's choices and ordinary work are not
defects):

* THE USER'S CHOICE: a card the user declined or left unanswered, a tool the
  user's rules deny, a low-trust refusal (``tool.denied`` kinds "permission
  denied", "paused", "low trust", "needs your OK", the POST lane's "cannot
  ask"), a Stop the user pressed (the registry's cancel / stop notes, a
  helper stopped with its reply, a CANCELLED helper run), Emergency stop, a
  reply the user stopped, a provider's safety refusal, a sign-in or key the
  user has to fix, an account's limit, and a restart that cut a reply off —
  for a helper's run and a helper door's refusal too (:func:`users_to_fix`).
* ORDINARY WORK: a command that RAN and exited non-zero — a test command
  that failed because the user's tests fail is the user's code, not Iron
  Jarvis. Only a command that could NOT RUN AT ALL counts: the shell did not
  know the program ("is not recognized", "command not found"), it was
  written for another shell ("was unexpected at this time", the ``;``
  guard), a guard refused it (the git guard, a ``cwd`` outside the folder),
  or it ran until its time limit. An output line is that marker only when it
  IS the shell's own message (or Iron Jarvis's appended hint) at the start of
  its line (``_NOT_FOUND_LINE`` / ``_WRONG_SHELL_LINE``): a failing test whose
  output QUOTES "is not recognized" ran.
* LOW TRUST: nothing is read from a run that ended at LOW trust (a helper
  whose row says ``trust = low``, an attempt — "Try on several models",
  ``build:<id>~try<n>`` — whose card row does not say it ended at full trust
  (v1.423.0, lane E: not known is left out too), or a lead's reply whose line
  says so — the lead's calls inside that reply's time window are skipped
  too, and a low-trust reply with no time window skips that session's lead
  calls): its
  text may be an injected instruction, and this report is pasted into
  another agent's prompt. The count left out is said. FAIL CLOSED (v1.423.0
  review): a lead's call whose session's lines could NOT be read (the replies
  unreadable, or the session deleted) is left out too — nobody can say it
  was not in a low-trust reply — and that count is said as well.

LOCAL ONLY (R0.2 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``): the report is
pasted into a coding model's prompt, and Local only work must never reach a
model off this network that way. A coding session is LOCAL ONLY — and left out
WHOLE, every call, reply, helper, finding and its id — when ANY record says
it ran Local only (:func:`_line_ran_local_only`, :func:`_local_only_work`):
its setup now (``providers/egress.setup_says_local_only``, the toggle or an
app holding it local), a line's ``localOnly`` mark (``daemon/routes/build``
writes it on the question and the reply of every turn that runs under Local
only, whatever its end: a reply that failed or was stopped keeps no route),
a reply line's ``route.local_only`` or a Local only refusal (``errorKind``),
one of its helpers' ``options.local_only``, or the event bus's ``local_only``
stamp on one of its ``tool.executed`` / ``tool.denied`` / ``autonomy.nudged``
events. A session switched off later is still left out: it ran Local only
work. (A reply written before the ``localOnly`` mark existed that failed or
was stopped before it ran a call left no record of Local only at all.) A
helper or an objective's teammate whose own run was Local only is left out on
its own. FAIL CLOSED: a session or run whose Local only setting cannot be
read is left out too, and makes the report incomplete — a setup or options
that is not JSON; a helper of a session whose replies were not read while the
saved Local only list cannot be read either; and, when the stamps cannot be
listed, a session with a reply in the window that kept no route and nothing
else saying Local only (a reply from before the mark: its calls' stamps were
its one record). What was left out is counted and said; ONE coding session
asked for that is Local only answers :data:`SCOPE_LOCAL_ONLY` and nothing
else (not even its title).

EVERY value that came from a model, a tool, a file or the user (an error, an
argument, a path, a title, a member's name) is masked
(``providers/failure_words.mask_failure_text`` = ``detections.redact.mask`` +
the shapes it does not know) and then promptguard-scanned
(``core/promptguard.scan_context`` — the report is pasted into a prompt)
BEFORE any cut — and FAILS CLOSED (v1.423.0, lane D): a value that could not
be masked or scanned is dropped (:data:`LEFT_OUT_UNMASKED`,
:data:`LEFT_OUT_UNSCANNED`), never shown raw. The whole report is at most :data:`REPORT_CHARS` characters
and lists at most :data:`MAX_PROBLEMS` problems, most frequent first; what
did not fit is said.

WHAT IS SHOWN OF A CALL (v1.423.0 review — the user's own text stays out):
a command that could not run by the lines that SHOW it
(:func:`command_failure_words`: the header and the shell's own message,
never the rest of what it printed — a ``type clients.csv & tail`` printed a
client file before the pipe failed); its command with every here-document's
body left out; any other tool's arguments with WHERE it acted first and every
other long value by its size (:func:`args_words`: sorted JSON put a
``write_file``'s ``content`` first, so the row was the file's text and the
path was cut off).

NOT RECORDED ANYWHERE (so not in the report): a helper's own reply cut off at
its output limit (the agent runtime notes it inside the run, nothing is
stored), how long a patience wait lasted when the reply then SUCCEEDED, and
Build › Code's real CLIs (their tools run inside Claude Code / Codex, not
through Iron Jarvis's ledger).
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

log = logging.getLogger(__name__)

#: The window, in days.
DEFAULT_DAYS = 7
MIN_DAYS = 1
MAX_DAYS = 30
#: At most this many problems are listed (most frequent first).
MAX_PROBLEMS = 20
#: Evidence rows per problem.
MAX_EVIDENCE = 3
#: Caps (after masking and scanning, never before).
EXAMPLE_CHARS = 400
ARGS_CHARS = 200
ERROR_CHARS = 300
TITLE_CHARS = 80
NAME_CHARS = 60
SHAPE_CHARS = 160
#: The whole report.
REPORT_CHARS = 30_000
#: Reads are bounded: the newest rows of each source.
MAX_FAILED_CALLS = 20_000
MAX_LEAD_CALLS = 50_000
MAX_THREADS = 300
MAX_HELPER_RUNS = 5_000
MAX_EVENTS = 20_000
#: Sessions named per problem, programs named per "not found" problem.
MAX_SESSIONS_SHOWN = 5
MAX_PROGRAMS_SHOWN = 8

#: The report's title and its one instruction for the agent that reads it.
TITLE = "# Fix request: Iron Jarvis coding sessions and model team"
INSTRUCTION = (
    "These are problems Iron Jarvis's coding sessions and model team ran into. Fix them in the "
    "Iron Jarvis repository; each problem says where it happened, what was seen, what was "
    "expected and the evidence."
)


#: R0.2: why Local only work is left out (said beside the count).
LOCAL_ONLY_WHY = "Local only work never goes into a fix request"
#: R0.2: the whole answer for ONE coding session asked for that is Local only
#: (or whose Local only setting could not be read) — nothing from it, not even
#: its title.
SCOPE_LOCAL_ONLY = "This coding session is Local only, so nothing from it goes into a fix request."
SCOPE_LOCAL_ONLY_UNKNOWN = (
    "Whether this coding session is Local only could not be read, so nothing from it goes into a "
    "fix request."
)
#: R0.2: named under "Could not read" when the event log's Local only stamps
#: could not be listed (each event read later still has its own stamp read,
#: and a session with a reply that kept no route is then not known).
STAMPS_UNREAD = "which work ran Local only"
#: R0.2: the events whose ``local_only`` stamp marks Local only work (the bus
#: stamps every event published under the scope: ``core/events``).
STAMPED_EVENT_TYPES = ("tool.executed", "tool.denied", "autonomy.nudged")

#: 21-a (next leaps, idea 21): the two scopes :func:`gather` reads. CODING:
#: the coding sessions and their model team (everything above). EVERYWHERE:
#: ONE tool's failed calls in plain chat and agent runs, for a fix to Iron
#: Jarvis's own code (``improve/self_fix``). What the tool was GIVEN and the
#: rest of what it printed are never read into it: only the error's own line,
#: by its shape (masked, scanned, fail closed), and where in Iron Jarvis it was
#: raised, so a coding model sees the error and never a file's text.
SCOPE_CODING = "coding"
SCOPE_EVERYWHERE = "everywhere"
EVERYWHERE_TITLE = "# Fix request: an Iron Jarvis tool that keeps failing"
EVERYWHERE_INSTRUCTION = (
    "A tool kept failing in Iron Jarvis's chats and agent runs. Fix it in the Iron Jarvis repository; each "
    "problem says how often it happened, the error's shape and where in Iron Jarvis it was raised. What the "
    "tool was given and what it read are left out: they are the user's own files."
)
#: The newest failed calls of the one tool read (bounded).
EVERYWHERE_CALLS = 2_000
#: 21-a review: the chat replies read to place those calls (more than this
#: and no plain chat call is read: fail closed), and the saved chats read
#: (one past this is not known), a few at a time.
EVERYWHERE_REPLIES = 20_000
EVERYWHERE_CHATS = 300
_CHATS_PER_READ = 25
#: Named under "Could not read" when the chat replies could not be read.
CHAT_REPLIES_UNREAD = "which chat reply each call ran in"


class UnknownSession(LookupError):
    """``session`` names no coding session (the route answers 404)."""


# --------------------------------------------------------------------------- #
# the problem kinds — each with ONE expected sentence and the modules that own it
# --------------------------------------------------------------------------- #

KIND_TABLE: dict[str, dict[str, Any]] = {
    "command_not_found": {
        "title": "A command the shell could not find",
        "expected": (
            "Every command a coding session or its helpers write runs in a shell that has that "
            "program (Git Bash on Windows when it is found), and the model is told which shell "
            "and programs it has before it writes one."
        ),
        "owners": (
            "src/iron_jarvis/harness/command_env.py",
            "src/iron_jarvis/sandbox/native.py",
            "src/iron_jarvis/sandbox/git_bash.py",
        ),
    },
    "command_wrong_shell": {
        "title": "A command written for a different shell",
        "expected": (
            "A command is written in the syntax of the shell that runs it, or Iron Jarvis runs it "
            "in the shell it was written for."
        ),
        "owners": (
            "src/iron_jarvis/harness/command_env.py",
            "src/iron_jarvis/sandbox/cmd_guard.py",
            "src/iron_jarvis/sandbox/git_bash.py",
            "src/iron_jarvis/harness/dialects.py",
        ),
    },
    "command_refused": {
        "title": "A command a guard refused",
        "expected": (
            "The model is told the rule before it writes the command, so a guard's refusal is rare "
            "and says what to do instead."
        ),
        "owners": (
            "src/iron_jarvis/harness/git_guard.py",
            "src/iron_jarvis/sandbox/shell_tool.py",
            "src/iron_jarvis/harness/command_env.py",
        ),
    },
    "command_timed_out": {
        "title": "A command that ran until its time limit",
        "expected": (
            "A long-running command (a server, a watcher, a whole test suite) is started in the "
            "background or given a longer limit; it never sits until the deadline."
        ),
        "owners": (
            "src/iron_jarvis/sandbox/native.py",
            "src/iron_jarvis/harness/process.py",
            "src/iron_jarvis/tools/registry.py",
        ),
    },
    # Problem reports, Phase 2a (``harness/failure_kind``): a failed call is
    # named by its cause. A traceback from Iron Jarvis's own code is a fault;
    # "is not supported" is a missing ability; "A tool call that failed" is
    # left for what the classifier could NOT tell (counted in the header as
    # "Could not classify", so a gap in the classifier is seen here).
    "app_fault": {
        "title": "A fault in Iron Jarvis's own code",
        "expected": "A tool never fails with an error raised inside Iron Jarvis; a fault is fixed where it was raised.",
        "owners": ("src/iron_jarvis/tools/registry.py", "src/iron_jarvis/harness/failure_kind.py"),
    },
    "missing_ability": {
        "title": "Something a tool does not support yet",
        "expected": (
            "A tool supports what its own description offers, and a model is told which options exist "
            "before it asks for one that does not."
        ),
        "owners": ("src/iron_jarvis/tools/registry.py",),
    },
    "tool_failed": {
        "title": "A tool call that failed",
        "expected": (
            "A tool is called with arguments that fit what is on disk; when a call fails, the model "
            "reads why and corrects the call instead of repeating it."
        ),
        "owners": ("src/iron_jarvis/tools/registry.py",),
    },
    # v1.508.0 (``harness/failure_kind``): a failed call that was the MODEL's
    # mistake (text not in the file, a helper not on the team, a command in
    # the wrong shell's words) is listed ONLY when the model never put it
    # right — a later call of the same tool on the same target that worked
    # is the system working, and is counted as left out instead.
    "model_mistake": {
        "title": "A model's mistake it did not put right",
        "expected": (
            "When a call fails because of how the model called it, the error tells it exactly what "
            "to change, and its next call on the same file, program or helper works."
        ),
        "owners": ("src/iron_jarvis/harness/failure_kind.py", "src/iron_jarvis/tools/registry.py"),
    },
    # v1.508.0: the PC or the folder was not what the call assumed (no git
    # repository, a file another program holds, a program not installed).
    "environment_mismatch": {
        "title": "A call that did not fit this PC or folder",
        "expected": (
            "A tool that cannot work in this folder or on this PC is not offered there, or its "
            "answer says what to use instead, and the model does not call it again."
        ),
        "owners": ("src/iron_jarvis/harness/failure_kind.py", "src/iron_jarvis/harness/helpers.py"),
    },
    "tool_not_given": {
        "title": "A tool the model was not given, or called with the wrong arguments",
        "expected": "A model calls only the tools it was given, with the arguments they require.",
        "owners": (
            "src/iron_jarvis/harness/dialects.py",
            "src/iron_jarvis/harness/helpers.py",
            "src/iron_jarvis/tools/registry.py",
        ),
    },
    "ask_not_carried": {
        "title": "A call that needed approval where nothing could ask",
        "expected": (
            "A call that needs the user's approval shows a card, or runs under a grant the user "
            "already gave; it is never refused because nothing could ask."
        ),
        "owners": (
            "src/iron_jarvis/daemon/routes/chat.py",
            "src/iron_jarvis/daemon/chat_turn.py",
            "src/iron_jarvis/agents/runtime.py",
            "src/iron_jarvis/tools/permissions.py",
        ),
    },
    "repeated_call": {
        "title": "The same failing call sent again",
        "expected": (
            "After a failed call the model changes its arguments or its approach; it does not send "
            "the identical call again."
        ),
        "owners": (
            "src/iron_jarvis/agents/runtime.py",
            "src/iron_jarvis/daemon/chat_turn.py",
        ),
    },
    "router_refused": {
        "title": "The team router found no one for a piece",
        "expected": (
            "A piece asked for by role goes to a team member who can take it, or the lead is told "
            "plainly and does it itself."
        ),
        "owners": (
            "src/iron_jarvis/agents/model_team.py",
            "src/iron_jarvis/harness/team.py",
            "src/iron_jarvis/agents/delegate_tool.py",
        ),
    },
    "helper_not_started": {
        "title": "A helper that could not start",
        "expected": "A helper the lead asks for starts, or the refusal says exactly what to change.",
        "owners": (
            "src/iron_jarvis/agents/delegate_tool.py",
            "src/iron_jarvis/agents/agent_tools.py",
            "src/iron_jarvis/harness/helpers.py",
        ),
    },
    "helper_failed": {
        "title": "A helper run that failed",
        "expected": (
            "A helper finishes its piece, or its failure is recovered (waited out, retried) before "
            "the lead has to redo the work."
        ),
        "owners": (
            "src/iron_jarvis/harness/helpers.py",
            "src/iron_jarvis/agents/runtime.py",
            "src/iron_jarvis/providers/router.py",
        ),
    },
    "helper_step_limit": {
        "title": "A helper that ran out of steps",
        "expected": (
            "A helper's piece fits its step budget, or the helper stops early and reports what it "
            "finished."
        ),
        "owners": (
            "src/iron_jarvis/agents/runtime.py",
            "src/iron_jarvis/harness/helpers.py",
            "src/iron_jarvis/agents/model_team.py",
        ),
    },
    "context_too_small": {
        "title": "A piece too big for the member's model",
        "expected": "A piece goes only to a member whose model can hold it beside its tools.",
        "owners": (
            "src/iron_jarvis/agents/model_team.py",
            "src/iron_jarvis/context/agent_window.py",
            "src/iron_jarvis/agents/runtime.py",
        ),
    },
    "text_tool_call": {
        "title": "A tool call written as text",
        "expected": (
            "The model calls the tool through the tool interface; its dialect and its instructions "
            "make that the obvious way."
        ),
        "owners": (
            "src/iron_jarvis/harness/mode.py",
            "src/iron_jarvis/harness/dialects.py",
            "src/iron_jarvis/agents/runtime.py",
        ),
    },
    "cut_off": {
        "title": "A reply cut off at the output limit",
        "expected": (
            "A reply's output budget fits the work (a large file is written in parts), so nothing "
            "is cut off."
        ),
        "owners": (
            "src/iron_jarvis/providers/reply_budget.py",
            "src/iron_jarvis/daemon/chat_turn.py",
        ),
    },
    "reply_failed": {
        "title": "A coding reply that ended on an error",
        "expected": (
            "A passing provider failure is waited out and the reply keeps its work; a lasting one "
            "says plainly what to do."
        ),
        "owners": (
            "src/iron_jarvis/harness/patience.py",
            "src/iron_jarvis/providers/router.py",
            "src/iron_jarvis/providers/failure_words.py",
        ),
    },
    "patience_gave_up": {
        "title": "A reply that kept retrying and then gave up",
        "expected": (
            "A wait that cannot succeed (a model server that is down) ends early and says so; one "
            "that can succeed is given long enough."
        ),
        "owners": (
            "src/iron_jarvis/harness/patience.py",
            "src/iron_jarvis/providers/router.py",
        ),
    },
    "review_not_run": {
        "title": "The team review did not run or did not finish",
        "expected": (
            "Every reply with a team reviewer gets its review within the time limit, and the "
            "verdict is read."
        ),
        "owners": (
            "src/iron_jarvis/harness/finish.py",
            "src/iron_jarvis/harness/helpers.py",
            "src/iron_jarvis/agents/model_team.py",
        ),
    },
    # v1.423.0 (Wave 3 lane D): THE TEAM'S WAY OF WORKING, read off the
    # reviewers' findings (``agents/team_findings``) — what the developer can
    # improve in Iron Jarvis (the briefs, the standard, the router), never a
    # bug in the user's code. A finding CONFIRMED fixed is the system
    # working: it is never a problem.
    "finding_did_not_apply": {
        "title": "A reviewer's finding the lead said did not apply",
        "expected": (
            "The reviewer checks each finding against the code and the request before it lists it, "
            "so the lead never spends a fix round on a false alarm."
        ),
        "owners": (
            "src/iron_jarvis/harness/finish.py",
            "src/iron_jarvis/harness/standard.py",
            "src/iron_jarvis/agents/model_team.py",
        ),
    },
    "finding_unanswered": {
        "title": "A reviewer's finding the lead never answered",
        "expected": (
            "After a team review the lead answers every finding by its number on its own line "
            "(\"R1 fixed\" or \"R2 does not apply: why\"), as the finish check's note asks, and "
            "Iron Jarvis reads each answer."
        ),
        "owners": (
            "src/iron_jarvis/harness/finish.py",
            "src/iron_jarvis/agents/team_findings.py",
            "src/iron_jarvis/harness/team.py",
        ),
    },
    "finding_said_fixed": {
        "title": "A finding the lead called fixed that no later piece changed",
        "expected": (
            "A finding the lead calls fixed is fixed by a later piece of the same reply (handed "
            "back to the worker who changed that file), so the fix is on the record."
        ),
        "owners": (
            "src/iron_jarvis/harness/finish.py",
            "src/iron_jarvis/agents/team_findings.py",
            "src/iron_jarvis/harness/team.py",
        ),
    },
    "finding_repeated": {
        "title": "The same kind of finding against one team member",
        "expected": (
            "A kind of mistake a reviewer finds in a member's work in two sessions is caught by "
            "that member's team notes or its role's brief, so it stops coming back."
        ),
        "owners": (
            "src/iron_jarvis/harness/standard.py",
            "src/iron_jarvis/agents/team_findings.py",
            "src/iron_jarvis/agents/model_team.py",
        ),
    },
}

#: The tool → module table a ``tool_failed`` problem adds to its owners.
TOOL_MODULES: dict[str, str] = {
    "read_file": "src/iron_jarvis/tools/builtins.py",
    "write_file": "src/iron_jarvis/tools/builtins.py",
    "edit_file": "src/iron_jarvis/harness/textedit.py",
    "list_files": "src/iron_jarvis/tools/builtins.py",
    "grep": "src/iron_jarvis/tools/builtins.py",
    "multi_edit": "src/iron_jarvis/harness/tools.py",
    "apply_patch": "src/iron_jarvis/harness/tools.py",
    "glob": "src/iron_jarvis/harness/tools.py",
    "notebook_edit": "src/iron_jarvis/harness/tools.py",
    "plan_update": "src/iron_jarvis/harness/tools.py",
    "process_start": "src/iron_jarvis/harness/process.py",
    "process_read": "src/iron_jarvis/harness/process.py",
    "process_write": "src/iron_jarvis/harness/process.py",
    "process_stop": "src/iron_jarvis/harness/process.py",
    "git_read": "src/iron_jarvis/harness/git_read.py",
    "web_fetch": "src/iron_jarvis/tools/webfetch.py",
    "web_search": "src/iron_jarvis/tools/websearch.py",
    "skill_load": "src/iron_jarvis/skills/tools.py",
    "skill_search": "src/iron_jarvis/skills/tools.py",
}

#: The order kinds are listed in when two problems were seen equally often.
_KIND_ORDER = {k: i for i, k in enumerate(KIND_TABLE)}

#: The tools that run a command (their failures are judged by the rule above).
COMMAND_TOOLS = frozenset({"shell", "process_start"})
#: The tools that start a helper.
HELPER_TOOLS = frozenset({"delegate", "spawn_agent"})

#: ``tool.denied`` kinds that are a PERSON's or a policy's decision.
_USER_DENIED_KINDS = frozenset({
    "permission denied", "paused", "low trust", "needs your ok",
    # ``chat_turn.SPEND_NOT_ASKED_LABEL``: the POST lane cannot show a card.
    "not run",
})
#: ``tool.denied`` kinds that are Iron Jarvis refusing a malformed call.
_NOT_GIVEN_KINDS = frozenset({"not armed"})
_REPEAT_KINDS = frozenset({"refused"})

#: Words a user's Stop or answer, a cancel, a restart, Emergency stop or a
#: low-trust refusal leaves as a row's OWN error (never a defect). Read off
#: the tool's error only — a command's output may quote any of them.
_STOP_MARKERS = (
    "stopped by you",
    "was stopped by the user",
    "the user stopped the reply",
    "stopped by the user before the helper finished",
    "the run was cancelled while the tool was running",
    "client disconnected while the tool was running",
    "iron jarvis stopped while this was running",
    "emergency stop is on",
    # Fourth plan G27 (CS6): a step stopped by the reply's time limit, by
    # Emergency stop, or by a stop nobody recorded (``stall.STOPPED_BY_WORDS``
    # — a test pins that every one of them is here).
    "stopped by iron jarvis when the reply reached its time limit",
    "stopped by emergency stop",
    "stopped while it was running",
    "the approval request timed out",
    "declined this call when asked",
    "left for the user:",
    "low trust needs the sandbox",
    # the permission engine: the user's own rule, the user's own answer
    "denied by policy",
    "rejected by user",
)
#: The permission engine refusing an ask nothing could put to the user
#: (``tools/permissions.authorize``) — no one was asked, so it is no choice of
#: the user's: a lane or a run that should have carried a card or a grant.
_NOTHING_ASKED = re.compile(
    r"requires approval; no resolver in headless mode|needs approval and nothing here could ask",
    re.IGNORECASE,
)

#: A command that could NOT RUN (the marker line names it).
_NOT_FOUND = re.compile(
    r"is not recognized as an internal or external command"
    r"|is not recognized as (?:the|a) name of a cmdlet"
    r"|command not found"
    r"|is not a valid win32 application"
    r"|cannot execute binary file"
    r"|exec format error"
    r"|python was not found; run without arguments to install",
    re.IGNORECASE,
)
_WRONG_SHELL = re.compile(
    r"was unexpected at this time"
    r"|the syntax of the command is incorrect"
    r"|syntax error near unexpected token"
    r"|unexpected eof while looking for matching"
    r"|is not a valid statement separator"
    r"|does not separate commands"
    # v1.423.0 review: Iron Jarvis's own hint under Git Bash
    # (``sandbox/git_bash`` — a cmd.exe idiom in a bash line).
    r"|this shell is git for windows' bash, not cmd\.exe",
    re.IGNORECASE,
)
#: v1.423.0 review: a line of the command's OUTPUT is a marker only when it
#: IS the shell's own message (or Iron Jarvis's appended hint) — at the start
#: of the line, as the shell prints it. A command that RAN and failed can
#: print the same words inside its own output (a failing test's assertion
#: quoting "'grep' is not recognized …", a log, a diff): that is the user's
#: work, never "a command the shell could not run". The tool's own error
#: (the header) is Iron Jarvis's or the shell's words and is read as before.
_SHELL_PREFIX = r"(?:(?:/usr/bin/|/bin/)?(?:ba|z|da)?sh(?:\.exe)?: )?(?:-c: )?(?:line \d+: )?"
_NOT_FOUND_LINE = re.compile(
    # cmd.exe quotes the name it could not find as it was typed, quotes
    # included (``'[A-Z]''``, ``''sales_order''`` — both on the owner's PC).
    r"^'[^\n]{1,200}?' is not recognized as an internal or external command"
    rf"|^{_SHELL_PREFIX}[^\s:'\"]{{1,80}}: command not found"
    r"|^zsh: command not found: "
    # Windows PowerShell names it first ("COUNT: : The term 'COUNT:' …").
    r"|^(?:[^\n]{1,80}? : )?the term '[^\n]{1,200}?' is not recognized as (?:the|a) name of a cmdlet"
    rf"|^{_SHELL_PREFIX}[^\n]{{0,200}}: cannot execute binary file"
    rf"|^{_SHELL_PREFIX}[^\n]{{0,200}}: exec format error"
    r"|^[^\n]{0,200} is not a valid win32 application"
    r"|^python was not found; run without arguments to install",
    re.IGNORECASE,
)
_WRONG_SHELL_LINE = re.compile(
    r"^[^\s][^\n]{0,80} was unexpected at this time\.?\s*$"
    r"|^the syntax of the command is incorrect\.?\s*$"
    rf"|^{_SHELL_PREFIX}syntax error near unexpected token"
    rf"|^{_SHELL_PREFIX}unexpected eof while looking for matching"
    r"|^(?:\+ )?\s{0,8}the token '[^'\n]{1,40}' is not a valid statement separator"
    # Iron Jarvis's own hint lines (``sandbox/shell_tool.SEMICOLON_HINT``,
    # ``sandbox/git_bash``): appended as their own line, at its start.
    r"|^\(this shell is windows cmd\.exe: ';' does not separate commands"
    r"|^\(this shell is git for windows' bash, not cmd\.exe",
    re.IGNORECASE,
)
#: cmd.exe's second line of its "not recognized" message.
_CMD_CONTINUATION = re.compile(r"^operable program or batch file\.?\s*$", re.IGNORECASE)
_REFUSED_CMD = re.compile(
    r"^refused:"
    r"|^`cwd` .{0,300}(?:is not a folder|is outside the)",
    re.IGNORECASE,
)
_TIMED_OUT = re.compile(r"^command timed out|did not finish within .{0,40} it was stopped", re.IGNORECASE)
#: The program name a "not recognized" / "command not found" line names.
_PROGRAM = re.compile(
    r"^'([^'\n]{1,80})' is not recognized"
    r"|^(?:bash: )?(?:line \d+: )?([^\s:'\"]{1,80}): command not found",
    re.IGNORECASE,
)

#: A ``delegate`` row whose output shows a run STARTED (its Session row counts it).
_CHILD_RAN = re.compile(
    r"could not finish|reached max steps|agent_run_id=|\bsession=session_", re.IGNORECASE
)
#: The team router's own refusal sentences (``agents/model_team.route_role``,
#: ``harness/team.UNLOCK_NOTE``).
_ROUTER = re.compile(
    r"^(?:no worker could take this|no one on |no team member |iron jarvis could not pick a team member"
    r"|no one on your model team)",
    re.IGNORECASE,
)
_NOT_GIVEN = re.compile(
    r"^unknown tool '|^missing required:|is not one of this agent's tools|^'[^'\n]{0,80}' is not a team role",
    re.IGNORECASE,
)
_REPEAT = re.compile(r"repeated-failure breaker|the same call failed", re.IGNORECASE)

#: Lines Iron Jarvis adds to a command's output (not the command's words).
_ADVISORY = re.compile(
    r"^\s*(?:\[native runtime|\[warning\] sandbox|\[earlier output dropped\])", re.IGNORECASE
)

#: A context window too small (``runtime.context_too_small_result``).
_TOO_SMALL = re.compile(r"context window \([\d,]+ tokens\) is too small", re.IGNORECASE)
_STEP_LIMIT = re.compile(r"reached max steps|ran out of steps|step limit", re.IGNORECASE)
#: A reply that waited and gave up (``harness/patience.tried_words``).
_TRIED = re.compile(r"iron jarvis tried \d+ times", re.IGNORECASE)
#: A restart that cut a reply off (``durable_turns.INTERRUPTED_DETAIL``,
#: ``harness/attempts.CUT_OFF_LINE``).
_RESTART = re.compile(r"^iron jarvis stopped while", re.IGNORECASE)
#: v1.423.0 review: a provider's safety refusal and a key the provider
#: refused, in ``providers/failure_words``' own words (a helper's summary).
_USER_FIX_WORDS = re.compile(
    r"\brefused your key\b|\bdeclined to (?:do|finish) this task\b"
    r"|\bdeclined to answer this conversation\b|\bdeclined to finish this answer\b",
    re.IGNORECASE,
)


def users_to_fix(text: Any) -> bool:
    """True when a helper's failure is the USER's to fix or a provider's own
    call, never Iron Jarvis's (v1.423.0 review — the module's rule held for
    the lead's replies only): a CLI that is not signed in
    (``cli_auth.is_sign_in_refusal``), a key the provider refused, an
    account's limit (``harness/patience``'s reading), a safety refusal.
    Never raises."""
    words = str(text or "")
    if not words:
        return False
    if _USER_FIX_WORDS.search(words):
        return True
    try:
        from ..providers.cli_auth import is_sign_in_refusal

        if is_sign_in_refusal(words):
            return True
    except Exception:  # noqa: BLE001 — a reading fault reads "not the user's"
        pass
    try:
        from ..harness import patience as _patience

        limit = getattr(_patience, "_ACCOUNT_LIMIT_RX", None)
        if limit is not None and limit.search(words):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


# --------------------------------------------------------------------------- #
# the kind of a reviewer's finding (v1.423.0, Wave 3 lane D)
# --------------------------------------------------------------------------- #

#: The FIXED kinds of a reviewer's finding, in the order they are tried (the
#: first that names the finding wins; its "what is wrong" is read first, then
#: its "what to change"). Fixed on purpose, like the coach's taxonomy
#: (``coach/taxonomy``): the same findings always give the same kinds, so "the
#: same kind of finding against one member" is countable across sessions. A
#: finding none of them names has NO kind and is never counted as a repeat.
#: LINEAR on model text: each is one alternation of literal words between
#: word boundaries — no nested or adjacent repetition — read over at most
#: :data:`FINDING_KIND_CHARS` (pinned with a pathological input in a child
#: process with a deadline).
FINDING_KINDS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("security", re.compile(
        r"\b(?:secrets?|passwords?|api[ _-]?keys?|credentials?|injections?|sanitiz\w*|unsanitized"
        r"|unescaped|xss|csrf|path traversal|insecure|unsafe|vulnerab\w*)\b", re.IGNORECASE)),
    ("concurrency", re.compile(
        r"\b(?:race conditions?|races?|deadlocks?|locking|thread[ -]?safe(?:ty)?|threads?"
        r"|concurren\w*|async\w*|awaits?)\b", re.IGNORECASE)),
    ("tests", re.compile(
        r"\b(?:tests?|testing|tested|untested|test cases?|coverage|assertions?|asserts?|pytest"
        r"|vitest|jest)\b", re.IGNORECASE)),
    ("error handling", re.compile(
        r"\b(?:exceptions?|error handling|unhandled|uncaught|try/except|try-except|catch(?:es)?"
        r"|raises?|traceback|crash(?:es|ed)?|swallow\w*)\b", re.IGNORECASE)),
    ("types", re.compile(
        r"\b(?:type hints?|typing|type annotations?|annotations?|mypy|typeerror|type errors?"
        r"|wrong type)\b", re.IGNORECASE)),
    ("edge cases", re.compile(
        r"\b(?:edge cases?|corner cases?|empty|null|nil|undefined|boundar(?:y|ies)|off[ -]by[ -]one"
        r"|out of bounds|overflow|negative|division by zero|validat\w*|unchecked|missing checks?"
        r"|guards?)\b", re.IGNORECASE)),
    ("the request", re.compile(
        r"\b(?:the request|requirements?|not implemented|unimplemented|asked for|missing feature"
        r"|spec)\b", re.IGNORECASE)),
    ("leftovers", re.compile(
        r"\b(?:unused|dead code|leftover|left over|duplicat\w*|redundant|unreachable|scratch files?"
        r"|debug prints?|commented[ -]out|stray)\b", re.IGNORECASE)),
    ("performance", re.compile(
        r"\b(?:slow(?:er|ly)?|performance|quadratic|inefficien\w*|n\+1)\b", re.IGNORECASE)),
    ("docs", re.compile(
        r"\b(?:docs?|docstrings?|documentation|readme|changelog|comments?)\b", re.IGNORECASE)),
    ("style", re.compile(
        r"\b(?:renam\w*|naming|misnamed|names?|style|formatt\w*|lint\w*|typos?|spelling"
        r"|indent\w*|pep ?8)\b", re.IGNORECASE)),
)
#: Each kind as the report says it ("4 findings about tests (missing, …)").
FINDING_KIND_WORDS: dict[str, str] = {
    "security": "security (secrets, injection, unsafe input)",
    "concurrency": "races and concurrency",
    "tests": "tests (missing, broken or too weak)",
    "error handling": "error handling",
    "types": "types",
    "edge cases": "edge cases and missing checks",
    "the request": "parts of the request that were missed",
    "leftovers": "unused, duplicate or leftover code",
    "performance": "performance",
    "docs": "documentation and comments",
    "style": "names and style",
}
#: The most of a finding's part the kinds read (a stored part is at most
#: ``team_findings.MAX_WHAT_CHARS`` / ``MAX_CHANGE_CHARS`` already).
FINDING_KIND_CHARS = 2000
#: A kind counts as REPEATED against one member from this many sessions.
REPEAT_MIN_SESSIONS = 2
#: Examples shown for a repeated kind (the brief: two).
REPEAT_EXAMPLES = 2


def finding_kind(what: Any, change: Any = "") -> str:
    """The FIXED kind of a reviewer's finding (:data:`FINDING_KINDS`) — its
    "what is wrong" first, then its "what to change" — or "" when none names
    it. Pure; never raises."""
    for part in (what, change):
        try:
            text = " ".join(str(part or "").split())[:FINDING_KIND_CHARS]
        except Exception:  # noqa: BLE001
            continue
        if not text:
            continue
        for key, rx in FINDING_KINDS:
            if rx.search(text):
                return key
    return ""


# --------------------------------------------------------------------------- #
# small helpers (pure)
# --------------------------------------------------------------------------- #


def clamp_days(days: Any) -> int:
    """``days`` as an int in [MIN_DAYS, MAX_DAYS] (anything unreadable is the default)."""
    try:
        n = int(days)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return max(MIN_DAYS, min(MAX_DAYS, n))


def bare_thread(session: Any) -> str:
    """A coding session's thread id from ``build:<id>`` / ``<id>`` (an
    attempt's ``~try<n>`` dropped)."""
    sid = str(session or "").strip()
    if sid.startswith("build:"):
        sid = sid[len("build:"):]
    return sid.split("~", 1)[0]


def short_id(session: Any) -> str:
    """A session id cut to its kind + 8 characters (``session_65e1c57a``,
    ``chat_382172c4``, ``chat_382172c4~try1``)."""
    sid = str(session or "")
    if sid.startswith("build:"):
        sid = sid[len("build:"):]
    base, sep, tail = sid.partition("~")
    head, us, rest = base.rpartition("_")
    if us and len(rest) > 8:
        base = f"{head}_{rest[:8]}"
    elif not us and len(base) > 16:
        base = base[:16]
    return base + (f"~{tail}" if sep else "")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


#: v1.423.0 (Wave 3 lane D, item 6): what a value is shown as when it could
#: not be masked, or not be scanned — never the value itself (FAIL CLOSED:
#: this report is pasted into another agent's prompt).
LEFT_OUT_UNMASKED = "[left out: could not be masked]"
LEFT_OUT_UNSCANNED = "[left out: could not be checked]"


def clean(value: Any, limit: int) -> str:
    """ONE line of text that came from a model, a tool, a file or the user:
    masked, then promptguard-scanned (the report is pasted into a prompt),
    then folded to one line and cut — never cut before it is masked.

    v1.423.0 (Wave 3 lane D, item 6): FAIL CLOSED. ``mask_failure_text``
    swallows its own fault and hands the text back UNMASKED, so the old
    "a mask fault never lets a value through" branch here was dead: the mask
    is asked to RAISE on a fault (``strict``) and the value is dropped
    (:data:`LEFT_OUT_UNMASKED`); a scan that cannot run drops it too
    (:data:`LEFT_OUT_UNSCANNED` — the review: the scan is asked to RAISE on
    its own fault too, ``scan_context(strict=True)``, which by default hands
    the text back unscanned)."""
    text = str(value or "")
    if not text:
        return ""
    try:
        from ..providers.failure_words import mask_failure_text

        text = mask_failure_text(text, strict=True)
    except Exception:  # noqa: BLE001 — a mask fault must never let a value through
        return LEFT_OUT_UNMASKED
    try:
        from ..core.promptguard import scan_context

        # v1.423.0 (lane D review): ``strict`` — by default ``scan_context``
        # swallows its own fault and hands the text back UNSCANNED, so the
        # branch below was as dead as the mask's was: asked to RAISE, a scan
        # that cannot run drops the value.
        text = scan_context(text, source="Iron Jarvis's records", cap=None, strict=True).text
    except Exception:  # noqa: BLE001 — an unscanned value is never shown
        return LEFT_OUT_UNSCANNED
    text = " ".join(str(text).split()).replace("`", "'")
    return _cut(text, limit)


_QUOTED = re.compile(r"'[^'\n]{0,200}'|\"[^\"\n]{0,200}\"|`[^`\n]{0,200}`|‘[^’\n]{0,200}’|“[^”\n]{0,200}”")
_UNC = re.compile(r"\\\\[^\s'\"`,;)]+")
#: v1.423.0 review: a drive path runs to its LAST separator on the line (a
#: folder name may hold spaces: ``C:\Users\VR\Open Source QB\a.ts``), then its
#: last part — or the same error about two files reads as two problems.
_WINPATH = re.compile(r"\b[A-Za-z]:[\\/](?:[^'\"`\n]*[\\/])?[^\s'\"`,;)\\/]*")
_SLASHPATH = re.compile(r"(?<![\w<])(?:\.{0,2}[\\/])?[\w.\-]+(?:[\\/][\w.\-]+)+")
_FILE = re.compile(r"\b[\w\-]+\.(?:py|ts|tsx|js|jsx|mjs|cjs|json|md|txt|toml|ya?ml|css|html|sql|sh|ps1|bat|cmd|exe|diff|log|ini|cfg|lock)\b", re.IGNORECASE)
_ID = re.compile(r"\b[a-z]+_[0-9a-f]{6,}\b", re.IGNORECASE)
_HEX = re.compile(r"\b[0-9a-f]{7,}\b", re.IGNORECASE)
_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def shape(text: Any) -> str:
    """The error's SHAPE (the grouping key): masked, then quoted text, paths,
    file names, ids and numbers normalised, spaces folded, cut. Two errors that
    differ only in which file or program they name are one problem."""
    raw = str(text or "")
    try:
        from ..providers.failure_words import mask_failure_text

        # v1.423.0 (lane D, item 6): a mask fault RAISES here (``strict``) —
        # the key is then empty, never the unmasked text.
        raw = mask_failure_text(raw, strict=True)
    except Exception:  # noqa: BLE001
        raw = ""
    s = _QUOTED.sub("'…'", raw)
    s = _UNC.sub("<path>", s)
    s = _WINPATH.sub("<path>", s)
    s = _SLASHPATH.sub("<path>", s)
    s = _FILE.sub("<file>", s)
    s = _ID.sub("<id>", s)
    s = _HEX.sub("N", s)
    s = _NUM.sub("N", s)
    return _cut(" ".join(s.split()), SHAPE_CHARS)


def split_failure(output: Any) -> tuple[str, list[str]]:
    """``(header, body lines)`` of a failed call's ledger text
    (``registry.compose_failure_text``: the tool's error, then ``[output]``,
    then the output's tail), Iron Jarvis's own advisory lines removed."""
    text = str(output or "")
    head, sep, body = text.partition("\n[output]\n")
    lines = [ln for ln in body.splitlines() if ln.strip() and not _ADVISORY.match(ln)] if sep else []
    return head.strip(), lines


def _first_line(text: str) -> str:
    for ln in str(text or "").splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def classify_call(tool: str, output: Any, denied_kind: str = "") -> "tuple[str, str] | None":
    """``(kind, the line that shows it)`` for one FAILED call, or None when it
    is left out (the module docstring's rule). Pure."""
    tool = str(tool or "")
    text = str(output or "")
    kind_word = str(denied_kind or "").strip().lower()
    head, body = split_failure(text)
    if _NOTHING_ASKED.search(head):
        return "ask_not_carried", head
    if kind_word in _USER_DENIED_KINDS:
        return None
    if any(m in head.lower() for m in _STOP_MARKERS):
        return None
    if kind_word in _REPEAT_KINDS or _REPEAT.search(head):
        return "repeated_call", head
    if kind_word in _NOT_GIVEN_KINDS or _NOT_GIVEN.search(head):
        return "tool_not_given", head
    if tool in HELPER_TOOLS:
        if _CHILD_RAN.search(text):
            return None  # the helper's own Session row is the record
        if users_to_fix(head):
            return None  # a sign-in, a key, a limit: the user's to fix
        if _ROUTER.search(head):
            return "router_refused", head
        return "helper_not_started", head
    if tool in COMMAND_TOOLS:
        if _TIMED_OUT.search(head):
            return "command_timed_out", head
        if _REFUSED_CMD.search(head):
            return "command_refused", head
        # The header is the tool's / Iron Jarvis's own words; an output line
        # counts only when it IS the shell's message (``_*_LINE``).
        if _WRONG_SHELL.search(head):
            return "command_wrong_shell", head
        for ln in body:
            if _WRONG_SHELL_LINE.search(ln.rstrip()):
                return "command_wrong_shell", ln.strip()
        if _NOT_FOUND.search(head):
            return "command_not_found", head
        for ln in body:
            if _NOT_FOUND_LINE.search(ln.rstrip()):
                return "command_not_found", ln.strip()
        return None  # it RAN and exited non-zero: the user's own work
    return "tool_failed", head or _first_line(text)


def group_shape(kind: str, line: str) -> str:
    """The SHAPE a problem is grouped by: for a command that could not run,
    the marker that showed it ("is not recognized as an internal or external
    command", "was unexpected at this time", …) — never the line, which names
    a different program or token every time; the timeouts and the breaker's
    refusals are one shape each; anything else is :func:`shape` of its line."""
    rx = {"command_not_found": _NOT_FOUND, "command_wrong_shell": _WRONG_SHELL}.get(kind)
    if rx is not None:
        m = rx.search(str(line or ""))
        if m:
            return m.group(0).lower()
    if kind == "command_timed_out":
        return "timed out"
    if kind == "repeated_call":
        return "repeated"
    return shape(line)


def program_of(line: str) -> str:
    """The program a "not recognized" / "command not found" line names."""
    m = _PROGRAM.search(str(line or "").strip())
    if not m:
        return ""
    return (m.group(1) or m.group(2) or "").strip()


def failure_example(output: Any) -> str:
    """A failed call's own words for "What happened": the tool's error and
    the output's tail with Iron Jarvis's advisory lines removed (raw — the
    caller cleans it)."""
    head, body = split_failure(output)
    return " · ".join(p for p in [head, " ".join(ln.strip() for ln in body)] if p)


def command_failure_words(output: Any) -> str:
    """A command that could NOT run, in the words that SHOW it (v1.423.0
    review): the tool's header ("exit 255", "command timed out") and only the
    output lines that are the shell's own message or Iron Jarvis's hint
    (``_NOT_FOUND_LINE`` / ``_WRONG_SHELL_LINE``, cmd.exe's second line of
    "not recognized"). Never the rest of what the command printed: a line
    like ``type clients.csv & tail -5`` printed the user's client file before
    the pipe failed, and this report is pasted into another agent's prompt.
    Raw — the caller cleans it."""
    head, body = split_failure(output)
    kept: list[str] = []
    after_marker = False
    for ln in body:
        line = ln.rstrip()
        if _NOT_FOUND_LINE.search(line) or _WRONG_SHELL_LINE.search(line):
            kept.append(line.strip())
            after_marker = True
        elif after_marker and _CMD_CONTINUATION.search(line.strip()):
            kept.append(line.strip())
            after_marker = False
        else:
            after_marker = False
    return " · ".join(p for p in [head, " ".join(kept)] if p)


#: The argument names a call's evidence row leads with (where it acted).
_PATH_KEYS = ("path", "file_path", "paths", "file", "folder", "cwd", "url", "pattern", "glob", "role")
#: An argument value longer than this is shown by its size, never its text
#: (a file's content, an edit's new text: the user's work, and the cap would
#: cut the path off the row).
ARG_VALUE_CHARS = 80


def _sized(value: Any) -> Any:
    """``value`` with every string longer than :data:`ARG_VALUE_CHARS`
    replaced by its size (recursively)."""
    if isinstance(value, str):
        return value if len(value) <= ARG_VALUE_CHARS else f"<{len(value):,} characters>"
    if isinstance(value, dict):
        return {str(k): _sized(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sized(v) for v in value]
    return value


def args_words(tool: str, args_json: Any) -> str:
    """A call's arguments as one line (raw — the caller cleans it).

    v1.423.0 review: a command tool's command with every here-document's
    BODY left out (``harness/finish.strip_heredocs`` — the body is the file
    the model meant to write, not the command's shape); any other tool's
    arguments as JSON with WHERE it acted first (``_PATH_KEYS``) and every
    long text shown by its size. Sorted JSON put ``content`` / ``new`` first,
    so the 200-character row was the user's file text and the path was cut
    off it."""
    try:
        args = json.loads(args_json) if isinstance(args_json, str) else args_json
    except (TypeError, ValueError):
        return str(_sized(str(args_json or "")))
    if not isinstance(args, dict):
        return str(_sized(args) if args is not None else "")
    if tool in COMMAND_TOOLS and isinstance(args.get("command"), str):
        command = args["command"]
        try:
            from ..harness.finish import strip_heredocs

            command = strip_heredocs(command)
        except Exception:  # noqa: BLE001 — a reading fault shows the size, never the text
            command = str(_sized(command))
        return command
    lead = [k for k in _PATH_KEYS if k in args]
    rest = sorted(str(k) for k in args if k not in lead)
    # Where it acted is shown whole (the row's own cap still bounds it);
    # every other long value by its size.
    ordered = {str(k): (args[k] if k in lead else _sized(args[k])) for k in [*lead, *rest]}
    try:
        return json.dumps(ordered, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(ordered)


def model_words(provider: Any, model: Any) -> str:
    p, m = str(provider or "").strip(), str(model or "").strip()
    return " · ".join(x for x in (p, m) if x)


def member_name(agent_name: Any, agent_type: Any) -> str:
    """The member a helper / teammate run worked as: a custom agent's name,
    else "a <type> helper"."""
    name = str(agent_name or "").strip()
    for prefix in ("custom:", "remote:", "dynamic:"):
        if name.startswith(prefix):
            return name[len(prefix):] or name
    base = name or str(getattr(agent_type, "value", agent_type) or "").strip().lower()
    return f"a {base} helper" if base else "a helper"


def os_words() -> str:
    """The operating system as the report states it. Never raises (never asks
    WMI: ``sys.getwindowsversion`` only)."""
    try:
        if sys.platform == "win32":
            v = sys.getwindowsversion()
            name = "Windows 11" if v.major == 10 and v.build >= 22000 else f"Windows {v.major}"
            return f"{name} ({v.major}.{v.minor}.{v.build})"
        import platform as _platform

        return " ".join(x for x in (_platform.system(), _platform.release()) if x) or "not known"
    except Exception:  # noqa: BLE001
        return "not known"


def _utc(value: Any) -> "datetime | None":
    """An aware UTC datetime from a SQLite value (naive = UTC), an ISO string
    or epoch milliseconds; None when unreadable."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def when(dt: "datetime | None") -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if dt else "time not recorded"


def _now() -> datetime:
    """The clock (a seam: the route's tests hold it still)."""
    return datetime.now(timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# what gather() collects
# --------------------------------------------------------------------------- #


@dataclass
class Occurrence:
    """One incident, with its RAW values (cleaned only when shown)."""

    kind: str
    who: str
    model: str
    tool: str
    shape: str
    surface: str
    session: str
    at: "datetime | None"
    example: str = ""
    args: str = ""
    error: str = ""
    program: str = ""
    #: A plain fact for the evidence row that is no error ("in round 3").
    note: str = ""
    #: The name the MODEL called the tool by (its dialect: "Bash", "Agent"),
    #: when it differs from Iron Jarvis's own (``ToolInvocation.called_as``).
    called_as: str = ""
    #: v1.423.0 (lane D): a reviewer's finding — the reply it belongs to
    #: (the line's ``turnId``), the place it names, the finding itself
    #: ("R<n>: what is wrong — what to change") and the lead's reason when
    #: it said the finding did not apply.
    reply: str = ""
    place: str = ""
    finding: str = ""
    answer: str = ""


@dataclass
class Problem:
    kind: str
    who: str
    model: str
    tool: str
    shape: str
    surface: str
    count: int
    first: "datetime | None"
    last: "datetime | None"
    sessions: list[str]
    example: str
    evidence: list[dict[str, str]]
    programs: list[tuple[str, int]] = field(default_factory=list)
    #: ``(total, noun)`` — "N of M <noun>"; None when there is no total.
    out_of: "tuple[int, str] | None" = None
    #: v1.423.0 (lane D): how "N of M <noun> …" ends ("" = "failed this way"
    #: for a tool, "went this way" otherwise — the older kinds' words).
    verb: str = ""
    #: 21-a (scope "everywhere"): the module the fault was raised in, read
    #: from the error's own frames (``failure_kind.shape_id``); it leads
    #: "Where in Iron Jarvis". "" otherwise.
    where: str = ""


@dataclass
class Gathered:
    version: str
    os: str
    days: int
    since: datetime
    until: datetime
    scope_id: str = ""
    scope_title: str = ""
    sessions: int = 0
    pieces: int = 0
    low_trust_left_out: int = 0
    #: v1.423.0 review: a lead's calls whose coding session's replies could
    #: not be read (unreadable, or the session is gone) — whether they ran in
    #: a low-trust reply is not known, so they are left out (fail closed).
    unknown_trust_left_out: int = 0
    #: v1.423.0 (lane D): the reviewers' findings read (asked, in the window,
    #: from a reply whose trust is known to be full) — and those left out
    #: because their session's replies could not be read (fail closed).
    findings: int = 0
    findings_unknown_left_out: int = 0
    #: v1.423.0 (lane D review): replies still running when the report was
    #: made — nothing they ran is read until they end (their trust is not
    #: settled), and the report says so.
    running_left_out: int = 0
    #: v1.423.0 (lane E, a round-2 review leftover): "Try on several models"
    #: ATTEMPTS (``build:<id>~try<n>``) whose calls were left out — those
    #: whose card row says they ended at LOW trust, and those whose trust is
    #: NOT KNOWN (no row says "full": an attempt that failed with an error
    #: frame saying nothing, one stopped or cut off, a card from before the
    #: row kept its trust, or a call no row's time span holds). Fail closed.
    attempts_low_left_out: int = 0
    attempts_unknown_left_out: int = 0
    #: v1.508.0 (``harness/failure_kind``): failed calls left out because the
    #: model put its own mistake right (a later call of the same tool on the
    #: same target worked), and intentional negative tests (a placeholder
    #: meant to fail). ``model_mistakes`` counts every model mistake read.
    model_mistakes: int = 0
    recovered_left_out: int = 0
    probes_left_out: int = 0
    #: Problem reports, Phase 2a: failed calls the classifier could not
    #: place (listed as "A tool call that failed", named in the header).
    unclassified: int = 0
    #: R0.2: Local only work left out — the coding sessions (whole), the
    #: helper or teammate runs outside them, and those whose Local only
    #: setting could not be read (fail closed). ``scope_local_only`` is
    #: "local" / "unknown" when the ONE session asked for is (or may be)
    #: Local only: then nothing else is read.
    local_only_sessions_left_out: int = 0
    local_only_runs_left_out: int = 0
    local_only_unknown_left_out: int = 0
    scope_local_only: str = ""
    unreadable: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    #: 21-a: the scope read (:data:`SCOPE_CODING`, or :data:`SCOPE_EVERYWHERE`:
    #: ONE tool's failed calls in plain chat and agent runs, ``tool``), and
    #: for the latter what it read and what it left out.
    scope: str = "coding"
    tool: str = ""
    chats: int = 0
    runs: int = 0
    #: Real faults and missing abilities among the calls read (never a
    #: model's mistake): what a fix to Iron Jarvis's own code is made from.
    faults: int = 0
    local_only_chats_left_out: int = 0
    local_only_chats_unknown_left_out: int = 0
    coding_left_out: int = 0
    #: 21-a review: plain chat calls placed in their REPLY (the chat's usage
    #: row, ``AgentRun`` ``session_id="chat"``): those in a reply that ran at
    #: low trust, and those whose reply (or its chat) is not known — no reply
    #: row holds the call, its chat is not saved, gone, or its lines or setup
    #: cannot be read (fail closed).
    low_trust_chats_left_out: int = 0
    chat_reply_unknown_left_out: int = 0


# --------------------------------------------------------------------------- #
# gather — BLOCKING, never raises (except UnknownSession)
# --------------------------------------------------------------------------- #


def _rows(engine: Any, sql: str, **params: Any) -> list[tuple]:
    from sqlalchemy import text

    from ..core.db import session_scope

    with session_scope(engine) as db:
        return [tuple(r) for r in db.exec(text(sql).bindparams(**params)).all()]  # type: ignore[call-overload]


def _naive(dt: datetime) -> str:
    """A bind value SQLite compares as text the way it stores datetimes."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


class _LeadModels:
    """The model a coding session's lead used at a given time: the chat
    usage row (``AgentRun``, ``session_id = 'chat'``, ``thread_id`` = the
    session) whose turn covers the moment, else the nearest turn after it,
    else the newest before it, else the session's own setup."""

    def __init__(self, runs: "dict[str, list[tuple[datetime, datetime, str]]]",
                 setups: "dict[str, str]") -> None:
        self.runs = runs
        self.setups = setups

    def at(self, thread: str, dt: "datetime | None") -> str:
        spans = self.runs.get(thread) or []
        if dt is not None and spans:
            for start, end, words in spans:
                if start <= dt <= end:
                    return words
            after = [s for s in spans if s[1] >= dt]
            if after:
                return min(after, key=lambda s: s[1])[2]
            return max(spans, key=lambda s: s[1])[2]
        if spans:
            return spans[-1][2]
        return self.setups.get(thread, "")


def _scope_clause(prefix: str, scope: str) -> tuple[str, dict[str, Any]]:
    """The SQL that keeps a ToolInvocation (alias ``t``) joined to its
    Session (alias ``s``) to the coding sessions and their team."""
    from ..agents.team import MISSION_MEMBER_ORIGIN
    from ..harness.helpers import BUILD_SESSION_OPTION, HELPER_ORIGIN

    if scope:
        build = f"build:{scope}"
        return (
            f"({prefix}t.session_id = :b OR substr({prefix}t.session_id, 1, :tn) = :bt "
            f"OR ({prefix}s.origin = :ho AND json_valid({prefix}s.options_json) "
            f"AND json_extract({prefix}s.options_json, :key) = :thread))"
        ), {"b": build, "bt": build + "~", "tn": len(build) + 1, "ho": HELPER_ORIGIN,
            "key": f"$.{BUILD_SESSION_OPTION}", "thread": scope}
    return (
        f"(substr({prefix}t.session_id, 1, 6) = 'build:' OR {prefix}s.origin IN (:ho, :mo))"
    ), {"ho": HELPER_ORIGIN, "mo": MISSION_MEMBER_ORIGIN}


def _who_of_session(origin: Any, agent_name: Any, agent_type: Any,
                    provider: Any, model: Any) -> tuple[str, str, str]:
    """``(who, model words, surface)`` of a helper / teammate run."""
    from ..agents.team import MISSION_MEMBER_ORIGIN

    surface = "an objective's teammate" if origin == MISSION_MEMBER_ORIGIN else "a coding session's helper"
    return member_name(agent_name, agent_type), model_words(provider, model), surface


def _lead_who(session_id: str) -> str:
    sid = str(session_id or "")
    if "~try" in sid:
        return f"an attempt ({sid.split('~', 1)[1]})"
    return "the lead"


#: The calls Iron Jarvis makes ITSELF inside a coding session's reply
#: (``ToolInvocation.called_as``, ``harness/finish.HARNESS_CALLED_AS``) —
#: never the lead's: a coding agent sent to the model's prompt for a command
#: the finish check re-ran would look in the wrong place.
_HARNESS_WHO: dict[str, str] = {
    "finish check": "Iron Jarvis's finish check",
    "project check": "Iron Jarvis's project checks",
}
#: The module that makes each of those calls (it leads "Where in Iron Jarvis").
_HARNESS_MODULES: dict[str, str] = {
    "Iron Jarvis's finish check": "src/iron_jarvis/harness/finish.py",
    "Iron Jarvis's project checks": "src/iron_jarvis/harness/checkers.py",
}
#: The finish check's team review (``harness/finish.REVIEW_CALLED_AS``).
REVIEW_CALLED_AS = "team review"
#: v1.423.0 (lane E): an attempt's tool session is ``build:<id>~try<n>``
#: (``harness/attempts.SID_SEP``); a call is placed in its card row's time
#: span (``since`` / ``ended``, epoch milliseconds) give or take this much.
_ATTEMPT_SEP = "~"
_ATTEMPT_SLACK_MS = 2000


def _harness_who(session_id: str, called_as: Any) -> str:
    """Who made a coding session's call: Iron Jarvis's own check, or the lead
    (or an attempt)."""
    return _HARNESS_WHO.get(str(called_as or ""), "") or _lead_who(session_id)


# --------------------------------------------------------------------------- #
# R0.2: Local only work (left out, counted, said)
# --------------------------------------------------------------------------- #

LOCAL = "local"
UNKNOWN = "unknown"


def _local_flag_sql(col: str) -> str:
    """A run's own Local only flag read in SQL from its options column: the
    value of ``local_only`` (JSON true reads 1), 0 when it has no options and
    -1 when its options cannot be read (fail closed)."""
    return (
        f"CASE WHEN {col} IS NULL OR trim({col}) = '' THEN 0 WHEN json_valid({col}) "
        f"THEN json_extract({col}, '$.local_only') ELSE -1 END"
    )


def _flag_state(value: Any) -> str:
    """:data:`LOCAL` / :data:`UNKNOWN` / "" for a value :func:`_local_flag_sql`
    read. Anything that is not plainly off counts as on (fail closed)."""
    if value is None or value is False:
        return ""
    if isinstance(value, (int, float)):
        return UNKNOWN if value == -1 else (LOCAL if value else "")
    return "" if str(value).strip().lower() in ("", "0", "false", "null") else LOCAL


def _line_ran_local_only(m: Any) -> bool:
    """A coding session's line that says its turn ran Local only: the turn's
    own mark on its question and reply (``localOnly``, ``routes/build``: also
    on a reply that failed or was stopped, which keeps no route), the route's
    receipt (``egress.route_flags``) or a Local only refusal."""
    if not isinstance(m, dict):
        return False
    if m.get("localOnly") is True:
        return True
    route = m.get("route")
    if isinstance(route, dict) and route.get("local_only") is True:
        return True
    return str(m.get("errorKind") or "") == "local_only"


def _reply_kept_no_route(m: Any, since: "datetime | None") -> bool:
    """A coding session's reply line that kept no route (the reply failed or
    was stopped, ``daemon/routes/build``) and no ``localOnly`` mark (written
    since R0.2 for a Local only turn; a line from before it may lack it): the
    bus's stamp is then the one record that it ran Local only. Only one that
    ended in the window, or whose time cannot be read: the stamps are read for
    the window."""
    if not isinstance(m, dict) or m.get("role") != "assistant" or isinstance(m.get("route"), dict):
        return False
    at = _utc(m.get("at"))
    return at is None or since is None or at >= since


class _LocalOnlyWork:
    """Which coding sessions and runs ran Local only (:func:`_local_only_work`)
    and what was left out because of it (counted once each)."""

    def __init__(self, *, threads: set[str], unknown_threads: set[str], runs: set[str],
                 read_threads: set[str], saved: "frozenset[str] | None") -> None:
        self.threads = threads
        self.unknown_threads = unknown_threads
        self.runs = runs
        self.read_threads = read_threads
        #: every saved chat switched Local only now (``egress.local_only_thread_ids``),
        #: None when it could not be read.
        self.saved = saved
        self.sessions_out: set[str] = set()
        self.runs_out: set[str] = set()
        self.unknown_out: set[str] = set()
        self.stamps_unread = False

    def thread(self, thread: str) -> str:
        """A coding session's state: :data:`LOCAL`, :data:`UNKNOWN` (its setup
        could not be read) or ""."""
        if thread in self.threads:
            return LOCAL
        # H-17: a setup this module could not parse is UNKNOWN (said as "could
        # not be read") before the saved set is asked, which now holds such a
        # chat as Local only too: either way it is left out (fail closed).
        if thread in self.unknown_threads:
            return UNKNOWN
        if self.saved is not None and thread in self.saved:
            return LOCAL
        return ""

    def run(self, sid: str, flag: Any, build: Any) -> str:
        """A helper or teammate run's state: its own flag, the bus's stamp, or
        the state of the coding session it worked for (one whose replies were
        not read and the saved Local only chats unreadable: not known)."""
        state = _flag_state(flag)
        if state:
            return state
        if sid in self.runs:
            return LOCAL
        b = str(build or "")
        if b:
            state = self.thread(b)
            if state:
                return state
            if b not in self.read_threads and self.saved is None:
                return UNKNOWN
        return ""

    def leave_out(self, state: str, *, thread: str = "", run: str = "", build: Any = "") -> None:
        """Count one thing left out: the WHOLE coding session when it is the
        session that is (or may be) Local only, else the one run."""
        b = str(build or "")
        if not thread and b and self.thread(b) == state:
            thread = b
        if state == LOCAL:
            (self.sessions_out if thread else self.runs_out).add(thread or run)
        else:
            self.unknown_out.add(f"t:{thread}" if thread else f"r:{run}")


def _local_only_work(engine: Any, *, threads: list[tuple],
                     lines_by_thread: "dict[str, list[dict[str, Any]]]", helpers: "list[tuple] | None",
                     lo: str, hi: str, since: "datetime | None" = None) -> "_LocalOnlyWork":
    """R0.2: which coding sessions ran Local only, read BEFORE anything else
    so every source leaves the same sessions out (the module docstring).
    *threads* are the read ``(id, title, messages, setup)`` rows, *helpers*
    the helper / teammate rows read for the window (``[11]`` = the coding
    session, ``[13]`` = the run's own flag), *since* the window's start.
    BLOCKING; never raises. Its ``stamps_unread`` is True when the stamps
    could not be listed (named last, under "Could not read"); then a read
    session with a reply in the window that kept no route, and nothing else
    saying Local only, is not known (fail closed)."""
    local: set[str] = set()
    unknown: set[str] = set()
    runs: set[str] = set()
    read: set[str] = set()
    for row in threads:
        tid = str(row[0])
        read.add(tid)
        raw = row[3]
        if raw:
            try:
                setup = json.loads(raw)
            except (TypeError, ValueError):
                setup = None
            if not isinstance(setup, dict):
                unknown.add(tid)  # a setup that cannot be read: fail closed
            else:
                from ..providers import egress as _egress

                if _egress.setup_says_local_only(raw):
                    local.add(tid)
        if any(_line_ran_local_only(m) for m in lines_by_thread.get(tid, ())):
            local.add(tid)
    for row in helpers or ():
        if _flag_state(row[13]) == LOCAL and row[11]:
            local.add(str(row[11]))
    # The bus's stamp (``core/events.EventBus._stamp_local_only``) on a call
    # of a coding session or a run: the record of a Local only reply that
    # failed after a call, also from before the lines' ``localOnly`` mark.
    # One DISTINCT read over the window.
    try:
        types = ", ".join(f"'{t}'" for t in STAMPED_EVENT_TYPES)
        for (sid,) in _rows(
            engine,
            f"SELECT DISTINCT session_id FROM eventrecord WHERE type IN ({types}) AND created_at >= :lo "
            "AND created_at <= :hi AND session_id IS NOT NULL AND instr(payload_json, '\"local_only\"') > 0 "
            "AND json_valid(payload_json) AND json_extract(payload_json, '$.local_only') = 1",
            lo=lo, hi=hi,
        ):
            sid = str(sid or "")
            if sid.startswith("build:"):
                local.add(bare_thread(sid))
            elif sid:
                runs.add(sid)
    except Exception:  # noqa: BLE001 — named; each event read later keeps its own stamp
        log.warning("fix request: the Local only stamps unreadable", exc_info=True)
        stamps_unread = True
    else:
        stamps_unread = False
    if stamps_unread:
        # FAIL CLOSED: a reply that failed or was stopped keeps no route, and
        # one from before the ``localOnly`` mark keeps nothing else either:
        # its stamp is the one record that it ran Local only. Without the
        # stamps, a session with such a reply (nothing else saying Local only)
        # is not known. (A run's own ``options.local_only`` is written when it
        # is made, ``orchestrator.create_session``: its stamp is a second record.)
        for tid, msgs in lines_by_thread.items():
            if tid not in local and any(_reply_kept_no_route(m, since) for m in msgs):
                unknown.add(tid)
    saved: "frozenset[str] | None" = None
    try:
        from ..providers import egress as _egress

        saved = _egress.local_only_thread_ids(engine)
    except Exception:  # noqa: BLE001 — None: a session not read is not known
        saved = None
    work = _LocalOnlyWork(threads=local, unknown_threads=unknown, runs=runs, read_threads=read, saved=saved)
    work.stamps_unread = stamps_unread
    return work


def gather(engine: Any, *, days: Any = DEFAULT_DAYS, session: Any = "", now: "datetime | None" = None,
           version: "str | None" = None, os_name: "str | None" = None, scope: str = SCOPE_CODING,
           tool: str = "") -> Gathered:
    """What the records say (the module docstring). BLOCKING; never raises,
    except :class:`UnknownSession` for a ``session`` that names no coding
    session (when the sessions could be read).

    21-a: ``scope="everywhere"`` reads ONE ``tool``'s failed calls in plain
    chat and agent runs instead (:func:`_gather_everywhere`): the report for
    a fix to Iron Jarvis's own code made from a tool that kept failing."""
    if scope == SCOPE_EVERYWHERE:
        return _gather_everywhere(engine, tool=str(tool or ""), days=days, now=now, version=version,
                                  os_name=os_name)
    days = clamp_days(days)
    until = (now or _now()).astimezone(timezone.utc)
    since = until - timedelta(days=days)
    if version is None:
        try:
            from .. import __version__ as version  # type: ignore[no-redef]
        except Exception:  # noqa: BLE001
            version = "not known"
    out = Gathered(version=str(version), os=os_name if os_name is not None else os_words(),
                   days=days, since=since, until=until)
    scope = bare_thread(session)
    s_lo, s_hi = _naive(since), _naive(until)
    occurrences: list[Occurrence] = []

    # ---- the coding sessions (and the scoped one) ------------------------ #
    threads: list[tuple] = []
    try:
        if scope:
            found = _rows(engine, "SELECT id, title FROM chatthreadrecord WHERE id = :id AND surface = 'build'",
                          id=scope)
            if not found:
                raise UnknownSession(scope)
            out.scope_id = scope
            out.scope_title = clean(found[0][1], TITLE_CHARS)
            threads = _rows(
                engine,
                "SELECT id, title, messages_json, setup_json FROM chatthreadrecord WHERE id = :id",
                id=scope,
            )
        else:
            threads = _rows(
                engine,
                "SELECT id, title, messages_json, setup_json FROM chatthreadrecord "
                "WHERE surface = 'build' AND updated_at >= :lo ORDER BY updated_at DESC LIMIT :n",
                lo=s_lo, n=MAX_THREADS,
            )
    except UnknownSession:
        raise
    except Exception:  # noqa: BLE001
        log.warning("fix request: coding sessions unreadable", exc_info=True)
        out.unreadable.append("the coding sessions' replies")
        if scope:
            out.scope_id = scope

    setups: dict[str, str] = {}
    lines_by_thread: dict[str, list[dict[str, Any]]] = {}
    #: v1.423.0 review: the sessions whose lines WERE read — a lead's call
    #: is read only from one of these (whether its reply ended at low trust
    #: is known only from the reply's line; unreadable or gone = left out).
    known_threads: set[str] = set()
    for row in threads:
        tid = str(row[0])
        try:
            setup = json.loads(row[3] or "{}") if row[3] else {}
        except (TypeError, ValueError):
            setup = {}
        if isinstance(setup, dict):
            setups[tid] = model_words(setup.get("provider"), setup.get("model"))
        try:
            msgs = json.loads(row[2] or "[]")
        except (TypeError, ValueError):
            msgs = None
        if isinstance(msgs, list):
            known_threads.add(tid)
        lines_by_thread[tid] = [m for m in msgs if isinstance(m, dict)] if isinstance(msgs, list) else []

    # ---- helper / teammate runs: READ here (R0.2: a helper that ran Local
    # only marks its coding session before any source is read), used below.
    from ..agents.team import MISSION_MEMBER_ORIGIN
    from ..harness.helpers import BUILD_SESSION_OPTION, HELPER_ORIGIN, REVIEW_ONLY_OPTION

    helper_rows: "list[tuple] | None" = None
    helper_fault: "Exception | None" = None
    try:
        if scope:
            helper_rows = _rows(
                engine,
                "SELECT id, origin, agent_name, agent_type, provider, model, status, summary, "
                "failure_detail, trust, created_at, json_extract(options_json, :key), "
                f"json_extract(options_json, :rkey), {_local_flag_sql('options_json')} FROM session "
                "WHERE origin = :ho AND json_valid(options_json) AND json_extract(options_json, :key) = :t "
                "AND created_at >= :lo AND created_at <= :hi ORDER BY created_at DESC LIMIT :n",
                ho=HELPER_ORIGIN, key=f"$.{BUILD_SESSION_OPTION}", t=scope, lo=s_lo, hi=s_hi,
                n=MAX_HELPER_RUNS, rkey=f"$.{REVIEW_ONLY_OPTION}",
            )
        else:
            helper_rows = _rows(
                engine,
                "SELECT id, origin, agent_name, agent_type, provider, model, status, summary, "
                "failure_detail, trust, created_at, CASE WHEN json_valid(options_json) "
                "THEN json_extract(options_json, :key) END, CASE WHEN json_valid(options_json) "
                f"THEN json_extract(options_json, :rkey) END, {_local_flag_sql('options_json')} FROM session "
                "WHERE origin IN (:ho, :mo) AND created_at >= :lo AND created_at <= :hi "
                "ORDER BY created_at DESC LIMIT :n",
                ho=HELPER_ORIGIN, mo=MISSION_MEMBER_ORIGIN, key=f"$.{BUILD_SESSION_OPTION}",
                rkey=f"$.{REVIEW_ONLY_OPTION}", lo=s_lo, hi=s_hi, n=MAX_HELPER_RUNS,
            )
    except Exception as exc:  # noqa: BLE001 — named where the runs are read
        helper_fault = exc

    # ---- R0.2: Local only work (the module docstring) ---------------------- #
    # (Not ``lw``: the replies' loop below uses that name for a review's words.)
    local_work = _local_only_work(engine, threads=threads, lines_by_thread=lines_by_thread,
                                  helpers=helper_rows, lo=s_lo, hi=s_hi, since=since)
    if scope:
        state = local_work.thread(scope)
        if state:
            # ONE session asked for that is (or may be) Local only: nothing
            # else is read, and its title is not said either.
            out.scope_title = ""
            out.scope_local_only = state
            if state == LOCAL:
                out.local_only_sessions_left_out = 1
            else:
                out.local_only_unknown_left_out = 1
            return out

    # Low-trust replies: their time windows (the lead's calls inside are
    # never read), or the whole session's lead calls when a window is missing.
    low_windows: dict[str, list[tuple[datetime, datetime]]] = {}
    low_all: set[str] = set()
    replies: list[tuple[str, dict[str, Any], "datetime | None"]] = []
    for tid, msgs in lines_by_thread.items():
        local_state = local_work.thread(tid)
        for m in msgs:
            if m.get("role") != "assistant":
                continue
            at = _utc(m.get("at"))
            if at is None or not (since <= at <= until):
                continue
            if local_state:
                local_work.leave_out(local_state, thread=tid)
                continue  # R0.2: nothing of a Local only session is read
            if str(m.get("trust") or "").strip().lower() == "low":
                out.low_trust_left_out += 1
                timing = m.get("timing") if isinstance(m.get("timing"), dict) else {}
                start, end = _utc(timing.get("startedAt")), _utc(timing.get("endedAt"))
                if start and end:
                    low_windows.setdefault(tid, []).append((start, end))
                else:
                    low_all.add(tid)
                continue
            replies.append((tid, m, at))

    # v1.423.0 (lane D review): a reply STILL RUNNING has no line yet, so no
    # low window — and its trust is settled only when it ends (a taint can
    # land at any moment; its kept record is saved once a round). Nothing it
    # ran is read yet: the lead's calls (and findings) from its start on are
    # left out, and said. Its ``ChatTurnRecord`` reads "running" from its
    # first frame until its end is written, AFTER its line — no moment when
    # neither covers it. FAIL CLOSED: when the records cannot be read, every
    # call after a session's newest kept line is left out.
    running_from: dict[str, datetime] = {}
    try:
        sql = "SELECT thread_id, started_at FROM chatturnrecord WHERE status = 'running'"
        rparams: dict[str, Any] = {}
        if scope:
            sql, rparams["t"] = sql + " AND thread_id = :t", scope
        for tid, started in _rows(engine, sql, **rparams):
            tid = str(tid or "")
            if tid not in known_threads or local_work.thread(tid):
                continue  # R0.2: a Local only session is left out whole, never "running"
            begun = _utc(started) or since
            out.running_left_out += 1
            if tid not in running_from or begun < running_from[tid]:
                running_from[tid] = begun
    except Exception:  # noqa: BLE001
        log.warning("fix request: the running replies unreadable", exc_info=True)
        out.unreadable.append("which replies are still running")
        for tid in known_threads:
            ends = [
                e for e in (
                    _utc((m.get("timing") or {}).get("endedAt")) if isinstance(m.get("timing"), dict) else None
                    for m in lines_by_thread.get(tid, []) if m.get("role") == "assistant"
                ) if e is not None
            ]
            running_from[tid] = max(ends) if ends else since

    def _in_low(thread: str, dt: "datetime | None") -> bool:
        if thread not in known_threads:
            return True  # fail closed: its replies (and their trust) were not read
        begun = running_from.get(thread)
        if begun is not None and (dt is None or dt >= begun):
            return True  # a reply still running (or not known): its trust is not settled
        if thread in low_all:
            return True
        if dt is None:
            return bool(low_windows.get(thread))
        return any(a <= dt <= b for a, b in low_windows.get(thread, ()))

    # v1.423.0 (lane E, a round-2 review leftover): "TRY ON SEVERAL MODELS".
    # An attempt runs as its own stream-lane turn (``build:<id>~try<n>``) and
    # its trust is NOT the session reply's: the attempts reply's line carries
    # no ``trust`` of its own, so an attempt that a tool result lowered to low
    # trust was read like any full-trust call. Each attempt's card row now
    # keeps the trust its turn ENDED at (``harness/attempts.Attempt.trust``);
    # an attempt's call is read only when the ONE row whose time span holds
    # it says "full" — low, not known, or no row: left out (fail closed) and
    # said. (The attempt ids repeat — every attempts turn has its ``try1`` —
    # so a call is placed by its row's ``since`` / ``ended``.)
    attempt_rows: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
    for tid, msgs in lines_by_thread.items():
        for m in msgs:
            card = m.get("attempts") if m.get("role") == "assistant" else None
            for item in (card.get("items") if isinstance(card, dict) else None) or []:
                if not isinstance(item, dict):
                    continue
                aid, began, ended = str(item.get("id") or ""), item.get("since"), item.get("ended")
                if not aid or not isinstance(began, int) or not isinstance(ended, int) or isinstance(
                        began, bool) or isinstance(ended, bool):
                    continue
                trust = str(item.get("trust") or "")
                attempt_rows.setdefault((tid, aid), []).append(
                    (began, ended, trust if trust in ("full", "low") else ""))
    attempts_low: set[str] = set()
    attempts_unknown: set[str] = set()

    def _attempt_left_out(sid: str, dt: "datetime | None") -> bool:
        """True (and counted once per attempt) when ``sid`` is an attempt's
        session whose card row does not say it ended at FULL trust."""
        if _ATTEMPT_SEP not in sid:
            return False
        thread, aid = bare_thread(sid), sid.split(_ATTEMPT_SEP, 1)[1]
        stamp = dt.timestamp() * 1000.0 if dt is not None else None
        hits = [
            (began, trust) for began, ended, trust in attempt_rows.get((thread, aid), ())
            if stamp is not None and began - _ATTEMPT_SLACK_MS <= stamp <= ended + _ATTEMPT_SLACK_MS
        ]
        if hits and all(trust == "full" for _b, trust in hits):
            return False
        if any(trust == "low" for _b, trust in hits):
            attempts_low.add(f"{thread}~{aid}@{min(b for b, t in hits if t == 'low')}")
        else:
            attempts_unknown.add(f"{thread}~{aid}@{min(b for b, _t in hits)}" if hits else sid)
        return True

    # ---- the lead's models over time ------------------------------------- #
    runs: dict[str, list[tuple[datetime, datetime, str]]] = {}
    try:
        lo = _naive(since - timedelta(days=1))
        hi = _naive(until + timedelta(days=1))
        if scope:
            got = _rows(engine, "SELECT thread_id, created_at, finished_at, provider, model FROM agentrun "
                                "WHERE session_id = 'chat' AND thread_id = :t AND created_at >= :lo "
                                "AND created_at <= :hi", t=scope, lo=lo, hi=hi)
        else:
            got = _rows(engine, "SELECT thread_id, created_at, finished_at, provider, model FROM agentrun "
                                "WHERE session_id = 'chat' AND thread_id IS NOT NULL AND created_at >= :lo "
                                "AND created_at <= :hi ORDER BY created_at DESC LIMIT :n",
                        lo=lo, hi=hi, n=MAX_LEAD_CALLS)
        for tid, created, finished, provider, model in got:
            start = _utc(created)
            end = _utc(finished) or start
            if start is None or end is None:
                continue
            runs.setdefault(str(tid), []).append((start, end, model_words(provider, model)))
    except Exception:  # noqa: BLE001
        log.debug("fix request: the lead's models unreadable", exc_info=True)
    for spans in runs.values():
        spans.sort(key=lambda s: s[0])
    leads = _LeadModels(runs, setups)

    clause, params = _scope_clause("", scope)
    threads_seen: set[str] = set(lines_by_thread) if scope else {tid for tid, _m, _a in replies}

    # ---- every call in scope (the "N of M" totals) ----------------------- #
    totals: Counter[tuple[str, str, str]] = Counter()
    # v1.508.0: each session's successful calls — (when, tool, target) — so a
    # model's mistake that a later call put right is not listed as a problem.
    from ..harness import failure_kind as _fk

    worked: dict[str, list[tuple[datetime, str, str]]] = {}
    try:
        got = _rows(
            engine,
            "SELECT t.session_id, t.tool, t.created_at, s.origin, s.agent_name, s.agent_type, "
            "s.provider, s.model, s.trust, CASE WHEN json_valid(s.options_json) "
            "THEN json_extract(s.options_json, '$.build_session') END, t.called_as, t.ok, t.args_json, "
            f"{_local_flag_sql('s.options_json')} "
            "FROM toolinvocation AS t LEFT JOIN session AS s ON s.id = t.session_id "
            f"WHERE t.created_at >= :lo AND t.created_at <= :hi AND {clause} "
            "ORDER BY t.created_at DESC LIMIT :n",
            lo=s_lo, hi=s_hi, n=MAX_LEAD_CALLS, **params,
        )
        for (sid, tool, created, origin, aname, atype, prov, model, trust, build, called, ok, a_json,
             lflag) in got:
            sid = str(sid or "")
            at = _utc(created)
            if ok in (1, True, "1"):
                worked.setdefault(sid, []).append((at, str(tool), _fk.target_of(str(tool), a_json)))
            if str(called or "") == REVIEW_CALLED_AS:
                continue  # the team review's own call: read off the reply line
            if sid.startswith("build:"):
                thread = bare_thread(sid)
                local_state = local_work.thread(thread)
                if local_state:
                    local_work.leave_out(local_state, thread=thread)
                    continue  # R0.2: a Local only session's calls are never counted
                threads_seen.add(thread)
                if _in_low(thread, at):
                    continue
                if _attempt_left_out(sid, at):
                    continue  # an attempt not known to have ended at full trust
                totals[(_harness_who(sid, called), leads.at(thread, at), str(tool))] += 1
            else:
                local_state = local_work.run(sid, lflag, build)
                if local_state:
                    local_work.leave_out(local_state, run=sid, build=build)
                    continue  # R0.2: a Local only run's calls are never counted
                if str(trust or "").strip().lower() == "low":
                    continue
                if build:
                    threads_seen.add(str(build))
                who, mw, _surface = _who_of_session(origin, aname, atype, prov, model)
                totals[(who, mw, str(tool))] += 1
    except Exception:  # noqa: BLE001
        log.warning("fix request: the tool-call ledger unreadable", exc_info=True)
        out.unreadable.append("the tool-call ledger")

    # ---- why each refusal was refused (tool.denied events) ---------------- #
    denied: dict[str, str] = {}
    try:
        got = _rows(
            engine,
            "SELECT payload_json FROM eventrecord WHERE type = 'tool.denied' AND created_at >= :lo "
            "AND created_at <= :hi ORDER BY created_at DESC LIMIT :n",
            lo=s_lo, hi=s_hi, n=MAX_EVENTS,
        )
        for (payload,) in got:
            try:
                p = json.loads(payload or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(p, dict) and p.get("invocation_id"):
                denied[str(p["invocation_id"])] = str(p.get("kind") or "")
    except Exception:  # noqa: BLE001
        log.warning("fix request: refusals unreadable", exc_info=True)
        out.unreadable.append("why calls were refused")

    # ---- failed calls ------------------------------------------------------ #
    try:
        got = _rows(
            engine,
            "SELECT t.id, t.session_id, t.tool, t.output, t.args_json, t.created_at, s.origin, "
            "s.agent_name, s.agent_type, s.provider, s.model, s.trust, t.called_as, "
            "CASE WHEN json_valid(s.options_json) THEN json_extract(s.options_json, :bskey) END, "
            f"{_local_flag_sql('s.options_json')} "
            "FROM toolinvocation AS t LEFT JOIN session AS s ON s.id = t.session_id "
            f"WHERE t.ok = 0 AND t.created_at >= :lo AND t.created_at <= :hi AND {clause} "
            "ORDER BY t.created_at DESC LIMIT :n",
            lo=s_lo, hi=s_hi, n=MAX_FAILED_CALLS, bskey=f"$.{BUILD_SESSION_OPTION}", **params,
        )
        for (iid, sid, tool, output, args_json, created, origin, aname, atype, prov, model, trust,
             called, build, lflag) in got:
            sid, tool, called = str(sid or ""), str(tool or ""), str(called or "")
            at = _utc(created)
            if called == REVIEW_CALLED_AS:
                # v1.423.0 review: the finish check's TEAM REVIEW is read off
                # the reply line (``finish.review``) — its own ``delegate``
                # row would count the same review a second time.
                continue
            if sid.startswith("build:"):
                thread = bare_thread(sid)
                local_state = local_work.thread(thread)
                if local_state:
                    local_work.leave_out(local_state, thread=thread)
                    continue  # R0.2: nothing of a Local only session is read
                if thread not in known_threads:
                    out.unknown_trust_left_out += 1
                    continue
                if _in_low(thread, at):
                    continue
                if _attempt_left_out(sid, at):
                    continue  # an attempt not known to have ended at full trust
                who, mw, surface = _harness_who(sid, called), leads.at(thread, at), "a coding session"
            else:
                local_state = local_work.run(sid, lflag, build)
                if local_state:
                    local_work.leave_out(local_state, run=sid, build=build)
                    continue  # R0.2: nothing of a Local only run is read
                if str(trust or "").strip().lower() == "low":
                    continue
                who, mw, surface = _who_of_session(origin, aname, atype, prov, model)
            verdict = classify_call(tool, output, denied.get(str(iid), ""))
            if verdict is None:
                continue
            kind, line = verdict
            if kind == "tool_failed":
                # v1.508.0: whose failure it is (``harness/failure_kind``).
                fk = _fk.classify(tool, args_json, output)
                if fk == _fk.POLICY:
                    continue
                if fk == _fk.PROBE:
                    out.probes_left_out += 1
                    continue
                if fk == _fk.MODEL:
                    out.model_mistakes += 1
                    target = _fk.target_of(tool, args_json)
                    if any(w_at > at and w_tool == tool and w_target == target
                           for w_at, w_tool, w_target in worked.get(sid, ())):
                        out.recovered_left_out += 1
                        continue
                    kind = "model_mistake"
                elif fk == _fk.ENVIRONMENT:
                    kind = "environment_mismatch"
                elif fk == _fk.HARNESS:
                    kind = "app_fault"
                elif fk == _fk.MISSING:
                    kind = "missing_ability"
                else:
                    out.unclassified += 1
            # A command that could not run is shown by the lines that SHOW it,
            # never by the rest of its output (the user's own data).
            words = command_failure_words(output) if tool in COMMAND_TOOLS else failure_example(output)
            occurrences.append(Occurrence(
                kind=kind, who=who, model=mw, tool=tool, shape=group_shape(kind, line), surface=surface,
                session=sid, at=at, example=words, args=args_words(tool, args_json), error=words,
                program=program_of(line) if kind == "command_not_found" else "",
                called_as=called if called and called != tool and called not in _HARNESS_WHO else "",
            ))
    except Exception:  # noqa: BLE001
        log.warning("fix request: failed calls unreadable", exc_info=True)
        if "the tool-call ledger" not in out.unreadable:
            out.unreadable.append("the tool-call ledger")

    # ---- helper / teammate runs (read above, before the Local only pass) --- #
    pieces: Counter[tuple[str, str]] = Counter()
    #: sid -> (who, model words, surface, low trust, R0.2 Local only state,
    #: the coding session it worked for).
    helper_sessions: dict[str, tuple[str, str, str, bool, str, str]] = {}
    try:
        if helper_rows is None:
            raise helper_fault or RuntimeError("the helpers' runs were not read")
        for (sid, origin, aname, atype, prov, model, status, summary, detail, trust, created, build,
             review_only, lflag) in helper_rows:
            who, mw, surface = _who_of_session(origin, aname, atype, prov, model)
            low = str(trust or "").strip().lower() == "low"
            local_state = local_work.run(str(sid), lflag, build)
            helper_sessions[str(sid)] = (who, mw, surface, low, local_state, str(build or ""))
            if local_state:
                local_work.leave_out(local_state, run=str(sid), build=build)
                continue  # R0.2: nothing of a Local only run is read or counted
            if build:
                threads_seen.add(str(build))
            if low:
                out.low_trust_left_out += 1
                continue
            pieces[(who, mw)] += 1
            if str(status or "").strip().lower() != "failed":
                continue  # completed (its failed calls are read above) / stopped by the user
            if review_only in (1, True, "1", "true"):
                continue  # the finish check's team review: read off the reply line
            words = str(summary or "")
            if any(m in words.lower() for m in _STOP_MARKERS):
                continue
            if users_to_fix(words):
                continue  # a sign-in, a key, a limit, a safety refusal: not Iron Jarvis's
            kind = ("context_too_small" if _TOO_SMALL.search(words)
                    else "helper_step_limit" if _STEP_LIMIT.search(words)
                    else "helper_failed")
            occurrences.append(Occurrence(
                kind=kind, who=who, model=mw, tool="", shape=shape(_first_line(words)), surface=surface,
                session=str(sid), at=_utc(created), example=words,
                error=str(detail or "") or words,
            ))
    except Exception:  # noqa: BLE001
        log.warning("fix request: helper runs unreadable", exc_info=True)
        out.unreadable.append("the helpers' runs")
    out.pieces = sum(pieces.values())

    # ---- tool calls written as text (autonomy.nudged) --------------------- #
    try:
        got = _rows(
            engine,
            "SELECT session_id, payload_json, created_at FROM eventrecord WHERE type = 'autonomy.nudged' "
            "AND created_at >= :lo AND created_at <= :hi ORDER BY created_at DESC LIMIT :n",
            lo=s_lo, hi=s_hi, n=MAX_EVENTS,
        )
        wanted: list[tuple[str, dict[str, Any], "datetime | None"]] = []
        missing: set[str] = set()
        for sid, payload, created in got:
            try:
                p = json.loads(payload or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(p, dict) or p.get("kind") != "text_tool_call":
                continue
            sid = str(sid or "")
            if sid.startswith("build:"):
                if scope and bare_thread(sid) != scope:
                    continue
            elif sid not in helper_sessions:
                missing.add(sid)
            wanted.append((sid, p, _utc(created)))
        if missing and not scope:
            for sid, origin, aname, atype, prov, model, trust, build, lflag in _rows(
                engine,
                "SELECT id, origin, agent_name, agent_type, provider, model, trust, "
                "CASE WHEN json_valid(options_json) THEN json_extract(options_json, :key) END, "
                f"{_local_flag_sql('options_json')} FROM session "
                "WHERE origin IN (:ho, :mo) AND id IN (SELECT value FROM json_each(:ids))",
                ho=HELPER_ORIGIN, mo=MISSION_MEMBER_ORIGIN, ids=json.dumps(sorted(missing)[:MAX_EVENTS]),
                key=f"$.{BUILD_SESSION_OPTION}",
            ):
                who, mw, surface = _who_of_session(origin, aname, atype, prov, model)
                helper_sessions[str(sid)] = (who, mw, surface, str(trust or "").strip().lower() == "low",
                                             local_work.run(str(sid), lflag, build), str(build or ""))
        for sid, p, at in wanted:
            call = str(p.get("call") or "").strip()
            # R0.2: the event's own stamp (the bus stamps what Local only
            # work publishes) — read even when the stamps could not be listed.
            stamped = LOCAL if p.get("local_only") is True else ""
            if sid.startswith("build:"):
                thread = bare_thread(sid)
                local_state = local_work.thread(thread) or stamped
                if local_state:
                    local_work.leave_out(local_state, thread=thread)
                    continue
                if thread not in known_threads:
                    out.unknown_trust_left_out += 1
                    continue
                if _in_low(thread, at):
                    continue
                if _attempt_left_out(sid, at):
                    continue  # an attempt not known to have ended at full trust
                threads_seen.add(thread)
                who, mw, surface = _lead_who(sid), leads.at(thread, at), "a coding session"
            else:
                known = helper_sessions.get(sid)
                if known is None:
                    continue
                local_state = known[4] or stamped
                if local_state:
                    local_work.leave_out(local_state, run=sid, build=known[5])
                    continue
                if known[3]:
                    continue
                who, mw, surface = known[0], known[1], known[2]
            shown = f"wrote a tool call as text ({call})" if call else "wrote a tool call as text"
            rnd = p.get("round")
            occurrences.append(Occurrence(
                kind="text_tool_call", who=who, model=mw, tool="", shape=shape(call or "text"),
                surface=surface, session=sid, at=at, example=shown,
                note=(f"in round {rnd}" if isinstance(rnd, int) and not isinstance(rnd, bool) else ""),
            ))
    except Exception:  # noqa: BLE001
        log.warning("fix request: events unreadable", exc_info=True)
        out.unreadable.append("the event log")

    # ---- the replies --------------------------------------------------------- #
    reply_totals: Counter[tuple[str, str]] = Counter()
    for tid, m, at in replies:
        route = m.get("route") if isinstance(m.get("route"), dict) else {}
        # The billed turn's model first (a failed reply's line has no route),
        # so a session's replies are counted under ONE model name.
        mw = leads.at(tid, at) or model_words(route.get("provider"), route.get("model"))
        who = "the lead"
        reply_totals[(who, mw)] += 1
        sid = f"build:{tid}"
        err = str(m.get("error") or "").strip()
        if err:
            ek = str(m.get("errorKind") or "")
            if ek in ("refusal", "sign_in", "key") or m.get("accountLimit") or _RESTART.search(err):
                pass  # a provider's own safety call, the user's sign-in / key, a limit, a restart
            else:
                title = str(m.get("errorTitle") or "") or _first_line(err)
                kind = "patience_gave_up" if _TRIED.search(err) else "reply_failed"
                occurrences.append(Occurrence(
                    kind=kind, who=who, model=mw, tool="", shape=shape(title), surface="a coding session",
                    session=sid, at=at, example=err, error=str(m.get("errorDetail") or "") or err,
                ))
        cut = route.get("cut_off") if isinstance(route.get("cut_off"), dict) else None
        if (cut and int(cut.get("times") or 0) > 0) or m.get("truncated") is True:
            if cut and int(cut.get("times") or 0) > 0:
                times = int(cut.get("times") or 0)
                picked = "picked up again" if cut.get("recovered") else "not picked up again"
                words = f"cut off at the output limit {times} time{'s' if times != 1 else ''}, {picked}"
            else:
                words = "the reply's text was cut off at the output limit"
            occurrences.append(Occurrence(
                kind="cut_off", who=who, model=mw, tool="", shape=shape(words.split(",")[-1]),
                surface="a coding session", session=sid, at=at, example=words, error=words,
            ))
        fin = m.get("finish") if isinstance(m.get("finish"), dict) else {}
        rv = fin.get("review") if isinstance(fin.get("review"), dict) else None
        if rv:
            state = str(rv.get("state") or "")
            why = str(rv.get("why") or "")
            lw = why.lower()
            keep = (
                state == "failed"
                or (state == "not_run" and "low trust" not in lw and not lw.startswith("permission denied"))
                or (state == "stopped" and "took longer than" in lw)
            )
            if keep:
                member = str(rv.get("member") or "").strip()
                words = f"the team review {'failed' if state == 'failed' else 'did not run' if state == 'not_run' else 'did not finish'}"
                occurrences.append(Occurrence(
                    kind="review_not_run", who=member or "the team reviewer",
                    model=str(rv.get("model") or ""), tool="", shape=shape(f"{state} {why}"),
                    surface="a coding session's finish check", session=sid, at=at,
                    example=f"{words}: {why}" if why else words, error=why or words,
                ))

    # ---- the reviewers' findings (v1.423.0, Wave 3 lane D) ---------------- #
    def _local_finding(thread: str) -> bool:
        """R0.2: a finding of a Local only session is left out (and counted)."""
        local_state = local_work.thread(thread)
        if local_state:
            local_work.leave_out(local_state, thread=thread)
        return bool(local_state)

    finding_totals = _gather_findings(
        engine, out, occurrences, scope=scope, lo=s_lo, hi=s_hi, lines_by_thread=lines_by_thread,
        known_threads=known_threads, in_low=_in_low, leads=leads, threads_seen=threads_seen,
        local_out=_local_finding,
    )

    out.local_only_sessions_left_out = len(local_work.sessions_out)
    out.local_only_runs_left_out = len(local_work.runs_out)
    out.local_only_unknown_left_out = len(local_work.unknown_out)
    if local_work.stamps_unread:
        out.unreadable.append(STAMPS_UNREAD)
    # (Every source leaves a Local only session out BEFORE it adds to
    # ``threads_seen``, so it is never counted as covered.)
    out.sessions = len({t for t in threads_seen if t})
    out.attempts_low_left_out = len(attempts_low)
    out.attempts_unknown_left_out = len(attempts_unknown)
    out.problems = _group(occurrences, totals, pieces, reply_totals, finding_totals)
    return out


# --------------------------------------------------------------------------- #
# 21-a: scope "everywhere" — ONE tool in plain chat and agent runs
# --------------------------------------------------------------------------- #

#: A failure kind (``harness/failure_kind``) -> this report's kind. Only
#: these are read: a real fault, a missing ability, a model's mistake nobody
#: put right (``failure_kind.COUNTED``).
_EVERYWHERE_KINDS = {"harness": "app_fault", "missing": "missing_ability", "model": "model_mistake"}
#: An exception's own line ("ValueError: …"), never a frame of the trace.
_EXC_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt|Warning)\b.*$")


def error_line(output: Any) -> str:
    """The ONE line of a failed call that says what went wrong: the
    exception's own line of a traceback, else the tool's first line. Never
    the rest of what the tool printed (a file's text can follow it). Raw:
    the caller shapes and cleans it. Pure."""
    head, _body = split_failure(output)
    lines = [ln.strip() for ln in head.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if _EXC_LINE.match(ln):
            return ln
    for ln in lines:
        if not ln.startswith(("Traceback (", 'File "')):
            return ln
    return ""


def _module_path(problem_id: str) -> str:
    """``harness.ValueError@documents.pdf`` -> ``src/iron_jarvis/documents/pdf.py``
    (the id is written by ``failure_kind.shape_id`` from the trace's frames,
    letters, digits, dots and underscores only). "" for any other id."""
    _head, at, module = str(problem_id or "").partition("@")
    if not at or not re.fullmatch(r"[A-Za-z0-9_.]{1,80}", module or ""):
        return ""
    parts = [p for p in module.split(".") if p]
    return "src/iron_jarvis/" + "/".join(parts) + ".py" if parts else ""


def _where_words(chats: int, runs: int) -> str:
    """"chats", "agent runs", "chats and agent runs"."""
    return " and ".join(w for n, w in ((chats, "chats"), (runs, "agent runs")) if n) or "chats"


#: A plain chat call made inside a reply that ran at low trust.
_LOW = "low"
#: What a reply's usage row says when it ran at full trust (``AgentRun.reply_trust``).
_FULL = "full"


class _ChatReplies:
    """21-a review: WHERE each plain chat call ran. Every chat call shares the
    session id "chat", so a call is placed by time in its REPLY (the reply's
    usage row, ``AgentRun`` ``session_id="chat"``: its start, its end, the
    trust it ended at and its saved chat) and read only when every reply that
    holds it is KNOWN to be neither Local only nor at low trust: its own row
    must SAY full trust (:func:`_chat_replies`). Fail closed: a row that says
    nothing of its trust is not known, never full."""

    def __init__(self, *, replies: "list[tuple[datetime, datetime, str, str]]", lowered: "list[datetime]",
                 work: "_LocalOnlyWork | None", known: set[str],
                 low_windows: "dict[str, list[tuple[datetime, datetime]]]", low_all: set[str],
                 capped: bool) -> None:
        self.replies = replies
        self.lowered = lowered
        self.work = work
        self.known = known
        self.low_windows = low_windows
        self.low_all = low_all
        self.capped = capped
        self.stamps_unread = bool(work is not None and work.stamps_unread)

    def state(self, at: Any) -> str:
        """:data:`LOCAL` (its chat is, or was, Local only), :data:`_LOW` (a
        reply that holds it ran at low trust), :data:`UNKNOWN` (FAIL CLOSED:
        no reply row holds it, a row that holds it does not say it ran at
        full trust, its chat is not saved or is gone, or the chat's lines or
        setup cannot be read) or "" (read it)."""
        t = _utc(at)
        if self.capped or t is None:
            return UNKNOWN
        holding = [(a, b, tid, trust) for a, b, tid, trust in self.replies if a <= t <= b]
        if not holding:
            return UNKNOWN
        states: set[str] = set()
        for a, b, tid, trust in holding:
            if trust == _LOW or any(a <= e <= b for e in self.lowered):
                states.add(_LOW)  # its row says so, or its turn's ``trust.lowered`` event
            elif trust != _FULL:
                # No record of the trust it ran at (a row older than the
                # column, or one that is not a reply's own): never read as full.
                states.add(UNKNOWN)
            if not tid:
                states.add(UNKNOWN)  # a chat that is not saved: its lines cannot be read
                continue
            local = self.work.thread(tid) if self.work is not None else UNKNOWN
            if local:
                states.add(local)
            if tid not in self.known:
                states.add(UNKNOWN)  # gone, not read, or its lines are not JSON
                continue
            if tid in self.low_all or any(x <= b and y >= a for x, y in self.low_windows.get(tid, ())):
                states.add(_LOW)
        for state in (LOCAL, _LOW, UNKNOWN):
            if state in states:
                return state
        return ""


def _chat_replies(engine: Any, chat_ats: "list[Any]", *, since: datetime, until: datetime) -> _ChatReplies:
    """21-a review: the chat replies that hold *chat_ats* (the failed plain
    chat calls' times) and what is known of each (:class:`_ChatReplies`).

    * a reply is its usage row (``daemon/chat_turn._persist_chat_usage``, both
      lanes, written when the reply ends: ``created_at`` its start,
      ``finished_at`` its end, ``thread_id`` its saved chat, ``reply_trust``
      the trust it ended at). A row with no end places nothing; more rows
      than :data:`EVERYWHERE_REPLIES` places nothing (every chat call is then
      not known);
    * FULL TRUST is read only from the row itself (``reply_trust == "full"``):
      a phone message's reply starts low at its door and saves no trust on
      its line, and the page saves only a LOW posture, so no saved line can
      ever prove full. A row that says nothing (older than the column, or
      not a reply's own) is NOT KNOWN;
    * LOW TRUST: the row says ``"low"``, a ``trust.lowered`` event of "chat"
      inside the reply (the chat lanes publish one when a tool result trips
      the scanner), or a line of its saved chat that says ``trust: "low"``
      whose ``timing`` overlaps the reply; such a line with no time window
      makes the WHOLE chat low;
    * LOCAL ONLY: R0.2's own reader (:func:`_local_only_work` →
      :meth:`_LocalOnlyWork.thread`): the chat's setup NOW, the saved Local
      only list, a line's ``localOnly`` / ``route.local_only`` / Local only
      refusal — a chat switched to Local only is left out whole;
    * NOT KNOWN: a chat that is gone, past :data:`EVERYWHERE_CHATS`, or whose
      lines or setup are not JSON.

    Only the marks are kept from a chat's lines, never their text. BLOCKING;
    RAISES when the records cannot be read (the caller names it)."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import AgentRun, ChatThreadRecord, EventRecord

    stamps = [t for t in (_utc(a) for a in chat_ats) if t is not None]
    empty = _ChatReplies(replies=[], lowered=[], work=None, known=set(), low_windows={}, low_all=set(),
                         capped=False)
    if not stamps:
        return empty
    first, last = min(stamps).replace(tzinfo=None), max(stamps).replace(tzinfo=None)
    with session_scope(engine) as db:
        got = list(db.exec(
            select(AgentRun.created_at, AgentRun.finished_at, AgentRun.thread_id, AgentRun.reply_trust)
            .where(AgentRun.session_id == "chat")
            .where(AgentRun.created_at <= last, AgentRun.finished_at >= first)  # type: ignore[operator]
            .limit(EVERYWHERE_REPLIES + 1)
        ))
    if len(got) > EVERYWHERE_REPLIES:
        empty.capped = True
        return empty
    replies: list[tuple[datetime, datetime, str, str]] = []
    for began, ended, thread, trust in got:
        a, b = _utc(began), _utc(ended)
        if a is not None and b is not None:
            replies.append((a, b, str(thread or "").strip(), str(trust or "").strip().lower()))
    if not replies:
        return empty
    ev_lo = min(r[0] for r in replies).replace(tzinfo=None)
    ev_hi = max(r[1] for r in replies).replace(tzinfo=None)
    tids = sorted({r[2] for r in replies if r[2]})[:EVERYWHERE_CHATS]
    rows: list[tuple] = []
    lines: dict[str, list[dict[str, Any]]] = {}
    known: set[str] = set()
    low_windows: dict[str, list[tuple[datetime, datetime]]] = {}
    low_all: set[str] = set()
    with session_scope(engine) as db:
        # (sqlmodel's ``select`` of ONE column yields the values themselves.)
        lowered = [t for t in (_utc(at) for at in db.exec(
            select(EventRecord.created_at)
            .where(EventRecord.type == "trust.lowered", EventRecord.session_id == "chat")
            .where(EventRecord.created_at >= ev_lo, EventRecord.created_at <= ev_hi)  # type: ignore[operator]
            .limit(MAX_EVENTS)
        )) if t is not None]
        for i in range(0, len(tids), _CHATS_PER_READ):
            chunk = tids[i:i + _CHATS_PER_READ]
            for tid, messages, setup in db.exec(
                select(ChatThreadRecord.id, ChatThreadRecord.messages_json, ChatThreadRecord.setup_json)
                .where(ChatThreadRecord.id.in_(chunk))  # type: ignore[attr-defined]
            ):
                tid = str(tid)
                rows.append((tid, "", None, setup))
                try:
                    msgs = json.loads(messages or "[]")
                except (TypeError, ValueError):
                    msgs = None
                if not isinstance(msgs, list):
                    lines[tid] = []
                    continue  # not known
                known.add(tid)
                marks: list[dict[str, Any]] = []
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    route = m.get("route")
                    marks.append({
                        "role": m.get("role"), "at": m.get("at"), "localOnly": m.get("localOnly"),
                        "errorKind": m.get("errorKind"),
                        **({"route": {"local_only": route.get("local_only")}} if isinstance(route, dict) else {}),
                    })
                    if str(m.get("trust") or "").strip().lower() == "low":
                        timing = m.get("timing") if isinstance(m.get("timing"), dict) else {}
                        a, b = _utc(timing.get("startedAt")), _utc(timing.get("endedAt"))
                        if a is not None and b is not None and a <= b:
                            low_windows.setdefault(tid, []).append((a, b))
                        else:
                            low_all.add(tid)  # no window: the whole chat
                lines[tid] = marks
    work = _local_only_work(engine, threads=rows, lines_by_thread=lines, helpers=None,
                            lo=_naive(since), hi=_naive(until), since=since)
    return _ChatReplies(replies=replies, lowered=lowered, work=work, known=known, low_windows=low_windows,
                        low_all=low_all, capped=False)


def _gather_everywhere(engine: Any, *, tool: str, days: Any, now: "datetime | None",
                       version: "str | None", os_name: "str | None") -> Gathered:
    """21-a: ONE tool's failed calls in plain chat and agent runs, grouped by
    the error's shape (the module docstring's rules: masked, scanned, fail
    closed, by :func:`clean`). BLOCKING (SQLite reads, bounded); never raises.

    LEFT OUT, each counted and said: a call refused by a person or a rule (a
    ``tool.denied`` call, a DENY verdict) is no failure at all; Local only
    work (a chat call whose own ``tool.executed`` event carries the bus's
    ``local_only`` stamp, a call in a chat any record says is Local only, an
    agent run whose own options say Local only) and, FAIL CLOSED, a chat call
    whose event was not kept or a call with no record of where it ran; a chat
    call in a reply that ran at LOW trust and an agent run at LOW trust; a
    chat call whose reply is not known (:func:`_chat_replies`: no reply holds
    it, a reply that holds it does not record that it ran at full trust, or
    its chat is not saved, gone or unreadable); a coding session's
    calls and its helpers' (their own report reads them); a skill tryout's
    practice run; a probe, a guess (unclassified), a model's mistake it put
    right, and a failure that was the PC's or a person's (never counted)."""
    from sqlalchemy import func
    from sqlmodel import select

    from ..agents.team import MISSION_MEMBER_ORIGIN
    from ..core.db import session_scope
    from ..core.models import EventRecord, PermissionMode, Session, ToolInvocation
    from ..harness import failure_kind as FK
    from ..harness.helpers import HELPER_ORIGIN

    days = clamp_days(days)
    until = (now or _now()).astimezone(timezone.utc)
    since = until - timedelta(days=days)
    if version is None:
        try:
            from .. import __version__ as version  # type: ignore[no-redef]
        except Exception:  # noqa: BLE001
            version = "not known"
    out = Gathered(version=str(version), os=os_name if os_name is not None else os_words(), days=days,
                   since=since, until=until, scope=SCOPE_EVERYWHERE, tool=clean(tool, NAME_CHARS))
    if not tool:
        return out
    lo, hi = since.replace(tzinfo=None), until.replace(tzinfo=None)
    try:
        with session_scope(engine) as db:
            rows = list(db.exec(
                select(ToolInvocation.id, ToolInvocation.session_id, ToolInvocation.args_json,
                       ToolInvocation.output, ToolInvocation.verdict, ToolInvocation.created_at,
                       Session.id, Session.origin, Session.options_json, Session.trust)
                .outerjoin(Session, Session.id == ToolInvocation.session_id)
                .where(ToolInvocation.tool == tool, ToolInvocation.ok == False)  # noqa: E712 - SQL boolean
                .where(ToolInvocation.created_at >= lo, ToolInvocation.created_at <= hi)
                .order_by(ToolInvocation.created_at.desc())
                .limit(EVERYWHERE_CALLS)
            ))
            ids = [str(r[0]) for r in rows]
            denied: set[str] = set()
            #: invocation id -> its own event said Local only (any value counts).
            stamped: dict[str, bool] = {}
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                for etype, payload in db.exec(
                    select(EventRecord.type, EventRecord.payload_json)
                    .where(EventRecord.type.in_(("tool.executed", "tool.denied")))  # type: ignore[attr-defined]
                    .where(EventRecord.created_at >= lo)
                    .where(func.json_valid(EventRecord.payload_json))
                    .where(func.json_extract(EventRecord.payload_json, "$.invocation_id").in_(chunk))
                ):
                    try:
                        data = json.loads(payload or "{}")
                    except (TypeError, ValueError):
                        continue
                    inv = str(data.get("invocation_id") or "") if isinstance(data, dict) else ""
                    if not inv:
                        continue
                    if str(getattr(etype, "value", etype)) == "tool.denied":
                        denied.add(inv)
                    stamped[inv] = stamped.get(inv, False) or ("local_only" in data)
            sessions = {str(r[1]) for r in rows}
            worked: dict[str, list[tuple[Any, str]]] = {}
            if sessions:
                for sid, args_json, at in db.exec(
                    select(ToolInvocation.session_id, ToolInvocation.args_json, ToolInvocation.created_at)
                    .where(ToolInvocation.tool == tool, ToolInvocation.ok == True)  # noqa: E712
                    .where(ToolInvocation.created_at >= lo, ToolInvocation.created_at <= hi)
                    .where(ToolInvocation.session_id.in_(sessions))  # type: ignore[attr-defined]
                    .limit(EVERYWHERE_CALLS * 4)
                ):
                    worked.setdefault(str(sid), []).append((at, FK.target_of(tool, args_json)))
    except Exception:  # noqa: BLE001 — named, never "nothing found"
        log.warning("fix request (everywhere): the ledger could not be read", exc_info=True)
        out.unreadable.append("the tool calls")
        return out
    # 21-a review: each plain chat call's reply (its trust, its chat).
    replies: "_ChatReplies | None" = None
    chat_ats = [r[5] for r in rows if str(r[1] or "") == "chat"]
    if chat_ats:
        try:
            replies = _chat_replies(engine, chat_ats, since=since, until=until)
        except Exception:  # noqa: BLE001 — named; every chat call is then not known
            log.warning("fix request (everywhere): the chat replies could not be read", exc_info=True)
            out.unreadable.append(CHAT_REPLIES_UNREAD)
        else:
            if replies.stamps_unread:
                out.unreadable.append(STAMPS_UNREAD)
    groups: dict[tuple[str, str, str], list[tuple[Any, str, str]]] = {}
    for iid, sid, args_json, output, verdict, at, s_id, origin, options, trust in rows:
        iid, sid, origin = str(iid), str(sid or ""), str(origin or "")
        if iid in denied or verdict == PermissionMode.DENY or str(verdict) in ("deny", "PermissionMode.DENY"):
            continue  # refused, never a failure of the tool
        if origin.startswith("tryout:"):
            continue  # a skill's practice on a throwaway copy
        if sid.startswith("build:") or origin in (HELPER_ORIGIN, MISSION_MEMBER_ORIGIN):
            out.coding_left_out += 1
            continue
        kind = FK.classify(tool, args_json, output)
        if kind == FK.PROBE:
            out.probes_left_out += 1
            continue
        if kind == FK.UNKNOWN:
            out.unclassified += 1
            continue
        if kind not in _EVERYWHERE_KINDS:
            continue  # the PC's, a person's, or a command that ran: not Iron Jarvis's code
        if sid == "chat":
            if iid not in stamped:
                out.local_only_chats_unknown_left_out += 1
                continue
            if stamped[iid]:
                out.local_only_chats_left_out += 1
                continue
            state = replies.state(at) if replies is not None else UNKNOWN
            if state == LOCAL:
                out.local_only_chats_left_out += 1  # a chat any record says is Local only
                continue
            if state == _LOW:
                out.low_trust_chats_left_out += 1
                continue
            if state:
                out.chat_reply_unknown_left_out += 1
                continue
            where = "chat"
        elif s_id is not None:
            if str(trust or "").strip().lower() == "low":
                out.low_trust_left_out += 1
                continue
            if _flag_state(_options_flag(options)):
                out.local_only_runs_left_out += 1
                continue
            where = "agent run"
        else:
            # A call with no record of where it ran: whether it was Local
            # only is not known (fail closed).
            out.local_only_unknown_left_out += 1
            continue
        if kind == FK.MODEL:
            out.model_mistakes += 1
            target = FK.target_of(tool, args_json)
            if any(w_at is not None and at is not None and w_at > at and w_target == target
                   for w_at, w_target in worked.get(sid, ())):
                out.recovered_left_out += 1
                continue
        else:
            out.faults += 1
        if where == "chat":
            out.chats += 1
        else:
            out.runs += 1
        problem = FK.shape_id(tool, args_json, output) or kind
        line = shape(error_line(output))
        groups.setdefault((_EVERYWHERE_KINDS[kind], problem, line), []).append((at, sid, where))
    never = datetime.min.replace(tzinfo=timezone.utc)
    problems: list[Problem] = []
    for (rkind, problem, line), items in groups.items():
        items.sort(key=lambda x: _utc(x[0]) or never, reverse=True)
        stamps = [t for t in (_utc(x[0]) for x in items) if t is not None]
        chats = sum(1 for x in items if x[2] == "chat")
        sessions: list[str] = []
        for _at, sid, _w in items:
            ref = short_id(sid)
            if ref not in sessions:
                sessions.append(ref)
        example = clean(line, EXAMPLE_CHARS)
        problems.append(Problem(
            kind=rkind, who="", model="", tool=out.tool, shape=problem, surface=_where_words(chats, len(items) - chats),
            count=len(items), first=min(stamps) if stamps else None, last=max(stamps) if stamps else None,
            sessions=sessions[:MAX_SESSIONS_SHOWN], example=example,
            evidence=[{"at": when(_utc(at)), "session": short_id(sid), "tool": out.tool, "args": "",
                       "error": clean(line, ERROR_CHARS), "note": ""} for at, sid, _w in items[:MAX_EVIDENCE]],
            where=_module_path(problem) or TOOL_MODULES.get(tool, ""),
        ))
    problems.sort(key=lambda p: (-p.count, -(p.last or never).timestamp(), p.shape, p.example))
    out.problems = problems
    return out


def _options_flag(options: Any) -> Any:
    """A run's own ``local_only`` from its options column, the way
    :func:`_local_flag_sql` reads it: 0 when it has none, -1 when its options
    cannot be read (fail closed)."""
    if options is None or not str(options).strip():
        return 0
    try:
        got = json.loads(options)
    except (TypeError, ValueError):
        return -1
    if not isinstance(got, dict):
        return -1
    return got.get("local_only", 0)


#: Where a reviewer's finding happened (the "Where:" line).
FINDING_SURFACE = "a coding session's team review"
#: The most findings read (the newest first).
MAX_FINDINGS = 5_000


def _reply_at(lines: "list[dict[str, Any]]", dt: "datetime | None") -> "dict[str, Any] | None":
    """The reply line of a coding session whose time window (``timing``)
    holds ``dt`` — the reply a review's findings belong to (a finding's own
    ``turn`` is the model team's reply key, never the line's ``turnId``).
    None when no line's window holds it: the reply still runs, has no line,
    or was rewound away."""
    if dt is None:
        return None
    for m in lines:
        if m.get("role") != "assistant":
            continue
        timing = m.get("timing") if isinstance(m.get("timing"), dict) else {}
        start, end = _utc(timing.get("startedAt")), _utc(timing.get("endedAt"))
        if start is not None and end is not None and start <= dt <= end:
            return m
    return None


def _ended_answering(m: "dict[str, Any]") -> bool:
    """Did the reply END as the lead's own answer — the finish check's record
    on it (the lead's R answers were read: ``harness/finish.FinishCheck.
    record`` settles them), and NOT ended by an error, a Stop or a restart,
    cut off at its output limit, or stopped by its step limit or its cap?
    Only then is a finding still open the lead's (it never answered); any
    other end is its own problem or the user's choice."""
    if m.get("error") or m.get("interrupted") or m.get("truncated") is True:
        return False
    if m.get("stepLimit") or m.get("capMet") or m.get("accountLimit"):
        return False
    route = m.get("route") if isinstance(m.get("route"), dict) else {}
    cut = route.get("cut_off") if isinstance(route.get("cut_off"), dict) else None
    if cut and int(cut.get("times") or 0) > 0 and not cut.get("recovered"):
        return False
    fin = m.get("finish")
    # v1.513.0 (second review S3): a record that only says the folder turned
    # the check off is not a check that read the lead's answers.
    return isinstance(fin, dict) and fin.get("off") != "folder"


def _place_words(path: Any, line: Any) -> str:
    p = str(path or "").strip()
    if not p:
        return "(general)"
    if isinstance(line, int) and not isinstance(line, bool) and line > 0:
        return f"{p}:{line}"
    return p


def _gather_findings(engine: Any, out: Gathered, occurrences: list[Occurrence], *, scope: str, lo: str,
                     hi: str, lines_by_thread: "dict[str, list[dict[str, Any]]]", known_threads: set[str],
                     in_low: Any, leads: "_LeadModels", threads_seen: set[str],
                     local_out: Any = None) -> "dict[tuple[str, str, str], int]":
    """v1.423.0 (Wave 3 lane D): the TEAM PROCESS problems the reviewers'
    findings (``agents/team_findings.TeamFinding``) reveal — about the
    team's way of working, which the developer can improve in Iron Jarvis
    (the briefs, the standard, the router), never about the user's code:

    * ``finding_did_not_apply`` — a finding the LEAD said does not apply: the
      reviewer was wrong, and a false alarm costs a fix round. Grouped by the
      reviewer member and its model, with the lead's reason (masked).
    * ``finding_unanswered`` — a finding still OPEN after a reply that was
      asked to answer it and ENDED as its own answer (:func:`_ended_answering`):
      the answer form was not followed (or not read). Grouped by the lead's
      model.
    * ``finding_said_fixed`` — a finding the lead SAID was fixed that no later
      piece of the reply changed (never confirmed). Grouped by the lead's
      model. A "(general)" finding names no file, so it can never be
      confirmed: it is left out.
    * ``finding_repeated`` — the same KIND of finding (:func:`finding_kind`)
      against one member in :data:`REPEAT_MIN_SESSIONS` or more sessions: a
      pattern the team notes should catch. The member, the count and two
      examples. A finding the lead said did not apply is the REVIEWER's
      error, never the member's, so it is not counted.

    A finding CONFIRMED fixed (``fixed``) is the system working: it is never a
    problem (it counts toward a repeated kind only).

    THE RULES (the module's): only findings the lead was ASKED to answer
    (``TeamFinding.asked``; ``team_findings.findings_for`` gives counts only,
    so the rows are read here — under the same filter), in the window, of a
    coding session (a mission's review is never asked); NOTHING from a reply
    that ended at LOW trust (its time window, as for the lead's calls); and
    FAIL CLOSED — a finding of a session whose replies could not be read is
    left out and counted; R0.2: a finding of a Local only coding session is
    left out before anything else (``local_out(thread)`` says so and counts
    it). Every value is cleaned when it is shown
    (:func:`clean`: mask → scan → cut). Returns the "N of M" totals, keyed
    ``(kind, who, model)``. BLOCKING; never raises (an unreadable table is
    named)."""
    from . import team_findings as TF

    totals: dict[tuple[str, str, str], int] = {}
    try:
        params: dict[str, Any] = {"lo": lo, "hi": hi, "n": MAX_FINDINGS}
        where = ""
        if scope:
            where, params["sc"] = " AND f.scope = :sc", f"build:{scope}"
        got = _rows(
            engine,
            "SELECT f.scope, f.number, f.path, f.line, f.what, f.change, f.status, f.answer, "
            "f.reviewer, f.member, f.created_at, r.provider, r.model, rs.provider, rs.model, "
            "ws.provider, ws.model "
            "FROM teamfinding AS f "
            "LEFT JOIN teamrolerun AS r ON r.id = f.review_row "
            "LEFT JOIN session AS rs ON rs.id = f.review_session "
            "LEFT JOIN session AS ws ON ws.id = f.worker_session "
            # Only a finding the lead was ASKED to answer (team_findings'
            # own rule: ``mark_asked``) is ever counted.
            "WHERE f.asked = 1 AND f.created_at >= :lo AND f.created_at <= :hi"
            # v1.423.0 review: a review's findings are stored in one go and
            # their ``created_at`` TIE (``utcnow`` ticks every 15.6 ms on 3.12
            # Windows) — the v1.286.0 rule: ties break on the rowid, newest
            # stored first (SQLite's own tie order is the scan's, oldest
            # first, and "What happened" named the first finding stored).
            f"{where} ORDER BY f.created_at DESC, f.rowid DESC LIMIT :n",
            **params,
        )
    except Exception:  # noqa: BLE001
        log.warning("fix request: the reviewers' findings unreadable", exc_info=True)
        out.unreadable.append("the reviewers' findings")
        return totals

    def _add(key: tuple[str, str, str]) -> None:
        totals[key] = totals.get(key, 0) + 1

    repeats: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    for (fscope, number, path, line, what, change, status, answer, reviewer, member, created,
         r_prov, r_model, rs_prov, rs_model, w_prov, w_model) in got:
        fscope = str(fscope or "")
        if not fscope.startswith("build:"):
            continue  # a mission's review is never asked (and has no reply line to judge trust by)
        thread = bare_thread(fscope)
        at = _utc(created)
        if local_out is not None and local_out(thread):
            continue  # R0.2: a Local only session's findings are never read
        if thread not in known_threads:
            out.findings_unknown_left_out += 1  # fail closed: its replies (and their trust) unread
            continue
        if in_low(thread, at):
            continue  # a reply at low trust: nothing is read from it (counted once, as a reply)
        reply = _reply_at(lines_by_thread.get(thread, []), at)
        if reply is None:
            continue  # the reply still runs, kept no line, or was rewound: not judged
        out.findings += 1
        threads_seen.add(thread)
        status = str(status or "")
        n = int(number or 0)
        place = _place_words(path, line)
        what_change = " — ".join(p for p in (str(what or "").strip(), str(change or "").strip()) if p)
        common = dict(
            tool="", surface=FINDING_SURFACE, session=fscope, at=at,
            reply=str(reply.get("turnId") or ""), place=place,
            finding=f"R{n}: {what_change}" if n else what_change,
        )
        # The reviewer's way of working: was it right?
        rev_who = str(reviewer or "").strip() or "the team reviewer"
        rev_model = model_words(r_prov, r_model) or model_words(rs_prov, rs_model)
        _add(("finding_did_not_apply", rev_who, rev_model))
        if status == TF.DID_NOT_APPLY:
            why = str(answer or "").strip()
            occurrences.append(Occurrence(
                kind="finding_did_not_apply", who=rev_who, model=rev_model, shape="did not apply",
                example=(f"{what or ''} — the lead said it does not apply: {why}" if why
                         else f"{what or ''} — the lead said it does not apply"),
                answer=why, **common,
            ))
        # The lead's way of working: did it answer, and was "fixed" fixed?
        lead_model = leads.at(thread, at)
        if _ended_answering(reply):
            _add(("finding_unanswered", "the lead", lead_model))
            if status == TF.OPEN:
                occurrences.append(Occurrence(
                    kind="finding_unanswered", who="the lead", model=lead_model, shape="open",
                    example=f"{what or ''} — the lead was asked to answer it and did not", **common,
                ))
        if str(path or "").strip() and status in (TF.SAID_FIXED, TF.FIXED):
            _add(("finding_said_fixed", "the lead", lead_model))
            if status == TF.SAID_FIXED:
                occurrences.append(Occurrence(
                    kind="finding_said_fixed", who="the lead", model=lead_model, shape="said fixed",
                    example=f"{what or ''} — the lead said it was fixed; no later piece changed {place}",
                    **common,
                ))
        # A member's pattern: the same kind of finding, again and again.
        who = str(member or "").strip()
        if who and status != TF.DID_NOT_APPLY:
            kind = finding_kind(what, change)
            if kind:
                repeats.setdefault((who, kind), []).append(
                    (fscope, at, model_words(w_prov, w_model), common),
                )

    for (who, kind), rows in repeats.items():
        sessions = {r[0] for r in rows}
        if len(sessions) < REPEAT_MIN_SESSIONS:
            continue
        never = datetime.min.replace(tzinfo=timezone.utc)
        newest_model = max(rows, key=lambda r: r[1] or never)[2]
        words = FINDING_KIND_WORDS.get(kind, kind)
        for _scope, _at, _model, common in rows:
            occurrences.append(Occurrence(
                kind="finding_repeated", who=who, model=newest_model, shape=kind,
                example=(f"{_plural(len(rows), 'finding')} about {words} in "
                         f"{_plural(len(sessions), 'session')}"),
                **common,
            ))
    return totals


_PIECE_KINDS = frozenset({"helper_failed", "helper_step_limit", "context_too_small"})
#: v1.423.0 (lane D): the finding kinds' "N of M <noun> <verb>".
_FINDING_OUT_OF: dict[str, tuple[str, str]] = {
    "finding_did_not_apply": ("findings by this reviewer", "were wrong (the lead said they did not apply)"),
    "finding_unanswered": ("findings the lead was asked to answer", "were never answered"),
    "finding_said_fixed": ("findings the lead said were fixed", "were never confirmed"),
}


def _evidence_items(kind: str, items: "list[Occurrence]") -> "list[Occurrence]":
    """The occurrences a problem's evidence shows (newest first): at most
    :data:`MAX_EVIDENCE`; for a REPEATED kind of finding :data:`REPEAT_EXAMPLES`,
    the newest of each session first — the examples show the pattern ACROSS
    sessions, never two from one."""
    if kind != "finding_repeated":
        return items[:MAX_EVIDENCE]
    first: list[Occurrence] = []
    seen: set[str] = set()
    for o in items:
        if o.session not in seen:
            seen.add(o.session)
            first.append(o)
    taken = {id(o) for o in first}
    rest = [o for o in items if id(o) not in taken]
    return (first + rest)[:REPEAT_EXAMPLES]
#: Kinds whose heading names the tool ("A tool call that failed: edit_file").
_TITLED_BY_TOOL = frozenset({"tool_failed", "tool_not_given", "repeated_call", "ask_not_carried",
                             "app_fault", "missing_ability"})
_REPLY_KINDS = frozenset({"reply_failed", "patience_gave_up", "cut_off"})


def _group(occ: Iterable[Occurrence], totals: Counter, pieces: Counter, reply_totals: Counter,
           finding_totals: "dict[tuple[str, str, str], int] | None" = None) -> list[Problem]:
    groups: dict[tuple[str, str, str, str, str], list[Occurrence]] = {}
    for o in occ:
        groups.setdefault((o.kind, o.who, o.model, o.tool, o.shape), []).append(o)
    problems: list[Problem] = []
    never = datetime.min.replace(tzinfo=timezone.utc)
    for (kind, who, mw, tool, shp), items in groups.items():
        items.sort(key=lambda o: (o.at or never, o.session), reverse=True)
        stamps = [o.at for o in items if o.at is not None]
        sessions: list[str] = []
        for o in items:
            ref = short_id(o.session)
            if ref not in sessions:
                sessions.append(ref)
        newest = items[0]
        shown = _evidence_items(kind, items)
        evidence = [{
            "at": when(o.at),
            "session": short_id(o.session),
            # v1.423.0 review: and the name the model called it by (its
            # dialect: "shell (as Bash)") — which dialect wrote the call.
            "tool": clean(o.tool, NAME_CHARS) + (
                f" (as {clean(o.called_as, NAME_CHARS)})" if o.called_as and o.tool else ""
            ),
            "args": clean(o.args, ARGS_CHARS),
            "error": clean(o.error, ERROR_CHARS),
            "note": clean(o.note, ERROR_CHARS),
            # v1.423.0 (lane D): a reviewer's finding — its reply, the place
            # it names, the finding ("R<n>: what — change", at most 300) and
            # the lead's reason when it said the finding did not apply.
            "reply": clean(short_id(o.reply), NAME_CHARS) if o.reply else "",
            "place": clean(o.place, ARGS_CHARS),
            "finding": clean(o.finding, ERROR_CHARS),
            "answer": clean(o.answer, ERROR_CHARS),
        } for o in shown]
        programs: Counter[str] = Counter()
        for o in items:
            if o.program:
                programs[clean(o.program, NAME_CHARS)] += 1
        if kind in _PIECE_KINDS:
            out_of = (pieces.get((who, mw), 0), "pieces handed to this member")
        elif kind in _REPLY_KINDS:
            out_of = (reply_totals.get((who, mw), 0), "replies")
        elif tool:
            noun = "member" if who != "the lead" else "lead"
            out_of = (totals.get((who, mw, tool), 0), f"{clean(tool, NAME_CHARS)} calls by this {noun}")
        elif kind in _FINDING_OUT_OF:
            out_of = ((finding_totals or {}).get((kind, who, mw), 0), _FINDING_OUT_OF[kind][0])
        else:
            out_of = None
        if out_of is not None and out_of[0] < len(items):
            out_of = (len(items), out_of[1])
        problems.append(Problem(
            # A tool's name can come from an extension (an MCP server): shown
            # cleaned like any other value that did not come from Iron Jarvis.
            kind=kind, who=clean(who, NAME_CHARS), model=clean(mw, NAME_CHARS),
            tool=clean(tool, NAME_CHARS), shape=shp,
            surface=newest.surface, count=len(items), first=min(stamps) if stamps else None,
            last=max(stamps) if stamps else None, sessions=sessions[:MAX_SESSIONS_SHOWN],
            example=clean(newest.example, EXAMPLE_CHARS), evidence=evidence,
            programs=sorted(programs.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_PROGRAMS_SHOWN],
            out_of=out_of, verb=_FINDING_OUT_OF[kind][1] if kind in _FINDING_OUT_OF else "",
        ))
    problems.sort(key=lambda p: (-p.count, -(p.last or never).timestamp(), _KIND_ORDER.get(p.kind, 99),
                                 p.who, p.model, p.tool, p.shape))
    return problems


# --------------------------------------------------------------------------- #
# render — PURE
# --------------------------------------------------------------------------- #


def _window_words(days: int) -> str:
    return "the last day" if days == 1 else f"the last {days} days"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _local_only_words(sessions: int, runs: int) -> str:
    """R0.2: the Local only work left out ("1 Local only coding session and
    2 helper or teammate runs that ran Local only")."""
    parts = []
    if sessions:
        parts.append(_plural(sessions, "Local only coding session"))
    if runs:
        parts.append(f"{_plural(runs, 'helper or teammate run')} that ran Local only")
    return " and ".join(parts)


def _local_only_unknown_words(n: int) -> str:
    """R0.2: work whose Local only setting could not be read (fail closed)."""
    return (
        f"{_plural(n, 'coding session or helper run', 'coding sessions or helper runs')} whose Local only "
        "setting could not be read"
    )


def nothing_line(g: Gathered) -> str:
    if g.scope == SCOPE_EVERYWHERE:
        extra = f" (could not read: {', '.join(g.unreadable)})" if g.unreadable else ""
        return (f"Nothing to report: {g.tool or 'the tool'} had no failures Iron Jarvis's own code could cause "
                f"in chats or agent runs in {_window_words(g.days)}{extra}.")
    if g.scope_local_only:
        # R0.2: ONE session asked for that is (or may be) Local only — said
        # alone, without its title or anything read from it.
        return SCOPE_LOCAL_ONLY if g.scope_local_only == LOCAL else SCOPE_LOCAL_ONLY_UNKNOWN
    where = (
        f"in this coding session (“{g.scope_title}”)" if g.scope_id and g.scope_title
        else "in this coding session" if g.scope_id
        else "in the coding sessions and their model team"
    )
    extra = f" (could not read: {', '.join(g.unreadable)})" if g.unreadable else ""
    local = g.local_only_sessions_left_out + g.local_only_runs_left_out
    if local:
        extra += (
            f" ({_local_only_words(g.local_only_sessions_left_out, g.local_only_runs_left_out)} "
            f"{'was' if local == 1 else 'were'} left out: {LOCAL_ONLY_WHY})"
        )
    if g.local_only_unknown_left_out:
        n = g.local_only_unknown_left_out
        extra += f" ({_local_only_unknown_words(n)} {'was' if n == 1 else 'were'} left out)"
    if g.unknown_trust_left_out:
        extra += f" ({_unknown_words(g.unknown_trust_left_out)} were left out)"
    if g.findings_unknown_left_out:
        extra += f" ({_unknown_findings_words(g.findings_unknown_left_out)} were left out)"
    if g.running_left_out:
        extra += f" ({_running_words(g.running_left_out)})"
    if g.attempts_unknown_left_out:
        extra += f" ({_attempts_unknown_words(g.attempts_unknown_left_out)} were left out)"
    return f"Nothing to report: Iron Jarvis ran into no problems {where} in {_window_words(g.days)}{extra}."


def _running_words(n: int) -> str:
    """v1.423.0 (lane D review): replies still running — nothing they ran is
    read until they end (their trust is settled only then), and said."""
    return (
        f"{_plural(n, 'reply', 'replies')} still running: what "
        f"{'it' if n == 1 else 'they'} ran is read once {'it ends' if n == 1 else 'they end'}"
    )


def _unknown_findings_words(n: int) -> str:
    """v1.423.0 (lane D): reviewer findings of coding sessions whose replies
    could not be read — left out (fail closed), and said."""
    return (
        f"{_plural(n, 'reviewer finding')} from coding sessions whose replies could not be read "
        "(whether they ended at low trust is not known)"
    )


def _attempts_low_words(n: int) -> str:
    """v1.423.0 (lane E): "Try on several models" attempts that ended at low
    trust — their calls are never read, and said."""
    return (
        f"{_plural(n, 'attempt')} on several models that ended at low trust "
        "(Iron Jarvis never reads their text)"
    )


def _attempts_unknown_words(n: int) -> str:
    """v1.423.0 (lane E): attempts whose trust is not known (fail closed)."""
    return (
        f"the calls of {_plural(n, 'attempt')} on several models whose trust was not recorded "
        "(an attempt that failed, was stopped or cut off, or ran before Iron Jarvis kept it: "
        "whether it ended at low trust is not known)"
    )


def _unknown_words(n: int) -> str:
    return (
        f"{_plural(n, 'call')} from coding sessions whose replies could not be read "
        "(whether they ended at low trust is not known)"
    )


def _problem_block(n: int, p: Problem) -> str:
    table = KIND_TABLE.get(p.kind, KIND_TABLE["tool_failed"])
    title = table["title"]
    if p.tool and p.kind in _TITLED_BY_TOOL:
        title = f"{title}: {p.tool}"
    lines = [f"## {n}. {title}", ""]
    seen = f"- Seen {_plural(p.count, 'time')} (first {when(p.first)}, last {when(p.last)})"
    if p.out_of is not None:
        verb = p.verb or f"{'failed' if p.tool else 'went'} this way"
        seen += f"; {p.count} of {p.out_of[0]} {p.out_of[1]} {verb}"
    lines.append(seen + ".")
    who = p.who + (f" ({p.model})" if p.model else "")
    # 21-a: a problem read everywhere has no "who" (a tool, in chats and runs).
    where = f"- Where: {p.surface}; who: {who}" if who else f"- Where: {p.surface}"
    if p.tool:
        where += f"; tool: {p.tool}"
    if p.sessions:
        where += f"; sessions: {', '.join(p.sessions)}"
    lines.append(where + ".")
    if p.example:
        lines.append(f"- What happened: `{p.example}`")
    if p.programs:
        lines.append("- Programs it could not find: " + ", ".join(f"{name} ({c})" for name, c in p.programs) + ".")
    lines.append(f"- What was expected: {table['expected']}")
    owners = list(table["owners"])
    extra = TOOL_MODULES.get(p.tool) if p.kind == "tool_failed" else None
    if extra and extra not in owners:
        owners.insert(0, extra)
    caller = _HARNESS_MODULES.get(p.who)
    if caller and caller not in owners:
        owners.insert(0, caller)
    if p.where:
        # 21-a: where the fault was raised, from its own trace, leads.
        if p.where in owners:
            owners.remove(p.where)
        owners.insert(0, p.where)
    lines.append("- Where in Iron Jarvis: " + ", ".join(f"`{o}`" for o in owners) + ".")
    lines.append("- Evidence:")
    for ev in p.evidence:
        parts = [ev["at"], ev["session"]]
        if ev.get("reply"):
            parts.append(f"reply {ev['reply']}")
        if ev["tool"]:
            parts.append(ev["tool"])
        if ev["args"]:
            parts.append(f"args: `{ev['args']}`")
        # v1.423.0 (lane D): a reviewer's finding — where, what, and the
        # lead's reason when it said the finding did not apply.
        if ev.get("place"):
            parts.append(f"file: `{ev['place']}`")
        if ev.get("finding"):
            parts.append(f"finding: `{ev['finding']}`")
        if ev.get("answer"):
            parts.append(f"the lead's reason: `{ev['answer']}`")
        if ev["error"]:
            parts.append(f"error: `{ev['error']}`")
        elif ev.get("note"):
            parts.append(ev["note"])
        lines.append("  - " + " · ".join(parts))
    return "\n".join(lines)


def render(g: Gathered, *, max_problems: int = MAX_PROBLEMS, max_chars: int = REPORT_CHARS) -> str:
    """The Markdown (deterministic: the same records give the same text)."""
    return render_listed(g, max_problems=max_problems, max_chars=max_chars)[0]


def render_listed(g: Gathered, *, max_problems: int = MAX_PROBLEMS,
                  max_chars: int = REPORT_CHARS) -> tuple[str, int]:
    """``(the Markdown, how many problems it LISTS)`` (v1.423.0 review: the
    button says how many it copied, never the count found)."""
    if not g.problems:
        return nothing_line(g), 0
    if g.scope == SCOPE_EVERYWHERE:
        return _render_blocks(_everywhere_head(g), g, max_problems=max_problems, max_chars=max_chars)
    facts = [
        f"- Iron Jarvis version: {g.version}",
        f"- Operating system: {g.os}",
        f"- Window: {_window_words(g.days)} ({when(g.since)} to {when(g.until)})",
    ]
    if g.scope_id:
        named = f"“{g.scope_title}” ({short_id(g.scope_id)})" if g.scope_title else short_id(g.scope_id)
        facts.append(f"- Coding session: {named}")
    facts.append(
        f"- Covers: {_plural(g.sessions, 'coding session')}, "
        f"{_plural(g.pieces, 'piece')} handed to helpers or teammates, "
        # v1.423.0 (lane D): the reviewers' findings the problems below read.
        f"{_plural(g.findings, 'reviewer finding')} the lead was asked to answer"
    )
    if g.local_only_sessions_left_out or g.local_only_runs_left_out:
        # R0.2: Local only work is left out first, and said first.
        words = _local_only_words(g.local_only_sessions_left_out, g.local_only_runs_left_out)
        facts.append(f"- Left out: {words} ({LOCAL_ONLY_WHY})")
    if g.local_only_unknown_left_out:
        facts.append(f"- Left out: {_local_only_unknown_words(g.local_only_unknown_left_out)}")
    if g.low_trust_left_out:
        facts.append(
            f"- Left out: {_plural(g.low_trust_left_out, 'reply or helper run', 'replies or helper runs')} "
            "that ended at low trust (Iron Jarvis never reads their text)"
        )
    if g.unknown_trust_left_out:
        facts.append(f"- Left out: {_unknown_words(g.unknown_trust_left_out)}")
    if g.findings_unknown_left_out:
        facts.append(f"- Left out: {_unknown_findings_words(g.findings_unknown_left_out)}")
    if g.running_left_out:
        facts.append(f"- Left out: {_running_words(g.running_left_out)}")
    if g.attempts_low_left_out:
        facts.append(f"- Left out: {_attempts_low_words(g.attempts_low_left_out)}")
    if g.attempts_unknown_left_out:
        facts.append(f"- Left out: {_attempts_unknown_words(g.attempts_unknown_left_out)}")
    if g.recovered_left_out:
        # v1.508.0: recovery is tracked, not every refused call a defect.
        facts.append(
            f"- Left out: {_plural(g.recovered_left_out, 'failed call')} the model put right itself "
            f"({g.recovered_left_out} of {_plural(g.model_mistakes, 'model mistake')} recovered)"
        )
    if g.probes_left_out:
        facts.append(
            f"- Left out: {_plural(g.probes_left_out, 'intentional negative test')} (a call meant "
            "to fail, such as a placeholder text)"
        )
    if g.unclassified:
        facts.append(
            f"- Could not classify: {_plural(g.unclassified, 'failed call')} (listed as \"A tool call "
            "that failed\"; each one is a shape `harness/failure_kind` should learn)"
        )
    if g.unreadable:
        facts.append(f"- Could not read: {', '.join(g.unreadable)}")
    head = "\n".join([TITLE, "", INSTRUCTION, "", *facts])
    return _render_blocks(head, g, max_problems=max_problems, max_chars=max_chars)


def _everywhere_head(g: Gathered) -> str:
    """21-a: the head of a report read everywhere (ONE tool): what it covers
    and, first, everything it left out and why."""
    calls = " and ".join(
        part for part in (
            _plural(g.chats, "failed call") + " in chats" if g.chats else "",
            (_plural(g.runs, "failed call") if not g.chats else str(g.runs)) + " in agent runs" if g.runs else "",
        ) if part
    ) or "no failed calls"
    facts = [
        f"- Iron Jarvis version: {g.version}",
        f"- Operating system: {g.os}",
        f"- Window: {_window_words(g.days)} ({when(g.since)} to {when(g.until)})",
        f"- Tool: {g.tool}",
        f"- Covers: {calls}",
    ]
    if g.local_only_chats_left_out:
        facts.append(f"- Left out: {_plural(g.local_only_chats_left_out, 'failed call')} in Local only chats "
                     f"({LOCAL_ONLY_WHY})")
    if g.local_only_runs_left_out:
        facts.append(f"- Left out: {_plural(g.local_only_runs_left_out, 'failed call')} in agent runs that ran "
                     f"Local only ({LOCAL_ONLY_WHY})")
    if g.local_only_chats_unknown_left_out:
        facts.append(f"- Left out: {_plural(g.local_only_chats_unknown_left_out, 'failed call')} in chats whose "
                     "Local only setting could not be read")
    if g.local_only_unknown_left_out:
        facts.append(f"- Left out: {_plural(g.local_only_unknown_left_out, 'failed call')} with no record of "
                     "where they ran (whether they were Local only is not known)")
    if g.low_trust_chats_left_out:
        facts.append(f"- Left out: {_plural(g.low_trust_chats_left_out, 'failed call')} in chat replies that ran "
                     "at low trust (Iron Jarvis never reads their text)")
    if g.chat_reply_unknown_left_out:
        facts.append(f"- Left out: {_plural(g.chat_reply_unknown_left_out, 'failed call')} in chat replies with "
                     "no record of whether they ran Local only or at low trust")
    if g.low_trust_left_out:
        facts.append(f"- Left out: {_plural(g.low_trust_left_out, 'failed call')} in agent runs that ran at low "
                     "trust (Iron Jarvis never reads their text)")
    if g.coding_left_out:
        facts.append(f"- Left out: {_plural(g.coding_left_out, 'failed call')} in coding sessions and their "
                     "helpers (they have their own report)")
    if g.recovered_left_out:
        facts.append(f"- Left out: {_plural(g.recovered_left_out, 'failed call')} the model put right itself")
    if g.probes_left_out:
        facts.append(f"- Left out: {_plural(g.probes_left_out, 'intentional negative test')}")
    if g.unclassified:
        facts.append(f"- Left out: {_plural(g.unclassified, 'failed call')} Iron Jarvis could not place "
                     "(a guess is never a fix)")
    if g.unreadable:
        facts.append(f"- Could not read: {', '.join(g.unreadable)}")
    return "\n".join([EVERYWHERE_TITLE, "", EVERYWHERE_INSTRUCTION, "", *facts])


def _render_blocks(head: str, g: Gathered, *, max_problems: int, max_chars: int) -> tuple[str, int]:
    """The head, then as many problem blocks as fit in ``max_chars``, then a
    line for what did not fit."""
    blocks: list[str] = []
    used = len(head)
    listed = 0
    reserve = 300  # room for the "left out" line
    for i, p in enumerate(g.problems[:max_problems], start=1):
        block = _problem_block(i, p)
        if used + 2 + len(block) + reserve > max_chars:
            break
        blocks.append(block)
        used += 2 + len(block)
        listed += 1
    left = len(g.problems) - listed
    tail: list[str] = []
    if left > 0:
        why = (
            f"the {max_problems} most frequent are listed"
            if listed == min(max_problems, len(g.problems)) and listed == max_problems
            else f"the report is capped at {max_chars:,} characters"
        )
        tail.append(f"Left out: {_plural(left, 'more problem')} ({why}).")
    return "\n\n".join([head, *blocks, *tail]), listed


def build_report(engine: Any, *, days: Any = DEFAULT_DAYS, session: Any = "", now: "datetime | None" = None,
                 version: "str | None" = None, os_name: "str | None" = None) -> dict[str, Any]:
    """``{"text", "problems", "listed", "complete", "since", "until",
    "sessions", "local_only_left_out"}`` — the route's answer. BLOCKING (call it off the loop); never
    raises except :class:`UnknownSession`. ``problems`` counts every problem
    found; v1.423.0 review: ``listed`` how many of them the text holds (at
    most :data:`MAX_PROBLEMS`, fewer when the character cap is met), and
    ``complete`` False when a source could not be read or a lead's calls were
    left out (their trust not known) — the button then says the text's own
    line, never a bare "nothing to report"."""
    try:
        g = gather(engine, days=days, session=session, now=now, version=version, os_name=os_name)
    except UnknownSession:
        raise
    except Exception:  # noqa: BLE001 — gather never raises; a last guard
        log.warning("fix request failed", exc_info=True)
        until = (now or _now()).astimezone(timezone.utc)
        days_n = clamp_days(days)
        g = Gathered(version=str(version or "not known"), os=os_name or "not known", days=days_n,
                     since=until - timedelta(days=days_n), until=until,
                     unreadable=["Iron Jarvis's records"])
    text, listed = render_listed(g)
    return {
        "text": text,
        "problems": len(g.problems),
        "listed": listed,
        "complete": (not g.unreadable and not g.unknown_trust_left_out and not g.findings_unknown_left_out
                     and not g.attempts_unknown_left_out and not g.local_only_unknown_left_out),
        "since": iso_z(g.since),
        "until": iso_z(g.until),
        "sessions": g.sessions,
        # R0.2 (additive, LAST): the coding sessions and runs left out as
        # Local only work (or whose Local only setting could not be read) —
        # the button says the report's own line when nothing else was found.
        "local_only_left_out": (g.local_only_sessions_left_out + g.local_only_runs_left_out
                                + g.local_only_unknown_left_out),
    }


__all__ = [
    "COMMAND_TOOLS", "DEFAULT_DAYS", "Gathered", "HELPER_TOOLS", "INSTRUCTION", "KIND_TABLE",
    "MAX_DAYS", "MAX_PROBLEMS", "MIN_DAYS", "Occurrence", "Problem", "REPORT_CHARS", "TITLE",
    "TOOL_MODULES", "UnknownSession", "args_words", "bare_thread", "build_report", "clamp_days",
    "classify_call", "clean", "command_failure_words", "users_to_fix", "failure_example", "gather", "render_listed", "group_shape", "member_name", "nothing_line", "os_words",
    "program_of", "render", "shape", "short_id", "split_failure",
    # v1.423.0 (lane D)
    "FINDING_KINDS", "FINDING_KIND_WORDS", "LEFT_OUT_UNMASKED", "LEFT_OUT_UNSCANNED", "REPEAT_MIN_SESSIONS",
    "finding_kind",
    # R0.2 (Local only work is left out)
    "LOCAL_ONLY_WHY", "SCOPE_LOCAL_ONLY", "SCOPE_LOCAL_ONLY_UNKNOWN", "STAMPED_EVENT_TYPES", "STAMPS_UNREAD",
    # 21-a (one tool, in chats and agent runs)
    "EVERYWHERE_INSTRUCTION", "EVERYWHERE_TITLE", "SCOPE_CODING", "SCOPE_EVERYWHERE", "error_line",
]
