"""Notifier — routes messages to one or more communication channels.

Owns a set of named channels and a routing policy. Also adapts the platform
:class:`EventBus` to outbound alerts: :meth:`on_event` formats and sends a
message whenever a *subscribed* event type fires (e.g. ``review.requested``,
``workflow.completed``, ``provider.failed``) and ignores everything else.
"""

from __future__ import annotations

import contextvars
import logging
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator

from ..core.events import EventDeliveryWorker, EventType
from .base import Channel

_NOTIFIER_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|secret|auth)=)[^&\s'\"]+",
    re.IGNORECASE,
)
_NOTIFIER_TG_BOT_RE = re.compile(
    r"\b(bot)[0-9]{1,20}:[A-Za-z0-9_-]{3,}",
    re.IGNORECASE,
)


def _scrub_notifier_error(text: str, *, limit: int = 300) -> str:
    """Mask secrets, bot tokens, and URL query credentials in channel error
    details before returning them to routes, tools, or ledgers (C22-B9)."""
    raw = str(text or "")
    try:
        from ..detections.redact import mask as _redact_mask

        cleaned = str(_redact_mask(raw))
    except Exception:  # noqa: BLE001 — fail closed if masking faults
        cleaned = ""
    cleaned = _NOTIFIER_TG_BOT_RE.sub(r"\1***", cleaned)
    cleaned = _NOTIFIER_QUERY_SECRET_RE.sub(r"\1***", cleaned)
    return cleaned[:limit]


log = logging.getLogger(__name__)

#: event types that, by default, raise an outbound alert.
#:
#: ``workflow.waiting`` is deliberately NOT here: the workflow engine already
#: delivers the parked-run question to every destination itself at park time
#: (``WorkflowEngine._deliver``, v1.121.0), and the pending-prompt handler
#: (``comm/prompts.py``, v1.137.0) additionally sends chat-enabled identities
#: the answerable copy — adding it to the default alert set would triple-send
#: the same question. :func:`format_event` still knows the type so a user who
#: EXPLICITLY subscribes it (``comm.event_types`` in config) gets a
#: phone-friendly line instead of the generic key=value dump.
#:
#: ``approval.requested`` IS here (v1.200.0), and the asymmetry with
#: ``workflow.waiting`` is deliberate: nothing else delivers an approval pause
#: — the runtime only publishes the event — so without a default subscription
#: the phone stayed silent for the whole 300s answer window, at exactly the
#: moment the two-way channel exists for (CONNECT-AUDIT-2026-08-22 §3). The
#: pending-prompt handler (``comm/prompts.py::handle_approval_requested``)
#: registers the answerable row but sends NO copy of its own, so this alert is
#: the ONE phone message. ``approval.resolved`` is deliberately NOT here:
#: answering is not news — the user (or the timeout) just acted, and echoing
#: every decision back would turn the alert channel into a log.
#: Goal NEWS (v1.209.0): a standing goal SATISFYING itself, TRIPPING its
#: breaker, or REFUSING to run is exactly the news an unattended-autonomy
#: channel exists for — each one is a decision the user may want to act on
#: (celebrate/stop, investigate, raise the budget). ``goal.iteration_started``
#: and ``goal.iteration_completed`` are deliberately NOT here — they are
#: routine heartbeats (a daily goal would buzz the phone twice a morning
#: forever), the same reasoning that keeps ``approval.resolved`` out below:
#: routine motion is a log, not news. The digest (``goals/digest.py``) is
#: where the routine record lives. Plain strings mirroring goals/engine.py's
#: constants (importing the engine would drag its sqlmodel chain into this
#: light module); tests/test_goal_digest_v1209.py pins them against the
#: engine's constants so they cannot drift.
GOAL_SATISFIED_EVENT = "goal.satisfied"
GOAL_TRIPPED_EVENT = "goal.tripped"
GOAL_ITERATION_REFUSED_EVENT = "goal.iteration_refused"

DEFAULT_ALERT_EVENTS: frozenset[str] = frozenset(
    {
        EventType.REVIEW_REQUESTED,
        EventType.WORKFLOW_COMPLETED,
        EventType.PROVIDER_FAILED,
        EventType.SESSION_COMPLETED,
        EventType.AUTONOMY_EXECUTED,
        EventType.PROVIDER_FAILOVER,
        EventType.SKILL_PROPOSAL_CREATED,
        EventType.APPROVAL_REQUESTED,
        GOAL_SATISFIED_EVENT,
        GOAL_TRIPPED_EVENT,
        GOAL_ITERATION_REFUSED_EVENT,
        # v1.399.0 (night shift N2): ONE message per night — the night's
        # summary with a short line per task (never one per task). On this PC
        # the bell / the tray say it, so "This PC" stays quiet for it.
        EventType.BUILD_NIGHT_SUMMARY,
        # v1.406.0 part 3: a pull request's check fix — ONLY its news (Iron
        # Jarvis stopped fixing, or the checks pass after its reviewed push);
        # every other step (``build.ci_step``) is a quiet bell row. On this PC
        # the bell / the tray say it, so "This PC" stays quiet for it.
        EventType.BUILD_CI_DONE,
        # v1.446.0 (ease-of-use review item 20): a rule that could NOT start
        # its action (its workflow deleted, its remote agent gone, Emergency
        # stop on) — once per failure episode, never a successful fire. On
        # this PC the bell / the tray say it, so "This PC" stays quiet.
        EventType.REFLEX_FAILED,
    }
)


def _goal_label(payload: dict) -> str:
    """The goal's NAME for a phone line, best recorded truth first.

    The engine's satisfied/tripped/refused payloads carry ``name`` since
    v1.209.0 (all five publish sites), so the name is the normal case. The
    fallbacks stay for the records that predate it and for defensive parsing
    of a hand-fed event: a v1.208.0 EventRecord replayed through a formatter
    has no ``name``, and an id names the exact goal, uglily — better than
    inventing one. Leap 08-a (review): a goal Local only work made comes with
    no name and ``local_only`` (H-1), and is said to be one."""
    if not str(payload.get("name") or "").strip() and payload.get("local_only") is True:
        return "a Local only goal"
    return (
        str(payload.get("name") or "").strip()
        or str(payload.get("goal_id") or "").strip()
        or "a goal"
    )


def _event_field(event: Any, attr: str, default: Any = None) -> Any:
    if isinstance(event, dict):
        return event.get(attr, default)
    return getattr(event, attr, default)


# --------------------------------------------------------------------------- #
# PLAIN WORDS FOR EVERY LINE THE NOTIFIER SENDS (v1.354.0 integrate)
# --------------------------------------------------------------------------- #
#
# The phone, Telegram, email, Slack, Discord and this PC's desktop toast all
# receive ``format_event``'s line. Every event type without a branch below
# used to fall through to ``"Iron Jarvis: session.completed — status=failed,
# summary=…, origin=schedule:daily (session session_7b32…)"`` — an event type
# name, key=value pairs and an internal id, on the user's lock screen. Each
# default alert now says what happened in the words the dashboard's bell
# uses for the same event (components/NotificationBell ``toActivity``), and
# a type nothing here knows says so in a sentence, never by its name.

#: Plain words for an event type — the twin of the dashboard's
#: ``lib/eventWords.EVENT_WORDS`` (the Time-travel feed and the run page),
#: pinned equal by ``tests/test_integrate_wave4_v13540.py``.
EVENT_WORDS: dict[str, str] = {
    "provider.routed": "Picked a model for this turn",
    "provider.failover": "Switched to another AI after a failure",
    "provider.downgraded": "No real model answered",
    "autonomy.proposed": "Proposed an action on its own",
    "autonomy.executed": "Ran an action on its own",
    "llm.completed": "Model call finished",
    "session.created": "Session started",
    "session.completed": "Session finished",
    "agent.started": "Agent started",
    "agent.state_changed": "Agent changed state",
    "agent.completed": "Agent finished",
    "action.reverted": "Action undone",
    "tool.executed": "Ran a tool",
    "tool.denied": "Refused a tool",
    # Leap 06-a: a rehearsal held a step (nothing was done).
    "tool.rehearsed": "Rehearsed a step (nothing done)",
    "delegation.started": "Handed work to a teammate",
    "delegation.completed": "Teammate finished",
    "comm.desktop": "Sent a desktop notification",
    # v1.433.0 (A10): the answers to a review (they now publish an event).
    "review.approved": "Review approved and merged",
    "review.rejected": "Review declined",
    # v1.446.0 (ease-of-use review item 20): a rule that could not start.
    "reflex.failed": "A rule couldn't start",
    # Leap 05-a (D-05.3): words for the Activity page only; the kind is not
    # sent to the phone (only the bell says it, once a day per rule).
    "reflex.paused": "A rule paused itself",
    # Leap 06-c: a bell row only (never the phone), once a day per rule or
    # schedule.
    "rehearsal.ready": "A rule or schedule was rehearsed on a real one",
    # v1.449.0 (readiness 0h.5 item 14): EVERY EventType member and every
    # OTHER_PUBLISHED_TYPES name — ``tests/test_event_words_every_type_v1449.py``
    # fails on a new type with no words; the dashboard twin is lib/eventWords.
    "session.queued": "A run was queued until a slot frees",
    "runs.busy": "Many unattended runs are working at once",
    "sessions.interrupted": "A restart cut off running work",
    "agent.paused": "An agent was paused at its allowance",
    "agent.allowance_warning": "An agent is near its monthly allowance",
    "assignment.created": "A task was queued for an agent",
    "assignment.started": "An agent started a queued task",
    "assignment.finished": "An agent finished a queued task",
    "assignment.blocked": "A queued task was blocked after repeated failures",
    "assignment.requeued": "Queued tasks were put back after a restart",
    "artifact.generated": "A file was made",
    "document.version": "A version of a document was kept",
    "memory.updated": "Memory was updated",
    "workflow.completed": "Workflow finished",
    "workflow.step_started": "A workflow step started",
    "workflow.step_completed": "A workflow step finished",
    "plan.created": "The agent made a plan",
    "plan.step_started": "A plan step started",
    "plan.step_completed": "A plan step finished",
    "approval.requested": "An agent asked for your OK",
    "approval.resolved": "An agent's ask was answered",
    "interrupt.asked": "A card or question was shown",
    "interrupt.answered": "A card or question was answered",
    "autonomy.nudged": "Carried on by itself",
    "batch.file_done": "A document in a batch was processed",
    "review.requested": "A change is waiting for your review",
    "provider.failed": "A model failed to answer",
    "context.trimmed": "Older messages were left out to fit the model",
    "context.compacted": "Older messages were summarized",
    "webhook.received": "A webhook arrived",
    "webhook.rejected": "A webhook was refused",
    "comm.received": "A message arrived",
    "comm.rejected": "A message from an unknown sender was refused",
    "comm.dropped": "A message was dropped during a restart",
    "comm.file_received": "A file from your phone was kept",
    "comm.file_sent": "A file went to your phone",
    "reflex.fired": "A rule fired",
    "schedule.fired": "A schedule fired",
    "computeruse.run_finished": "A computer-use run finished",
    "skill.proposal_created": "A new skill was proposed",
    "skill.recorded": "A task you recorded in the browser was saved as a skill",
    "coach.proposal": "A coaching suggestion for an agent",
    "improvement.night_review": "The night review found something",
    "preference.suggested": "Suggested remembering a preference",
    "preference.kept": "A preference was kept",
    "preference.declined": "A preference was declined",
    "client.suggested": "Noticed names in your folders that may be clients",
    "client.confirmed": "A client was confirmed",
    "client.declined": "A name was marked not a client",
    "client.changed": "A client was updated",
    "ui.page_opened": "A page was opened",
    "config.changed": "A setting changed",
    "memory.meaning_on": "Search by meaning was turned on",
    "chat.thread_updated": "A chat was updated",
    "report.arrived": "A report arrived in an archived chat",
    "report.chat_gone": "The chat a report went to is gone",
    # Next leaps 04-b: a Not yet also publishes it, and closes nothing.
    "work.open_item_changed": "An open item changed",
    "build.account_limit": "A coding session hit its account's limit",
    "build.resumed": "A coding session carried on",
    "build.rewound": "A coding session was rewound",
    "build.turn_finished": "A coding session's reply finished",
    "chat.turn_finished": "A long chat reply finished",
    "build.turn_stalled": "A coding session's reply stalled",
    "build.night_summary": "The night shift's summary is ready",
    "build.phone_code": "Coding work from your phone started or ended",
    "build.ci_step": "A pull-request check step",
    "build.ci_done": "A pull-request check ended",
    "build.pr_comments": "Review comments arrived on a pull request",
    "library.proposal": "A lesson or rule was proposed for a folder",
    "agent_thread.updated": "A team conversation was updated",
    "remote.message": "A remote agent messaged back",
    "peer.paired": "Paired with another computer",
    "peer.removed": "A paired computer was removed",
    "peer.code_ended": "A pairing code was typed wrong too often and stopped working",
    "peer.allows_changed": "What a paired computer may do changed",
    "peer.model_call": "A paired computer asked to use one of your models",
    "peer.stop_answered": "Your other computers answered Emergency stop",
    "phone.paired": "A phone was paired with this PC",
    "phone.changed": "A paired phone was switched off, renamed, removed or signed in again",
    "phone.pressed": "A coding press was made on your paired phone",
    "phone.secure_address": "The secure address for your phone was turned on or off",
    "phone.code_ended": "A code for your phone was typed wrong too often and stopped working",
    "model.download.progress": "A model download moved on",
    "model.download.ended": "A model download ended",
    "model.loaded": "A model was loaded",
    "model.unloaded": "A model was unloaded",
    "model.removed": "A model was removed",
    "model.try.progress": "A model you are trying answered one of your questions",
    "model.try.ended": "A model was tried on your last questions",
    "browser.connected": "The browser add-on connected",
    "browser.disconnected": "The browser add-on disconnected",
    "browser.tab_activated": "You switched browser tabs",
    "browser.navigation_completed": "A browser tab finished loading a page",
    "browser.tab_removed": "A browser tab was closed",
    "browser.download_completed": "A browser download finished",
    "browser.replay_finished": "A recorded task ran",
    "desktop.reading": "Jarvis read a program's window",
    "desktop.acting": "Jarvis acted in a program's window",
    "detection.finding": "A safety check flagged something",
    "trust.lowered": "Trust was lowered after suspicious content",
    "context.blocked": "Suspicious text was removed before it reached the model",
    "grant.created": "A standing approval was granted",
    "grant.revoked": "A standing approval was revoked",
    "mcp.loaded": "Tool extensions loaded",
    "microapp.opened": "An interactive view was opened",
    "microapp.updated": "An interactive view was updated",
    "comm.email_composed": "An email was drafted or sent",
    "desktop.incident": "The desktop app reported a problem",
    "envelope.adapted": "The request was adapted to the model's limits",
    "envelope.probe_started": "Started measuring a model's limits",
    "envelope.probe_completed": "Finished measuring a model's limits",
    "goal.created": "A goal was created",
    "goal.iteration_started": "A goal's run started",
    "goal.iteration_completed": "A goal's run finished",
    "goal.iteration_refused": "A goal's run was refused",
    "goal.satisfied": "A goal was satisfied",
    "goal.tripped": "A goal's breaker tripped",
    "goal.stopped": "A goal was stopped",
    # Leap 08-a: words for the Activity page and a subscribed destination; the
    # kind is not sent to the phone by default (the bell says it, once a pause).
    "goal.budget_reached": "A goal paused at its budget",
    "mcp.pack_failed": "A tool extension failed",
    "media.completed": "A picture, video or sound is ready",
    "media.failed": "A picture, video or sound could not be made",
    "slack.event": "A Slack message arrived",
    "workflow.waiting": "A workflow is waiting for your answer",
    # Idea 09 (09-c): a run parked on a Wait until (quiet: no default alert).
    "workflow.waiting_until": "A workflow is waiting until something happens",
}

#: The line for a subscribed type nothing here has words for.
UNKNOWN_EVENT_LINE = "Iron Jarvis has an update for you. Open the app to see it."

#: How an unattended run is named — the bell's ``UNATTENDED_SUBJECT``
#: (``Session.origin`` is ``<door>:<name>``; a goal's suffix is an internal
#: id and is never shown).
_UNATTENDED_SUBJECT: dict[str, Any] = {
    "schedule": lambda n: f"Your schedule {n}" if n else "A schedule",
    "goal": lambda n: "Your goal's run",
    "workflow": lambda n: f"A step of your workflow {n}" if n else "A workflow step",
    "reflex": lambda n: f"Your rule {n}" if n else "A rule",
    "comm": lambda n: f"Your request from {n}" if n else "A request from your phone",
    "autonomy": lambda n: "An autonomy run",
    # v1.357.0 (G61 + G76): a task another computer running Iron Jarvis sent
    # (agents/task_door.REMOTE_TASK_ORIGIN, "remote:<caller>") — the bell's
    # lib/remoteTask.remoteTaskSubject words, and its DEFAULT_CALLER.
    "remote": lambda n: f"A task from {n}" if n else "A task from another computer",
}

#: A mission's root run (agents/team.py) — the bell's "Your objective …".
_MISSION_ORIGIN = "job:mission"

#: The longest summary a phone line carries.
_SUMMARY_MAX = 300


def _text(value: Any) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def _clip(text: str, limit: int = _SUMMARY_MAX) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _plain_summary(summary: Any) -> str:
    """A run's model-written summary as plain words on one line (v1.358.0,
    lane 8A): "# Final Report ## What happened …" reaches no phone line —
    ``run_outcome.plain_text``, the rule the Schedules row's detail is
    written with. Not an exact twin of the bell's ``lib/plainText.
    summaryLine``: Python drops heading words when other text exists, the
    bell keeps them — both are plain words, never markdown. Never raises."""
    if not isinstance(summary, str):
        return ""
    try:
        from ..scheduling.run_outcome import plain_text

        return _text(plain_text(summary))
    except Exception:  # noqa: BLE001 — wording only, never the alert
        return _text(summary)


def _with_summary(title: str, summary: Any) -> str:
    said = _clip(_plain_summary(summary))
    return f"{title} — {said}" if said else title


def _run_words(payload: dict) -> str:
    """How a run ended, in the bell's words (``runVerdict`` + its rows): only
    a positive ``completed`` outcome is "finished". v1.358.0 (lane 8A): a run
    that ENDED FAILED "could not finish" even when an ask expired on the way
    — the schedule row says Failed and the run's own badge says Failed;
    "needs you" is a run that finished with the user as the next step."""
    status = _text(payload.get("status"))
    outcome = _text(payload.get("outcome"))
    ran = status == "completed" and payload.get("ok") is not False
    if status == "cancelled":
        return "was stopped"
    if not ran:
        return "could not finish"
    if outcome == "needs_you":
        return "needs you"
    if outcome == "completed":
        # The intelligence plan, release 4: a step that was done but could
        # not be checked is said on the line, never a plain "finished".
        from ..agents.outcome import unchecked_words

        extra = unchecked_words(payload.get("unchecked_steps"))
        return f"finished. {extra.rstrip('.')}" if extra else "finished"
    if outcome == "completed_with_failures":
        return "finished, but part of it failed"
    if outcome == "did_nothing":
        # v1.503.0 (north-star 3.11): an unattended run that made no tool
        # call (agents/outcome.OUTCOME_DID_NOTHING) is not "finished".
        return "finished without doing anything. Check what it said"
    return "finished. Check what it did"


def _session_line(payload: dict) -> str:
    origin = _text(payload.get("origin"))
    summary = payload.get("summary")
    if origin == _MISSION_ORIGIN:
        status = _text(payload.get("status"))
        outcome = _text(payload.get("outcome"))
        ran = status == "completed" and payload.get("ok") is not False
        if status == "cancelled":
            title = "Your objective was stopped"
        elif not ran:
            title = "Your objective could not be finished"
        elif outcome == "completed":
            from ..agents.outcome import unchecked_words

            extra = unchecked_words(payload.get("unchecked_steps"))
            title = f"Your objective is done. {extra.rstrip('.')}" if extra else "Your objective is done"
        elif outcome == "needs_you":
            title = "Your objective finished, but something needs you"
        elif outcome == "completed_with_failures":
            title = "Your objective finished, but part of it failed"
        elif not outcome:
            title = "Your objective finished"
        else:
            title = "Your objective finished. Check what it did"
        return _with_summary(title, summary)
    kind, _, name = origin.partition(":")
    subject_for = _UNATTENDED_SUBJECT.get(kind.strip())
    subject = subject_for(name.strip()) if subject_for else "A run"
    return _with_summary(f"{subject} {_run_words(payload)}", summary)


def _workflow_line(payload: dict) -> str:
    name = _text(payload.get("workflow"))
    subject = f"Your workflow {name}" if name else "A workflow"
    status = _text(payload.get("status"))
    if status == "failed":
        return f"{subject} could not finish — the Workflows page shows which step stopped."
    if status == WORKFLOW_PART_FAILED:
        # v1.446.0 (review item 22): a step set to "skip if it fails" failed
        # and the run went on — it finished, but part of it failed.
        return f"{subject} finished, but part of it failed — {workflow_part_failed_body(payload)}"
    if status == "completed":
        return f"{subject} finished"
    if status == "cancelled":
        return f"{subject} was stopped"
    return f"{subject} ended"


#: v1.446.0 (review item 22): a workflow run that FINISHED with a failed step
#: it was told to skip — workflows/engine.py writes this status (the dashboard's
#: lib/statusWords reads it "Part failed").
WORKFLOW_PART_FAILED = "completed_with_failures"
#: The bell row's body for it when no step is named (NotificationBell,
#: desktop/main.js: one fixture).
WORKFLOW_PART_FAILED_BODY = "The Workflows page shows which step failed."


def workflow_part_failed_body(payload: dict) -> str:
    """Which steps a part-failed run went on past (``failed_steps``, names),
    in the bell's words — the twin of NotificationBell's and main.js's."""
    raw = payload.get("failed_steps")
    names = [_text(n) for n in raw if _text(n)] if isinstance(raw, list) else []
    if not names:
        return WORKFLOW_PART_FAILED_BODY
    quoted = ", ".join(f"“{n}”" for n in names[:5])
    which = f"Its step {quoted} failed" if len(names) == 1 else f"Its steps {quoted} failed"
    return f"{which}. The Workflows page shows why."


def reflex_failed_title(payload: dict) -> str:
    """The bell's, the tray's and the phone's headline for ``reflex.failed``
    (v1.446.0, review item 20) — one fixture holds the three equal."""
    name = _text(payload.get("rule"))
    return f"Your rule {name} couldn't start" if name else "A rule couldn't start"


def remote_message_title(payload: dict) -> str:
    """The bell's and the tray's headline for ``remote.message`` (readiness
    0j.5 item 10): a remote agent's line back — a job's report comes home to
    the chat it was asked from. One fixture (one-notice-v13600) holds the
    bell, the tray and this equal."""
    name = _text(payload.get("agent")) or "A remote agent"
    kind = _text(payload.get("kind"))
    if kind == "done":
        return f"{name} reported back"
    if kind == "question":
        return f"{name} has a question"
    if kind == "progress":
        return f"{name} sent an update"
    return f"{name} sent a message"


def _reflex_failed_line(payload: dict) -> str:
    reason = _clip(_text(payload.get("reason")))
    title = reflex_failed_title(payload)
    return f"{title}: {reason}" if reason else title


def build_took_words(seconds: Any) -> str:
    """How long a Build turn took, in the bell's words ("took 3 min 12 s");
    "" for a value that is not a number of seconds. The twin of the
    dashboard's ``lib/buildLinks.buildTookWords`` and desktop/main.js's
    ``runOutcomeBuildTook`` (one fixture, one-notice-v13600)."""
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or seconds < 0:
        return ""
    whole = int(round(seconds))
    if whole < 60:
        return f"took {whole} s"
    minutes, rest = divmod(whole, 60)
    return f"took {minutes} min {rest} s" if rest else f"took {minutes} min"


#: v1.392.0 review: one session of Build's "Coding sessions" view, mid-sentence
#: — the daemon's twin of the dashboard's ``lib/buildWords.CODING_SESSION``
#: (v1.389.0, the user's word). Every NEW sentence a person reads uses it;
#: "Build session" stays only where an older fixture holds it equal.
CODING_SESSION = "coding session"


def build_ask_words(payload: dict) -> str:
    """A coding session's card on the phone (v1.392.0, decision 3): "Your
    coding session “Fix the nav bar” is waiting for your OK to run a command"
    — the session's title, and the call in the card's own words
    (``agents/mission.card_words``). Names only; never the call's
    arguments. Never raises."""
    if not isinstance(payload, dict):
        payload = {}
    title = _text(payload.get("title"))
    title = title if len(title) <= 80 else title[:79] + "…"
    subject = f"Your {CODING_SESSION} “{title}”" if title else f"Your {CODING_SESSION}"
    tool = _text(payload.get("tool"))
    try:
        from ..agents.mission import card_words

        what = card_words(tool) if tool else "use a tool"
    except Exception:  # noqa: BLE001 — wording only
        what = f"use {tool}" if tool else "use a tool"
    count = payload.get("count")
    many = (
        f" ({count} calls)"
        if isinstance(count, int) and not isinstance(count, bool) and count > 1 else ""
    )
    return f"{subject} is waiting for your OK to {what}{many}"


def build_finished_title(payload: dict) -> str:
    """The bell's headline for ``build.turn_finished`` (v1.374.0).

    v1.503.0 (north-star 3.6): ``needs_you`` — the reply ended, but its own
    finish check found failing tests or points still open (the objective's
    own words for the same verdict).

    Third plan RB10: ``limit`` — the reply stopped at its step limit or at
    the session's reply limit (minutes or dollars) and waits for the user's
    Keep going: it did not finish, so it never says "finished". The twins:
    desktop/main.js (the tray) and dashboard/lib/buildLinks.ts (the bell).

    Fourth review C-CS-3: ``choose`` — a "Try on several models" turn ended
    with one or more attempts finished; the user picks the one to keep."""
    outcome = _text(payload.get("outcome"))
    if outcome == "failed":
        return "Your coding session could not finish"
    if outcome == "limit":
        return BUILD_LIMIT_TITLE
    if outcome == "choose":
        return BUILD_CHOOSE_TITLE
    if outcome == "needs_you":
        return "Your coding session finished, but something needs you"
    return "Your coding session finished"


#: Third plan RB10: the headline of a coding reply that stopped at its limit.
BUILD_LIMIT_TITLE = "Your coding session stopped at its limit and needs you"
#: Fourth review C-CS-3: the headline of an attempts turn with a finished attempt.
BUILD_CHOOSE_TITLE = "Your attempts are ready: choose the one to keep"


def _build_finished_line(payload: dict) -> str:
    """A long Build turn ended (v1.374.0) — said on a destination that
    subscribed the type (never "This PC": the bell / the tray watcher say it
    there). The session's title and how long it took, never an id."""
    title = str(payload.get("title") or "").strip() if isinstance(payload.get("title"), str) else ""
    title = title if len(title) <= 120 else title[:119] + "…"
    bits = [b for b in (title, build_took_words(payload.get("seconds"))) if b]
    return build_finished_title(payload) + (f" — {' · '.join(bits)}" if bits else "")


#: v1.420.0 (C6.10): the headlines of ``chat.turn_finished`` — a long chat
#: reply that ended. The twins of desktop/main.js ``runOutcomeNotice`` (the
#: one-notice fixture holds them equal).
CHAT_FINISHED_TITLE = "Jarvis finished your chat's answer"
CHAT_FAILED_TITLE = "Jarvis could not finish your chat's answer"


def chat_finished_line(payload: dict) -> str:
    """A long chat reply ended (v1.420.0, C6.10) — said on a destination
    that subscribed the type (it is not a default alert; the tray says it on
    this PC). The chat's title and how long it took, never an id."""
    if not isinstance(payload, dict):
        payload = {}
    head = CHAT_FAILED_TITLE if payload.get("outcome") == "failed" else CHAT_FINISHED_TITLE
    title = str(payload.get("title") or "").strip() if isinstance(payload.get("title"), str) else ""
    title = title if len(title) <= 120 else title[:119] + "…"
    bits = [b for b in (title, build_took_words(payload.get("seconds"))) if b]
    return head + (f" — {' · '.join(bits)}" if bits else "")


#: v1.392.0: the bell's headline for ``build.turn_stalled`` (the twin of the
#: dashboard's ``lib/buildLinks.BUILD_STALLED_HEADLINE`` and desktop/main.js —
#: one fixture, one-notice-v13600).
BUILD_STALLED_HEADLINE = f"Your {CODING_SESSION} has stopped making progress"


def build_stalled_body(payload: dict) -> str:
    """The bell's body for ``build.turn_stalled``: the session's title and
    the live line's own sentence ("No progress for 10 minutes — waiting on
    …"), joined like a finished turn's."""
    if not isinstance(payload, dict):
        payload = {}
    title = _text(payload.get("title"))
    title = title if len(title) <= 120 else title[:119] + "…"
    words = _text(payload.get("words"))
    return " · ".join(b for b in (title, words) if b)


def _build_stalled_line(payload: dict) -> str:
    """A Build reply made no progress for ten minutes (v1.392.0) — said on a
    destination that subscribed the type (never "This PC": the bell / the
    tray watcher say it there)."""
    body = build_stalled_body(payload)
    return BUILD_STALLED_HEADLINE + (f" — {body}" if body else "")


def _provider_name(provider: str) -> str:
    try:
        from ..providers.failure_words import heading, plain_name

        return heading(plain_name(provider)) or "The AI service"
    except Exception:  # noqa: BLE001 — wording only
        return provider or "The AI service"


#: ``"ProviderError: "`` — the exception class the router puts first.
_CLASS_PREFIX_RX = re.compile(r"^[A-Za-z_][\w.]*: ")


#: v1.455.0: the way back from a failed CHAT turn's phone line — the chat
#: has the Retry press (the phone line itself has none).
CHAT_TURN_FAILED_FIX = "Open the chat and press Retry."
CODE_TURN_FAILED_FIX = f"Open the {CODING_SESSION} and press Retry."
#: How much of a chat's title the line quotes.
_CHAT_TITLE_CHARS = 60
#: The transport failures an event can name by class (the router publishes
#: ``"<Class>: <message>"``, and an httpx timeout's message is often empty):
#: after the first words of a reply (``partial``) each is the connection
#: dropping mid-answer, which is how the chat itself words it.
_TRANSPORT_CLASSES = frozenset({
    "ReadTimeout", "ReadError", "RemoteProtocolError", "WriteError", "WriteTimeout",
    "ConnectError", "ConnectTimeout", "PoolTimeout", "TimeoutException",
    "NetworkError", "TransportError", "ProtocolError", "CloseError",
})


def _labelled(provider: str, label: str) -> Any:
    """A stand-in for the provider manager that answers the event's OWN
    ``label`` for a ``fleet-*`` provider (v1.455.0: the router stamps the
    label it knows; this module has no manager to ask), else ``None``."""
    if not label or not (provider == "custom" or provider.startswith("fleet-")):
        return None
    from types import SimpleNamespace

    node = SimpleNamespace(label=label)

    class _Manager:
        def get(self, *_a: Any, **_k: Any) -> Any:
            return SimpleNamespace(node=node)

    return _Manager()


def _chat_title_words(title: Any) -> str:
    t = " ".join(str(title or "").split()) if isinstance(title, str) else ""
    if len(t) > _CHAT_TITLE_CHARS:
        t = t[: _CHAT_TITLE_CHARS - 1].rstrip() + "…"
    return t


def _retry_is_the_fix(fix: str) -> bool:
    """Is *fix* (``failure_words``' way out) "press Retry" and nothing more
    useful — the generic words, the dropped connection's — so the phone line
    may say "Open the chat and press Retry" instead? Never raises."""
    try:
        from ..providers.failure_words import GENERIC_FIX, GENERIC_FIX_BUILD

        f = str(fix or "")
        return (
            f in (GENERIC_FIX, GENERIC_FIX_BUILD)
            or f.startswith("Press Retry")
            or f.startswith("The reply above is incomplete")
        )
    except Exception:  # noqa: BLE001
        return False


def _provider_failed_line(payload: dict) -> str:
    """The SAME sentence the chat's failure line shows for this failure
    (``failure_words`` title + fix), read from the event's error text — the
    router publishes ``"<Class>: <message>"``, so the class is set aside and
    the message classified. Never the server's raw text.

    v1.455.0: a failure inside a CHAT turn (``turn_id`` on the payload)
    names the chat ("Your chat “…” didn't finish: <what happened>. Open the
    chat and press Retry."); the title is the one ``Notifier.on_event``
    read (``chat_title``). Everything else keeps its line."""
    provider = _text(payload.get("provider"))
    label = _text(payload.get("label"))
    error = str(payload.get("error") or "")
    head = _CLASS_PREFIX_RX.match(error)
    message = error[head.end():] if head else error
    in_turn = bool(_text(payload.get("turn_id")))
    try:
        from ..providers.failure_words import (
            GENERIC_FIX,
            GENERIC_FIX_BUILD,
            SURFACE_BUILD,
            SURFACE_CHAT,
            classify,
            heading,
            plain_name,
        )

        build = in_turn and payload.get("chat_surface") == "build"
        manager = _labelled(provider, label)
        if provider == "custom" and manager is not None:
            # v1.455.0 review: the slot's own name rides its fleet twin
            # ("custom" alone always reads "your model server").
            provider = "fleet-custom"
        exc = RuntimeError(message)
        if in_turn and payload.get("partial") is True and head is not None:
            cls = head.group(0).rstrip(": ").rsplit(".", 1)[-1]
            if cls in _TRANSPORT_CLASSES:
                # The chat's own words for it (the router's refusal kind).
                exc.kind = "interrupted"  # type: ignore[attr-defined]
                exc.partial = True  # type: ignore[attr-defined]
        # v1.455.0 review: a coding session's failure is worded for one
        # ("this session"), never "this chat".
        surface = (SURFACE_BUILD if build else SURFACE_CHAT) if in_turn else None
        words = classify(exc, provider=provider, manager=manager, surface=surface)
        if words is None:
            name = heading(plain_name(provider, manager)) or "The AI service"
            words = (f"{name} couldn't answer", GENERIC_FIX_BUILD if build else GENERIC_FIX)
        if in_turn:
            what = CODING_SESSION if build else "chat"
            title = _chat_title_words(payload.get("chat_title"))
            named = f"Your {what} “{title}”" if title else f"Your {what}"
            fix = words[1]
            # v1.455.0 review: "Open the chat and press Retry" only where a
            # Retry is the way out — a refused key, a sign-in, an account's
            # usage limit, a server to bring back up keep their own words.
            if _retry_is_the_fix(fix):
                fix = CODE_TURN_FAILED_FIX if build else CHAT_TURN_FAILED_FIX
            return f"{named} didn't finish: {words[0]}. {fix}"
        return f"{words[0]}. {words[1]}"
    except Exception:  # noqa: BLE001 — wording only
        return f"{_provider_name(provider)} couldn't answer."


def _failover_line(payload: dict) -> str:
    was = _provider_name(_text(payload.get("from")))
    now = _provider_name(_text(payload.get("to")))
    why = _text(payload.get("reason"))
    because = f" ({why})" if why else ""
    return (
        f"{EVENT_WORDS['provider.failover']}: {was} couldn't answer{because}, "
        f"so {now} answered instead."
    )


def _review_line(payload: dict) -> str:
    files = payload.get("changed_files")
    n = len(files) if isinstance(files, (list, tuple)) else 0
    risk = _text(payload.get("risk")).lower()
    bits = []
    if n:
        bits.append(f"{n} file{'' if n == 1 else 's'} changed")
    if risk:
        bits.append(f"{risk} risk")
    detail = f" ({', '.join(bits)})" if bits else ""
    return f"A change is waiting for your review{detail}. Open Iron Jarvis to look it over."


def format_event(event: Any) -> str:
    """Build a concise human-readable alert line from an event."""
    etype = _event_field(event, "type", "event")
    payload = _event_field(event, "payload", {}) or {}
    if etype == "workflow.waiting":
        # Phone-friendly park alert (v1.137.0): carry the question and point
        # at the answer paths a pocket actually has.
        wf = str(payload.get("workflow") or payload.get("run_id") or "a workflow")
        q = str(payload.get("question") or "").strip()
        detail = f": {q}" if q else ""
        return (
            f"Workflow '{wf}' needs you{detail} — reply with a number or "
            "/answer <text> from a chat-enabled destination."
        )
    if etype == EventType.APPROVAL_REQUESTED:
        # Phone-friendly pause alert (v1.200.0): name the tool and BOTH answer
        # paths a pocket actually has — the dashboard bell, or replying right
        # here (comm/prompts.py registers the answerable prompt that makes
        # "reply here" true on chat-enabled destinations).
        tool = str(payload.get("tool") or "").strip() or "a tool"
        if isinstance(payload, dict) and payload.get("surface") == "build":
            # v1.392.0 (decision 3): a coding session's card nobody answered
            # in the app for five minutes — the session by its title, what
            # the call would do in the card's own words.
            return f"⏸ {build_ask_words(payload)} — answer in Iron Jarvis, or reply here: approve / deny."
        # 10-b: the short preview, built by code from the card itself (its
        # cost note, or what the call does and two of its redacted
        # arguments); none for Local only work or a bare ask.
        from .prompts import approval_preview

        preview = approval_preview(payload)
        if preview:
            return f"⏸ {preview} — approve from the dashboard bell, or reply here: approve / deny."
        return (
            f"⏸ An agent is asking to use {tool} — approve from the "
            "dashboard bell, or reply here: approve / deny."
        )
    if etype == GOAL_SATISFIED_EVENT:
        # House voice (v1.209.0): the verifier's checks all held — say so
        # plainly; the digest carries the evidence trail.
        return f"✅ Goal satisfied: {_goal_label(payload)}"
    if etype == GOAL_TRIPPED_EVENT:
        reason = str(payload.get("reason") or "").strip()
        return f"🛑 Goal breaker tripped: {_goal_label(payload)}" + (
            f" — {reason}" if reason else ""
        )
    if etype == GOAL_ITERATION_REFUSED_EVENT:
        # A refusal names its reason (budget exhausted / tripped / paused /
        # already running) — the one line that tells the user WHY the goal
        # went quiet instead of letting silence read as progress.
        reason = str(payload.get("reason") or "").strip()
        return f"⏸ Goal run refused: {_goal_label(payload)}" + (
            f" — {reason}" if reason else ""
        )
    if etype == EventType.SKILL_PROPOSAL_CREATED:
        name = str(payload.get("skill_name") or "").strip() or "a new skill"
        if payload.get("auto"):
            # auto=True: the explicit auto-approve setting already wrote the
            # skill to disk — "review it" would point at an empty review queue.
            return f"New skill added automatically: {name} — see it on the Skills page"
        return f"New skill suggested: {name} — review it on the Skills page"
    # v1.354.0 integrate: every other default alert in the bell's words, and
    # never an event type name, a key=value pair or an internal id.
    if not isinstance(payload, dict):
        payload = {}
    if etype == EventType.SESSION_COMPLETED:
        return _session_line(payload)
    if etype == EventType.WORKFLOW_COMPLETED:
        return _workflow_line(payload)
    if etype == EventType.REFLEX_FAILED:
        return _reflex_failed_line(payload)
    if etype == EventType.PROVIDER_FAILED:
        return _provider_failed_line(payload)
    if etype == EventType.PROVIDER_FAILOVER:
        return _failover_line(payload)
    if etype == EventType.REVIEW_REQUESTED:
        return _review_line(payload)
    if etype == EventType.AUTONOMY_EXECUTED:
        return "Iron Jarvis ran an action on its own — see it on the Autonomy page."
    if etype == EventType.BUILD_TURN_FINISHED:
        return _build_finished_line(payload)
    if etype == EventType.CHAT_TURN_FINISHED:
        return chat_finished_line(payload)
    if etype == EventType.BUILD_TURN_STALLED:
        return _build_stalled_line(payload)
    if etype == EventType.BUILD_CI_DONE:
        # v1.406.0 part 3: the daemon wrote the words (routes/ci_watch: the
        # bell's row and the tray's notice say exactly these).
        head = str(payload.get("title") or "").strip() or "Your pull request's checks"
        body = str(payload.get("body") or "").strip()
        body = body if len(body) <= 300 else body[:299] + "…"
        return head + (f" — {body}" if body else "")
    if etype == EventType.BUILD_NIGHT_SUMMARY:
        # v1.399.0 (night shift N2): the night's ONE message — its title, a
        # short line per task, where to act (harness/night_morning).
        from ..harness.night_morning import phone_message

        return phone_message(payload)
    if etype == EventType.IMPROVEMENT_NIGHT_REVIEW:
        # 17-a: the COUNT only, never what a suggestion says (D-17.3). 17-b:
        # the night review sends its own phone line (``improve/night_review.
        # _phone``, under ``night_review_phone``); the event path sends none.
        return night_review_line(payload)
    words = EVENT_WORDS.get(str(etype or ""))
    if words:
        return _with_summary(f"Iron Jarvis: {words}", payload.get("summary"))
    return UNKNOWN_EVENT_LINE


# --------------------------------------------------------------------------- #
# ONE NOTICE PER OUTCOME (v1.360.0, lane 10A — the re-audit's G03 regression)
# --------------------------------------------------------------------------- #
#
# One failed scheduled run used to raise up to THREE desktop notifications
# while a window was open, in different words: the bell's own ping ("Your
# schedule X could not finish"), the schedule's delivery to "This PC"
# ("Schedule “X”: FAILED — …") and this notifier's generic session.completed
# alert to "This PC" ("Your schedule X could not finish — …"); a failed
# workflow rang a step row AND a workflow row, and "This PC" toasted both.
#
# Who owns the desktop notice for a run's outcome:
#
# * a window is open → the dashboard's bell, which pings exactly the rows
#   `bell_pings` describes (its twin is NotificationBell `toActivity`: a row
#   that is neither null nor quiet; both read
#   dashboard/__tests__/fixtures/one-notice-v13600.json);
# * the app sits in the tray → desktop/main.js's run-outcome watcher, which
#   says the bell's attention rows in the bell's words (the renderer, and so
#   both the bell and the "This PC" bridge, is gone then);
# * the "This PC" destination stays QUIET for exactly those outcomes
#   (`Notifier.on_event` here, `platform._deliver_outcome` for a schedule's
#   own delivery), and for a workflow STEP's completion: its workflow's own
#   notice says how the workflow ended.
#
# And a run a SCHEDULE started is announced by that schedule's own delivery
# (which honours its `notify` / `notify_channels`), so inside a schedule fire
# this notifier sends no generic run alert to ANY destination — one notice
# per outcome on the phone too (it used to get the schedule's line AND this
# alert, and `notify: false` silenced only the first).

#: The run-outcome alerts the rules above apply to.
RUN_OUTCOME_EVENTS: frozenset[str] = frozenset(
    {EventType.SESSION_COMPLETED, EventType.WORKFLOW_COMPLETED}
)


def _origin_kind(payload: dict) -> str:
    origin = _text(payload.get("origin"))
    return origin.partition(":")[0].strip()


def is_workflow_step(payload: dict) -> bool:
    """A ``session.completed`` of one STEP of a workflow (origin
    ``workflow:<name>``): its workflow's own completion says how it ended."""
    return _origin_kind(payload) == "workflow"


def _made(payload: dict, key: str = "made") -> int:
    raw = payload.get(key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0
    return max(0, int(raw))


def night_review_line(payload: dict) -> str:
    """17-a: the night review's one phone line — "Iron Jarvis has 3
    suggestions from last night." (17-b: the words of ``improve/morning_line.
    phone_words``, which the night review sends itself). The count only
    (D-17.3): never a suggestion's words, an agent's name or a file. 18-b:
    with the count of accepted changes that may be making things worse."""
    from ..improve.morning_line import phone_words

    p = payload if isinstance(payload, dict) else {}
    return phone_words(_made(p), _made(p, "worse"))


def is_rehearsal_run(payload: Any) -> bool:
    """Leap 06-a: a ``session.completed`` of a REHEARSAL's run (its outcome
    ``rehearsed``, or the ``rehearsal`` mark its completion payload carries
    for a failed or stopped one). The bell, the tray and every destination
    say nothing for it; its report card does. The Python twin of
    ``NotificationBell``'s ``isRehearsalRun``."""
    if not isinstance(payload, dict):
        return False
    return _text(payload.get("outcome")) == "rehearsed" or payload.get("rehearsal") is True


def is_background_run(payload: Any) -> bool:
    """17-c review: a ``session.completed`` of BACKGROUND work's run (the
    ``background`` mark its completion payload carries: the night review's
    memory tidy-up). No destination says it, completed, failed or stopped
    alike: the work that started it says the result (the night's one
    notice). The bell and the tray already say nothing for its origin."""
    if not isinstance(payload, dict):
        return False
    return bool(_text(payload.get("background")))


def is_woken_goal_run(payload: Any) -> bool:
    """Leap 08-c (review 3): a ``session.completed`` of a try a goal's own
    WAKE started, or of a helper run it handed work to (the ``woken`` mark
    its completion payload carries). No destination, no bell row and no tray
    notice says it, completed, failed or stopped alike: the goal's quiet
    decision (``goals/wake.decide_report``: something new, a few a day,
    Tell me less) is its one notice, and its finish (``goal.satisfied``), a
    pause (``goal.tripped``) and an ask keep their own. The Python twin of
    ``NotificationBell``'s ``isWokenGoalRun`` and desktop/main.js
    ``runOutcomeNotice``."""
    return isinstance(payload, dict) and payload.get("woken") is True


#: Next leaps 07-b: ``browser/replay.EVENT_FINISHED`` (a recorded task's run;
#: 35-c: a recorded task in a program's window says it too, ``where:
#: "desktop"``, so the bell, the tray and the phone say both the same way).
REPLAY_FINISHED = "browser.replay_finished"


def bell_pings(event: Any) -> bool:
    """Does the dashboard bell raise a desktop ping for this event while a
    window is open? The Python twin of ``NotificationBell.toActivity`` for the
    two run-outcome types (a row that is neither null nor ``quiet``):

    * ``session.completed`` of an UNATTENDED door (schedule, goal, workflow
      step, reflex, phone, autonomy, another computer) that did not end
      cleanly done and was not stopped by the user — the bell's "could not
      finish" / "needs you" / "finished, but part of it failed" rows;
    * ``session.completed`` of a mission's root run, unless stopped;
    * ``workflow.completed`` that FAILED, or (v1.446.0, review item 22)
      that finished with a failed step it was told to skip
      (``completed_with_failures``);
    * ``reflex.failed`` (v1.446.0, review item 20): a rule that could not
      start its action — counted, said from the tray, one phone line;
    * ``build.turn_finished`` (v1.374.0): a Build turn that ran longer than a
      minute and ended — the bell's "Your coding session finished" row (it
      rings unless the user is LOOKING at that session in a window, a rule
      only the window can apply);
    * ``build.account_limit`` and ``build.resumed`` (v1.369.0; v1.393.0
      review pinned them in the one-notice fixture): a coding session's
      account at its limit, the reply carried on (by itself, or by another
      account of its group) — every such event has a row. Neither is a
      default alert, so "This PC" never repeats them.

    * ``build.night_summary`` (v1.399.0, night shift N2): a night's Last
      night summary — ONE row per night, counted on the badge (nobody was
      watching the night's work), the tray says it with no window open.

    * ``improvement.night_review`` (17-a): last night's review made
      suggestions — ONE row a night, counted, said from the tray. Not a
      default alert, so "This PC" never repeats it (17-b: the phone's one
      count-only line is the night review's own, off until turned on).

    * ``build.ci_done`` (v1.406.0 part 3): Iron Jarvis stopped fixing a
      pull request's failing checks, or they pass after the fix it pushed —
      counted, said from the tray, one phone line.

    * ``remote.message`` (readiness 0j.5 item 10): a remote agent's report,
      message or question (never its ``progress`` lines) — counted, said
      from the tray. Not a default alert, so "This PC" never repeats it.

    * ``browser.replay_finished`` (next leaps 07-b): a schedule's recorded
      task that did not end Done and was not stopped by Emergency stop —
      counted, said from the tray. Not a
      default alert; the schedule's own delivery keeps "This PC" quiet.

    * ``chat.turn_finished`` (v1.420.0, C6.10) is NOT one: a long chat reply
      that ended is said from the TRAY only (desktop/main.js
      ``runOutcomeNotice``) — with a window open the chat shows its own
      answer, and it is not a default alert, so "This PC" never says it.

    A run with no session id has no bell row. Never raises."""
    try:
        etype = _event_field(event, "type")
        payload = _event_field(event, "payload", {}) or {}
        if not isinstance(payload, dict):
            return False
        if etype == EventType.CHAT_TURN_FINISHED:
            return False
        if etype == REPLAY_FINISHED:
            # Next leaps 07-b: a schedule's recorded task in the Jarvis
            # browser. Done is the bell's quiet row; any other end rings
            # (counted, said from the tray), so the schedule's own delivery
            # keeps "This PC" quiet for it (``platform._bell_says``). A run
            # Emergency stop stopped (``cancelled``) is the person's own stop:
            # a quiet row too (07-b review).
            return _text(payload.get("status")) not in ("done", "cancelled")
        if etype == EventType.BUILD_NIGHT_SUMMARY:
            return bool(_text(payload.get("night")))
        if etype == EventType.IMPROVEMENT_NIGHT_REVIEW:
            # 17-a: last night's review made suggestions — ONE row a night,
            # counted, said from the tray; a night that made nothing never
            # publishes, and a payload that says 0 rings nothing. 18-b: or it
            # found accepted changes that may be making things worse.
            return bool(_text(payload.get("night"))) and (_made(payload) > 0 or _made(payload, "worse") > 0)
        if etype == EventType.BUILD_CI_DONE:
            # v1.406.0 part 3: a pull request's check-fix NEWS (gave up, or
            # passing after the reviewed push) rings; its quiet steps
            # (``build.ci_step``) never do.
            return bool(_text(payload.get("thread_id")) or _text(_event_field(event, "session_id")))
        if etype == EventType.WORKFLOW_COMPLETED:
            return _text(payload.get("status")) in ("failed", WORKFLOW_PART_FAILED)
        if etype == EventType.REFLEX_FAILED:
            return True
        if etype == EventType.REMOTE_MESSAGE:
            # Readiness 0j.5 item 10: a remote's report, message or question
            # rings; its progress lines are the bell's quiet rows.
            return _text(payload.get("kind")) != "progress"
        if etype in (EventType.BUILD_ACCOUNT_LIMIT, EventType.BUILD_RESUMED):
            return True
        if etype in (EventType.BUILD_TURN_FINISHED, EventType.BUILD_TURN_STALLED):
            # v1.392.0: a Build reply that made no progress for ten minutes
            # rings exactly like a long one that ended (one per episode).
            return bool(_text(payload.get("thread_id")) or _text(_event_field(event, "session_id")))
        if etype != EventType.SESSION_COMPLETED:
            return False
        if not _text(_event_field(event, "session_id")):
            return False
        status = _text(payload.get("status"))
        if status == "cancelled":
            return False
        if is_rehearsal_run(payload):
            # Leap 06-a: a rehearsal's run is said by its own report card.
            return False
        if is_woken_goal_run(payload):
            # Leap 08-c (review 3): a goal's woken try is said by the goal.
            return False
        origin = _text(payload.get("origin"))
        if origin == _MISSION_ORIGIN:
            return True
        if _origin_kind(payload) not in _UNATTENDED_SUBJECT:
            return False
        ran = status == "completed" and payload.get("ok") is not False
        done = ran and _text(payload.get("outcome")) == "completed"
        return not done
    except Exception:  # noqa: BLE001 — a wording rule must never drop an alert
        return False


def tray_says(event: Any) -> bool:
    """Does the desktop app say this event from the TRAY (no window open)?
    The Python twin of desktop/main.js ``runOutcomeNotice`` (non-null), held
    equal by the one-notice fixture's ``tray`` key (default: ``attention``).

    v1.420.0 (C6.10): the bell's attention rows (:func:`bell_attention`),
    plus what used to end silently in the tray — a MISSION's root run that
    ended (unless the user stopped it), a run the user started from CHAT
    (origin ``chat``; unless stopped) and a long chat reply that ended
    (``chat.turn_finished``). With a window open the tray says none of them
    (the bell, or the open chat, already did). Never raises."""
    try:
        if bell_attention(event):
            return True
        etype = _event_field(event, "type")
        payload = _event_field(event, "payload", {}) or {}
        if not isinstance(payload, dict):
            return False
        if etype == EventType.CHAT_TURN_FINISHED:
            return bool(_text(payload.get("thread_id"))) and _text(payload.get("outcome")) in (
                "done", "failed",
            )
        if etype != EventType.SESSION_COMPLETED or not _text(_event_field(event, "session_id")):
            return False
        if _text(payload.get("status")) == "cancelled":
            return False
        return _text(payload.get("origin")) in (_MISSION_ORIGIN, "chat")
    except Exception:  # noqa: BLE001
        return False


def bell_attention(event: Any) -> bool:
    """The bell's ATTENTION rows among the ones it pings (counted on its
    badge): every unattended shortfall and a failed workflow — never a
    mission's row. The tray says each of them (and, since v1.420.0, more:
    :func:`tray_says`).

    v1.393.0 review: a coding reply that carried on (``build.resumed``, a
    move within a group included) and one that WAITS for its account's reset
    by itself (``build.account_limit`` with ``waiting``) are news, never
    counted. A limit that waits for the user's press is the bell's attention
    row; the tray does not say that one yet (the open item since v1.369.0 —
    no fixture case claims it)."""
    if not bell_pings(event):
        return False
    payload = _event_field(event, "payload", {}) or {}
    etype = _event_field(event, "type")
    if etype == EventType.BUILD_RESUMED:
        return False
    if etype == EventType.BUILD_ACCOUNT_LIMIT:
        return payload.get("waiting") is not True
    return not (
        etype == EventType.SESSION_COMPLETED
        and _text(payload.get("origin")) == _MISSION_ORIGIN
    )


class _FireScope:
    """One schedule fire's announcing window. ``open`` is cleared when the
    fire returns, so work it started that outlives it (a background run
    copies the context) is announced as usual."""

    __slots__ = ("name", "open")

    def __init__(self, name: str) -> None:
        self.name = name
        self.open = True


_SCHEDULE_FIRE: ContextVar["_FireScope | None"] = ContextVar(
    "iron_jarvis_schedule_fire", default=None
)


@contextmanager
def schedule_fire(name: str) -> Iterator[None]:
    """Mark everything this fire runs as announced by the schedule's own
    delivery (``platform._run_scheduled``). The event bus runs its handlers
    through ``asyncio.to_thread``, which copies the context, so the notifier
    sees the mark for every run the fire awaits."""
    scope = _FireScope(str(name or ""))
    token = _SCHEDULE_FIRE.set(scope)
    try:
        yield
    finally:
        scope.open = False
        _SCHEDULE_FIRE.reset(token)


def in_schedule_fire() -> bool:
    """Is the current code running inside a schedule fire that will deliver
    its own notice?"""
    scope = _SCHEDULE_FIRE.get()
    return bool(scope is not None and scope.open)


def is_desktop_channel(channel: Any) -> bool:
    """The "This PC" destination (a ``DesktopChannel``, whatever name it was
    registered under)."""
    try:
        from .channels import DesktopChannel

        return isinstance(channel, DesktopChannel)
    except Exception:  # noqa: BLE001
        return False


def _turn_being_looked_at(payload: dict) -> bool:
    """Was (or is) a window showing the chat turn this failure happened in?
    The router's ``looked_at`` at publish time, or the turn's log now
    (``durable_turns.turn_looked_at``). Never raises."""
    if payload.get("looked_at") is True:
        return True
    try:
        from ..daemon.durable_turns import turn_looked_at

        return turn_looked_at(_text(payload.get("turn_id"))) is True
    except Exception:  # noqa: BLE001 — an unknown turn is not being looked at
        return False


def _turn_engine(payload: dict) -> Any:
    """Best-effort engine for a live chat turn when ``Notifier.engine`` is unset."""
    try:
        tid = _text(payload.get("turn_id"))
        if not tid:
            return None
        from ..daemon import durable_turns as _dt

        lg = _dt._LIVE.get(tid)
        return getattr(lg, "engine", None) if lg is not None else None
    except Exception:  # noqa: BLE001
        return None


def _with_chat(event: Any, payload: dict) -> Any:
    """*event* with its chat's title and surface on the payload
    (``chat_title``, ``chat_surface``) for the line. BLOCKING (the title is
    one read of the chat's row; the bus runs this handler off the loop).
    Never raises: a title that cannot be read is left out."""
    try:
        from ..daemon.durable_turns import turn_chat

        thread, title, surface = turn_chat(
            _text(payload.get("turn_id")), _text(payload.get("thread_id"))
        )
    except Exception:  # noqa: BLE001
        thread, title, surface = _text(payload.get("thread_id")), "", "chat"
    out = {**payload, "chat_title": title, "chat_surface": surface}
    if thread:
        out["thread_id"] = thread
    return {
        "type": _event_field(event, "type"),
        "payload": out,
        "session_id": _event_field(event, "session_id"),
    }


#: v1.502.0 (north-star 2.6): the payload keys that carry the WORK's own
#: words into an alert line — a run's model-written summary, a chat's or
#: coding session's title, a workflow's question, a check's body, a reason.
#: An alert for Local only work leaves them out: the title line only.
LOCAL_ONLY_DROPPED_KEYS: tuple[str, ...] = (
    "summary",
    "title",
    "chat_title",
    "question",
    "body",
    "reason",
    "words",
    "workflow",
    "failed_steps",
    "rule",
    "origin",
    "unchecked_steps",
    "skill_name",
    "name",
)


def _local_only_stamped(event: Any, engine: Any) -> Any:
    """*event* as a dict with ``payload["local_only"] = True`` when it is for
    Local only work (``core/events.event_is_local_only``: the bus's stamp,
    the session row, the saved chat), else *event* unchanged. BLOCKING with
    an engine (the bus runs this handler off the loop). Never raises."""
    try:
        from ..core.events import LOCAL_ONLY_KEY, event_is_local_only

        payload = _event_field(event, "payload", {}) or {}
        if not isinstance(payload, dict) or payload.get(LOCAL_ONLY_KEY) is True:
            return event
        if not event_is_local_only(event, engine):
            return event
        return {
            "type": _event_field(event, "type"),
            "payload": {**payload, LOCAL_ONLY_KEY: True},
            "session_id": _event_field(event, "session_id"),
        }
    except Exception:  # noqa: BLE001 — wording only
        return event


def _title_only(event: Any) -> Any:
    """For an event stamped Local only: the same event with the work's own
    words (:data:`LOCAL_ONLY_DROPPED_KEYS`) left out, so the line is its
    title alone. Any other event unchanged. Never raises."""
    try:
        payload = _event_field(event, "payload", {}) or {}
        if not isinstance(payload, dict) or payload.get("local_only") is not True:
            return event
        return {
            "type": _event_field(event, "type"),
            "payload": {k: v for k, v in payload.items() if k not in LOCAL_ONLY_DROPPED_KEYS},
            "session_id": _event_field(event, "session_id"),
        }
    except Exception:  # noqa: BLE001
        return event


def remote_asks_on(notifier: Any) -> bool:
    """Is Remote on (``config.remote_asks``): may an ask for the user's OK
    reach a destination? A notifier with no reader bound keeps asks as they
    were (True); a reader that fails reads as OFF, so a fault never sends an
    ask out. Never raises."""
    reader = getattr(notifier, "remote_asks", None)
    if reader is None:
        return True
    try:
        return bool(reader())
    except Exception:  # noqa: BLE001 — an unreadable switch sends nothing
        return False


def phone_home(session_id: Any, engine: Any) -> str:
    """The destination a session's work was started from (its origin
    ``comm:<name>``: a message on Slack, Telegram, email), or "". An ask of
    such work goes back there even while Remote is off. BLOCKING (one read
    of the session row; the bus runs alert handlers off the loop). Never
    raises: a session that cannot be read is no phone's work."""
    sid = str(session_id or "").strip()
    if not sid or engine is None:
        return ""
    try:
        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            row = db.get(Session, sid)
            origin = str(getattr(row, "origin", "") or "") if row is not None else ""
    except Exception:  # noqa: BLE001
        return ""
    return origin[len("comm:"):].strip() if origin.startswith("comm:") else ""


#: Bounded background queue size for EventBus-triggered notifications (P0-6).
MAX_PENDING_NOTIFICATIONS = 256


class Notifier:
    def __init__(
        self,
        *,
        default_channel: str | None = None,
        event_types: set[str] | None = None,
        formatter: Callable[[Any], str] | None = None,
    ) -> None:
        self._channels: dict[str, Channel] = {}
        self.default_channel = default_channel
        self.event_types: set[str] = (
            set(event_types) if event_types is not None else set(DEFAULT_ALERT_EVENTS)
        )
        self._formatter = formatter or format_event
        #: v1.502.0 (north-star 2.6): the database the Local only reading uses
        #: for an event the bus did not stamp (the session row, the saved
        #: chat) — set by the daemon (``create_app``); None reads the stamp
        #: alone.
        self.engine: Any = None
        #: Next leaps 11-c (D-11.3): the link an alert ends with on a phone
        #: destination (``phone/links.page_link``, bound to the platform by
        #: ``build_platform``): event -> link, "" for none. None (a notifier
        #: no platform built) adds no link.
        self.page_link: Callable[[Any], str] | None = None
        #: Remote (the composer's switch, ``config.remote_asks``): whether an
        #: ask for the user's OK may reach a destination at all. Bound by
        #: ``build_platform`` to read the live setting at alert time; None (a
        #: notifier no platform built) keeps every ask as before.
        self.remote_asks: Callable[[], bool] | None = None
        #: v1.455.0 review: turn id -> the newest provider failure inside that
        #: chat turn, held until the turn ends (:meth:`_said_at_turn_end`).
        self._turn_failures: dict[str, tuple[Any, dict]] = {}
        self._turn_lock = threading.Lock()
        #: Bounded background worker used when dispatched from EventBus (P0-6)
        #: so slow Telegram/Slack/Discord HTTP calls never stall ``publish``.
        self._worker = EventDeliveryWorker(
            name="ij-notifier-delivery",
            maxsize=MAX_PENDING_NOTIFICATIONS,
        )

    # -- channel management ---------------------------------------------
    def add_channel(self, name: str, channel: Channel) -> None:
        self._channels[name] = channel
        if self.default_channel is None:
            self.default_channel = name

    def remove_channel(self, name: str) -> bool:
        """Drop a channel; returns whether it existed. Re-points the default."""
        existed = self._channels.pop(name, None) is not None
        if self.default_channel == name:
            self.default_channel = next(iter(sorted(self._channels)), None)
        return existed

    def get(self, name: str) -> Channel | None:
        return self._channels.get(name)

    def channels(self) -> list[str]:
        return sorted(self._channels)

    def without_desktop(self, names: list[str]) -> list[str]:
        """``names`` minus the "This PC" destinations (v1.360.0, lane 10A):
        for an outcome the bell (window open) or the desktop app's tray
        watcher (no window) already says on this PC."""
        return [n for n in names if not is_desktop_channel(self._channels.get(n))]

    # -- routing ---------------------------------------------------------
    def _targets(self, channels: list[str] | None) -> list[str]:
        if channels:
            return list(channels)
        if self.default_channel and self.default_channel in self._channels:
            return [self.default_channel]
        return self.channels()

    def notify(
        self,
        message: str,
        channels: list[str] | None = None,
        *,
        buttons: "dict[str, list[tuple[str, str]]] | None" = None,
        link: str = "",
    ) -> dict[str, dict[str, Any]]:
        """Send ``message`` to ``channels`` (or the default/all) and report results.

        ``buttons`` (10-b): per destination name, the buttons under the
        message; a destination not named gets the words alone.

        H-24: the message's own text is data. A copy of the phone link's
        words in it (any case or spacing, the known look-alikes, up to five
        letters stood for by another script's letter or digit or by a sign
        that is not a keyboard's own) is made harmless
        (``phone/links.defang``) before it goes anywhere, and ``link`` (from
        :meth:`notify_linked` only) is then added as the last line. What
        defang does not read as a copy (six or more letters swapped) is
        listed under LEFT OPEN in docs/rules/messaging.md (H-24)."""
        from ..phone.links import defang, with_link

        message = defang(message)
        if link:
            message = with_link(message, link)
        results: dict[str, dict[str, Any]] = {}
        for name in self._targets(channels):
            channel = self._channels.get(name)
            if channel is None:
                results[name] = {"ok": False, "detail": f"unknown channel '{name}'"}
                continue
            try:
                row = (buttons or {}).get(name)
                res = channel.send(message, buttons=row) if row else channel.send(message)
                if isinstance(res, dict) and not res.get("ok") and res.get("detail"):
                    res = dict(res)
                    raw_detail = str(res["detail"])
                    res["detail"] = _scrub_notifier_error(
                        raw_detail, limit=max(300, len(raw_detail))
                    )
                results[name] = res
            except Exception as exc:  # a channel must never break the fan-out
                results[name] = {
                    "ok": False,
                    "detail": _scrub_notifier_error(f"{type(exc).__name__}: {exc}"),
                }
        return results

    def notify_linked(
        self,
        message: str,
        channels: list[str] | None,
        link: str,
        *,
        buttons: "dict[str, list[tuple[str, str]]] | None" = None,
    ) -> dict[str, dict[str, Any]]:
        """Next leaps 11-c (D-11.3): :meth:`notify`, with ``link`` as the
        message's last line on each destination that reaches the owner ALONE
        (H-24, ``phone/links.link_names``: a Slack direct message, a
        Telegram private chat, an email to the address the email account
        signs in with); every other destination (a channel, a group, a
        webhook, another person's address, one Iron Jarvis cannot tell,
        "This PC") gets the message as it is. An empty ``link`` is
        :meth:`notify` exactly."""
        if not link:
            return self.notify(message, channels, buttons=buttons) if buttons else self.notify(message, channels)
        from ..phone.links import link_names

        targets = self._targets(channels)
        alone = set(link_names(dict(self._channels), [n for n in targets if n in self._channels]))
        phone = [n for n in targets if n in alone]
        rest = [n for n in targets if n not in alone]
        results: dict[str, dict[str, Any]] = {}
        for names, linked in ((rest, False), (phone, True)):
            if not names:
                continue
            row = {n: b for n, b in (buttons or {}).items() if n in names}
            kw: dict[str, Any] = {"link": link} if linked else {}
            if row:
                kw["buttons"] = row
            got = self.notify(message, names, **kw)
            if isinstance(got, dict):
                results.update(got)
        return results

    def link_for(self, event: Any, targets: list[str] | None = None) -> str:
        """The link an alert about ``event`` ends with on a phone destination
        (:attr:`page_link`), "" for none, and "" without asking when none of
        ``targets`` (when given) reaches the owner alone (H-24,
        ``phone/links.link_names``). BLOCKING (the bus runs alerts off the
        loop). Never raises."""
        fn = self.page_link
        if fn is None:
            return ""
        try:
            if targets is not None:
                from ..phone.links import link_names

                if not link_names(dict(self._channels), [n for n in targets if n in self._channels]):
                    return ""
            return str(fn(event) or "")
        except Exception:  # noqa: BLE001 — an alert never fails over its link
            log.debug("an alert's link could not be made", exc_info=True)
            return ""

    def notify_file(
        self,
        paths: list[str],
        channels: list[str] | None = None,
        *,
        caption: str = "",
        chat_id: Any = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """10-c: send FILES to ``channels`` (or the default/all), each through
        the destination's own ``send_files`` (Telegram, Slack, email), to the
        address its lines go to, or to ``chat_id`` (the phone chat that asked,
        10-b's answer and Send). ``{destination: [one result per path]}``.
        "This PC" and a destination that takes no files answer that in words
        for every path; nothing raises. A failure is never the exception's
        own text (a file address can carry a bot token), nor its class:
        ``base.upload_failed_words``. BLOCKING (uploads): call it off the
        event loop. The one caller is ``comm/media.send_to_phone``, which
        applies the caps, the folder rule and the Local only ask first."""
        from .base import upload_failed_words

        files = [str(p) for p in paths or [] if str(p or "").strip()]
        results: dict[str, list[dict[str, Any]]] = {}
        for name in self._targets(channels):
            channel = self._channels.get(name)
            if channel is None:
                results[name] = [{"ok": False, "detail": "that destination is not set up"} for _ in files]
                continue
            if is_desktop_channel(channel) or not getattr(channel, "supports_files", False):
                results[name] = [{"ok": False, "detail": "this destination can't take files"} for _ in files]
                continue
            try:
                got = list(channel.send_files(files, chat_id=chat_id, caption=caption) or [])
            except Exception as exc:  # noqa: BLE001 — a channel never breaks the fan-out
                got = [{"ok": False, "detail": upload_failed_words(exc)} for _ in files]
            results[name] = (got + [{"ok": False, "detail": "it did not go"}] * len(files))[: len(files)]
        return results

    def _approval_buttons(self, targets: list[str], payload: dict) -> dict[str, list[tuple[str, str]]]:
        """Approve and Deny under an approval's alert (10-b), on each
        destination that can take a press AND answer it: buttons, two-way
        chat, and an allowed sender who has talked to Jarvis there (the
        pending-prompt handler gives each of them their own answerable
        prompt, ``prompts.handle_approval_requested``). BLOCKING with an
        engine (one read per destination; the bus runs this off the loop).
        Never raises."""
        out: dict[str, list[tuple[str, str]]] = {}
        try:
            from .prompts import _identities, approval_buttons

            approval_id = str(payload.get("approval_id") or "").strip()
            if not approval_id:
                return out
            for name in targets:
                ch = self._channels.get(name)
                try:
                    if ch is None or not getattr(ch, "supports_buttons", False) or not ch.chat_enabled():
                        continue
                    if self.engine is not None and not any(
                        ch.is_authorized(i.sender_id) for i in _identities(self.engine, name)
                    ):
                        continue
                except Exception:  # noqa: BLE001 — a config quirk: the words alone
                    continue
                out[name] = approval_buttons(approval_id)
        except Exception:  # noqa: BLE001 — an alert never fails over its buttons
            log.warning("the approval's buttons could not be made", exc_info=True)
        return out

    # -- event bus adapter ----------------------------------------------
    def on_event(self, event: Any) -> dict[str, dict[str, Any]] | None:
        """EventBus handler: alert on subscribed event types, ignore the rest.

        Returns the per-channel results when it fired, ``None`` when ignored.
        Safe to register via ``event_bus.add_handler(notifier.on_event)``.
        """
        etype = _event_field(event, "type")
        if etype not in self.event_types:
            return None
        if etype == EventType.IMPROVEMENT_NIGHT_REVIEW:
            # 17-b (D-17.3): the night review sends its ONE phone line itself,
            # under its own switch (``night_review_phone``); a destination
            # that subscribed the event never gets a second copy.
            return None
        # LOCAL ONLY (v1.502.0, north-star 2.6): an alert for Local only work
        # is still sent (the owner asked to hear it ended), as its title
        # line only — stamped here so a held chat-turn failure keeps it.
        event = _local_only_stamped(event, self.engine)
        if etype == EventType.PROVIDER_FAILED:
            # v1.378.0 review: a provider's SAFETY REFUSAL is not an outage —
            # the turn or run that was declined already says so where it was
            # asked (ONE notice, v1.360.0), and this alert's words ("couldn't
            # answer. Press Retry … pick another model") were the Retry and
            # the "send it elsewhere" the refusal rule forbids. The ledger
            # keeps it (`kind: "refusal"`).
            payload = _event_field(event, "payload", {}) or {}
            if isinstance(payload, dict) and payload.get("kind") == "refusal":
                return None
            # v1.422.0 review (Wave 2, B1): a coding reply's round that its
            # patience asked AGAIN after a passing failure — ONE notice per
            # round (its first failure), never one per try: a 529 storm sent
            # up to five "couldn't answer" toasts while the reply said it was
            # trying again. The ledger keeps every try (`providers/
            # retry_round`).
            if isinstance(payload, dict) and payload.get("retry"):
                return None
            # v1.492.0: a call nobody was waiting for (a recap of finished
            # work, ``providers/background_call``) rings nothing: the user
            # never asked for it and cannot retry it. The ledger keeps it.
            if isinstance(payload, dict) and payload.get("background"):
                return None
            # v1.455.0 (a USER BUG): a failure inside a CHAT turn. While a
            # window shows that turn the chat itself shows the failure — no
            # destination repeats it (the phone got "couldn't answer" while
            # the user was looking at the very chat). Else the line names the
            # chat (its title read here, off the loop).
            if isinstance(payload, dict) and _text(payload.get("turn_id")):
                if _turn_being_looked_at(payload):
                    return {}
                # v1.455.0 review: "didn't finish" is said only once the turn
                # has really ended in an error — a failover, a patience retry
                # or a one-shot inside the turn can fail and the turn still
                # finish. A turn this process holds is waited for.
                if self._said_at_turn_end(etype, event, payload):
                    return {}
                event = _with_chat(event, payload)
                # C12-B5: re-evaluate Local only AFTER _with_chat resolves
                # thread_id/chat_title so Local-only titles never leak out.
                event = _local_only_stamped(event, self.engine or _turn_engine(payload))
        return self._fan_out(etype, event)

    def _said_at_turn_end(self, etype: str, event: Any, payload: dict) -> bool:
        """Hold a provider failure inside a chat turn until that turn ends,
        then send the chat's line ONCE — the newest failure's — only when the
        turn ended in an error and no window was showing it. False when this
        process holds no such turn (the caller sends the line now)."""
        turn_id = _text(payload.get("turn_id"))
        with self._turn_lock:
            waiting = turn_id in self._turn_failures
            self._turn_failures[turn_id] = (event, payload)
        if waiting:
            return True  # the hook already registered sends the newest one

        def _ended(status: str, looked: bool) -> None:
            with self._turn_lock:
                ev, pl = self._turn_failures.pop(turn_id, (event, payload))
            if status != "error" or looked or pl.get("looked_at") is True:
                return
            enriched = _with_chat(ev, pl)
            # C12-B5: a held turn may link its Local-only thread_id via
            # link_later before ending; re-stamp AFTER _with_chat resolves it.
            enriched = _local_only_stamped(enriched, self.engine or _turn_engine(pl))

            def _deliver() -> None:
                try:
                    self._fan_out(etype, enriched)
                except Exception:  # noqa: BLE001 — an alert never raises
                    log.warning("sending a chat turn's failure failed", exc_info=True)

            # Dispatch external delivery via background worker when open so
            # finishing a turn on the event loop never blocks on channel HTTP.
            if not self._worker.submit(_deliver):
                _deliver()

        try:
            from ..daemon.durable_turns import after_turn

            held = after_turn(turn_id, _ended)
        except Exception:  # noqa: BLE001
            held = False
        if not held:
            with self._turn_lock:
                self._turn_failures.pop(turn_id, None)
        return held

    def _fan_out(self, etype: str, event: Any) -> dict[str, dict[str, Any]]:
        """Send *event* to every destination its type reaches (the rest of
        :meth:`on_event`, lifted so a held chat-turn failure goes the same
        way)."""
        # The intelligence plan, release 9: a model tried by itself while the
        # PC was idle is said by its Model servers card only — "No notice",
        # whatever event types a destination was set to receive.
        if str(etype) == "envelope.probe_completed":
            _pl = _event_field(event, "payload", {}) or {}
            if isinstance(_pl, dict) and _pl.get("auto") is True:
                return {}
        # v1.118.0: fan out to EVERY channel whose per-registration config
        # allows this event type — not just the default. A channel config may
        # carry ``events: [...]`` to narrow what it receives (the Notifications
        # page's per-destination checkboxes); absent/empty means everything,
        # which is exactly the old behaviour for existing channels. Before this,
        # notify(None-targets) meant auto-alerts only ever reached the DEFAULT
        # channel — a second connected destination silently got nothing.
        targets = [
            name
            for name, ch in sorted(self._channels.items())
            if not (getattr(ch, "config", None) or {}).get("events")
            or etype in (ch.config.get("events") or [])
        ]
        if etype in RUN_OUTCOME_EVENTS:
            # v1.360.0 (lane 10A): ONE notice per outcome. A run a schedule
            # started is said by that schedule's own delivery, on every
            # destination; on this PC the bell / the tray watcher say what
            # they ring, and a workflow's own notice says its steps.
            if in_schedule_fire():
                return {}
            payload = _event_field(event, "payload", {}) or {}
            # Leap 06-a: a REHEARSAL's run reaches no destination: the person
            # who pressed Rehearse reads its report where they pressed it.
            if is_rehearsal_run(payload):
                return {}
            # 17-c review: background work's run (the night review's memory
            # tidy-up) reaches no destination either: the night's one notice
            # says what it made, and only that.
            if is_background_run(payload):
                return {}
            # Leap 08-c (review 3, D-08.3): nor a try a goal's own wake
            # started (or its helper): the goal's quiet decision says it, a
            # few a day, and Tell me less keeps only its finish.
            if is_woken_goal_run(payload):
                return {}
            if bell_pings(event) or (
                etype == EventType.SESSION_COMPLETED
                and isinstance(payload, dict)
                and is_workflow_step(payload)
            ):
                targets = self.without_desktop(targets)
        elif etype == EventType.APPROVAL_REQUESTED:
            # v1.449.0 (G54): a once-only SAFETY card (a page click that pays
            # or sends, a commit / push, a guarded edit) goes to NO
            # destination: it is answered where it is read, and the bell
            # already lists it (``core/approvals.SAFETY_REASONS``).
            from .prompts import _held_card, _safety_card

            # Remote OFF (the default): an ask waits in Iron Jarvis and goes
            # to NO destination; only the user's own switch sends it out. Work
            # the user started FROM a destination asks back there alone (they
            # are away, and that is where the work came from).
            if not remote_asks_on(self):
                home = phone_home(_event_field(event, "session_id"), self.engine)
                if not home or home not in targets:
                    return {}
                targets = [home]
            _ask_payload = _event_field(event, "payload", {}) or {}
            if isinstance(_ask_payload, dict) and _safety_card(_ask_payload):
                return {}
            # Next leaps 11-a (sixth and seventh review): nor a card for a
            # tool held for the PC, once a phone was ever paired here: it
            # waits for the PC (``prompts._held_card``).
            if isinstance(_ask_payload, dict) and _held_card(_ask_payload, self.engine):
                return {}
            # v1.360.0 integrate (lane 10A note g): ONE notice per ask on this
            # PC too. Every agent ask is listed by GET /chat/approvals/pending,
            # which the bell counts and pings ("N pending · an agent asking
            # permission") while a window is open, and which the desktop app's
            # ask watcher toasts while it sits in the tray. "This PC" (alive
            # only while a window is) added a second toast beside the first.
            # The phone and every other destination keep their one line.
            targets = self.without_desktop(targets)
            if not targets:
                return {}
            # 10-b: the same one line, with Approve and Deny under it where
            # a press can be answered.
            rows = self._approval_buttons(targets, _ask_payload if isinstance(_ask_payload, dict) else {})
            if rows:
                # 11-c: the card's line ends with the link to that card on
                # a phone destination, buttons and all.
                return self.notify_linked(self._formatter(_title_only(event)), targets,
                                          self.link_for(event, targets), buttons=rows)
        elif etype in (EventType.BUILD_TURN_FINISHED, EventType.BUILD_TURN_STALLED,
                       EventType.BUILD_NIGHT_SUMMARY, EventType.BUILD_CI_DONE,
                       EventType.REFLEX_FAILED):
            # v1.374.0: a long Build turn that ended is said on this PC by the
            # bell (a window is open) or the desktop app's tray watcher (none
            # is) — never a second toast from "This PC". A destination that
            # subscribed the type (the phone) still hears it.
            # v1.399.0: and a night's summary — the phone's ONE message of
            # the night, never a second toast on this PC.
            targets = self.without_desktop(targets)
        if not targets:
            return {}
        # Next leaps 11-c (D-11.3): on a phone destination the line ends with
        # the link that opens its page in Iron Jarvis on a paired phone
        # (Local only work: its title line, and the link).
        return self.notify_linked(self._formatter(_title_only(event)), targets, self.link_for(event, targets))

    def enqueue_event(self, event: Any) -> bool:
        """Non-blocking EventBus entry point (P0-6 / DC-P0-1): evaluates ALL
        ContextVar, local-only, turn-watched, turn-end-hold, and suppression
        checks synchronously BEFORE enqueueing external HTTP/SMTP delivery onto
        the bounded background worker.
        """
        etype = _event_field(event, "type")
        if etype not in self.event_types or etype == EventType.IMPROVEMENT_NIGHT_REVIEW:
            return False
        if etype in RUN_OUTCOME_EVENTS and in_schedule_fire():
            return False
        if (
            not self._channels
            and "_fan_out" not in self.__dict__
            and "notify" not in self.__dict__
        ):
            return False
        # Evaluate local-only stamping synchronously while publisher ContextVars
        # and session rows are live (DC-P0-1 guardrail).
        event = _local_only_stamped(event, self.engine)
        payload = _event_field(event, "payload", {}) or {}
        if etype == EventType.PROVIDER_FAILED and isinstance(payload, dict):
            if payload.get("kind") == "refusal":
                return False
            if payload.get("retry") or payload.get("background"):
                return False
            if _text(payload.get("turn_id")):
                if _turn_being_looked_at(payload):
                    return False
                if self._said_at_turn_end(etype, event, payload):
                    return False
                event = _with_chat(event, payload)
                # C12-B5: re-evaluate Local only AFTER _with_chat resolves
                # thread_id/chat_title so Local-only titles never leak out.
                event = _local_only_stamped(event, self.engine or _turn_engine(payload))
        elif etype in RUN_OUTCOME_EVENTS and isinstance(payload, dict):
            if (
                is_rehearsal_run(payload)
                or is_background_run(payload)
                or is_woken_goal_run(payload)
            ):
                return False
        ctx = contextvars.copy_context()
        return self._worker.submit(lambda: ctx.run(self._fan_out, etype, event))

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait for all queued background notifications to complete."""
        return self._worker.flush(timeout=timeout)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush queued notifications and stop the background delivery worker."""
        return self._worker.close(timeout=timeout)

    shutdown = close


# Tell EventBus to route ``event_bus.add_handler(notifier.on_event)`` through
# the non-blocking ``enqueue_event`` worker while keeping direct calls to
# ``notifier.on_event(event)`` synchronous.
Notifier.on_event._eventbus_async_method = "enqueue_event"  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# Walk-away notification dispatch (v1.806.0)
# --------------------------------------------------------------------------- #

def _in_quiet_hours(config: Any, now: Any = None) -> bool:
    """Return True when quiet hours are explicitly enabled on *config* and *now*
    (or local wall time) falls inside the configured quiet window. Never raises."""
    if config is None:
        return False
    try:
        start = ""
        end = ""
        enabled = False

        if getattr(config, "quiet_hours_enabled", False) is True:
            enabled = True
            start = str(
                getattr(config, "quiet_hours_start", "")
                or getattr(config, "night_window_start", "")
                or "23:00"
            ).strip()
            end = str(
                getattr(config, "quiet_hours_end", "")
                or getattr(config, "night_window_end", "")
                or "07:00"
            ).strip()
        else:
            comm_cfg = getattr(config, "comm", None)
            if isinstance(comm_cfg, dict):
                qh = comm_cfg.get("quiet_hours")
                if isinstance(qh, dict):
                    if qh.get("enabled") is True or (
                        qh.get("enabled") is not False
                        and str(qh.get("start") or "").strip()
                        and str(qh.get("end") or "").strip()
                    ):
                        enabled = True
                        start = str(qh.get("start") or "23:00").strip()
                        end = str(qh.get("end") or "07:00").strip()
                elif comm_cfg.get("quiet_hours_enabled") is True:
                    enabled = True
                    start = str(comm_cfg.get("quiet_hours_start") or "23:00").strip()
                    end = str(comm_cfg.get("quiet_hours_end") or "07:00").strip()

        if not enabled or not start or not end:
            return False

        from ..harness.night import now_local
        from ..harness.night_window import in_window

        at = now if now is not None else now_local()
        return bool(in_window(at, start, end))
    except Exception:  # noqa: BLE001 — fail safe: do not crash caller
        return False


def _walkaway_message(title: str, body: str) -> str:
    """Secret-mask and join *title* and *body* into one concise outbound text."""
    from ..detections.redact import mask

    clean_title = " ".join(str(mask(str(title or "")) or "").split())[:200]
    clean_body = " ".join(str(mask(str(body or "")) or "").split())[:1000]
    if clean_title and clean_body:
        return f"{clean_title}\n{clean_body}"
    return clean_title or clean_body


def _deliver_walkaway_sync(
    notifier: Notifier,
    message: str,
    targets: list[str],
    *,
    thread_id: str = "",
) -> bool:
    """Send a walk-away notice over *targets* (attaching a phone page link only
    for destinations that reach the owner alone). BLOCKING; never raises."""
    try:
        link = ""
        if thread_id:
            link = notifier.link_for(
                {"type": EventType.CHAT_TURN_FINISHED, "payload": {"thread_id": thread_id}},
                targets,
            )
        if link:
            results = notifier.notify_linked(message, targets, link)
        else:
            results = notifier.notify(message, targets)
        return any(isinstance(r, dict) and bool(r.get("ok")) for r in (results or {}).values())
    except Exception:  # noqa: BLE001 — never raise into callers
        log.warning("walk-away notice delivery failed", exc_info=True)
        return False


#: Channels that are NOT external walk-away / phone destinations: the in-app
#: stand-in ("mock"), the process log ("console"), and "This PC" ("desktop").
_NOT_A_WALKAWAY_CHANNEL = frozenset({"mock", "console", "desktop"})

#: Fixed zero-content ping sent for ``Local only`` completions ONLY when the
#: user explicitly opts in via ``walkaway_local_ping = True``. Carries zero
#: title, body, filenames, or thread identifiers.
LOCAL_ONLY_WALKAWAY_PING = "Finished your local task — open Iron Jarvis on your PC"


def _walkaway_notices_enabled(config: Any) -> bool:
    """True unless the user explicitly turned walk-away notices off."""
    if config is None:
        return True
    if getattr(config, "walkaway_notices", True) is False:
        return False
    comm_cfg = getattr(config, "comm", None)
    if isinstance(comm_cfg, dict) and comm_cfg.get("walkaway_notices") is False:
        return False
    return True


def _walkaway_local_ping_enabled(config: Any) -> bool:
    """True only when the user explicitly opted into zero-content Local-only pings."""
    if config is None:
        return False
    if getattr(config, "walkaway_local_ping", False) is True:
        return True
    comm_cfg = getattr(config, "comm", None)
    if isinstance(comm_cfg, dict) and comm_cfg.get("walkaway_local_ping") is True:
        return True
    return False


def _destination_accepts_walkaway(ch: Any, kind: str = "") -> bool:
    """Honor per-destination ``events`` filters when configured.

    Backward-compatible default: when ``events`` is empty or unspecified on a
    destination, walk-away notices are allowed. When ``events`` is explicitly
    configured, deliver only if ``"walkaway"`` (or ``kind`` / ``walkaway.<kind>``)
    is listed.
    """
    cfg = getattr(ch, "config", None) or {}
    events = cfg.get("events") if isinstance(cfg, dict) else None
    if not events:
        return True
    if isinstance(events, str):
        allowed = {events.strip().lower()}
    else:
        allowed = {str(e).strip().lower() for e in events if str(e or "").strip()}
    if not allowed:
        return True
    if "walkaway" in allowed:
        return True
    k = str(kind or "").strip().lower()
    if k and (k in allowed or f"walkaway.{k}" in allowed):
        return True
    return False


def _walkaway_targets(notifier: Notifier, *, kind: str = "") -> list[str]:
    """External / phone destinations registered on *notifier*, excluding the
    in-app stand-in, console log, and desktop-only channels, and honoring each
    destination's ``events`` filter."""
    out: list[str] = []
    for name in notifier.without_desktop(notifier.channels()):
        if str(name or "").strip().lower() in _NOT_A_WALKAWAY_CHANNEL:
            continue
        ch = notifier.get(name)
        if ch is None:
            continue
        service = str(getattr(ch, "name", "") or "").strip().lower()
        if service in _NOT_A_WALKAWAY_CHANNEL:
            continue
        if not _destination_accepts_walkaway(ch, kind=kind):
            continue
        out.append(name)
    return out


def _thread_or_session_local_only(engine: Any, ref_id: str) -> bool:
    """True when *ref_id* is a Local only thread OR Session (or unreadable:
    fail closed). BLOCKING."""
    from ..providers import egress

    if egress.thread_local_only_read(engine, ref_id) is not False:
        return True
    try:
        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            sess = db.get(Session, ref_id)
            if sess is None:
                return False
            sess_lo = egress.setup_local_only_read(getattr(sess, "options_json", ""))
            return sess_lo is not False
    except Exception:  # noqa: BLE001 — fail closed on unreadable session
        return True


def _session_is_rehearsal(engine: Any, ref_id: str) -> bool:
    """True when *ref_id* names a rehearsed ``Session`` OR a rehearsed
    ``WorkflowRunRecord`` (or cannot be read safely — fail closed). BLOCKING."""
    try:
        from ..core.db import session_scope
        from ..core.models import Session
        from ..tools import rehearsal as _rehearsal
        from ..workflows.models import WorkflowRunRecord

        with session_scope(engine) as db:
            sess = db.get(Session, ref_id)
            if sess is not None and _rehearsal.rehearsal_of(sess):
                return True
            wf_run = db.get(WorkflowRunRecord, ref_id)
            if wf_run is not None and str(getattr(wf_run, "rehearsal_id", "") or "").strip():
                return True
            return False
    except Exception:  # noqa: BLE001 — fail closed: never send during unreadable rehearsal check
        return True


async def notify_walkaway_event(
    platform: Any,
    *,
    kind: str,
    title: str,
    body: str,
    thread_id: str = "",
    local_only: bool | None = None,
    now: Any = None,
) -> bool:
    """Safely send a walk-away notice through ``platform.notifier`` / paired-phone
    channels without ever raising.

    Strictly honors:
    - rehearsals (zero outbound sends while a rehearsal is active or for a rehearsed session),
    - the global ``walkaway_notices`` off switch,
    - ``Local only`` (explicit flag, active egress scope, platform config, or saved thread/session
      setup — failing closed if unreadable; silent by default, or sends ONLY the fixed zero-content
      :data:`LOCAL_ONLY_WALKAWAY_PING` with no title/body/thread link when ``walkaway_local_ping``
      is explicitly enabled),
    - configured ``quiet_hours_enabled`` / ``quiet_hours_start`` / ``quiet_hours_end`` (or
      ``comm["quiet_hours"]``),
    - per-destination ``events`` filters (matching ``"walkaway"`` when configured, defaulting
      backward-compatibly when ``events`` is empty/unspecified).

    Runs channel I/O off the event loop via :func:`asyncio.to_thread`.
    """
    import asyncio

    try:
        if platform is None:
            return False
        cfg = getattr(platform, "config", None)
        engine = getattr(platform, "engine", None)
        tid = str(thread_id or "").strip()

        # 0. Rehearsal gate: rehearsals NEVER fire real outbound walk-away notices.
        from ..tools import rehearsal as _rehearsal

        if _rehearsal.current():
            return False
        if tid and engine is not None:
            if await asyncio.to_thread(_session_is_rehearsal, engine, tid):
                return False

        # 1. Global walk-away off switch.
        if not _walkaway_notices_enabled(cfg):
            return False

        # 2. Quiet hours gate.
        if _in_quiet_hours(cfg, now=now):
            return False

        # 3. Local only gate (FAIL CLOSED): silent by default; opt-in zero-content ping only.
        from ..providers import egress

        scope = egress.current_scope()
        is_local = (
            local_only is True
            or scope.on
            or scope.unread
            or getattr(cfg, "local_only", False) is True
        )
        if not is_local and tid and engine is not None:
            is_local = await asyncio.to_thread(_thread_or_session_local_only, engine, tid)

        if is_local:
            if not _walkaway_local_ping_enabled(cfg):
                return False
            message = LOCAL_ONLY_WALKAWAY_PING
            send_thread_id = ""
        else:
            message = _walkaway_message(title, body)
            send_thread_id = tid

        # 4. Notifier & configured external/phone targets (never desktop/mock/console).
        notifier = getattr(platform, "notifier", None)
        if notifier is None:
            return False
        targets = _walkaway_targets(notifier, kind=kind)
        if not targets or not message:
            return False

        # 5. Send off the event loop.
        return await asyncio.to_thread(
            _deliver_walkaway_sync,
            notifier,
            message,
            targets,
            thread_id=send_thread_id,
        )
    except Exception:  # noqa: BLE001 — walk-away notices must never break callers
        log.warning("notify_walkaway_event failed for kind=%s", str(kind or ""), exc_info=True)
        return False


from .report_phone import (  # noqa: E402, F401 — re-exported for caller convenience
    format_office_deliverable_notice,
    format_swarm_finish_notice,
)
