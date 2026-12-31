"""Persistence models (§14 Session, §13 AgentRun, §19 ToolInvocation, §31 events).

SQLModel tables backed by SQLite (zero-setup local-first, §22). JSON-shaped
fields are stored as text columns to keep the slice dependency-light.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any

from sqlmodel import Field, SQLModel

from .ids import new_id, utcnow

#: ``ChatThreadRecord.surface`` values (v1.367.0, IJ harness Phase 4).
CHAT_SURFACE = "chat"
BUILD_SURFACE = "build"


class AgentType(str, enum.Enum):
    SUPERVISOR = "supervisor"
    PLANNER = "planner"
    BUILDER = "builder"
    REVIEWER = "reviewer"
    RESEARCHER = "researcher"
    MEMORY = "memory"
    AUTOMATION = "automation"
    MAINTAINER = "maintainer"  # self-development: edits Iron Jarvis's own source
    GUIDE = "guide"  # v1.224.0: the built-in expert on Iron Jarvis itself


class AgentState(str, enum.Enum):
    """Lifecycle states (§13)."""

    CREATED = "created"
    INITIALIZING = "initializing"
    RUNNING = "running"
    WAITING = "waiting"
    PAUSED = "paused"
    DELEGATING = "delegating"
    REVIEWING = "reviewing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class SessionStatus(str, enum.Enum):
    ACTIVE = "active"
    #: Parked by the concurrency governor (v1.166.0): created but not yet
    #: started because every ``max_concurrent_sessions`` slot was busy. The
    #: orchestrator holds its UN-started coroutine FIFO and promotes it to
    #: ACTIVE when a slot frees.
    QUEUED = "queued"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PermissionMode(str, enum.Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class Project(SQLModel, table=True):
    """The CONTEXT SPINE: a workspace every session/chat/workflow can tag into.

    The project's brief + recent activity inject into every tagged agent call,
    so every surface shares one thread of "what the user is working on"."""

    id: str = Field(default_factory=lambda: new_id("project"), primary_key=True)
    name: str
    root: str = ""  # optional folder this project lives in (for terminals etc.)
    brief: str = ""  # short description of what the project is
    #: Custom instructions injected as a system directive into EVERY project
    #: chat + task ("respond as…", "always cite…") — the Claude-Projects
    #: instructions concept, distinct from the descriptive brief.
    instructions: str = ""
    #: Optional per-project default model ("provider::model" halves) applied to
    #: project chats/tasks when the user hasn't picked one for the turn.
    default_provider: str = ""
    default_model: str = ""
    #: LTM source names this project reads from, JSON list (v1.110.0). EMPTY is
    #: meaningful and is the default: search every base, i.e. exactly the old
    #: behaviour. Naming bases here NARROWS recall to them, so a client project
    #: can be grounded in that client's notes without the rest of the firm's
    #: memory bleeding in. Names, not ids — a base is identified by its name
    #: everywhere else (LTMManager.search(source=...)), and storing ids would
    #: invent a second identity for the same thing.
    memory_sources: str = ""
    status: str = "active"  # active | archived
    created_at: datetime = Field(default_factory=utcnow)
    #: THE PROJECT'S TEAM (v1.304.0, project worlds): a JSON list of ROSTER
    #: names (``builder`` | ``custom:<slug>`` | ``remote:<name>``) the user
    #: curated for this project — the seats at its round table. EMPTY (or NULL
    #: on a row older than the column) = no team yet, and the world shows the
    #: "build the team" step. Validated against the roster on
    #: ``PUT /projects/{id}/team``; read through ``projects.world.decode_team``
    #: so a NULL and a corrupt blob both read as "no team". Additive column
    #: (auto-reconciled by ``core.db._reconcile_additive_columns``).
    team_json: str = ""
    #: THE PROJECT'S BRAIN PROFILE (v1.406.0): "" (or NULL on an older row) =
    #: follow the app's choice (``Config.brain_profile``), ``"off"`` = no
    #: primary brain in this project, else a ``BrainProfileRecord`` id. Read
    #: only through ``brain.profiles.resolve`` (the ONE rule). Additive column.
    brain_profile: str = ""


class ProjectKnowledge(SQLModel, table=True):
    """A persistent knowledge item attached to ONE project (a file's extracted
    text, or a pasted note). Every conversation and task in the project is
    grounded in these — the Claude-Projects "project knowledge" concept.
    Embedded on write so large knowledge bases retrieve the relevant parts."""

    id: str = Field(default_factory=lambda: new_id("pk"), primary_key=True)
    project_id: str = Field(index=True)
    name: str = ""
    kind: str = "note"  # note | file
    text: str = ""
    size: int = 0  # characters (shown in the UI, drives the all-vs-retrieve choice)
    embedding_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)


#: Bounds for a per-session step budget (v1.174.0, Contract 4). ONE definition,
#: imported by the API validator (``daemon/schemas.SessionCreate``) and by the
#: orchestrator's defensive normalizer — two copies would drift, and the two
#: layers disagreeing about "valid" is how a 422 and a silent clamp end up
#: describing the same request.
SESSION_MAX_STEPS_MIN = 1
SESSION_MAX_STEPS_MAX = 200


class Session(SQLModel, table=True):
    id: str = Field(default_factory=lambda: new_id("session"), primary_key=True)
    project_id: str | None = Field(default=None, index=True)
    task: str = ""
    agent_type: AgentType = AgentType.BUILDER
    #: WHO ran, not merely WHAT SHAPE it ran as (v1.193.0). ``agent_type`` is the
    #: builtin the run EXECUTED as, so nothing on this row could tell
    #: ``custom:tax-reader`` apart from the ``builder`` it is based on — a user
    #: pressing Run on their OWN agent left it reading "(no runs yet)" forever
    #: while its runs were credited to the base type. This carries the ROSTER
    #: NAME verbatim (``"builder"`` | ``"custom:<name>"`` | ``"remote:<name>"``)
    #: and is stamped by every door that KNOWS it: ``POST /agents/{name}/spawn``,
    #: ``delegate``, ``spawn_agent``. EMPTY means "not recorded" — readers
    #: (:func:`iron_jarvis.agents.roster.resolve_roster_name`) then fall back to
    #: the delegation ledger and finally to ``agent_type``, i.e. exactly the
    #: pre-v1.193.0 behaviour, so every existing row keeps reading correctly.
    #: Additive column (auto-reconciled).
    agent_name: str = ""
    provider: str = "mock"
    model: str = "claude-opus-4-8"
    status: SessionStatus = SessionStatus.ACTIVE
    workspace_path: str = ""
    #: Per-session tool grant (JSON list of perm_keys). The user approved these
    #: tools UP FRONT (bundled) for THIS task, so the runtime treats an "ask" on
    #: one of them as allowed for this session only — never overriding a hard
    #: "deny". Empty = no extra grants. Additive column (auto-reconciled).
    allow_tools_json: str = "[]"
    #: THE APPROVAL POSTURE that rode in from the chat that escalated
    #: (v1.232.0, audit A7): ``"approve_for_me"`` | ``"always_ask"`` | ``""``.
    #: ``""`` = nobody stated one (every non-chat door) and reads as the
    #: default. ``yolo`` NEVER lands here — ``runtime.inherited_approval_mode``
    #: maps it to ``approve_for_me`` at every door, because a chat's
    #: auto-approve was consented to one turn at a time with the user
    #: watching, and a 28-call background run is a different blast radius.
    #: Continue and rerun inherit it. Additive column (auto-reconciled).
    approval_mode: str = ""
    summary: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    #: USD this session's completions cost (v1.300.0): the sum of
    #: ``eval.pricing.step_cost`` per completion — the adapter's own
    #: ``usage["cost_usd"]`` when it reported one, else the price table
    #: (cache-aware). Under a subscription (``claude-cli``) it is a LIST-PRICE
    #: EQUIVALENT, not a charge. The runtime adds every step to the session
    #: object it holds (so failed and cancelled runs count too) and the
    #: child-stamping doors copy the run's figure. ``agents.allowance.
    #: month_spend`` reads it (falling back to the table over tokens for rows
    #: older than the column, which read NULL/0). Additive column
    #: (auto-reconciled).
    cost_usd: float = 0.0
    #: TX-01 provenance — WHO or WHAT initiated this session, so the audit
    #: timeline can answer "did I start this, or did it start itself?": user_chat
    #: | user_task | autonomy | schedule | comm | reflex | workflow | self_dev |
    #: continuation | rerun. Additive nullable column (auto-reconciled).
    origin: str | None = Field(default=None, index=True)
    #: Per-session STEP BUDGET (v1.174.0, Contract 4). The perceive→act loop and
    #: decompose's mini-loops resolve ``session.max_steps or
    #: config.max_agent_steps``, so a job the user KNOWS is big ("rename all 26
    #: files in this folder") can be given the room it needs without raising the
    #: global default for every small task. ``None`` = the configured default,
    #: i.e. exactly today's behavior. Bounded by SESSION_MAX_STEPS_MIN/MAX at
    #: both entry points. Additive nullable column (auto-reconciled).
    max_steps: int | None = None
    #: THE HONEST VERDICT on a finished session (v1.227.0, audit A5/U1):
    #: ``completed`` | ``completed_with_failures`` | ``needs_you`` | None.
    #: ``status`` says whether the RUN ended cleanly; this says whether the
    #: JOB was done. A run in which every mutating call was denied by the
    #: approval clock ended without an exception and so read COMPLETED, with
    #: "Task complete" as the card headline — ``needs_you`` is that case
    #: (any ask for the session resolved ``timeout``), ``completed_with_
    #: failures`` is a mutating tool that failed with nobody asked, and None
    #: is "not finalized yet" or a status (cancelled) that already tells the
    #: truth on its own. Derived from the ledger by ``agents/outcome`` at
    #: finalize, never from prose. Additive nullable column (auto-reconciled
    #: by ``core.db._reconcile_additive_columns`` on boot, like ``max_steps``).
    outcome: str | None = None
    #: How many steps of this run's plan were DONE BUT COULD NOT BE CHECKED
    #: (the intelligence plan, release 4): the check itself did not run (the
    #: checking model failed, or its answer could not be read), so the step
    #: was let through. The verdict above stays ``completed`` (the work was
    #: done); this is what keeps the result line from reading as plain
    #: "Done". None for a run with no such step (every run that made no
    #: plan). Written at finalize from the run's kept plan
    #: (``agents/outcome.session_result``), never from prose. Additive
    #: nullable column (auto-reconciled on boot, like ``outcome``).
    unchecked_steps: int | None = None
    #: v1.249.0 (R-02): set by the boot reconcile when a restart (an update, a
    #: crash) cut this run off mid-work; cleared when the user continues or
    #: dismisses it. The bell and the Overview offer Continue while it is set.
    #: Additive nullable column (auto-reconciled on boot, like ``outcome``).
    interrupted_at: datetime | None = None
    #: TRUST POSTURE (v1.298.0): ``"full"`` | ``"low"``. A run started from an
    #: inbound channel message, the child of a low-trust run, or a run whose
    #: own reading tripped the injection scanner is LOW: the tools that write
    #: durable state the next run reads (``core.trust.LOW_TRUST_DENY``) are
    #: kept away and ``shell`` must run in the isolating sandbox. Normalised
    #: at ``create_session`` (``""`` reads as full); continue/rerun and the
    #: three child doors inherit it. Additive column (auto-reconciled).
    trust: str = "full"
    #: One sentence saying WHY the run is low (``"started from an inbound
    #: telegram message"``, ``"read content flagged as … from web_fetch"``);
    #: ``""`` when full. Additive column (auto-reconciled).
    trust_reason: str = ""
    #: Set the FIRST time this run's own reading lowered it mid-run (the
    #: fence's ``detect_injection`` flag); None for a run that was low from
    #: its door or never lowered. Additive nullable column (auto-reconciled).
    tainted_at: datetime | None = None
    #: RUN OPTIONS the door stated (v1.299.0), a JSON object: ``skip_memory``
    #: (the runtime injects no lessons / memory index / fabric grounding) and
    #: ``folder_rules`` (the runtime loads the workspace's AGENTS.md /
    #: .ironjarvis.md as "# Folder rules"). Written by ``create_session``'s
    #: ``options``; continue/rerun inherit it. ``"{}"`` = no options, which is
    #: exactly the pre-v1.299.0 behaviour. Decoded by
    #: ``scheduling/knobs.session_options``. Additive column (auto-reconciled).
    options_json: str = "{}"
    #: THE FAILURE'S OWN WORDS, kept apart (readiness 12A, G28): a failed run's
    #: ``summary`` is one plain sentence ("The run failed: Codex couldn't
    #: finish this task. …") and the adapter's or server's raw text — masked,
    #: bounded (``failure_words.technical_text``) — is kept here for the run
    #: page's folded Details, the chat's title/fix/technical split for a run.
    #: Written only by ``Orchestrator._finalize_failed``; "" when the summary
    #: already IS the failure's words or nothing failed. Served by ``GET
    #: /sessions/{id}`` only (never the lists). A continue/rerun builds a new
    #: row, so it never inherits one. Additive column (auto-reconciled; NULL
    #: on older rows).
    failure_detail: str = ""
    #: THE CHAT TURN THAT HANDED THIS RUN OFF (v1.529.0): the reply's name
    #: (``turnId``) a chat hand-off names, or "" for every other door. Two
    #: windows on one chat each end the reply that hands off, and each posts
    #: the hand-off: ``agents.hand_off_guard`` starts at most one run per name
    #: and gives the second window this row back. Stored so it holds across a
    #: restart; never inherited by a continue or rerun (a new row). Additive
    #: column (auto-reconciled; NULL on older rows); indexed through
    #: ``core.db._HOT_INDEXES`` for an existing install.
    handed_from_turn: str = Field(default="", index=True)
    #: WHAT THE RUN WAS TOLD before it started that its page names (v1.554.0,
    #: next leaps 14-a): a JSON list of parts (``"work"``: "Earlier work on
    #: record"), written by ``agents.runtime.note_told`` when the part is in
    #: the run's prompt; served as ``told`` by ``GET /sessions/{id}`` only.
    #: Never inherited by a continue or rerun (a new row). Additive column
    #: (auto-reconciled; NULL on older rows).
    told_json: str = "[]"
    #: WHAT THE RUN WAS GIVEN FROM MEMORY (next leaps 15-c): the run's
    #: "From memory" list, ``{"used": [...], "more": n}`` as
    #: ``memory.used.run_record`` writes it, noted where each grounding hop
    #: built its text (``agents.runtime``); "" when it was given nothing.
    #: Served as ``used`` / ``used_more`` by ``GET /sessions/{id}`` and the
    #: receipt read. Never inherited by a continue or rerun (a new row).
    #: Additive column (auto-reconciled; NULL on older rows).
    used_json: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None


class AgentRun(SQLModel, table=True):
    id: str = Field(default_factory=lambda: new_id("run"), primary_key=True)
    session_id: str = Field(index=True)
    parent_id: str | None = Field(default=None, index=True)  # subagents (§12)
    agent_type: AgentType = AgentType.BUILDER
    provider: str = "mock"
    model: str = "claude-opus-4-8"
    state: AgentState = AgentState.CREATED
    steps: int = 0
    result: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    #: USD this run's completions cost (v1.300.0) — ``eval.pricing.step_cost``
    #: summed per step (agent runs) or per turn (chat's ``session_id="chat"``
    #: rows). The usage rollup reads it when > 0 and prices the tokens
    #: otherwise (rows older than the column). Additive column
    #: (auto-reconciled).
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    #: The saved chat a ``session_id="chat"`` row billed for (v1.335.0) — the
    #: turn's ``body.thread_id``; None for an unsaved chat, an agent run, or a
    #: row older than the column. Lets a chat show what IT has used instead of
    #: every chat's spend in one bucket. Additive (auto-reconciled); indexed
    #: through ``core.db._HOT_INDEXES``.
    thread_id: str | None = None
    #: WHAT THE REPLY WAS SENT (v1.572.0), on a chat reply's row. All four are
    #: None when not known: a row older than the columns, an agent run older
    #: than release 6 of the intelligence plan, a provider that reported no
    #: cache figure. Never a made-up 0. Additive (auto-reconciled).
    #: The parts of ``input_tokens`` the provider served from / wrote to its
    #: prompt cache, summed over the reply's model calls.
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    #: The NAMES of the tools whose definitions were sent with the reply's
    #: model calls: a JSON list, in the order first sent; ``[]`` = sent none.
    #: Names only, never a definition's text or a call's arguments.
    tools_sent_json: str | None = None
    #: Those definitions' size in tokens, summed over the calls that sent them
    #: (comparable with ``input_tokens``). An ESTIMATE
    #: (``chat_turn._tool_spec_tokens``), not a provider's count.
    tool_spec_tokens: int | None = None
    #: WHAT THE REPLY USED (the intelligence plan, release 6), on a chat
    #: reply's row AND an agent run's (which now fills the four columns above
    #: too, summed over its steps). All None when not known, never a made-up
    #: 0. Sizes and names only: never the text of any part, a file's content
    #: or a tool's arguments. Additive (auto-reconciled).
    #: The size of each part of what the reply was sent when it BEGAN
    #: (``context.breakdown.sent_record``): a small JSON object, every size
    #: an ESTIMATE; a part that was not measured is absent from it.
    parts_json: str | None = None
    #: How long the model took, summed over the reply's own model calls that
    #: answered (milliseconds, the router's clock), and how many those were.
    model_ms: int | None = None
    model_calls: int | None = None
    #: From the reply's start to the first word shown (milliseconds): the
    #: stream lane and an agent run. None where no word is shown before the
    #: end (the POST lane).
    first_word_ms: int | None = None
    #: WHERE ``cost_usd`` CAME FROM (next leaps 46-a): ``vendor`` (every
    #: completion carried the vendor's own figure: measured), ``table`` (the
    #: price table: estimated), ``plan`` (a flat subscription: never money),
    #: ``free`` (the user's own hardware); ``eval.pricing.merge_source`` over
    #: each completion. "" on a row older than the column, read as
    #: estimated. Additive column (auto-reconciled; NULL on older rows).
    cost_source: str = ""
    #: A CHAT REPLY'S TRUST (next leaps 21-a review), on its own row:
    #: ``"full"`` or ``"low"`` (it started low at its door, a phone message
    #: for one, or read flagged content), written by both chat lanes when the
    #: reply ends (``chat_turn.reply_trust_of``). None on every other row and
    #: on a row older than the column: NOT KNOWN, never read as full
    #: (``agents/fix_request._chat_replies``). Additive (auto-reconciled).
    reply_trust: str | None = None
    #: WHAT IRON JARVIS TOOK THE REQUEST TO NEED (intent-first release 2), on
    #: a chat reply's row: what the understanding step ("Feature lookup
    #: first") named, whether it answered in time, and what became of each
    #: pick (a place, asks first, or no place and why). A small JSON object
    #: (``capability_search/understood``): FEATURE NAMES, codes, counts and
    #: a time only, never the user's words. Written by both chat lanes when
    #: the reply ends (``chat_turn._sent_fields``); read by the copied fix
    #: request (``agents/fix_request_reply``). None on every other row and on
    #: a row older than the column: not recorded. Additive (auto-reconciled).
    understood_json: str | None = None


class OpenModelCall(SQLModel, table=True):
    """One model call of a chat reply that has not ended yet (v1.529.0,
    owner decision 4).

    A reply's usage row (:class:`AgentRun`, ``session_id="chat"``) is written
    once, when the reply ends; a hard kill in the middle used to lose the
    calls already made. Each call the reply counts is written here as it is
    counted (``eval.call_ledger.JournaledTally``); the reply's own row deletes
    its calls IN THE SAME transaction that inserts it, and the next start
    folds what is left into one row per reply (``call_ledger.settle_open_calls``).
    Emptied at every reply's end and every start, so it stays small. A new
    table (``create_all`` makes it; no column to reconcile)."""

    id: str = Field(default_factory=lambda: new_id("call"), primary_key=True)
    #: The reply these calls belong to (a fresh key per reply).
    owner: str = Field(index=True)
    #: The daemon that wrote it: the start-up step settles only another
    #: (earlier) daemon's calls, never a reply running now.
    process: str = ""
    session_id: str = "chat"
    thread_id: str = ""
    turn_id: str = ""
    provider: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cost_usd: float = 0.0
    #: When the reply began (its row's ``created_at``).
    started_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    #: Fourth plan PG4: the reply ENDED but its end row could not be saved —
    #: the state that row would have had ("completed", "failed"), written by
    #: ``TurnLedger.mark_ended``. None = no end was seen (a stop cut it off).
    #: Additive nullable column (auto-reconciled at start).
    ended: str | None = None


class ToolInvocation(SQLModel, table=True):
    id: str = Field(default_factory=lambda: new_id("tool"), primary_key=True)
    session_id: str = Field(index=True)
    agent_run_id: str = Field(index=True)
    tool: str = ""
    args_json: str = "{}"
    verdict: PermissionMode = PermissionMode.ALLOW
    ok: bool = True
    output: str = ""
    #: TX-01 undo: the tool's declared reversibility ("readonly"|"reversible"|
    #: "irreversible") captured at call time, so the timeline can offer (or
    #: honestly withhold) an Undo without re-deriving it. Additive nullable.
    reversibility: str | None = None
    #: Set when THIS invocation has been undone (its inverse applied), so a
    #: second undo is refused and the UI shows "undone".
    undone_at: datetime | None = None
    #: When this row is ITSELF an undo action, the id of the invocation it
    #: reverted — so the undo is a first-class, auditable entry in the ledger.
    undo_of: str | None = Field(default=None, index=True)
    #: v1.232.0 (audit T5): HOW confined the call was, when the tool says —
    #: ``"sandbox"`` (Docker), ``"native-unconfined"`` (the policy asked for
    #: isolation and the native runtime could not give it), ``"native"``
    #: (native by configuration). None for every tool that has no runtime
    #: to report. Additive nullable; the session page reads it off the
    #: transcript for the "Shell ran unconfined" chip.
    confinement: str | None = None
    #: v1.299.0: the STANDING GRANT (``core/grants.py``) that lifted this
    #: call's ask, when one did — so the Activity page can say "allowed by a
    #: standing grant" and link the row. "" for every other verdict. The
    #: ``verdict`` stays ALLOW; this names WHY. Additive.
    grant_id: str = ""
    #: v1.366.0 (IJ harness Phase 3): the name the MODEL used when a dialect
    #: translated its call (``Bash`` for a row whose ``tool`` is ``shell``).
    #: ``tool`` is always the REAL tool — the gate, approvals and undo all
    #: judged that one. "" when the model used the real name. Additive.
    called_as: str = ""
    #: v1.421.0 (Wave 1, A1): the shell language a ``shell`` /
    #: ``process_start`` command was written in and run with — ``"bash"``
    #: when its context said so (``ToolContext.shell_syntax``: Claude Code's
    #: ``Bash`` in a coding session, and a coding session's HELPER on Windows
    #: with Git for Windows' bash found). The finish check re-runs a helper's
    #: test command in the shell it was written for (``harness/finish.
    #: helper_commands``). "" = the platform's own shell. Additive.
    shell_syntax: str = ""
    #: Leap 06-a: this row is a REHEARSAL's — the call was held (nothing ran)
    #: or refused, and ``would`` says what the real run would have done:
    #: ``run``, ``ask`` (it would have asked the user first) or ``refuse``.
    #: A rehearsed row has no Undo and is never "created" or "changed" work
    #: (``agents/outcome``). False / "" on every other row. Additive.
    rehearsed: bool = False
    would: str = ""
    #: H-1: the ABSOLUTE path a file-changing call really wrote, when the tool
    #: says it (``Tool.wrote_path``: the document open in Word or Excel, a
    #: version put back over a file), so the record of file changes
    #: (``detections/ledger``) names the file and not what the call was given
    #: (a bare name, a relative path, or nothing for "the one in front").
    #: "" for every other row. Additive.
    wrote: str = ""
    #: Next leaps 40-b: the chat REPLY this call belongs to — the page's
    #: named turn (``ToolContext.turn_id``, which BOTH chat lanes fill from
    #: ``body.turn_id``) — and the saved chat it was asked in, written by
    #: ``registry.invoke``. ``GET /changes?turn_id=`` lists one reply's
    #: changes by them. None on every older row and on every call no reply
    #: made (an agent run, a schedule, a page). Additive and nullable: an
    #: existing database gains them at start-up (``_reconcile_additive_
    #: columns``); their PARTIAL indexes are built beside start-up, never in
    #: it (``core.db.ensure_turn_stamp_indexes``), so they are not
    #: ``index=True`` here.
    turn_id: str | None = None
    thread_id: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class ToolIntent(SQLModel, table=True):
    """A tool call that has STARTED and has no ``ToolInvocation`` row yet
    (v1.335.0, borrowed from pi-durable's "intent is committed before
    execute"). ``registry.invoke`` writes one just before ``tool.execute`` and
    the finished row deletes it in the same transaction, so this table is
    empty whenever nothing is running. A row that is still here at boot is a
    call the process died during: the boot reconcile turns it into a failed
    ``ToolInvocation`` with the SAME id that says so, and whether the call is
    safe to run again (``tools.base.replay_safe``). Before this, a crash
    mid-call left no trace at all — the effect could land with nothing in the
    ledger."""

    id: str = Field(primary_key=True)  # == the ToolInvocation id it becomes
    session_id: str = Field(index=True)
    agent_run_id: str = ""
    tool: str = ""
    args_json: str = "{}"  # REDACTED, exactly as the finished row would be
    verdict: PermissionMode = PermissionMode.ALLOW
    reversibility: str | None = None
    replay_safe: bool = False
    grant_id: str = ""
    #: Next leaps 40-b: the reply (and chat) the call belongs to, as its
    #: finished row would carry them (``registry.turn_stamp``), so a call a
    #: restart cut off stays under its reply when the boot reconcile turns
    #: it into a row. Additive and nullable; this table holds only the calls
    #: running now, so it needs no index.
    turn_id: str | None = None
    thread_id: str | None = None
    started_at: datetime = Field(default_factory=utcnow)


class RunTranscript(SQLModel, table=True):
    """An agent run's own conversation with its model (v1.337.0, from
    pi-durable: "if the process dies mid-turn, reopening picks the work up
    where it stopped").

    The ledger kept a run's tool rows and its result, never what the model
    was actually told and said, so Continue after a restart could only start
    a NEW run from a one-paragraph recap. The flat perceive→act loop now
    writes its message list here when the model asks for tools and again
    when their results are in (``agents/transcript.py``); a resumed run
    (``options.resume_run``) starts from it, and a tool call the stop cut off
    is answered with what the boot reconcile recorded for it. JSON list of
    ``{role, content, tool_call_id?, name?, tool_calls?}`` (images and native
    blocks are not kept)."""

    run_id: str = Field(primary_key=True)
    session_id: str = Field(default="", index=True)
    messages_json: str = "[]"
    updated_at: datetime = Field(default_factory=utcnow)
    #: v1.391.0 (the long-jobs plan's Phase 2): a CODING SESSION's reply keeps
    #: its conversation here too (``harness/reply_record``, ``run_id`` =
    #: ``build-turn:<turn id>``), and this says the reply was parked on the
    #: user (an approval card, its own question, an app's question) — a boot
    #: never resumes such a reply by itself. NULL for every agent run (and
    #: for a reply that is working). Additive; the reconciler adds it.
    waiting: bool | None = None
    #: v1.422.0 review (Wave 2 "Never lose work"): a coding session's reply
    #: that ran at LOW trust (from its door, or a flagged tool result) — the
    #: reason, written by the SAME save that keeps the rounds holding what
    #: lowered it. The restart's carry-on and "Continue from where it
    #: stopped" start low from it. NULL for every other row. Additive; the
    #: reconciler adds it.
    low_trust: str | None = None


class RunPlan(SQLModel, table=True):
    """A DECOMPOSED run's plan and the steps it has finished (v1.339.0).

    The planned-steps lane (``agents/decompose.py``) runs each step in a
    fresh mini-loop, so it has no single conversation for ``RunTranscript``
    to keep — Continue after a restart started it over from a recap and
    re-planned. The lane now writes the plan when it is made and each step's
    result as it finishes; a resumed run (``options.resume_run``) skips the
    finished steps, carries their results forward, and re-runs the step the
    stop cut off with a note to check what already happened.
    ``plan_json``: ``[{goal, success_criteria, tools}]``; ``results_json``:
    the finished steps' ``StepResult`` fields, in order."""

    run_id: str = Field(primary_key=True)
    session_id: str = Field(default="", index=True)
    plan_json: str = "[]"
    results_json: str = "[]"
    updated_at: datetime = Field(default_factory=utcnow)


class ChatTurnRecord(SQLModel, table=True):
    """One chat turn the DAEMON ran (v1.336.0, from pi-durable: "everything
    is committed to storage before anything is shown").

    The chat page used to own its turn through the HTTP response: a reload,
    a closed window or a crash ended the turn and lost what it had written.
    ``daemon/durable_turns`` now runs a named turn as its own task and keeps
    every frame it sends; this row is that log on disk (written about once a
    second while the turn runs, and when it ends), so a reopened window can
    replay a finished turn the page never saved, and a restart can show what
    a turn had written before it was cut off. ``frames_json`` is a JSON list
    of ``[event, data_json]`` pairs with consecutive token/thinking frames
    merged. ``status``: running | done | error | stopped | interrupted."""

    id: str = Field(primary_key=True)  # the page's turn_id
    thread_id: str = Field(default="", index=True)
    status: str = "running"
    frames_json: str = "[]"
    started_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    #: Third plan G6 (CS5): has the reply reached its chat? "due" = not yet
    #: (the daemon writes it home, ``durable_turns.write_home``), "home" = it
    #: is there (or there is nothing to write). None = a record written by an
    #: older version, whose reply the page saved WITHOUT a turn name: never
    #: written home again (it would be a second copy). Additive nullable
    #: column (auto-reconciled).
    home: str | None = None
    #: Third plan G19 (RB1, CS4): WHEN the user asked this reply to stop — set
    #: by ``POST /chat/turns/{id}/stop`` before the stop is acted on, kept by
    #: every later write (never cleared), read by everything that might carry
    #: a reply on by itself (``durable_turns.stop_asked``). None = never asked.
    #: Additive nullable column (auto-reconciled).
    stop_asked_at: datetime | None = None
    #: Fourth plan G27 (CS6/DT4): WHO asked that stop — "you" (the user),
    #: "time_limit" (Iron Jarvis at the reply's time limit), "emergency"
    #: (Emergency stop) or "" (not recorded). None = no stop, or a record
    #: written before this column (read as ""). Written with
    #: ``stop_asked_at`` and kept with it (the first stop wins). Its own key:
    #: the orphan guard's ``"stopped_by": "unwatched"`` frame field is a
    #: different fact. Additive nullable column (auto-reconciled).
    stop_author: str | None = None


class UndoJournal(SQLModel, table=True):
    """The captured INVERSE of a reversible tool call (TX-01 time-travel).

    One row per undoable action, keyed by the ToolInvocation id it mirrors. The
    pre-image itself (prior file bytes, dropped memory ref) lives either inline
    (``pre_inline`` for small values) or on disk under ``.ironjarvis/undo/``
    (``pre_ref``) so large snapshots never bloat the DB. ``applied_at`` marks the
    inverse as consumed. All fields are redaction-safe — a secret prior value is
    spilled to the encrypted vault, never persisted here in plaintext."""

    action_id: str = Field(primary_key=True)  # == the ToolInvocation.id
    session_id: str = Field(index=True)
    agent_run_id: str = ""
    tool: str = ""
    #: file_restore | file_delete | memory_delete | setting_restore | …
    kind: str = ""
    reversible: bool = True
    #: Pointer to the on-disk pre-image blob (under .ironjarvis/undo/), or None.
    pre_ref: str | None = None
    #: Small pre-images stored inline (JSON) instead of a blob file.
    pre_inline: str | None = None
    #: sha256 of the pre- and post-mutation target, so a revert can detect that
    #: the target changed since (conflict) and refuse rather than clobber.
    pre_sha256: str | None = None
    post_sha256: str | None = None
    applied_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class PendingReviewRecord(SQLModel, table=True):
    """A git-native session whose change awaits human review, persisted so it
    survives a daemon restart (the in-memory review/worktree state does not).
    Deleted on approve/reject; rehydrated on boot if the worktree still exists."""

    session_id: str = Field(primary_key=True)
    repo: str = ""  # the repo the worktree was created from (project_root or self-dev)
    branch: str = ""
    base: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class DynamicToolRecord(SQLModel, table=True):
    """A runtime-defined, reusable tool authored by a user or an agent — "tools
    that make tools". The tool runs an argv-template command (placeholders filled
    from typed parameters) in the session workspace, gated under ``custom:<name>``.
    Persisted so every FUTURE agent/session sees and can call it."""

    id: str = Field(default_factory=lambda: new_id("tool"), primary_key=True)
    name: str = Field(index=True, unique=True)
    description: str = ""
    params_json: str = "[]"  # JSON list[{name,type,required,description}]
    argv_json: str = "[]"  # JSON list[str] command template ({param} placeholders)
    timeout_seconds: int = 60
    created_by: str = ""  # session id of the author (provenance), or "" for user
    created_at: datetime = Field(default_factory=utcnow)


class LiveDocRecord(SQLModel, table=True):
    """A LIVING document: a prompt + format + optional schedule. Each
    regeneration rewrites the same output file, so reports stay fresh
    (weekly client status PDF, daily briefing, …) instead of going stale."""

    id: str = Field(default_factory=lambda: new_id("livedoc"), primary_key=True)
    name: str = ""
    prompt: str = ""  # what the document should contain, in plain language
    format: str = "md"  # md | html | docx | pdf
    path: str = ""  # the stable output file (rewritten on each regeneration)
    schedule_name: str = ""  # the scheduler entry driving auto-refresh ("" = manual)
    provider: str = ""
    model: str = ""
    last_error: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime | None = None


class ChatThreadRecord(SQLModel, table=True):
    """A saved chat conversation — frontier parity: threads survive navigation
    and restarts, listed in a sidebar, resumable any time."""

    id: str = Field(default_factory=lambda: new_id("chat"), primary_key=True)
    title: str = ""
    persona: str = ""
    messages_json: str = "[]"  # [{role, content, attachmentNames?}]
    #: The thread's working SETUP — {tools, skill, workspace_dir, provider,
    #: model} as compact JSON — so reopening a thread restores HOW the user
    #: works in it, not just what was said (repetitive work stops being
    #: re-setup work). "" = none. Additive column (auto-reconciled).
    setup_json: str = ""
    #: Who WRITES this thread (v1.136.0 messaging surfaces): "user" = the
    #: browser owns messages_json (client assembles + autosaves via PUT, the
    #: status quo); "daemon" = a comm thread — the SERVER appends inbound
    #: messages and its own replies atomically (comm/threads.py), so a PUT
    #: messages write from the dashboard is rejected elsewhere (route guard)
    #: to stop the client autosave clobbering the daemon's copy. Additive
    #: columns (auto-reconciled); pre-existing rows read NULL → treat as
    #: "user", the zero-behavior-change default.
    owner: str = "user"
    comm_channel: str = ""  # daemon-owned only: the channel name, e.g. "telegram"
    comm_display: str = ""  # daemon-owned only: human label for the sender ("Val")
    project_id: str | None = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    #: When the user ARCHIVED this chat (v1.328.0): hidden from the chat list
    #: by default, kept whole (nothing deleted, still searchable, reopenable,
    #: ``POST /chat/threads/{id}/unarchive`` brings it back). None = not
    #: archived. Additive column (auto-reconciled): pre-existing rows read
    #: NULL, which is "not archived", the zero-behavior-change default.
    archived_at: datetime | None = None
    #: The messages WAITING for this chat's running reply (v1.336.0, from
    #: pi-durable's per-conversation inbox) — the page's queue, kept here so
    #: a reload does not lose it. JSON list, written ONLY by
    #: ``PUT /chat/threads/{id}/queue`` (which leaves ``updated_at`` alone, so
    #: it can never make a message save 409). "" = nothing waiting.
    queued_json: str = ""
    #: WHERE this conversation lives (v1.367.0, IJ harness Phase 4): "chat"
    #: = the Chat list (every thread before this field existed reads NULL,
    #: which is "chat"); "build" = an IJ harness session in Build. Written
    #: ONCE, by ``POST /build/sessions`` — no route changes it afterwards, so
    #: a chat can never become a build session or back. Every chat list
    #: (``GET /chat/threads``, the "@" menu, the history index, the Guide's
    #: search, the Status map) reads only :func:`chat_surface_only` rows, and
    #: Build reads only "build" rows. Additive column (auto-reconciled).
    surface: str | None = Field(default=CHAT_SURFACE)


def chat_surface_only(column: Any = None) -> Any:
    """The SQL clause "this thread lives in Chat" (v1.367.0): NULL (every
    thread saved before ``surface`` existed) or anything but "build". ``column``
    defaults to ``ChatThreadRecord.surface``. ``!=`` alone would drop the NULL
    rows (SQL's NULL compares as unknown), so the IS NULL arm is load-bearing."""
    from sqlalchemy import or_

    col = ChatThreadRecord.surface if column is None else column
    return or_(col.is_(None), col != BUILD_SURFACE)  # type: ignore[union-attr]


def is_build_thread(row: Any) -> bool:
    """True for an IJ harness session's row (``surface == "build"``)."""
    return str(getattr(row, "surface", "") or "") == BUILD_SURFACE


class BuildFolderRecord(SQLModel, table=True):
    """The DISPLAY NAME of a folder in Build's session list (v1.367.0, IJ
    harness Phase 4) — ONE store for "this folder shows as X". The folder on
    disk is never renamed. When the folder is a Jarvis project's root, the
    project's own name is the display name (renaming the group renames the
    project) and no row here is used — one name, never two.

    ``key`` is the folder normalised the way ``projects/locate`` compares
    roots (both separators folded, no trailing slash, case-folded)."""

    key: str = Field(primary_key=True)
    path: str = ""
    name: str = ""
    updated_at: datetime = Field(default_factory=utcnow)
    #: v1.403.0 (the coding-session team, ``harness/team``): the TEAM a new
    #: session in this folder starts with — ``{"workers": [...], "reviewer":
    #: name | ""}`` as JSON, "" = none. Additive (the reconciler adds the
    #: column to an older database); the display name above is untouched by it.
    team_json: str = ""
    #: v1.426.0 (Wave 6 lane B, E5): what NEW coding sessions in this folder
    #: start with, per view — ``{"code": {provider, model, reasoning,
    #: approval_mode}, "tool": {harness, model, effort, mode}}`` as JSON
    #: (``harness/folder_defaults``), "" = none. Additive like ``team_json``:
    #: the reconciler adds it to an older database, whose rows read as none.
    defaults_json: str = ""


class SavedPromptRecord(SQLModel, table=True):
    """A reusable task template / saved prompt the user can re-run with one
    click (daily-driver: stop retyping the same task into a blank box)."""

    id: str = Field(default_factory=lambda: new_id("prompt"), primary_key=True)
    name: str = ""
    #: Plain string, NOT AgentType (v1.128.0): the pickers offer DYNAMIC agent
    #: names too, and the enum cast rejected every one of them with a 400.
    #: Legacy rows hold enum NAMES ("BUILDER") — TemplateStore normalizes on
    #: read, so never query this column raw.
    agent_type: str = "builder"
    task: str = ""
    provider: str | None = None
    model: str | None = None
    #: WHEN to reach for this template — shown on the card so templates are
    #: self-explanatory ("use this when…"), not just a name.
    description: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class EventRecord(SQLModel, table=True):
    """Persisted event log for observability & replay (§29, §30, §31)."""

    id: str = Field(primary_key=True)
    type: str = Field(index=True)
    session_id: str | None = Field(default=None, index=True)
    payload_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)


class FaultRecord(SQLModel, table=True):
    """Deduplicated, scrubbed problem ledger for fast issue triage (Track 0).

    Captures unhandled backend errors, plug-in circuit-breaker failures, and
    frontend UI errors in a bounded ring buffer. Every text field is scrubbed
    of secrets, local PC paths, and confirmed client names before persistence.
    """

    fingerprint: str = Field(primary_key=True)
    subsystem: str = Field(index=True)
    kind: str = Field(index=True)
    severity: str = Field(default="error")
    summary: str = Field(default="")
    location: str = Field(default="")
    last_trace_id: str = Field(default="", index=True)
    count: int = Field(default=1)
    status: str = Field(default="open", index=True)
    first_seen_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow, index=True)
    details_json: str = Field(default="{}")
