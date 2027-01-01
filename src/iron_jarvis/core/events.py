"""Event Bus (§31).

In-process async pub/sub. The single coordination point for the platform:
the agent runtime, tools, and providers publish; observability/persistence
(sync handlers) and the dashboard WebSocket (async subscribers) consume.

Redis Streams / NATS adapters are a later concern — this interface is what they
would implement.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

from .ids import new_uid, utcnow

logger = logging.getLogger("iron_jarvis.events")

#: Bound each subscriber's queue so a slow/stuck consumer cannot grow memory
#: without limit; on overflow the oldest event is dropped (see :meth:`publish`).
_SUBSCRIBER_QUEUE_MAX = 1000


class EventType:
    """Canonical event names (§31)."""

    SESSION_CREATED = "session.created"
    # Concurrency governor (v1.166.0): the run was parked FIFO because every
    # ``max_concurrent_sessions`` slot was busy. {task, position} — position is
    # the 1-based place in the queue at park time. Tagged session_id.
    SESSION_QUEUED = "session.queued"
    # v1.333.0: an unusual number of UNATTENDED runs are working at once
    # (more than ``busy_runs_notice_at``) and no cap is set. {running,
    # threshold, cap} — cap is what the bell's "Queue extras" offers. ONE per
    # episode, at most one an hour, none during the bell's "Not now" quiet
    # (Orchestrator._busy_notice_due). Not tagged with a session_id.
    RUNS_BUSY = "runs.busy"
    SESSION_COMPLETED = "session.completed"
    # v1.249.0 (R-02): the boot reconcile found work a restart cut off —
    # {count, session_ids, cause}. ONE event per boot, not one per session;
    # the bell and the Overview offer Continue from GET /sessions/interrupted.
    SESSIONS_INTERRUPTED = "sessions.interrupted"
    AGENT_STARTED = "agent.started"
    AGENT_STATE_CHANGED = "agent.state_changed"
    AGENT_COMPLETED = "agent.completed"
    # v1.295.0 (the job card): a custom agent's monthly allowance. Both carry
    # {name, spent_tokens, spent_usd, allowance_tokens, allowance_usd, month};
    # PAUSED adds {reason}, the WARNING adds {pct} and goes out ONCE per month
    # (``DynamicAgentRecord.allowance_warned_month``). Published by
    # ``agents.allowance.after_run`` from the post-run hook. Not tagged with a
    # session_id: they are about the AGENT, not one run.
    AGENT_PAUSED = "agent.paused"
    AGENT_ALLOWANCE_WARNING = "agent.allowance_warning"
    # v1.296.0 (assignments): a job given to an agent waits for it.
    # created {id, assignee, title, source, reason, project_id} (the store);
    # started {id, assignee, session_id, title} (the dispatcher, tagged with
    # the session); finished {id, assignee, title, ok, session_id, error}
    # (the orchestrator's post-run hook, every finalize path); blocked {id,
    # assignee, title, blocked_reason} (the 3-strike breaker in the store);
    # requeued {count, ids} — ONE per boot when claimed/running rows had no
    # live session behind them.
    ASSIGNMENT_CREATED = "assignment.created"
    ASSIGNMENT_STARTED = "assignment.started"
    ASSIGNMENT_FINISHED = "assignment.finished"
    ASSIGNMENT_BLOCKED = "assignment.blocked"
    ASSIGNMENT_REQUEUED = "assignment.requeued"
    # {tool, ok, mode, invocation_id, reversibility, risk_class} — risk_class
    # joined in v1.237.0 with the acting browser tools, so an audit can tell a
    # read from something that changed a page without re-deriving it from the
    # tool name. Merged onto its ToolInvocation row by invocation_id.
    TOOL_EXECUTED = "tool.executed"
    TOOL_DENIED = "tool.denied"
    # Leap 06-a: a REHEARSAL held a call (nothing ran) — {tool, would,
    # invocation_id, reversibility, risk_class, kind}: no argument text, as
    # ``tool.executed``. Never ``tool.executed``: nothing was executed.
    TOOL_REHEARSED = "tool.rehearsed"
    # TX-01 audit: one event per LLM completion so every token is individually
    # replayable — {run_id, step, provider, model, input_tokens, output_tokens,
    # cost_usd, task_class}. The per-run AGGREGATE still lives on AgentRun.
    LLM_COMPLETED = "llm.completed"
    # TX-01 time-travel: a reversible action's inverse was applied (undone).
    ACTION_REVERTED = "action.reverted"
    ARTIFACT_GENERATED = "artifact.generated"
    MEMORY_UPDATED = "memory.updated"
    WORKFLOW_COMPLETED = "workflow.completed"
    # Live run narration (v1.120.0): the engine publishes one event as each step
    # begins and one as it settles, so chat can stream a run's progress in-thread.
    # step_started: {run_id, workflow, step, index, total, agent, session_id};
    # step_completed adds {status, summary}.
    WORKFLOW_STEP_STARTED = "workflow.step_started"
    WORKFLOW_STEP_COMPLETED = "workflow.step_completed"
    # Short-horizon decomposition (v1.132.0): a local (prompted-tools) model's
    # task is split into small verifiable steps (agents/decompose.py).
    # plan.created {run_id, steps: [goals]}; plan.step_started {run_id, index,
    # goal}; plan.step_completed {run_id, index, ok}. All tagged session_id.
    PLAN_CREATED = "plan.created"
    PLAN_STEP_STARTED = "plan.step_started"
    PLAN_STEP_COMPLETED = "plan.step_completed"
    # Mid-run tool approvals (v1.189.0): a RUNNING agent session paused on an
    # ask-tier tool and is waiting for the user. requested: {approval_id, tool,
    # args (redacted), timeout_s}; resolved adds {decision}. Tagged session_id
    # so the chat page can render the card under the escalated turn the user
    # is actually watching — the measured failure was an approval surfacing on
    # the Tools page while the user stared at chat.
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_RESOLVED = "approval.resolved"
    # v1.402.0 (autonomy metrics, ``core/nudges``): EVERY card or question
    # any lane puts to the user (chat, Build, agent runs, night, the bench),
    # and its answer — for counting only: never a default alert, never on the
    # bell, never sent to the phone. asked: {kind: card|question|plan, tool,
    # surface, thread_id?, turn_id?, once_only?}; answered adds {decision,
    # actor: app|phone|grant|timeout|bench, wait_ms}.
    INTERRUPT_ASKED = "interrupt.asked"
    INTERRUPT_ANSWERED = "interrupt.answered"
    # v1.402.0: Iron Jarvis moved a run ON BY ITSELF where the user used to
    # have to nudge it: {kind (core/nudges.NUDGE_KINDS), thread_id?, turn_id?}.
    # Counted apart from the user's own nudges.
    AUTONOMY_NUDGED = "autonomy.nudged"
    # THE TEAM ANNOUNCES ITSELF (v1.193.0). Delegation had NO event of its own:
    # the only trace of a coordinator handing work out was a
    # tool.executed{tool:"delegate"} plus a session.created that read like an
    # orphan, and rebuilding the tree meant querying AgentRun.parent_id.
    # started: {parent_run_id, child_session_id, agent, task}; completed adds
    # {child_run_id, ok, result} (result is a SHORT summary — the full text is
    # on the run). Both are tagged with the PARENT's session_id: the delegation
    # is an act of the session the user is watching, and the child's own id
    # rides in the payload, so one event carries the whole edge.
    # ``delegation.started`` deliberately carries NO child_run_id — the child's
    # AgentRun row is minted inside AgentRuntime.run, i.e. after this fires, and
    # an empty string that looks like an id is worse than an absent field.
    DELEGATION_STARTED = "delegation.started"
    DELEGATION_COMPLETED = "delegation.completed"
    #: ONE DOCUMENT of a `batch_documents` run finished (v1.251.0, C-04).
    #: {folder, index, total, name, status} where status is
    #: ``extracted`` | ``cached`` | ``failed``; ``index`` is 1-based, like
    #: ``workflow.step_started``'s. Tagged with the caller's session_id.
    #:
    #: THE FIRST PER-ITEM EVENT INSIDE A SINGLE TOOL CALL, and it exists
    #: because the registry structurally cannot provide this: it publishes
    #: ``tool.executed`` ONCE, when the call returns, while a folder of 30
    #: documents is ~30 model calls and several minutes during which the only
    #: honest thing to show the user is which file is being read right now.
    #: A batch that silently spends real money for minutes is the "did it
    #: hang?" report this app keeps paying for.
    BATCH_FILE_DONE = "batch.file_done"
    REVIEW_REQUESTED = "review.requested"
    #: v1.433.0 (A10): the person approved (merged) or rejected a review.
    #: {branch, merged?} — tagged with the session's id, the key the bell and
    #: the mood orb clear ``review.requested`` by. Before these existed nothing
    #: was published, so the bell's badge and the orb's "alert" stayed on after
    #: the review was answered. Not a default alert: the person just did it.
    REVIEW_APPROVED = "review.approved"
    REVIEW_REJECTED = "review.rejected"
    PROVIDER_FAILED = "provider.failed"
    PROVIDER_FAILOVER = "provider.failover"
    PROVIDER_DOWNGRADED = "provider.downgraded"
    #: An agent run did not fit the answering model's context window and had to
    #: give something up (v1.152.0). Persisted, not just streamed: a run that
    #: quietly worked from a truncated task and then reported success is the
    #: exact failure "honest errors beat fabricated output" exists to prevent,
    #: and the person reading the session afterwards needs to see it.
    CONTEXT_TRIMMED = "context.trimmed"
    #: A run replaced its older steps with a VERIFIED model-written summary
    #: (v1.153.0). Distinct from ``context.trimmed``: trimming drops content and
    #: leaves a deterministic receipt, compaction substitutes a paraphrase — a
    #: heavier change to what the model believes, so it gets its own record.
    CONTEXT_COMPACTED = "context.compacted"
    # Auto routing (§6): the routing model classified a request into a tier and
    # sent it to a specific model. Carries {tier, provider, model, classifier}.
    PROVIDER_ROUTED = "provider.routed"
    WEBHOOK_RECEIVED = "webhook.received"
    #: v1.231.0 (audit AE15): an inbound webhook POST was REFUSED before any
    #: handler ran — bad/missing signature, replayed signature, unresolvable
    #: secret, or an unknown slug. Carries {slug, reason}; the timeline shows
    #: a probed or misconfigured secret instead of a 200 nobody reads.
    WEBHOOK_REJECTED = "webhook.rejected"
    # Two-way comm (inbound): an authorized message arrived on a channel and a
    # session was spawned for it; or a sender was refused (not on the allowlist).
    COMM_RECEIVED = "comm.received"
    COMM_REJECTED = "comm.rejected"
    #: v1.231.0 (audit AE14): an authorized message was in flight when the
    #: daemon stopped and was dropped (at-most-once). Carries {channel,
    #: update_id, chat_id, resent_notice}; the sender is asked to resend.
    COMM_DROPPED = "comm.dropped"
    #: 10-a: a photo, a file or a voice note from an allowed sender was kept
    #: in the phone chat's folder. Carries {channel, kind, bytes} only: never
    #: the file's name or path (they cross to every event listener).
    COMM_FILE_RECEIVED = "comm.file_received"
    #: 10-b: a finished file went back to the phone with an answer.
    #: Carries {channel, kind, bytes} only, like the one above.
    COMM_FILE_SENT = "comm.file_sent"
    # Reflex Loop (the ambient operator): an inbound signal (webhook / comm)
    # matched a rule and fired a bound action (workflow / remote agent / session).
    REFLEX_FIRED = "reflex.fired"
    #: v1.446.0 (ease-of-use review item 20): a matched rule could NOT start
    #: its action (its workflow was deleted, its remote agent is gone or did
    #: not answer, Emergency stop is on, the action raised). Published once
    #: per failure EPISODE (a rule failing again for the same reason says
    #: nothing new) and never for a fire a person is watching (the Reflex
    #: page's Test, the phone's /run). {rule, rule_id, source, action,
    #: target, reason} — ``reason`` is plain words. The bell's attention row,
    #: the tray's notice and a default phone alert (comm/notifier).
    REFLEX_FAILED = "reflex.failed"
    #: Leap 05-a (D-05.3): a rule started 12 times in an hour (its own
    #: ``max_fires_per_hour``) and PAUSED itself. Said at most once a day per
    #: rule; the bell's row opens the rule (Resume, or Keep it paused). Not
    #: sent to the phone. {rule, rule_id, source, reason, limit}.
    REFLEX_PAUSED = "reflex.paused"
    #: Leap 06-c: a rule or schedule that waits to be kept was rehearsed on a
    #: REAL signal or time; its report is in the chat that made it. The
    #: bell's QUIET row, at most once a day per rule or schedule (counted
    #: from the rehearsal rows); Keep it is the stop answer (it then runs for
    #: real and is never rehearsed by itself again). Not sent to the phone.
    #: {rehearsal_id, kind, subject_id, name, status, thread_id}.
    REHEARSAL_READY = "rehearsal.ready"
    SCHEDULE_FIRED = "schedule.fired"
    COMPUTERUSE_RUN_FINISHED = "computeruse.run_finished"
    # Motivation Layer (the pulse): a deliberation tick produced a candidate
    # action (proposed), or auto-executed one within governance (executed).
    AUTONOMY_PROPOSED = "autonomy.proposed"
    AUTONOMY_EXECUTED = "autonomy.executed"
    # Skill learning (v1.135.0): the distill sweep minted a reviewable draft
    # skill. {proposal_id, kind, skill_name, auto} — auto=True means the
    # explicit auto-approve setting already wrote it to the skills directory.
    SKILL_PROPOSAL_CREATED = "skill.proposal_created"
    # v1.458.0: a task the user recorded in the browser add-on was saved as a
    # skill. NAMES ONLY {skill_name, steps, values, hosts} — never a step's
    # words or a value (browser/recording.ledger_row).
    SKILL_RECORDED = "skill.recorded"
    # The reflection coach (v1.297.0): a reviewable instruction edit for a
    # CUSTOM agent was minted from its recent runs. {id, agent, categories,
    # rationale} — nothing is written until POST /coach/proposals/{id}/accept.
    COACH_PROPOSAL = "coach.proposal"
    # The night review (17-a, ``improve/night_review``): last night's review
    # made suggestions — ONE per night, only when it made something.
    # {night, made, by_kind, title, body}: counts and the app's own words,
    # never a suggestion's words. The bell and the tray say it; not a default
    # alert (the phone line is 17-b, off until the owner turns it on).
    IMPROVEMENT_NIGHT_REVIEW = "improvement.night_review"
    # Preferences you approve (v1.305.0, idea from agent-personalizer, MIT):
    # a repeated correction became ONE suggestion (proposed row) — {id, text,
    # count, via: "chat" | "scan"}; the user kept it ({id, text}) or said
    # "not this" ({id}). No message text rides beyond the proposal sentence.
    PREFERENCE_SUGGESTED = "preference.suggested"
    PREFERENCE_KEPT = "preference.kept"
    PREFERENCE_DECLINED = "preference.declined"
    # Clients (v1.499.0, vision plan leap 3 Phase 3, ``workmap/clients``):
    # names noticed in folder names now wait for an answer ({ids}); the owner
    # said a name is a client ({id}), or Not a client ({id}); a client was
    # renamed, restored or had a folder or preference changed ({id}). IDS
    # ONLY, never a client's name: events can reach the phone channel.
    CLIENT_SUGGESTED = "client.suggested"
    CLIENT_CONFIRMED = "client.confirmed"
    CLIENT_DECLINED = "client.declined"
    CLIENT_CHANGED = "client.changed"
    # Calm UI redesign S0 (v1.321.0): the dashboard tells the daemon which
    # page was opened ({route, via}) so usage of each surface is countable
    # over time. Route = the first path segment only; no ids, no query.
    UI_PAGE_OPENED = "ui.page_opened"
    # Redesign S2: a setting changed through the one writer ({keys, actor,
    # action_id}); the Settings page and chat cards refresh from it.
    CONFIG_CHANGED = "config.changed"
    # Next leaps 16-b (``memory/meaning.negligible_on``): search by meaning
    # was turned on with NO question, because the search model that comes
    # with Iron Jarvis costs a negligible amount here (D-16.1). ONE quiet bell
    # line, once ever: {title, body, href} -- the daemon's own words.
    MEMORY_MEANING_ON = "memory.meaning_on"
    # Messaging surfaces (v1.136.0): the DAEMON appended a message to a chat
    # thread (comm/threads.py — inbound phone message or the daemon's reply),
    # so an open dashboard thread can live-refresh. {thread_id, messages} —
    # messages = the thread's NEW message count after the append. Published
    # only for daemon-origin writes; desktop PUT saves don't self-notify.
    CHAT_THREAD_UPDATED = "chat.thread_updated"
    # Idea 39 (39-a): a REPORT (something set up from a chat wrote its result
    # into that chat, ``agents/chat_delivery.report_to_chat``) arrived in a
    # chat the user ARCHIVED — the chat stays archived (D-39.2) and the bell
    # says so; opening the row opens the chat. {thread_id, title, kind, name}
    # — titles only, never the report's words. And the chat a record reported
    # to is GONE: the record's link was cleared and its results show on its
    # own page now. {kind, name, id, href}.
    REPORT_ARRIVED = "report.arrived"
    REPORT_CHAT_GONE = "report.chat_gone"
    # Next leaps 04-b (workmap/open_items): an open item of a folder was
    # closed (Done, No longer needed) or reopened, by the owner's press or a
    # chat the owner asked. {id, status} — IDS ONLY, never the item's words
    # or its folder: events can reach the phone channel.
    WORK_OPEN_ITEM_CHANGED = "work.open_item_changed"
    # IJ harness accounts (v1.368.0, Phase 5). A Build session's ONE account
    # could not serve its turn (parked, needs sign-in, gone) and the turn
    # ended on the account-limit card: {thread_id, title, account_name,
    # vendor, kind, resets_at}. And a "Resume when ready" wait found the
    # account usable again and CONTINUED the session as a new build turn:
    # {thread_id, title, account, account_name, turn_id} — the bell says it
    # resumed. session_id = "build:<thread id>". Names only, never an e-mail.
    BUILD_ACCOUNT_LIMIT = "build.account_limit"
    BUILD_RESUMED = "build.resumed"
    # IJ harness Phase 7 (v1.370.0). A Build session was REWOUND to before
    # one of its turns: {thread_id, to, turns, files} (counts only).
    BUILD_REWOUND = "build.rewound"
    # IJ harness part 2, Phase 3 (v1.374.0). A Build turn that ran longer
    # than a minute ENDED (it finished, or failed on something other than its
    # account's limit — that card is its own news, ``build.account_limit``):
    # {thread_id, turn_id, title, seconds, outcome: "done" | "failed"}.
    # Published once per turn, after its reply line is written; never for a
    # turn the user stopped or a shutdown cut off. The bell says it (and the
    # desktop app from the tray); "This PC" stays quiet for it
    # (comm/notifier.bell_pings). session_id = "build:<thread id>".
    BUILD_TURN_FINISHED = "build.turn_finished"
    # v1.420.0 (C6.10): a CHAT reply the daemon owns that ran longer than a
    # minute ended — the chat twin of ``build.turn_finished``: {thread_id,
    # turn_id, title, seconds, outcome: "done" | "failed"} (never for a turn
    # the user stopped or a shutdown cut off; never for a Chat › Code turn,
    # which has its own). The desktop app says it from the tray (no window
    # open); the bell and "This PC" do not (comm/notifier.bell_pings), and it
    # is not a default alert. No session id (a chat turn has no Session row).
    CHAT_TURN_FINISHED = "chat.turn_finished"
    # The long-jobs plan's Phase 3 (v1.392.0, never stalls silently). A Build
    # reply made NO PROGRESS — no frame, no tool output — for ten minutes
    # while it was not waiting on the user: {thread_id, turn_id, title,
    # words, minutes, step?} (words = the live line's own sentence, "No
    # progress for 10 minutes — waiting on …"; step = {id, name} of the call
    # "Stop the step" would stop). ONE per stall episode; the bell says it
    # (and the desktop app from the tray) unless the user is looking at that
    # session; "This PC" stays quiet for it (comm/notifier.bell_pings).
    # session_id = "build:<thread id>".
    BUILD_TURN_STALLED = "build.turn_stalled"
    # Night shift N2 (v1.399.0, "the morning"): ONE night's Last night summary
    # is ready — its last task ended, or the night window closed:
    # {night, label, title, body, counts, total, answered, lines} (titles and
    # branch names only, never a path, a command or an id; 26-d: ``answered``
    # = the review comments answered overnight). ONE per night: the bell
    # says it (and the desktop app from the tray), the phone gets ONE message
    # with a line per task; "This PC" stays quiet for it
    # (comm/notifier.bell_pings). No session id.
    BUILD_NIGHT_SUMMARY = "build.night_summary"
    # Next leaps 12-a (harness/phone_code): coding work the PHONE started has
    # started, or ended: {task_id, step: "started" | "ended"} — never its
    # words (the daemon's own handler reads them from the task's record and
    # tells the phone chat that pressed Start). Not a bell row, not an alert.
    BUILD_PHONE_CODE = "build.phone_code"
    # v1.406.0 part 3 (a pull request's checks, watched and fixed —
    # harness/ci_fix, daemon/routes/ci_watch): ONE STEP of the watch on a
    # coding session's pull request — checks failed, a fix started, the
    # review's verdict, the fix pushed, the fix kept on a side branch, the
    # fix waiting for the user, the watch stopped: {thread_id, kind, title,
    # body, round, session_title} (the daemon wrote the words; names of
    # checks and branches only, never a path, a log or an id). A QUIET bell
    # row (no ping, no badge, no phone). session_id = "build:<thread id>".
    BUILD_CI_STEP = "build.ci_step"
    # v1.406.0 part 3: the watch's NEWS — Iron Jarvis stopped fixing the
    # pull request's checks (``kind: "gave_up"``), or the checks pass after
    # the fix it pushed (``kind: "passing"``): the same payload. The bell
    # rings it and counts it, the desktop app says it from the tray, the
    # phone gets one line; "This PC" stays quiet (comm/notifier.bell_pings).
    BUILD_CI_DONE = "build.ci_done"
    # 26-a (R2.16, harness/pr_comments): review comments arrived on a coding
    # session's pull request: {thread_id, count, title, body, session_title}
    # (the daemon wrote the words: a count and GitHub names only, never a
    # comment's own words; a Local only session's carry none). A QUIET bell
    # row, at most one per pull request a day, none after "Stop telling me
    # about comments here". session_id = "build:<thread id>".
    BUILD_PR_COMMENTS = "build.pr_comments"
    # The experience library proposed something for a project folder — a
    # lesson to keep, or an edit to the folder's harness files — that waits
    # for the user's Accept: {id, kind, folder_name, thread_id, summary}
    # (summary = the lesson's first line or the file the edit changes; never
    # the folder's full path). session_id = "build:<thread id>".
    LIBRARY_PROPOSAL = "library.proposal"
    # Live round-tables (v1.140.0): the agent-thread store persisted one round
    # entry — the user's turn or one participant's answer — so an open
    # Agents-page thread can render the round AS it unfolds (agents/threads.py
    # publishes after every atomic per-entry append). {thread_id, who,
    # entries} — who = "user" or the participant key "<source>:<name>";
    # entries = the thread's NEW total message count after the append.
    AGENT_THREAD_UPDATED = "agent_thread.updated"
    # A remote agent MESSAGED BACK (v1.285.0) through its inbound endpoint —
    # progress, a question, a result or files landed in a room (and, for a
    # phone conversation, on the phone). {agent, thread_id, kind, documents}.
    # AGENT_THREAD_UPDATED fires for the same entry; this one names the door.
    REMOTE_MESSAGE = "remote.message"
    # YOUR OTHER COMPUTERS (v1.497.0, daemon/routes/peers.py): a pairing with
    # another computer running Iron Jarvis was made or ended. {name} — what
    # this computer calls the other one; PEER_REMOVED adds by = "here" (the
    # user removed it on this computer) or "them" (the other computer did).
    # Never a token, never an address.
    PEER_PAIRED = "peer.paired"
    PEER_REMOVED = "peer.removed"
    # The code this computer was showing stopped working before it was used
    # (review, v1.497.0): {why: "wrong_tries"} — typed wrong too often, so the
    # card showing it takes it down and says so. Never the code.
    PEER_CODE_ENDED = "peer.code_ended"
    # Next leaps 41-a: what a paired computer may do changed. {name, by} —
    # by = "here" (a switch on this computer's card, or chat turned one off)
    # or "them" (the other computer said what it now lets this one do). The
    # card reads its list again. Never a token, never an address.
    PEER_ALLOWS_CHANGED = "peer.allows_changed"
    # Next leaps 42-a ("Use my models", peers/model_relay): a paired computer
    # used one of this computer's models, or was turned away. {name, server,
    # model, ok, waited_s?, place?, refused?, said?} — said in plain words.
    # Never a token, a key or an address.
    PEER_MODEL_CALL = "peer.model_call"
    # H-33 (harness/peer_code.ask_to_stop): Emergency stop was turned on here
    # and the paired computers that hold coding work this computer sent were
    # asked to stop it; what each answered is on the rows (GET /autonomy's
    # ``other_computers``). {computers: how many were asked}. Never a name,
    # a token or an address.
    PEER_STOP_ANSWERED = "peer.stop_answered"
    # Next leaps 11-a (phone/door.py, daemon/routes/phone.py): a phone was
    # paired with this PC {phone_id, name}; a paired phone was switched off,
    # renamed or removed {phone_id, what}; the code shown for the phone was
    # typed wrong too often {why: "wrong_tries"}. Never a key, a code or an
    # address.
    PHONE_PAIRED = "phone.paired"
    PHONE_CHANGED = "phone.changed"
    PHONE_CODE_ENDED = "phone.code_ended"
    # Next leaps 11-b (phone/presses.py): a coding press (Commit, Push, Open
    # a pull request, Merge, Discard, Merge all and its Undo) made on a
    # paired phone {phone_id, name, action, press, where, thread_id?, branch?,
    # url?}. Not a bell row, not an alert; the activity record says it.
    # phone.changed's ``what`` is also "signed_in" (a paired phone typed a new
    # code: its sign-in is now, D-11.2).
    PHONE_PRESSED = "phone.pressed"
    # Next leaps 11-c (phone/secure.py, daemon/routes/phone.py): the secure
    # address for your phone (Tailscale's own https name for the door) was
    # turned on or off {on: bool}. Not a bell row, not an alert; the activity
    # record says it. Never a name, an address or Tailscale's words.
    PHONE_SECURE_ADDRESS = "phone.secure_address"
    # Next leaps 43-a (fleet/pulls): a model download from the library moved
    # or ended. {id, node_id, model, bytes_done, bytes_total, percent} at most
    # once per whole percent and once a second; ENDED adds state ("done" |
    # "stopped" | "failed") and error (plain words). Never a key.
    MODEL_DOWNLOAD_PROGRESS = "model.download.progress"
    MODEL_DOWNLOAD_ENDED = "model.download.ended"
    # Next leaps 43-b (fleet/library): a model on a model server was loaded,
    # unloaded or removed from the library or chat. {node_id, server, model,
    # name, by ("page" | "chat")}; LOADED adds context (the room the server
    # gave it, tokens; null when not reported). One row each on Activity.
    MODEL_LOADED = "model.loaded"
    MODEL_UNLOADED = "model.unloaded"
    MODEL_REMOVED = "model.removed"
    # Next leaps 43-d (fleet/try_model): a model of your own was tried on a
    # chat's last questions. {id, thread_id, model, name, server, done, total,
    # state ("asking" | "done" | "stopped" | "failed"), by ("page" | "chat")}.
    # PROGRESS once per answer, for the card only (Activity leaves it out);
    # ENDED is the try's one Activity row. Never a question or an answer.
    MODEL_TRY_PROGRESS = "model.try.progress"
    MODEL_TRY_ENDED = "model.try.ended"
    # YOUR BROWSER (v1.235.0) — the user's own Chrome/Edge over /browser/ws.
    # Ambient facts about a browser, so they carry NO session_id: nothing here
    # belongs to one conversation. No payload ever carries the pairing token;
    # extension_id is public, the token is not.
    # {extension_id, extension_version, host_permission, access}
    BROWSER_CONNECTED = "browser.connected"
    # {reason, detail} — reason is one of closed | replaced | revoked | error.
    # DERIVED at the release site, never a string typed at the publish call, so
    # "replaced" can never be reported for a browser the user closed themselves.
    BROWSER_DISCONNECTED = "browser.disconnected"
    # The two below publish the tab id and the SITE (scheme + host) only, never
    # the path, query or title (v1.515.0, B4: events are stored and backed up).
    # The full active tab stays in memory on the browser backend.
    # {tab_id, site} — the user switched tabs.
    BROWSER_TAB_ACTIVATED = "browser.tab_activated"
    # {tab_id, site} — a navigation settled (the daemon drops that tab's snapshot).
    BROWSER_NAVIGATION_COMPLETED = "browser.navigation_completed"
    # {tab_id} — the user closed a tab (v1.266.0). Ends that tab's approval grant
    # (browser/grants.py) and drops its cached snapshot.
    BROWSER_TAB_REMOVED = "browser.tab_removed"
    # {download_id, filename, local_path, source_url, tab_id, bytes, mime} —
    # local_path is ABSOLUTE (chrome.downloads gives the real destination), which
    # is what lets the existing file tools reach the file at all. The addresses
    # are published without their query or fragment (v1.515.0, B4).
    BROWSER_DOWNLOAD_COMPLETED = "browser.download_completed"
    #: Detections (v1.290.0): after a session completes its tool ledger is
    #: scanned (``iron_jarvis.detections``) and ONE event is published per
    #: high/critical finding — ``Finding.to_dict(text=False)`` (rule_id, title,
    #: severity, reason, count, evidence without tool output). At most once
    #: per (rule_id, session_id) per process. Tagged with the session's id.
    DETECTION_FINDING = "detection.finding"
    #: TRUST (v1.298.0): a run's posture was LOWERED mid-run because content
    #: it read tripped the injection scanner (the untrusted-content fence in
    #: ``agents/runtime`` / both chat lanes). {session_id, tool, category,
    #: reason}; at most ONCE per session. Persisted on the row too
    #: (``Session.trust`` / ``trust_reason`` / ``tainted_at``).
    TRUST_LOWERED = "trust.lowered"
    #: A context seam (project knowledge, an agent's folder, a skill, an
    #: attachment, the memory fabric, a lesson) WITHHELD a block the prompt
    #: guard flagged before it reached a prompt (v1.298.0, ``core/promptguard``).
    #: {session_id, source, count, categories}; the block is not in the payload.
    CONTEXT_BLOCKED = "context.blocked"
    #: STANDING GRANTS (v1.299.0, ``core/grants.py``): an approval remembered
    #: by ARGUMENTS was minted (an "always" card answer, or the goals ladder's
    #: PATCH) / revoked (``POST /grants/{id}/revoke``). {id, scope_kind,
    #: scope_id, tool, label, expires_at} — the label is the REDACTED line.
    GRANT_CREATED = "grant.created"
    GRANT_REVOKED = "grant.revoked"
    #: The daemon's BACKGROUND MCP load finished (v1.311.0): boot no longer
    #: waits on pack handshakes, so this says when the packs' tools reached
    #: the registry. {packs: [{name, state, tools_loaded}], tools, ms}.
    MCP_LOADED = "mcp.loaded"
    #: On-demand sealed micro-apps: opened or updated in a chat thread's side
    #: canvas. {microapp_id, thread_id, title, version, canvas_path}.
    MICROAPP_OPENED = "microapp.opened"
    MICROAPP_UPDATED = "microapp.updated"


#: v1.433.0 (W1): event names the daemon publishes OUTSIDE ``EventType`` —
#: module constants (``goals.engine.GOAL_*``, ``mcp.tools.EVENT_PACK_FAILED``,
#: ``media.jobs.MEDIA_*``, ``daemon.routes.envelope.PROBE_*``,
#: ``agents.runtime.ENVELOPE_ADAPTED``, ``comm.compose.EMAIL_COMPOSED``) and a
#: few literals (``workflow.waiting``, ``comm.desktop``, ``slack.event``,
#: ``desktop.incident``). With ``EventType`` this is the list an outbound
#: webhook may subscribe to: delivery matches a type EXACTLY, so a misspelt
#: name saved fine and never fired. ``tests/test_wave1_webhook_types_v14330.py``
#: scans every publish call in ``src/`` and fails on a name this list misses.
OTHER_PUBLISHED_TYPES: frozenset[str] = frozenset(
    {
        "workflow.waiting",
        # Idea 09 (09-c): a run parked on a "Wait until" (quiet: no bell row,
        # no phone line; the Workflows page reads it).
        "workflow.waiting_until",
        "comm.desktop",
        "comm.email_composed",
        "slack.event",
        "desktop.incident",
        "envelope.adapted",
        "envelope.probe_started",
        "envelope.probe_completed",
        "goal.created",
        "goal.iteration_started",
        "goal.iteration_completed",
        "goal.iteration_refused",
        "goal.satisfied",
        "goal.tripped",
        "goal.stopped",
        # Leap 08-a: a goal paused itself at its budget (once per pause).
        "goal.budget_reached",
        "mcp.pack_failed",
        "media.completed",
        "media.failed",
        "document.version",
        # Next leaps 07-b: a recorded task's run in the Jarvis browser ended
        # (``browser/replay.EVENT_FINISHED``: the bell's row and its picture).
        "browser.replay_finished",
        # Next leaps 35-a: Jarvis started or finished reading a program's
        # window (``desktop/tools.EVENT_READING``): the desktop app's border.
        "desktop.reading",
        # Next leaps 35-b: Jarvis started or finished one action in a
        # program's window (``desktop/acting.EVENT_ACTING``): the desktop
        # app's border, pointer, word and Stop button.
        "desktop.acting",
    }
)


def known_event_types() -> frozenset[str]:
    """Every event name Iron Jarvis publishes by itself (v1.433.0, W1):
    ``EventType``'s values plus :data:`OTHER_PUBLISHED_TYPES`. A schedule of
    kind "event" can publish a name of the user's own on top of these; the
    outbound webhook store adds those (``OutboundWebhooks.extra_event_types``)."""
    own = {
        v for k, v in vars(EventType).items() if k.isupper() and isinstance(v, str) and "." in v
    }
    return frozenset(own) | OTHER_PUBLISHED_TYPES


@dataclass
class Event:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    id: str = field(default_factory=lambda: new_uid("evt"))
    ts: str = field(default_factory=lambda: utcnow().isoformat())
    _json_cache: str | None = field(default=None, init=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "session_id": self.session_id,
            "ts": self.ts,
            "payload": self.payload,
        }

    def to_json(self) -> str:
        """DC-P2-3: serialise once per broadcast event and reuse across all
        connected ``/events`` WebSocket subscribers."""
        cached = self._json_cache
        if cached is None:
            cached = json.dumps(self.to_dict(), default=str)
            self._json_cache = cached
        return cached


def _drop_build_turn_scope() -> None:
    """Clear a Build turn's model hold, account pin, command rule and progress
    mark (v1.372.0 review; v1.392.0 review: the mark) in
    the CURRENT context — always the worker thread's own copy of the
    publisher's context (``asyncio.to_thread`` runs the handlers in a copy),
    so the turn itself keeps both. A helper's run is finalized INSIDE the
    turn that started it; without this a handler that schedules background
    work from ``session.completed`` (the skill-distill sweep) carried the
    session's account and model into it. Never raises."""
    try:
        from ..providers.hold import PROVIDER_HOLD

        PROVIDER_HOLD.set(None)
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..iron_proxy.pin import ACCOUNT_PIN

        ACCOUNT_PIN.set(None)
    except Exception:  # noqa: BLE001
        pass
    try:
        # v1.394.0 review: and a model team member's run marker — work a
        # handler starts is not the member's run.
        from ..agents.model_team import MEMBER_RUN

        MEMBER_RUN.set(False)
    except Exception:  # noqa: BLE001
        pass
    try:
        # v1.455.0: and the chat turn it ran in (core/turn_ref) — a failure in
        # work a handler starts is not that chat's, and must never name it
        # or stay quiet because its window is open.
        from .turn_ref import CURRENT as _CHAT_TURN

        _CHAT_TURN.set(None)
    except Exception:  # noqa: BLE001
        pass
    try:
        # v1.381.0: and its command rule (harness/command_shell) — work a
        # handler starts is not the command's turn.
        from ..harness.command_shell import TURN_RULE

        TURN_RULE.set(None)
    except Exception:  # noqa: BLE001
        pass
    try:
        # v1.392.0 review: and its progress mark (core/progress — the stall
        # watch's ear): output from work a handler starts (a reflex run, the
        # skill-distill sweep) is not the reply's, and must never move the
        # reply's stall clock.
        from .progress import _PROGRESS

        _PROGRESS.set(None)
    except Exception:  # noqa: BLE001
        pass
    try:
        # v1.398.0 (night shift N1): and its night task — work a handler
        # starts is not the night task's turn, and must never take its
        # card wait (or write notes on its record).
        from ..harness.night import NIGHT_TURN

        NIGHT_TURN.set(None)
    except Exception:  # noqa: BLE001
        pass


#: v1.502.0 (north-star 2.6): the payload key an event published for Local
#: only work carries (``True``). Read by the phone alerts (the title-only line)
#: and the outbound webhooks (the event is skipped).
LOCAL_ONLY_KEY = "local_only"

#: How many Local only sessions the bus remembers, so an event published for
#: one AFTER its scope ended (``session.completed``) is stamped too.
_LOCAL_ONLY_SESSIONS_MAX = 2000

#: The session id every chat turn's tools and events share
#: (``chat_turn.turn_session_id``). Never remembered as a Local only session.
_SHARED_CHAT_SESSION = "chat"


def _local_only_now() -> bool:
    """Is the work publishing right now under a Local only scope? Lazy import
    (``providers`` imports this module); never raises."""
    try:
        from ..providers.egress import current_scope

        return bool(current_scope().on)
    except Exception:  # noqa: BLE001
        return False


def _session_row_local_only(engine: Any, session_id: str) -> bool:
    """The session row's ``options.local_only`` (BLOCKING, one indexed read).
    A missing row or empty ``options_json`` is False; corrupt/non-dict
    ``options_json`` or a DB read error fails CLOSED (True)."""
    try:
        import json as _json

        from sqlmodel import select

        from .db import session_scope
        from .models import Session

        with session_scope(engine) as db:
            raw = db.exec(select(Session.options_json).where(Session.id == session_id)).first()
        if raw is None or raw == "":
            return False
        if not isinstance(raw, str):
            return True
        opts = _json.loads(raw)
        if not isinstance(opts, dict):
            return True
        return opts.get("local_only") is True
    except Exception:  # noqa: BLE001 — fail closed on DB/JSON errors
        return True


def _workflow_run_local_only(engine: Any, run_id: str) -> bool:
    """The workflow run row's ``local_only`` (BLOCKING, one indexed read).
    A missing row is False; a DB read error fails CLOSED (True). Queries
    ``workflowrunrecord`` directly so ``core`` adds no import edge on
    ``workflows``."""
    try:
        from sqlalchemy import text

        from .db import session_scope

        with session_scope(engine) as db:
            row = db.execute(
                text("SELECT local_only FROM workflowrunrecord WHERE id = :id"),
                {"id": run_id},
            ).first()
        if row is None:
            return False
        val = row[0] if not isinstance(row, (bool, int)) else row
        return bool(val)
    except Exception as exc:  # noqa: BLE001 — fail closed on DB errors
        msg = str(exc).lower()
        if "no such table" in msg and "workflowrunrecord" in msg:
            return False
        return True


def _goal_row_local_only(engine: Any, goal_id: str) -> bool:
    """Whether ``goalcontract`` row *goal_id* is Local only (either
    ``local_only = True`` or linked to a Local-only ``chat_thread_id``).
    BLOCKING, one indexed read; queries ``goalcontract`` directly so ``core``
    adds no import edge on ``goals``. Missing row is False; a DB read error
    fails CLOSED (True) (C9-B7)."""
    try:
        from sqlalchemy import text

        from .db import session_scope

        with session_scope(engine) as db:
            row = db.execute(
                text("SELECT local_only, chat_thread_id FROM goalcontract WHERE id = :id"),
                {"id": goal_id},
            ).first()
        if row is None:
            return False
        local_val = row[0]
        if bool(local_val):
            return True
        chat_tid = str(row[1] or "").strip() if len(row) > 1 else ""
        if chat_tid:
            from ..providers.egress import thread_local_only_or_unread

            if thread_local_only_or_unread(engine, chat_tid):
                return True
        return False
    except Exception as exc:  # noqa: BLE001 — fail closed on DB errors
        msg = str(exc).lower()
        if "no such table" in msg and "goalcontract" in msg:
            return False
        return True


def _reflex_rule_local_only(engine: Any, rule_id: str) -> bool:
    """Whether ``reflexrule`` row *rule_id* is Local only (either
    ``local_only = True`` or linked to a Local-only ``chat_thread_id``).
    BLOCKING, one indexed read; queries ``reflexrule`` directly so ``core``
    adds no import edge on ``reflex``. Missing row is False; a DB read error
    fails CLOSED (True) (C11-B2)."""
    try:
        from sqlalchemy import text

        from .db import session_scope

        with session_scope(engine) as db:
            row = db.execute(
                text("SELECT local_only, chat_thread_id FROM reflexrule WHERE id = :id"),
                {"id": rule_id},
            ).first()
        if row is None:
            return False
        local_val = row[0]
        if bool(local_val):
            return True
        chat_tid = str(row[1] or "").strip() if len(row) > 1 else ""
        if chat_tid:
            from ..providers.egress import thread_local_only_or_unread

            if thread_local_only_or_unread(engine, chat_tid):
                return True
        return False
    except Exception as exc:  # noqa: BLE001 — fail closed on DB errors
        msg = str(exc).lower()
        if "no such table" in msg and "reflexrule" in msg:
            return False
        return True


def _turn_thread_local_only(engine: Any, turn_id: str) -> bool:
    """Resolve *turn_id* to its chat ``thread_id`` (from the in-memory live turn
    registry if loaded, else ``chatturnrecord``) and check whether that chat is
    Local only. Uses ``sys.modules`` + raw SQL so ``core`` adds no import edge
    on ``daemon`` (C12-B5). Fails closed on unexpected DB errors."""
    resolved_tid = ""
    try:
        dt = sys.modules.get("iron_jarvis.daemon.durable_turns")
        if dt is not None:
            turn_chat_fn = getattr(dt, "turn_chat", None)
            if callable(turn_chat_fn):
                t_tid, _t_title, _t_surf = turn_chat_fn(turn_id)
                resolved_tid = str(t_tid or "").strip()
    except Exception:  # noqa: BLE001
        resolved_tid = ""
    if not resolved_tid:
        try:
            from sqlalchemy import text

            from .db import session_scope

            with session_scope(engine) as db:
                row = db.execute(
                    text("SELECT thread_id FROM chatturnrecord WHERE id = :id"),
                    {"id": turn_id},
                ).first()
            if row is not None:
                resolved_tid = str(row[0] or "").strip()
        except Exception as exc:  # noqa: BLE001 — fail closed on DB errors
            msg = str(exc).lower()
            if "no such table" in msg and "chatturnrecord" in msg:
                return False
            return True
    if not resolved_tid:
        return False
    from ..providers.egress import thread_local_only_or_unread

    return bool(thread_local_only_or_unread(engine, resolved_tid))


def event_is_local_only(event: Any, engine: Any = None) -> bool:
    """Was *event* published for Local only work (v1.502.0, north-star 2.6)?

    True when its payload carries the bus's stamp (:data:`LOCAL_ONLY_KEY`);
    else, with an *engine*, when the session it names was created Local only
    (``options.local_only``), the workflow run it names (``run_id``) is marked
    ``WorkflowRunRecord.local_only``, the goal it names (``goal_id``) is
    marked ``GoalContractRecord.local_only`` or linked to a Local-only chat
    (C9-B7), or the saved chat it names (``thread_id`` / ``chat_thread_id``)
    is switched to Local only (``setup.local_only``) — for an event the bus
    never saw run (a run cut by a restart and finished at boot, a parked
    workflow failing after resume, a chat's ``chat.turn_finished`` published
    after the turn's scope ended). BLOCKING with an engine (up to four indexed
    reads): a sync event handler runs off the loop. Never raises; fails closed
    on unexpected DB errors when *engine* is given."""
    try:
        if isinstance(event, dict):
            payload = event.get("payload") or {}
            sid = event.get("session_id")
        else:
            payload = getattr(event, "payload", None) or {}
            sid = getattr(event, "session_id", None)
        if not isinstance(payload, dict):
            payload = {}
        if payload.get(LOCAL_ONLY_KEY) is True:
            return True
        if engine is None:
            return False
        sid = str(sid or payload.get("session_id") or "").strip()
        if sid and _session_row_local_only(engine, sid):
            return True
        run_id = str(payload.get("run_id") or "").strip()
        if run_id and _workflow_run_local_only(engine, run_id):
            return True
        goal_id = str(payload.get("goal_id") or "").strip()
        if goal_id and _goal_row_local_only(engine, goal_id):
            return True
        rule_id = str(payload.get("rule_id") or "").strip()
        if rule_id and _reflex_rule_local_only(engine, rule_id):
            return True
        tids: list[str] = []
        for key in ("thread_id", "chat_thread_id"):
            val = str(payload.get(key) or "").strip()
            if val and val not in tids:
                tids.append(val)
        if tids:
            # H-14: the saved chat read FAIL CLOSED: a switch that cannot be
            # read counts as Local only (no webhook, a title-only phone line).
            from ..providers.egress import thread_local_only_or_unread

            for tid in tids:
                if thread_local_only_or_unread(engine, tid):
                    return True
        turn_id = str(payload.get("turn_id") or "").strip()
        if turn_id and _turn_thread_local_only(engine, turn_id):
            return True
        return False
    except Exception:  # noqa: BLE001 — fail closed when an engine was supplied (C9-B7)
        return engine is not None


#: Bounded background queue defaults for non-blocking EventBus handlers (P0-6).
DEFAULT_DELIVERY_QUEUE_MAX = 256
#: Short adaptive fast-path grace wait (seconds) when a delivery worker is idle
#: and has not recently observed slow I/O. Sub-millisecond in-memory doubles
#: finish immediately before ``EventBus.publish()`` returns, while slow/hanging
#: endpoints (>25 ms, e.g. 2s–10s network calls) return promptly and complete
#: asynchronously in the background. Once busy or marked slow, subsequent
#: publishes skip the wait completely (0 ms).
_FAST_DELIVERY_GRACE_S = 0.025
#: Idle daemon worker exits automatically so short-lived platforms and tests
#: never leak background threads or pin engines in memory.
_WORKER_IDLE_EXIT_S = 5.0


class EventDeliveryWorker:
    """Bounded FIFO background worker for non-blocking EventBus delivery
    handlers (outbound webhooks, phone notifications)."""

    def __init__(
        self,
        *,
        name: str,
        maxsize: int = DEFAULT_DELIVERY_QUEUE_MAX,
        grace_s: float = _FAST_DELIVERY_GRACE_S,
        idle_exit_s: float = _WORKER_IDLE_EXIT_S,
    ) -> None:
        self._name = name
        self._maxsize = max(1, int(maxsize))
        self._grace_s = max(0.0, float(grace_s))
        self._idle_exit_s = max(0.1, float(idle_exit_s))
        self._lock = threading.Lock()
        self._has_work = threading.Condition(self._lock)
        self._idle = threading.Condition(self._lock)
        self._queue: deque[tuple[Callable[[], Any], threading.Event]] = deque()
        self._thread: threading.Thread | None = None
        self._in_flight = False
        self._recently_slow = False
        self._closed = False
        self._dropped = 0

    def submit(self, job: Callable[[], Any]) -> bool:
        done = threading.Event()
        with self._lock:
            if self._closed:
                return False
            should_wait = (
                self._grace_s > 0.0
                and not self._in_flight
                and not self._queue
                and not self._recently_slow
            )
            if len(self._queue) >= self._maxsize:
                _old_job, old_done = self._queue.popleft()
                old_done.set()
                self._dropped += 1
                if self._dropped == 1 or self._dropped % 50 == 0:
                    logger.warning(
                        "%s queue full (%d); dropped oldest pending delivery (%d total)",
                        self._name,
                        self._maxsize,
                        self._dropped,
                    )
            self._queue.append((job, done))
            if self._thread is None or not self._thread.is_alive():
                t = threading.Thread(target=self._run, name=self._name, daemon=True)
                self._thread = t
                t.start()
            self._has_work.notify()
        if should_wait and not done.wait(timeout=self._grace_s):
            with self._lock:
                self._recently_slow = True
        return True

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._queue and not self._closed:
                    if not self._has_work.wait(timeout=self._idle_exit_s):
                        if not self._queue:
                            if self._thread is threading.current_thread():
                                self._thread = None
                            return
                if not self._queue:
                    if self._thread is threading.current_thread():
                        self._thread = None
                    self._idle.notify_all()
                    return
                job, done = self._queue.popleft()
                self._in_flight = True
            started = time.monotonic()
            try:
                job()
            except Exception:  # noqa: BLE001 — background delivery never kills worker
                logger.warning("%s background delivery failed", self._name, exc_info=True)
            finally:
                elapsed = time.monotonic() - started
                done.set()
                with self._lock:
                    self._in_flight = False
                    if self._grace_s > 0.0 and elapsed >= self._grace_s:
                        self._recently_slow = True
                    elif not self._queue:
                        self._recently_slow = False
                    if not self._queue:
                        self._idle.notify_all()

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._lock:
            while self._queue or self._in_flight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(timeout=remaining)
            return True

    def close(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        drained = self.flush(timeout=timeout)
        with self._lock:
            self._closed = True
            self._has_work.notify_all()
            thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(timeout=remaining)
        return drained

    shutdown = close


class EventBus:
    def __init__(self, history_size: int = 1000) -> None:
        self._sub_lock = threading.Lock()
        self._subscribers: set[asyncio.Queue[Event]] = set()
        # The loop each subscriber queue was created on, so a publish from a
        # FOREIGN thread/loop (e.g. the APScheduler thread running asyncio.run)
        # wakes the queue's owner loop thread-safely instead of corrupting it.
        self._queue_loops: dict[int, asyncio.AbstractEventLoop] = {}
        self._handlers: list[Callable[[Event], None]] = []
        self.history: deque[Event] = deque(maxlen=history_size)
        #: v1.502.0 (north-star 2.6): sessions seen publishing under a Local
        #: only scope (insertion-ordered, bounded), so their later events —
        #: ``session.completed`` is published after the run's scope ended —
        #: carry the stamp too.
        self._local_only_sessions: dict[str, None] = {}

    def _stamp_local_only(
        self, payload: dict[str, Any], session_id: "str | None"
    ) -> dict[str, Any]:
        """*payload* with ``local_only: True`` when it is published for Local
        only work: under the scope now, or for a session seen under it. A
        COPY (never the caller's dict); a payload that already says
        ``local_only`` keeps its own value. Never raises."""
        try:
            sid = str(session_id or "").strip()
            on = _local_only_now()
            # EVERY chat turn publishes as the one session id "chat" (lead
            # review): remembering it would stamp every later chat, Local
            # only or not. Only an id that names ONE piece of work is kept.
            if sid == _SHARED_CHAT_SESSION:
                return {**payload, LOCAL_ONLY_KEY: True} if on and LOCAL_ONLY_KEY not in payload else payload
            if on and sid and sid not in self._local_only_sessions:
                if len(self._local_only_sessions) >= _LOCAL_ONLY_SESSIONS_MAX:
                    self._local_only_sessions.pop(next(iter(self._local_only_sessions)))
                self._local_only_sessions[sid] = None
            if (on or (sid and sid in self._local_only_sessions)) and LOCAL_ONLY_KEY not in payload:
                return {**payload, LOCAL_ONLY_KEY: True}
        except Exception:  # noqa: BLE001 — a stamp never breaks a publish
            pass
        return payload

    def add_handler(self, handler: Callable[[Event], None]) -> None:
        """Register a synchronous handler (logging, persistence)."""
        self._handlers.append(handler)

    async def publish(
        self,
        type: str,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Event:
        event = Event(
            type=type,
            payload=self._stamp_local_only(payload or {}, session_id),
            session_id=session_id,
        )
        self.history.append(event)
        # Deliver to subscribers (the dashboard WS) FIRST so a slow/blocking sync
        # handler (e.g. an offline Slack/webhook POST) can't withhold or reorder
        # the live feed — the subscriber enqueue is instant and non-blocking.
        # Deliver via the queue's OWNING loop so a publish from a foreign loop (the
        # scheduler thread) is thread-safe and actually wakes the waiter.
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - publish is always awaited
            running = None
        with self._sub_lock:
            targets = [(q, self._queue_loops.get(id(q))) for q in self._subscribers]
        for queue, owner in targets:
            if owner is not None and owner is not running:
                if not owner.is_running():
                    continue
                try:
                    owner.call_soon_threadsafe(self._enqueue, queue, event)
                except RuntimeError:
                    # C7-C3: owner loop closed between is_running() and the hop;
                    # never crash publish or drop remaining subscribers/handlers.
                    continue
            else:
                self._enqueue(queue, event)
        # THEN the sync handlers (persistence, logging, comm/webhook delivery),
        # which may do BLOCKING work. They run off the event loop so a slow handler
        # can't freeze the daemon — sequentially so a single publish never fans out
        # concurrent SQLite writers. Awaiting keeps the contract "handlers have run
        # by the time publish returns".
        #
        # ONE executor hop for all of them (v1.311.0, finding
        # eventbus-serial-hops-and-webhook-select-per-event). Each handler used
        # to get its own `to_thread`, so a publish awaited ~9 serial threadpool
        # round trips — and the agent runtime and router await publish inline
        # (provider.routed, llm.completed, tool.executed, plan.step_* on every
        # step). Same order, same one-at-a-time, same per-handler isolation.
        handlers = list(self._handlers)
        if handlers:
            await asyncio.to_thread(self._run_handlers, handlers, event)
        return event

    @staticmethod
    def _invoke_handler(handler: Callable[[Event], None], event: Event) -> None:
        """Invoke *handler* for *event*.

        Handlers whose underlying method advertises ``_eventbus_async_method``
        (e.g. :meth:`Notifier.on_event`, :meth:`OutboundWebhooks.on_event`) are
        dispatched via their non-blocking background queue so slow network I/O
        cannot stall :meth:`publish`, while direct calls to ``on_event`` remain
        synchronous for unit tests and callers inspecting return values.
        """
        owner = getattr(handler, "__self__", None)
        func = getattr(handler, "__func__", None)
        if owner is not None and func is not None:
            async_name = getattr(func, "_eventbus_async_method", None)
            if async_name:
                getattr(owner, async_name)(event)
                return
        handler(event)

    @staticmethod
    def _run_handlers(handlers: "list[Callable[[Event], None]]", event: Event) -> None:
        """Run every sync handler for one event, in registration order, on the
        calling (worker) thread. A raising handler is logged and the rest still
        run — a bad consumer must not break publishing."""
        _drop_build_turn_scope()
        for handler in handlers:
            try:
                EventBus._invoke_handler(handler, event)
            except Exception:
                logger.warning(
                    "event handler %r failed for %s", handler, event.type, exc_info=True
                )

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait for any background delivery handlers and buffered event writes
        registered on this bus to drain. Returns ``True`` when all drained
        within *timeout* seconds."""
        ok = True
        seen_owners: set[int] = set()
        seen_engines: set[int] = set()
        for handler in list(self._handlers):
            owner = getattr(handler, "__self__", None)
            if owner is not None and id(owner) not in seen_owners:
                seen_owners.add(id(owner))
                flush_fn = getattr(owner, "flush", None)
                if callable(flush_fn):
                    try:
                        if flush_fn(timeout=timeout) is False:
                            ok = False
                    except Exception:
                        logger.warning("event handler flush failed for %r", owner, exc_info=True)
                        ok = False
            for cell in getattr(handler, "__closure__", None) or ():
                try:
                    val = cell.cell_contents
                except ValueError:
                    continue
                if hasattr(val, "_ironjarvis_event_batcher") and id(val) not in seen_engines:
                    seen_engines.add(id(val))
                    try:
                        val._ironjarvis_event_batcher.flush()
                    except Exception:
                        logger.warning("event batcher flush failed", exc_info=True)
                        ok = False
        return ok

    def close(self, timeout: float = 5.0) -> bool:
        """Flush and cleanly shut down background delivery handlers attached to
        this bus."""
        ok = True
        seen_owners: set[int] = set()
        seen_engines: set[int] = set()
        for handler in list(self._handlers):
            owner = getattr(handler, "__self__", None)
            if owner is not None and id(owner) not in seen_owners:
                seen_owners.add(id(owner))
                stop_fn = getattr(owner, "close", None) or getattr(owner, "shutdown", None)
                if callable(stop_fn):
                    try:
                        if stop_fn(timeout=timeout) is False:
                            ok = False
                    except Exception:
                        logger.warning("event handler shutdown failed for %r", owner, exc_info=True)
                        ok = False
            for cell in getattr(handler, "__closure__", None) or ():
                try:
                    val = cell.cell_contents
                except ValueError:
                    continue
                if hasattr(val, "_ironjarvis_event_batcher") and id(val) not in seen_engines:
                    seen_engines.add(id(val))
                    try:
                        val._ironjarvis_event_batcher.flush()
                    except Exception:
                        logger.warning("event batcher flush failed", exc_info=True)
                        ok = False
        return ok

    shutdown = close

    @staticmethod
    def _enqueue(queue: "asyncio.Queue[Event]", event: Event) -> None:
        """Bounded put with drop-oldest on overflow."""
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            try:
                queue.get_nowait()  # evict oldest
            except asyncio.QueueEmpty:  # pragma: no cover - race
                pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - race
                pass

    @staticmethod
    async def _dispatch(handler: Callable[[Event], None], event: Event) -> None:
        """Run ONE sync handler off the loop; a failure is logged, never raised.
        (``publish`` batches every handler into one hop since v1.311.0; this
        stays for callers that dispatch a single handler.)"""
        def _run() -> None:
            _drop_build_turn_scope()
            EventBus._invoke_handler(handler, event)

        try:
            await asyncio.to_thread(_run)
        except Exception:  # a bad consumer must not break publishing
            logger.warning(
                "event handler %r failed for %s", handler, event.type, exc_info=True
            )

    async def subscribe(self) -> AsyncIterator[Event]:
        """Async stream of events; used by the dashboard WebSocket."""
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_MAX)
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - subscribe runs on a loop
            loop = None
        with self._sub_lock:
            self._subscribers.add(queue)
            if loop is not None:
                self._queue_loops[id(queue)] = loop
        try:
            while True:
                yield await queue.get()
        finally:
            with self._sub_lock:
                self._subscribers.discard(queue)
                self._queue_loops.pop(id(queue), None)
