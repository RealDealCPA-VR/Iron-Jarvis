"""Platform wiring — assembles every subsystem into one object.

This is the composition root the Daemon and CLI build once. It owns mutable
global state (§9): config, event bus, persistence, providers/router, tool
registry, and the permission engine.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from sqlalchemy import Engine

from .core.config import Config, load_config
from .codelab.store import CodeArtifactStore
from .core.db import open_db, persist_event, search_index as shared_search_index
from typing import TYPE_CHECKING, Any

from .core.db import session_scope
from .core.events import EventBus, EventType
from .core.streams import StreamHub

if TYPE_CHECKING:  # annotation only — the namespace is optional at runtime and
    # is imported lazily inside build_platform so a platform that cannot start
    # it still boots (see the ReplRegistry block below).
    from .repl.session import ReplRegistry
    from .coach import CoachEngine
    from .skills.curator import SkillCurator
from .core.fs_policy import register_protected_root
from .core.logging import get_logger
from .providers.manager import ProviderManager
from .providers.router import ModelRouter
from .tools.builtins import default_registry
from .tools.dynamic import DynamicToolRegistry, dynamic_tool_tools
from .tools.permissions import AskResolver, PermissionEngine
from .tools.registry import ToolRegistry

# Subsystem imports. Importing the model-bearing packages at module load time
# registers their SQLModel tables on the shared metadata BEFORE init_db runs.
from .agents.consult_tool import ConsultTool
from .agents.delegate_tool import DelegateTool
from .artifacts.store import ArtifactStore
from .eval.evaluation import Evaluator
from .eval.observability import Observability
from .memory.layers import MemoryLayers
from .memory.tools import memory_tools
from .sandbox.shell_tool import SandboxedShellTool
from .skills import SkillLearningEngine, SkillRegistry, skill_tools
from .workflows import models as _wf_models  # noqa: F401  (registers WorkflowRunRecord)

# Robust feature set (each importing its package registers any SQLModel tables).
from .agents import dynamic_models as _dyn_models  # noqa: F401
from .agents import remote as _remote_models  # noqa: F401  (registers RemoteAgentRecord)
from .agents.remote import register_remote_agent_tool
from .agents.agent_tools import agent_management_tools
from .assignments import AssignWorkTool, AssignmentStore
from .assignments import models as _asg_models  # noqa: F401  (registers AssignmentRecord)
from .agents.dynamic import DynamicAgentRegistry
from .agents.files import AgentFiles
from .agents.notebook_tool import NotebookTool
from .blackboard import BlackboardStore, blackboard_tools
from .blackboard import models as _bb_models  # noqa: F401  (registers BlackboardRecord)
from .worklist import WORKLIST_TOOL_NAMES, WorklistStore, worklist_tools
from .worklist import models as _wl_models  # noqa: F401  (registers WorklistItem)
from .comm import (
    Notifier,
    build_notifier,
    httpx_get,
    httpx_get_bytes,
    httpx_post,
    httpx_post_file,
    notify_tools,
)
from .comm import models as _comm_models  # noqa: F401  (registers InboundOffsetRecord)
from .comm.notifier import bell_pings as _bell_pings
from .comm.notifier import schedule_fire as _schedule_fire
from .filesearch import FileSearchService, filesearch_tools
from .integrations import IntegrationRegistry, integration_tools
from .integrations import models as _intg_models  # noqa: F401
from .integrations.builtin import register_builtins
from .ltm import (
    LongTermMemory,
    MarkdownBrainConnector,
    NotionConnector,
    ObsidianConnector,
    load_custom_sources,
    ltm_tools,
)
from .ltm import sources as _ltm_sources  # noqa: F401  (registers LTMSourceRecord)
from .memory.embeddings import build_embedder  # noqa: F401  (registers EmbeddingRecord; 16-a builds through memory/meaning)
from .memory.fabric import MemoryFabric
from .memory.recall import recall_tools
from .search import SearchIndex
from .search.tools import history_search_tools
from .scheduling import Scheduler
from .scheduling import models as _sched_models  # noqa: F401
from .scheduling import run_outcome as _run_outcome
from .templates import MEMORY_REVIEW_SCHEDULE
from .reflex import models as _reflex_models  # noqa: F401  (registers ReflexRule)
from .personas import models as _persona_models  # noqa: F401  (registers PersonaRecord)
from .sentinels import SentinelService, sentinel_tools
from .sentinels import models as _sentinel_models  # noqa: F401
from .secrets import SecretsManager, secret_tools
from .secrets import models as _sec_models  # noqa: F401
from .webhooks import InboundWebhooks, OutboundWebhooks
from .webhooks import models as _whk_models  # noqa: F401

# Documents (all file types) + self-correcting learning loop.
from .documents import document_tools

# Web search (keyless) + page fetch + MCP client (consume external MCP servers).
from .tools.websearch import web_search_tools
from .tools.webfetch import web_fetch_tools
from .browser import (
    BrowserRuntime,
    ExtensionBackend,
    PairingStore,
    SnapshotCache,
    browser_tools,
)
from .mcp import mcp_tools
from .learning import LearningEngine, learning_tools
from .learning import models as _learn_models  # noqa: F401

# ImprovementEngine: measured outcomes feed back into lesson weights + proposals.
from .improve.engine import ImprovementEngine
from .improve import outcome_models as _improve_models  # noqa: F401

# Motivation Layer ("the pulse"): standing goals + off-by-default deliberation.
from .motivation import IntentEngine, goal_tools
from .motivation import models as _motiv_models  # noqa: F401

# LLM Connections (API key + OAuth2/PKCE).
from .connections import ConnectionRegistry
from .connections import models as _conn_models  # noqa: F401

# Computer use (opt-in, gated, traced).
from .computeruse import (
    ApprovalQueue,
    ComputerUsePolicy,
    CUContext,
    FakeBrowser,
    PlaywrightBrowser,
    TraceRecorder,
    computeruse_tools,
)
from .computeruse import models as _cu_models  # noqa: F401

# Terminals (multi-session PTY manager for the dashboard).
from .terminals import TerminalManager


#: Module logger for the wiring itself. ``build_platform`` keeps a LOCAL ``log``
#: bound to the event-bus logger, so anything that is not an event uses this one.
_log = get_logger("platform")


class _ScheduledRunFailed(RuntimeError):
    """A scheduled task's session ended FAILED (v1.351.0, G01). Its message is
    the run's own reason in plain words; ``_run_scheduled`` words the row
    ("The run failed: <reason>"). A class of its own only so the log line can
    say which kind of failure it was — the row never shows a class name.

    Readiness 12A review: ``plain_words`` — its message IS the person's
    sentence, so the row's one rule (``failure_words.plain_reason``) keeps it
    as it is (a scheduled workflow that stopped at a step raises it too)."""

    plain_words = True


class _ScheduleRefused(RuntimeError):
    """A fire the schedule itself refused, in a sentence written for a person
    (readiness 12A review): a paused agent, an agent that was deleted, a
    workflow that no longer exists (and a goal iteration's own verdict, kept
    as it was). ``plain_words`` keeps that sentence on the row — the generic
    "couldn't start this task" never replaces a real reason — while any OTHER
    failure before a run existed is worded by the run's one rule instead of
    its raw ``str(exc)``."""

    plain_words = True


@dataclass
class Platform:
    config: Config
    event_bus: EventBus
    engine: Engine
    providers: ProviderManager
    router: ModelRouter
    registry: ToolRegistry
    permissions: PermissionEngine
    memory: MemoryLayers
    skills: SkillRegistry
    artifacts: ArtifactStore
    #: Saved, re-runnable scripts agents wrote (v1.95.0). Distinct from
    #: ``artifacts`` (generated MEDIA files): this holds source code.
    code_artifacts: CodeArtifactStore
    evaluator: Evaluator
    observability: Observability
    secrets: SecretsManager
    integrations: IntegrationRegistry
    notifier: Notifier
    inbound_webhooks: InboundWebhooks
    outbound_webhooks: OutboundWebhooks
    filesearch: FileSearchService
    ltm: LongTermMemory
    learning: LearningEngine
    connections: ConnectionRegistry
    computeruse: CUContext
    #: YOUR BROWSER (v1.235.0) — the user's own Chrome/Edge, reached through the
    #: browser add-on over ``/browser/ws``. Distinct from ``computeruse`` above,
    #: which drives a SEPARATE headless Chromium and shares no session with it.
    #: Built either way so the card and ``/health`` can report honestly; the
    #: capability itself stays off until ``config.browser_access`` says otherwise.
    browser: BrowserRuntime
    terminals: TerminalManager
    #: PANE-SCOPED CAPABILITY TOKENS (v1.238.0). THE SAME OBJECT the
    #: TerminalManager holds — exposed here, never rebuilt, because the manager
    #: is what revokes on kill/purge_dead/kill_all and a second store would be a
    #: second set of live credentials that nothing revokes.
    pane_tokens: Any
    #: Outward MCP sessions (the Mcp-Session-Id lifecycle), memory only.
    mcp_sessions: Any
    blackboard: "BlackboardStore | None" = None
    #: THE JARVIS BROWSER (next leaps 07-a): Iron Jarvis's own Edge with the
    #: sign-ins the user makes in it (``browser/managed_backend.py``). A second
    #: ``BrowserRuntime`` with the SAME policy, approvals and risk door as
    #: ``browser``; its own setting (``jarvis_browser_access``, off by default)
    #: and its own per-site rows. None only on a platform built without it.
    jarvis_browser: "BrowserRuntime | None" = None
    #: HANDS FOR ANY WINDOW (next leaps 35-a): the programs Jarvis may read
    #: and the user's own additions to the never list
    #: (``desktop/programs.DesktopPrograms``). None on a platform built without it.
    desktop_programs: Any = None
    #: The department's durable WORKLIST (v1.174.0) — which units of a bulk job
    #: exist, which are claimed, which are finished and what each produced. Same
    #: scope as ``blackboard`` (the root session id), so a supervisor and its
    #: subagents share one list.
    worklist: "WorklistStore | None" = None
    scheduler: Scheduler | None = None
    sentinels: "SentinelService | None" = None
    agents_registry: DynamicAgentRegistry | None = None
    tools_registry: "DynamicToolRegistry | None" = None
    intent: "IntentEngine | None" = None
    improvement: "ImprovementEngine | None" = None
    #: Skill learning (v1.135.0): finished sessions feed a suggest-only loop
    #: that distils repeatable procedures into reviewable draft skills.
    skill_learning: "SkillLearningEngine | None" = None
    #: The reflection coach (v1.297.0): reads a CUSTOM agent's recent runs off
    #: the ledger and proposes the smallest instruction edit (real model only;
    #: suggest-only -- nothing is written until a person accepts).
    coach: "CoachEngine | None" = None
    #: Skill curator (v1.297.0): provenance + lifecycle for agent-made skills
    #: (usage counted, stale ones archived — never deleted —, pinned exempt).
    skill_curator: "SkillCurator | None" = None
    #: The SHARED embedder (real Ollama when reachable, offline mock otherwise;
    #: persistent-cached). Built once and injected into filesearch/ltm — kept on
    #: the platform so later consumers (memory graph, runtime-added LTM sources)
    #: use the SAME one instead of accidentally falling back to the mock.
    embedder: "object | None" = None
    #: The Memory Fabric — one federated ``recall()`` across every store (files,
    #: notes, memory graph, project knowledge, lessons, sessions). Powers the
    #: ``recall`` tool and the auto-grounding folded into chat + agent runs.
    fabric: "MemoryFabric | None" = None
    #: FTS5 history search (v1.142.0) — ONE ranked index over every conversation
    #: (chat threads, messaging threads, round-tables, agent sessions). Built
    #: once here and shared: the capability probe is cached and the writes are
    #: serialized by the index's own lock, so every consumer (the
    #: ``history_search`` tool, ``GET /search/history``, the memory fabric, the
    #: daemon's backfill loop) must use THIS instance, never its own.
    #:
    #: CANONICAL ACCESSOR: ``core.db.search_index(engine)``. This attribute is
    #: the same object — ``build_platform`` obtains it from that accessor rather
    #: than constructing one — so the write seams (which reach it through
    #: ``core.db``, without a platform in scope) and everything holding a
    #: platform share ONE lock. Never write ``SearchIndex(engine)`` outside
    #: ``core.db.search_index``.
    search_index: "SearchIndex | None" = None
    #: The Reflex Loop's durable rule store (signal→action bindings). The
    #: executing ReflexRouter is built by the daemon (it needs the orchestrator).
    reflex: "object | None" = None
    #: FX-01 ephemeral per-session token/tool stream hub (NOT the event bus — see
    #: core/streams.py). Optional so bare-platform unit tests still construct.
    streams: "StreamHub | None" = None
    #: Per-session Python namespaces (v1.159.0). Tool results can be bound to
    #: variables here instead of being pasted into the model's context; the
    #: `repl` tool then reaches them by name. None on a platform built without
    #: it — every caller treats the namespace as an optimisation, never a
    #: precondition.
    repl: "ReplRegistry | None" = None
    #: The agent orchestrator, attached by the daemon after it builds one
    #: (v1.119.0) — task-kind schedules fire real agent sessions through it.
    #: Optional so bare-platform unit tests still construct; the dispatcher
    #: raises an honest error when a task schedule fires without it.
    orchestrator: "object | None" = None
    #: Assignments (v1.296.0): the queue a job waits in for its agent, and
    #: the dispatcher loop the daemon lifespan runs over it (None on a bare
    #: platform — the routes and the tool then say so instead of running).
    assignments: "AssignmentStore | None" = None
    assignment_dispatcher: "object | None" = None
    #: Goal CONTRACTS (v1.208.0, ``goals/``) — the engine that runs ONE honest
    #: iteration of a standing goal (hard budget gate, verifier, breaker).
    #: Built in ``build_platform`` (it only needs the platform); the daemon
    #: hands it the SHARED orchestrator right where it attaches
    #: ``platform.orchestrator`` (``goal_engine._orch = orchestrator``), so
    #: cancel/observability reach a goal iteration's live session — a bare
    #: platform lazily builds a private one (``GoalEngine.orch``). Consumed by
    #: ``routes/goals.py`` and the ``kind="goal"`` schedule dispatch below.
    goal_engine: "object | None" = None
    #: LOCAL FLEET registry (the user's own inference machines). Seeded from the
    #: two config endpoint slots, so it is populated with zero setup.
    fleet: "object | None" = None
    #: v1.395.0: the daemon's fleet SAMPLER (made in ``create_app``; None in a
    #: bare platform) — the model team's router reads a local box's load off
    #: its last pass (``agents/model_team.local_box``), never a request.
    fleet_sampler: "object | None" = None
    #: The memory steward (v1.143.0) — ONE shared instance, so the weekly review
    #: schedule (``_dispatch_scheduled``) and the Memory page's review card window
    #: the same history and write the same run ledger instead of each building a
    #: private steward. Optional so bare-platform unit tests still construct; every
    #: reader treats ``None`` as "this build has no curation" rather than failing.
    memory_steward: "object | None" = None
    #: Capability requests (v1.178.0) — the suggest-only queue an agent files
    #: into when the app has no verb for the job. ONE shared store so the tool
    #: and the review routes cannot diverge. Optional: every reader treats
    #: ``None`` as "this build cannot take requests", never as a failure.
    capabilities: "object | None" = None
    #: Mid-turn tool approvals (v1.187.0 chat, v1.189.0 sessions) — the pending
    #: asks a human can answer while a turn or run is PAUSED on them. ONE
    #: registry here so the chat route and the agent runtime share it, and
    #: ``POST /chat/approvals/{id}`` answers a pause wherever it happened.
    #: Optional for bare-platform tests; build_platform always attaches one.
    approvals: "object | None" = None
    #: Standing grants store (v1.299.0): exact-argument grants per scope.
    grants: "object | None" = None
    #: Media services (v1.346.0): the ``media.registry.MediaRegistry`` that
    #: picks which service makes an image/video/audio for ``generate_media``
    #: (Pixio, OpenAI Images, the fake under IRONJARVIS_MEDIA_FAKE=1).
    media: "object | None" = None
    #: Background media jobs (v1.346.0): ``media.jobs.MediaJobs`` — a
    #: generation that takes a while finishes here, comes home to its chat
    #: and rings the bell; the daemon lifespan reconciles it at boot and
    #: cancels it at shutdown. Built always (no disk, no thread, no task
    #: until a job is handed over).
    media_jobs: "object | None" = None
    #: Iron-Proxy (v1.301.0): the ONE service that locates / starts / stops
    #: Iron-Proxy and hands out its client (``iron_proxy.service``). Also
    #: reachable as ``iron_proxy.service.current()`` for the adapters.
    iron_proxy: "object | None" = None
    #: Share my profile with Build (v1.306.0): keeps the generated profile
    #: block in a switched-on CLI's instruction files (``profile/share.py``).
    profile_share: "object | None" = None
    #: v1.358.0 re-review: ``settle_stopped_waiting(run_id) -> bool`` — the
    #: Workflows page's Cancel of a WAITING scheduled run settles that
    #: schedule's "Needs you" row (the cancel publishes no completion).
    #: ``None`` on a platform whose builder did not set it.
    settle_stopped_waiting: "Any" = None
    #: Idea 09 (09-c): the daemon's ``workflows/waits.WaitKeeper``, which
    #: carries on every run that waits until something. ``None`` on a
    #: platform built without a daemon (the CLI): its parked waits are armed
    #: when the daemon next starts.
    wait_keeper: "Any" = None
    #: Leap 08-c: the daemon's ``goals/wake.GoalWaker``, which wakes a goal
    #: when what it waits for happens (and watches the web pages goals
    #: watch). ``None`` on a platform built without a daemon.
    goal_waker: "Any" = None
    #: MCP packs whose handshake was DEFERRED (v1.311.0): the server configs
    #: ``build_platform(defer_mcp=True)`` left for the daemon lifespan to load
    #: through :func:`load_deferred_mcp`. Empty on every platform built
    #: WITHOUT a lifespan (the ~40 CLI entrypoints), whose packs are loaded
    #: synchronously before ``build_platform`` returns — exactly as before.
    mcp_deferred: "list[dict[str, Any]]" = field(default_factory=list)



# --------------------------------------------------------------------------- #
# The harness launch path (v1.238.0, plan 13.3)
# --------------------------------------------------------------------------- #
#: The port the daemon is served on when nobody says otherwise. `serve` takes
#: `--port`, but that value never reaches this function, so the ONE signal that
#: is actually readable here is the environment variable the desktop supervisor
#: and the dev scripts already use to move the daemon (`desktop/main.js`:
#: `DAEMON_PORT = process.env.IJ_DAEMON_PORT || "8787"`, inherited by the
#: spawned daemon). Anything else would be a name nobody sets.
DEFAULT_DAEMON_PORT = "8787"


def own_mcp_url() -> str:
    """The URL a harness inside a Build pane should POST its MCP calls to.

    Loopback on purpose: the pane's child runs on this machine, and a harness
    that could be pointed at another host would be a credential leaving the box.
    """
    port = (os.environ.get("IJ_DAEMON_PORT") or "").strip()
    if not port.isdigit():
        port = DEFAULT_DAEMON_PORT
    return f"http://127.0.0.1:{port}/mcp"


def build_recipe_preparer(url: str):
    """The adapter between `TerminalManager`'s seam and `terminals/recipes.py`.

    The manager owns the token (it is the thing that revokes it) and knows the
    pane; the recipe knows what the installed CLI can be told and writes its
    file in Iron Jarvis's own folder (`home`). This function is the only place those two
    meet. It returns the recipe's whole result (third fix plan, TM5); the
    manager merges ONLY its `.env` into the child environment, so a
    `config_writes` or `argv_extra` key can never arrive as a bogus variable in
    the harness's process, and keeps `argv_extra`, `set_up` and `limitations`
    for the launch that types the tool's start command.

    It runs on Starlette's threadpool (POST /terminals is a sync `def`) and both
    probing and writing are blocking, which is why the seam is synchronous and
    `recipes.prepare_async` is not used here.

    A failure is NOT swallowed here. `_prepare_recipe` already degrades a
    raising preparer to "a pane with a token and no harness configuration" and
    logs it, so catching it a second time would only hide which recipe failed
    behind an empty dict that looks like success.
    """

    def prepare(
        *,
        recipe: str,
        pane_id: str,
        token: str,
        capabilities: dict[str, bool] | None = None,
        cwd: str = "",
        home: str = "",
        **_unused: Any,
    ) -> Any:
        # Third plan TM5: the RecipeResult itself, not its env alone — the
        # manager takes ONLY ``.env`` into the child environment and keeps
        # ``argv_extra`` (typed after the tool's start command) and whether
        # anything was really set up (said where the user pressed, not only
        # in this log line).
        from .terminals import recipes

        entry = recipes.recipe_for(recipe)
        if entry is None:  # most of the Launch catalog: no recipe, no change
            return {}
        # Fourth plan D9 B: `home` (Iron Jarvis's own folder) is where a
        # terminal's own tool file goes; nothing is written in `cwd`.
        result = entry.prepare(pane_id, token, url, capabilities or {}, cwd=cwd, home=home)
        _log.info(
            "launch recipe %s for pane %s: ok=%s method=%s wrote=%s",
            recipe,
            pane_id,
            result.ok,
            result.method,
            result.config_writes,
        )
        return result

    def inspect(*, recipe: str, **_unused: Any) -> Any:
        """The recipe's dry run (writes nothing, mints nothing), asked BEFORE a
        token is minted (third plan TM5). None = no recipe for this CLI."""
        from .terminals import recipes

        entry = recipes.recipe_for(recipe)
        return None if entry is None else entry.inspect()

    prepare.inspect = inspect  # type: ignore[attr-defined]
    return prepare


#: 10-c review 6: the most a schedule row's files line ("Send its files to
#: my phone") adds after the run's outcome, which it never cuts.
_ROW_NOTE_CAP = 1000

#: Longest string the events LOG line shows per payload value (v1.311.0).
EVENT_LOG_VALUE_CHARS = 200
#: Items of a list/tuple the events log line shows before eliding the rest.
_EVENT_LOG_ITEMS = 20


def _clip_log_value(value: Any, _depth: int = 0) -> Any:
    """A payload value as the ``ironjarvis.events`` log line shows it: a long
    string keeps its head and says how much was cut, containers are clipped
    item by item (bounded depth), every other value is untouched. Display
    only — ``persist_event`` stores the event whole."""
    if isinstance(value, str):
        if len(value) <= EVENT_LOG_VALUE_CHARS:
            return value
        return f"{value[:EVENT_LOG_VALUE_CHARS]}…(+{len(value) - EVENT_LOG_VALUE_CHARS} chars)"
    if _depth >= 3:
        return value if isinstance(value, (int, float, bool, type(None))) else "…"
    if isinstance(value, dict):
        return {k: _clip_log_value(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        head = [_clip_log_value(v, _depth + 1) for v in list(value)[:_EVENT_LOG_ITEMS]]
        if len(value) > _EVENT_LOG_ITEMS:
            head.append(f"…(+{len(value) - _EVENT_LOG_ITEMS} more)")
        return head
    return value


class DeferredMcpLoad:
    """A background MCP load in flight (v1.311.0): the pack configs, and the
    future the worker thread resolves with their wrapped tools."""

    def __init__(self, cfgs: "list[dict[str, Any]]", future: "concurrent.futures.Future") -> None:
        self.cfgs = cfgs
        self.future = future


def start_deferred_mcp(platform: "Platform") -> "DeferredMcpLoad | None":
    """Start the handshakes ``build_platform(defer_mcp=True)`` left pending —
    NOW, on a daemon thread, without waiting for the event loop to get round to
    a task (v1.311.0). The lifespan calls this first thing, synchronously, so
    the handshakes overlap the rest of boot; ``finish_deferred_mcp`` then
    registers what they return. ``None`` when nothing was deferred.

    A plain daemon thread, not the loop's default executor: ``asyncio.run``
    joins the default executor when its loop closes, so a pack parked in its
    15 s connect timeout would hold the shutdown open."""
    cfgs = list(platform.mcp_deferred or [])
    platform.mcp_deferred = []
    if not cfgs:
        return None
    fut: concurrent.futures.Future = concurrent.futures.Future()
    secret_get = platform.secrets.get
    home = platform.config.home

    def _work() -> None:
        # RUNNING first: a shutdown that cancels the awaiting task then cannot
        # cancel this future under us (set_result on a cancelled future
        # raises InvalidStateError in this thread); the result is simply
        # never registered. False = cancelled before the thread got here.
        if not fut.set_running_or_notify_cancel():
            return
        try:
            fut.set_result(mcp_tools(cfgs, secret_resolver=secret_get, home=home))
        except BaseException as exc:  # noqa: BLE001 — handed to the awaiting task
            fut.set_exception(exc)

    threading.Thread(target=_work, name="mcp-boot-load", daemon=True).start()
    return DeferredMcpLoad(cfgs, fut)


async def finish_deferred_mcp(
    platform: "Platform", started: "DeferredMcpLoad | None"
) -> dict[str, Any]:
    """Wait for a :func:`start_deferred_mcp` load and register its tools.

    THE ORDER IS THE CONTRACT (verifier adjustments b + c):

    1. the handshakes ran on a worker thread through the same ``mcp_tools``
       loader boot always used — concurrent across packs (v1.257.0), each
       bounded by its connect timeout, every outcome on its load record;
    2. ``registry.register(tool, mcp=True)`` runs HERE, on the loop thread,
       after the await — agent runs iterate the registry on the loop, so a
       worker thread must never mutate it;
    3. ``quarantine_registered`` runs after the registration (the loader also
       diffs each pack's manifest as it lists it; this is the same backstop
       boot ran), so a write-like tool that arrived in an update is never
       usable unquarantined. Deliberately NOT load-bearing (review round): the
       loader is called with ``home=`` and quarantines as it builds each tool,
       which is what the boot test's ``quarantined is True`` pins; this call
       only keeps the deferred path identical to the synchronous one in
       ``build_platform`` so the two boots cannot drift.

    Steps 2-3 contain no ``await``, so no request is served between "the tools
    exist" and "the quarantine applies". Returns a summary for the caller's
    ``mcp.loaded`` event. Never raises: a loader fault marks every pack still
    "starting" as failed, so nothing reads as starting forever.
    """
    from .mcp.tools import STATE_STARTING, load_status, quarantine_registered
    from .mcp.tools import _record_load

    if started is None:
        return {"packs": [], "tools": 0}
    cfgs = started.cfgs
    registered = 0
    try:
        try:
            tools = await asyncio.wrap_future(started.future)
        except asyncio.CancelledError:
            # Shutdown arrived first: nothing is registered, and whatever the
            # handshake still produces is CLOSED when it lands — an unowned
            # stdio child must not outlive the app that started it.
            started.future.add_done_callback(_close_discarded_mcp)
            raise
        # The user may have acted on a pack WHILE it was starting (review,
        # v1.311.0): a DELETE that landed in the window must not be undone by
        # the handshake arriving later (agents would hold a removed pack's
        # tools, with a live child, that no surface can unload), and a Retry
        # that already registered its own tools has WON — registering ours
        # over it would orphan its clients. Either way our tools are dropped
        # and their clients closed, exactly as a cancelled load's are.
        keep, dropped, gone = _deferred_tools_to_keep(platform, cfgs, tools)
        for tool in keep:
            platform.registry.register(tool, mcp=True)
            registered += 1
        if dropped:
            _close_mcp_tools(dropped)
        for name in gone:
            _forget_load(name)
        quarantine_registered(platform.registry, platform.config.home)
    except Exception as exc:  # noqa: BLE001 — a pack load never breaks the daemon
        _log.exception("background MCP load failed")
        for cfg in cfgs:
            name = cfg.get("name") or "mcp"
            if (load_status(name) or {}).get("state") == STATE_STARTING:
                _record_load(name, error=f"{type(exc).__name__}: {exc}", tools_loaded=0, cfg=cfg)
    packs = []
    for cfg in cfgs:
        name = cfg.get("name") or "mcp"
        rec = load_status(name) or {}
        packs.append(
            {
                "name": name,
                "state": rec.get("state"),
                "tools_loaded": len(platform.registry.mcp_names(name)),
            }
        )
    return {"packs": packs, "tools": registered}


def _deferred_tools_to_keep(
    platform: "Platform", cfgs: "list[dict[str, Any]]", tools: "list[Any]"
) -> "tuple[list[Any], list[Any], list[str]]":
    """Split a background load's tools into (register, drop) — and name the
    packs that are no longer configured at all (v1.311.0 review).

    A pack's tools are KEPT only when the pack is still configured with the
    config the load started from (a delete — or a delete and re-add with a
    different command — makes this result stale) and the registry holds none
    of its tools yet (a Retry pressed during the window already registered a
    fresh connection; it wins). Runs on the loop thread with no await."""
    current: dict[str, dict[str, Any]] = {}
    for cfg in list(getattr(platform.config, "mcp_servers", None) or []):
        if isinstance(cfg, dict):
            current[cfg.get("name") or "mcp"] = cfg
    started = {(c.get("name") or "mcp"): c for c in cfgs if isinstance(c, dict)}
    usable: set[str] = set()
    gone: list[str] = []
    for name, cfg in started.items():
        now = current.get(name)
        if now is None:
            gone.append(name)
        elif _same_connection(now, cfg) and not platform.registry.mcp_names(name):
            usable.add(name)
    keep: list[Any] = []
    dropped: list[Any] = []
    for tool in tools:
        server = getattr(tool, "server_name", None)
        if server is None:
            # Not a pack tool we can attribute (never produced by mcp_tools
            # today) — keep the old behaviour rather than silently drop it.
            keep.append(tool)
        elif server in usable:
            keep.append(tool)
        else:
            dropped.append(tool)
    return keep, dropped, gone


def _same_connection(a: "dict[str, Any]", b: "dict[str, Any]") -> bool:
    """Whether two pack configs connect the same way — ``auto_approve`` is a
    permission, toggled in place by the Tools page, not a connection."""
    def strip(c: "dict[str, Any]") -> "dict[str, Any]":
        return {k: v for k, v in c.items() if k != "auto_approve"}

    return a is b or strip(a) == strip(b)


def _forget_load(name: str) -> None:
    """Drop the load record of a pack deleted while it was starting, so no
    surface lists a removed pack as starting (or ready). Never raises."""
    try:
        from .mcp import tools as _mcp_tools_mod

        _mcp_tools_mod.forget_load_record(name)
        # v1.324.0: a pack with no tools has no tool client to close here, so
        # its live client (prompts/resources) is forgotten by name.
        _mcp_tools_mod.forget_live_client(name)
    except Exception:  # noqa: BLE001
        pass


def _close_mcp_tools(tools: "list[Any]") -> None:
    """Close each distinct client behind ``tools`` (never raises). The one
    closer is ``mcp.tools.close_tools_clients`` (v1.342.0, lane D)."""
    from .mcp.tools import close_tools_clients

    close_tools_clients(tools)


def _close_discarded_mcp(fut: "concurrent.futures.Future") -> None:
    """Close the clients of a load nobody will register (never raises)."""
    try:
        if fut.cancelled() or fut.exception() is not None:
            return
        _close_mcp_tools(list(fut.result() or []))
    except Exception:  # noqa: BLE001
        pass


async def load_deferred_mcp(platform: "Platform") -> dict[str, Any]:
    """:func:`start_deferred_mcp` + :func:`finish_deferred_mcp` in one await
    (v1.311.0) — for a caller that has no boot of its own to overlap."""
    return await finish_deferred_mcp(platform, start_deferred_mcp(platform))


class _LazyPlatform:
    """Forwards attribute reads to the platform once it exists (the settings
    tools are registered before the Platform object is assembled)."""

    def __init__(self, holder: list) -> None:
        self._holder = holder

    def __getattr__(self, name: str):
        if not self._holder:
            raise AttributeError(name)
        return getattr(self._holder[0], name)


def build_platform(
    project_root: str,
    ask_resolver: AskResolver | None = None,
    *,
    defer_mcp: bool = False,
) -> Platform:
    config = load_config(project_root)
    config.ensure_dirs()

    event_bus = EventBus()
    # v1.342.0 (lane B): a pack that FAILS TO LOAD (boot, deferred boot,
    # Retry) announces one mcp.pack_failed on this bus; a call-time failure
    # announces on its own tool context's bus regardless.
    from .mcp.tools import set_event_bus as _mcp_set_event_bus

    _mcp_set_event_bus(event_bus)
    # v1.415.0: where an npx/uvx pack's launcher answers are kept, so its
    # server can be started without the launcher idling beside it.
    from .mcp.direct_launch import set_state_dir as _mcp_direct_state

    # Only the daemon (defer_mcp) ASKS a launcher in the background; a CLI
    # one-shot reads the kept answers but never starts an npm/uv install it
    # would kill half way on exit (review, v1.415.0).
    _mcp_direct_state(config.home, ask=defer_mcp)
    streams = StreamHub()  # FX-01: ephemeral token/tool stream side-channel
    # open_db self-heals a corrupt DB (quarantine + fresh) so the daemon always
    # boots instead of wedging on a malformed file.
    engine = open_db(config.db_path)
    # v1.518.0: the work record reads the owner's chats in other coding tools
    # only for the tools this setting names, read again at every use.
    from .workmap import outside as _outside

    _outside.allow(engine, lambda: getattr(config, "other_tools_in_memory", _outside.SWITCH_DEFAULT))

    # Observability (§30): persist every event + log it.
    log = get_logger("events")
    event_bus.add_handler(lambda ev: persist_event(engine, ev))
    # v1.311.0: CLIPPED. The line carried every payload value in full, so
    # agent.completed `result` / session.completed `summary` wrote multi-KB
    # bodies — private memory-note text included — into the 5 MB rotating
    # daemon.log users paste into bug reports (up to 18.5 KB per line,
    # ~9% of the log). The full payload is still persisted by the handler
    # above; the log keeps the shape and the head of each value.
    event_bus.add_handler(
        lambda ev: log.info(
            "%s %s",
            ev.type,
            {k: _clip_log_value(v) for k, v in ev.payload.items() if k != "content"},
        )
    )

    # 29-c (review): the sealed room bubblewrap makes shows every system folder
    # whole, so it is never used while this folder is inside one.
    from .sandbox.room import note_app_home

    note_app_home(config.home)
    # Never let an agent file tool (read_document/extract_pdf/file_search) read
    # the Fernet key material, regardless of the FS allowlist (security).
    register_protected_root(config.home / "secrets")
    register_protected_root(config.browser_dir)
    # 07-a (D-07.1): the Jarvis browser's kept profile holds the user's
    # sign-ins (cookies, saved sessions). No agent file tool reads it, no
    # backup holds it, no file goes from it to another computer.
    from .browser.managed_backend import folder_of as _jarvis_browser_folder

    register_protected_root(_jarvis_browser_folder(config.home))
    # TX-01 undo journal pre-images can hold prior file content (incl. from the
    # user's real folders) — never let an agent file tool read them back out.
    register_protected_root(config.home / "undo")
    # The app SQLite DB is NOT an fs allowlist root, but an agent file tool could
    # still name it by absolute path — and it holds INLINE undo pre-images (<8KB)
    # plus the plaintext tool/event ledger. Protect the DB file and its WAL/SHM
    # sidecars by exact path (files, not dirs, so nothing else under home is
    # affected — workspaces + the user's real folders stay readable).
    register_protected_root(config.db_path)
    register_protected_root(Path(str(config.db_path) + "-wal"))
    register_protected_root(Path(str(config.db_path) + "-shm"))
    # v1.499.3: the app's own backups hold the whole database (ledger, undo
    # pre-images, every note) — no agent file tool reads them back out.
    register_protected_root(config.home / "backups")
    # C10-C14: terminals-mcp holds per-pane bearer/control metadata and
    # Iron-Proxy's data dir holds proxy.json, vault.key, vault.json, and
    # CLI OAuth credential homes; never agent-readable.
    register_protected_root(config.home / "terminals-mcp")
    # C12-C1: hosted/ holds the live Code Host TCP bearer record
    # (hosted/codehost.json), and logs/iron-proxy.log{,.1} record the
    # Iron-Proxy admin token on startup; never agent-readable.
    register_protected_root(config.home / "hosted")
    register_protected_root(config.home / "logs" / "iron-proxy.log")
    register_protected_root(config.home / "logs" / "iron-proxy.log.1")
    # C13-C5: raw shell logs, terminal scrollback/state, and trash (carried
    # Claude conversations & set-aside files) are never agent-readable even
    # when readable_folders includes config.home.
    register_protected_root(config.home / "shell-logs")
    register_protected_root(config.home / "terminals-scrollback")
    register_protected_root(config.home / "terminals.json")
    register_protected_root(config.home / "trash")
    # C15-C4: filesearch cache holds plaintext extracted text from previously
    # searched documents, phone/ and phone_secure_address.json hold paired
    # phone credentials/registry, and <home>/token.txt may hold the bearer token.
    register_protected_root(config.home / "filesearch_cache.db")
    register_protected_root(config.home / "filesearch_cache.db-wal")
    register_protected_root(config.home / "filesearch_cache.db-shm")
    register_protected_root(config.home / "phone")
    register_protected_root(config.home / "phone_secure_address.json")
    register_protected_root(config.home / "token.txt")
    register_protected_root(Path.home() / ".iron-proxy")
    _iron_proxy_dir_env = os.environ.get("IRON_PROXY_DATA_DIR", "").strip()
    if _iron_proxy_dir_env:
        register_protected_root(Path(_iron_proxy_dir_env).expanduser())
    # v1.499.3: the INSTALL TOKEN. The desktop keeps it in its userData
    # folder, the parent of the packaged state home (desktop/main.js
    # getOrCreateToken); whoever reads it can drive this daemon. By exact
    # file, so nothing else beside the state home is affected.
    register_protected_root(Path(config.home).parent / "token.txt")
    try:
        from .daemon.client import _token_files

        for token_file in _token_files():
            register_protected_root(token_file)
    except Exception:  # noqa: BLE001 — the line above already covers the packaged app
        pass

    # Secrets vault + LLM Connections (OAuth2/PKCE + API key) — built early so the
    # provider manager resolves live credentials and reports REAL availability.
    secrets = SecretsManager(config.home, engine)
    from .connections.probe import live_probe

    def _oauth_app(provider: str) -> dict:
        """Resolve user-registered OAuth app credentials from the vault.

        The daemon-callback redirect default applies ONLY to a user-registered
        custom app (which the user registers WITH that callback). Embedded
        public clients (e.g. Claude Code's) only accept their OWN registered
        redirects — sending the daemon's localhost callback gets a hard
        "Redirect URI ... is not supported by client" — so with no custom
        client id the redirect is left empty and the registry falls back to
        ``spec.oauth_redirect_uri``.
        """
        client_id = secrets.get(f"{provider}_oauth_client_id")
        redirect = secrets.get(f"{provider}_oauth_redirect_uri") or (
            f"http://localhost:8787/oauth/{provider}/callback" if client_id else ""
        )
        return {
            "client_id": client_id,
            "client_secret": secrets.get(f"{provider}_oauth_client_secret"),
            "redirect_uri": redirect,
        }

    from .core.http import client as _pooled_http_client

    connections = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _pooled_http_client(timeout=30),
        # Real network reachability for the Connections "Test" button so a bad key
        # is caught at Test, not silently at first session.
        prober=live_probe,
        oauth_app=_oauth_app,
    )
    # One-time migration: Anthropic/OpenAI are now API-key-only, with the
    # subscription inherited from the `claude`/`codex` CLI. Purge any account
    # OAuth token this app minted under the retired in-app login flow so it can
    # never reach the raw API. Idempotent; safe every boot.
    try:
        connections.purge_app_minted_oauth()
    except Exception:  # noqa: BLE001 — migration must never block boot
        pass

    def _grok_cli_available() -> bool:
        """True when the local Grok CLI is installed AND has a valid on-disk
        account session. Cheap (reads two small JSON files under ~/.grok) and
        never raises, so it's safe on the availability/health hot path."""
        try:
            from .providers.cli_detect import grok_session

            return grok_session() is not None
        except Exception:  # noqa: BLE001
            return False

    # Built BEFORE the manager: the manager's availability oracle closes over it,
    # and register_providers() runs the moment the manager exists.
    from .fleet.registry import FleetRegistry

    fleet_registry = FleetRegistry(config)
    # The gateway-key fix: THE vault read every saved endpoint's key comes
    # through (chat adapters, the sampler, detection, discovery, the seed,
    # OpenCode's proxy read, the doctor, voice) — set before anything asks.
    fleet_registry.set_secret_resolver(secrets.get)

    def _opencode_allowed() -> list[str]:
        """LOCAL OpenCode models only — never its hosted tier, never a paid
        passthrough alias sitting behind a local-looking proxy. The proxy's
        routing table is read with the saved key of the endpoint that IS that
        server (the gateway-key fix: ``FleetRegistry.headers_for_url``)."""
        from .providers.opencode import allowed_models

        return allowed_models(config, headers_for=fleet_registry.headers_for_url)

    providers = ProviderManager(
        default_model=config.default_model,
        credential_resolver=connections.credential,
        # Presence-only availability check — never triggers a (blocking) OAuth
        # token refresh on the event loop from /health, routing, or onboarding.
        presence_resolver=connections.has_credential,
        # Local OpenAI-compatible (Ollama) endpoint — "network optional" local LLM.
        ollama_base_url=config.ollama_base_url,
        ollama_model=config.ollama_model,
        # Custom OpenAI-compatible endpoint (Ollama Cloud / LM Studio / vLLM...).
        custom_base_url=config.custom_base_url,
        custom_model=config.custom_model,
        # Locally-installed Grok CLI: live on-disk session probe (binary present
        # + a valid ~/.grok account session). Injected here so the manager stays
        # hermetic in unit tests; in the real app grok-cli lights up the moment
        # the CLI is installed + logged in, no restart.
        grok_cli_available=_grok_cli_available,
        # Inherit the logged-in `claude`/`codex` CLI login when Claude/OpenAI is
        # requested without an API key (the sanctioned subscription path). The
        # raw API-key path is unaffected.
        inherit_cli_logins=True,
        # Local fleet: availability for the runtime-registered fleet-* providers
        # comes from the sampler's CACHED last-known reachability (never a live
        # probe — this is called per provider per request).
        dynamic_available=lambda name: fleet_registry.reachable(name),
        # v1.362.0: where a model PROXY sends each name, from its own routing
        # table (read in the background by the fleet sampler; a cached read).
        upstream_place=lambda name, model: fleet_registry.route_place(name, model),
        # OpenCode is offered LOCAL-ONLY: it can also reach hosted/paid models,
        # and the user asked for their own hardware only. See providers/opencode.
        opencode_allowed=lambda: _opencode_allowed(),
        # Capability envelope (v1.201.0): measured profiles live under
        # <home>/envelopes; cloud/CLI/mock providers are trusted by
        # construction and never touch this store.
        envelope_home=config.home,
    )
    # v1.230.0 (U5): the Connections status reads the SAME inheritance answer
    # the router/health use, so a keyless Anthropic served through the
    # logged-in `claude` CLI shows "Inherited from claude-cli", not
    # "Not connected" beside an `available: true`.
    connections.inherited_from = providers.inherited_from

    # v1.354.0 (G47): the model-server card reads "Connected" when a KEYLESS
    # server on it answers — the router's own answer, never a second truth.
    # The slot itself (custom_base_url / ollama_base_url) is exactly
    # ``providers.available(slot)`` (what /health says). The custom card also
    # lists every endpoint the user saved there (each its own "fleet-<id>"
    # provider): a keyless one counts only once the sampler or Verify tools
    # has SEEN it answer — an unprobed node reads available by default, and a
    # mistyped address must not read "Connected" beside "could not reach".
    # Cached reads only (status() runs on every Connections read).
    def _endpoint_answers(slot: str) -> bool:
        if providers.available(slot):
            return True
        if slot != "custom":
            return False
        from .fleet.registry import provider_name as _fleet_provider

        for node in fleet_registry.routable_nodes():
            if node.source != "user" or node.api_key_name:
                continue
            if fleet_registry.reachable(_fleet_provider(node.id)) is True:
                return True
        return False

    connections.available = _endpoint_answers
    # LOCAL FLEET — the user's own inference machines. The registry derives nodes
    # from the two config endpoint slots (so it works with zero setup) plus any
    # the user added, and registers one provider per ROUTABLE node. Topology
    # children discovered behind a proxy are observability-only: they are already
    # reachable through the proxy's alias, and registering them again would show
    # the same GPU twice in every picker.
    fleet_registry.register_providers(providers, secret_resolver=secrets.get)
    # Self-tuning router (§6 phase-1), OFF by default: only when the user opts in
    # (prefer_local_when_capable) AND a local Ollama model is configured AND it has
    # demonstrably met the quality bar for a task class do we prefer it for that
    # class. `observability` is assigned below in this same scope and exists long
    # before this closure is ever invoked (at request time), so the reference is
    # safe. When the flag is off the closure returns None and routing is unchanged.
    def _local_oracle(task_class: str | None) -> tuple[str, str] | None:
        """Prefer the SMALLEST local model that has demonstrably done this class
        of work well (§6 phase-1, generalized in v1.148.0).

        THE BUG THIS FIXES: every path here was hardwired to Ollama — the
        ``ollama_base_url`` gate, the provider name, and the model. A user whose
        hardware is a fleet node (``fleet-custom``), an LM Studio/vLLM endpoint
        (``custom``), or OpenCode got ``None`` on every call, so
        ``prefer_local_when_capable`` could not fire for them no matter what they
        set. That is most local-fleet users, and it is exactly the group the
        setting exists for.

        Now: walk the local ladder smallest-first (``providers.local``) and take
        the first rung that clears the quality bar for this task class. Smallest
        first is the point — "the smallest model likely to complete the task" —
        and the bar is still evidence, not optimism: a model with fewer than
        ``local_quality_min_samples`` evaluated sessions returns None from
        ``local_quality`` and is skipped, so a fresh install changes nothing
        until the evidence exists.
        """
        if not getattr(config, "prefer_local_when_capable", False):
            return None
        bar = float(getattr(config, "local_quality_bar", 0.75))
        min_samples = int(getattr(config, "local_quality_min_samples", 3))
        try:
            from .providers.local import local_ladder

            rungs = local_ladder(providers, config)
        except Exception:  # noqa: BLE001 — routing must never break on this
            return None
        for rung in rungs:
            quality = observability.local_quality(
                rung["provider"],
                task_class=task_class,
                min_samples=min_samples,
                # Judge the model that will ACTUALLY serve, not the provider in
                # aggregate: one endpoint can serve a 14B and a 120B, and their
                # track records are not interchangeable.
                model=rung["model"] or None,
            )
            if quality is not None and quality >= bar:
                return (rung["provider"], rung["model"])
        return None

    async def _auto_route(system, messages, tools, task_class):
        """The routing model at work (§6): decide a difficulty tier for the
        request (a zero-cost heuristic first, else a cheap classifier call to the
        user's routing model) and map it to the best CONNECTED model. Returns
        ``{provider, model, tier, classifier}`` or ``None`` to let the router fall
        back. Never raises — the router treats a raised/None result as fallback."""
        from .providers import egress as _egress
        from .providers import roles as _roles
        from .providers import routing as _routing
        from .providers.adapters.base import LLMMessage

        _scope = _egress.current_scope()
        _local_only = _scope.on and not _egress.is_allowed_once(_scope, "auto")
        # Explicit opt-in role routing (`config.model_roles`): when the user
        # mapped turn roles (fast/triage -> qwen4-35b-a3b, vision -> glm-5.3-flash,
        # code/plan -> deepseek-v4.1-flash), honor them directly under Auto
        # without silent cloud failover when local_primary_policy == "refuse".
        if getattr(config, "model_roles", None):
            _def_prov = str(getattr(config, "default_provider", "") or "").strip()
            _fb_prov = _def_prov if _def_prov not in ("", "auto", "mock") else None
            _turn_role = _roles.infer_turn_role(messages, tools, task_class)
            _role_res = _roles.resolve_role(
                config,
                providers,
                _turn_role,
                fallback_provider=_fb_prov,
                fallback_model=None,
            )
            if _role_res.applied and _role_res.provider:
                if not _local_only or _egress.stays_on_this_network(
                    _role_res.provider, providers, config, str(_role_res.model or "")
                ):
                    return {
                        "provider": _role_res.provider,
                        "model": _role_res.model or "",
                        "tier": f"role:{_turn_role}",
                        "classifier": "",
                    }

        connected = _routing.connected_real_models(providers, config)
        # LOCAL ONLY (v1.332.0): under the chat's toggle Auto chooses only
        # among models that stay on this network (unless the user allowed
        # Auto itself for this message), and the classifier below runs only
        # when IT stays on this network too; otherwise the zero-cost
        # heuristic decides. The classifier is called DIRECTLY (not through
        # the router), so this is its only guard.
        if _local_only:
            connected = [
                e for e in connected
                if _egress.stays_on_this_network(
                    str(e.get("provider") or ""), providers, config, str(e.get("model") or "")
                )
            ]
        if not connected:
            return None
        # LATENCY-AWARE tie-break: among equally-cheap models for a tier, the
        # faster-observed one (router-maintained EWMA) wins. A manual
        # routing_tiers_json override still takes precedence over the derived map.
        tiers = _routing.parse_tiers_json(
            getattr(config, "routing_tiers_json", "") or ""
        ) or _routing.derive_tiers(
            connected,
            latency=_routing.LATENCY.ewma,
            # v1.148.0: with local-first on, every tier is drawn from the user's
            # own hardware and cloud is reached only by escalation. A manual
            # routing_tiers_json override above still wins — an explicit map is
            # a stronger statement than a preference.
            local_first=bool(getattr(config, "prefer_local_when_capable", False)),
        )
        if not tiers:
            return None
        classifier = _routing.parse_pm(getattr(config, "routing_model", "") or "")
        used_classifier = ""
        tier = _routing.heuristic_tier(messages, tools, task_class)
        if tier is None:
            # Ambiguous → ask the cheap routing model to classify through
            # ModelRouter.complete so circuit breakers, PROVIDER_HOLD, and
            # token/cost accounting (call_ledger) are all honoured.
            if (
                classifier
                and classifier[0] != "auto"
                and providers.available(classifier[0])
                and (
                    not _local_only
                    or _egress.stays_on_this_network(
                        classifier[0], providers, config, str(classifier[1] or "")
                    )
                )
            ):
                try:
                    from types import SimpleNamespace as _NS

                    from .eval import call_ledger as _call_ledger

                    _cls_ctx = _NS(engine=engine, session_id="router", thread_id="")
                    with _call_ledger.tool_scope("auto_route_classifier", _cls_ctx):
                        route = await router.complete(
                            provider=classifier[0],
                            model=classifier[1] or None,
                            system=_routing.CLASSIFY_SYSTEM,
                            messages=[
                                LLMMessage(
                                    role="user", content=_routing.classify_input(messages)
                                )
                            ],
                            tools=[],
                            task_class="classify",
                            pin=True,
                        )
                    tier = _routing.parse_tier(route.response.text)
                    used_classifier = _routing.format_pm(classifier)
                except Exception:  # classifier hiccup → sensible default
                    tier = "standard"
            else:
                tier = "standard"
        target = tiers.get(tier) or tiers.get("standard") or tiers.get("heavy")
        if target is None:
            return None
        return {
            "provider": target[0],
            "model": target[1] or "",
            "tier": tier,
            "classifier": used_classifier,
        }

    # Pass the default provider as a LIVE callable so a model switch in the UI
    # (PUT /settings mutates config) reaches provider-less callers — routing and
    # the motivation/improvement loops — without a daemon restart.
    router = ModelRouter(
        providers,
        lambda: config.default_provider,
        event_bus,
        local_oracle=_local_oracle,
        auto_route=_auto_route,
        # Live: an explicitly-picked provider must answer (or fail honestly)
        # while the pin is on — no substitution. Settings toggle, no restart.
        strict_pin=lambda: bool(getattr(config, "strict_model_pin", False)),
        # Live (v1.228.0): a LOCAL primary that answered with an error refuses
        # by name unless the user chose "failover" in Settings. No restart.
        local_policy=lambda: str(getattr(config, "local_primary_policy", "refuse") or "refuse"),
        # Live (v1.514.0, F2): "Send coding work to a model server" words.
        code_route=lambda: config,
    )
    registry = default_registry()

    # Phase 4: route the shell tool through the Sandbox Manager (same "shell" name).
    registry.register(SandboxedShellTool())
    # v1.364.0 (IJ harness Phase 1): the coding tools Claude Code and Codex
    # give their models (harness/parity.py records every one). Registered so
    # a caller can arm them BY NAME; no roster carries them and no chat rule
    # arms them by itself (tests/test_roster_coverage_v1178._OFF_ROSTER_BY_DESIGN).
    from .harness.git_read import git_read_tools
    from .harness.page_shot import page_tools
    from .harness.process import process_tools
    from .harness.session_tools import session_tools
    from .harness.tools import harness_tools

    # v1.367.0 (Phase 4): ask_user and exit_plan_mode, armed only by a Build
    # session's turn (harness/mode.plan_tools) — same rule, no roster.
    # v1.421.0 (Wave 1, A4): git_read — read-only git, armed ONLY for a
    # review-only helper (harness/helpers.helper_definition).
    for tool in (*harness_tools(), *process_tools(), *session_tools(), *page_tools(),
                 *git_read_tools()):
        registry.register(tool)
    # v1.90.0: disposable code execution — the agent's escape hatch when no
    # tool reliably fits (same "ask" trust tier as shell).
    # v1.95.0: every run is ALSO recorded in the Code Lab store. Execution is
    # unchanged (still disposable in the workspace) — this only keeps the
    # SOURCE, which otherwise died with the session workspace, so the user can
    # browse and re-run what agents built from the Artifacts page.
    from .tools.runcode import RunCodeTool

    code_artifacts = CodeArtifactStore(engine)

    def _code_sink(
        name, language, code, session_id, exit_code, output, purpose="", project_id=None
    ):  # noqa: ANN001
        """Persist an executed script. An EXPLICIT ``project_id`` wins
        (v1.200.0 — chat runs as session_id="chat", not a Session row, so
        inheritance can't cover it); otherwise resolves the producing session's
        project so a script written during project work is scoped to it
        (context spine). Also settles the one-line USE CASE shown on the
        gallery tile: what the agent stated, else what the code's own header
        says, else nothing (never invented)."""
        from .codelab.purpose import purpose_for

        if project_id is None and session_id:
            try:
                from .core.models import Session as _Session

                with session_scope(engine) as db:
                    parent = db.get(_Session, session_id)
                    project_id = parent.project_id if parent is not None else None
            except Exception:  # noqa: BLE001 — provenance is a nice-to-have
                project_id = None
        code_artifacts.save(
            name,
            language,
            code,
            description=purpose_for(code, language, purpose),
            session_id=session_id,
            project_id=project_id,
            exit_code=exit_code,
            output=output,
        )

    registry.register(RunCodeTool(sink=_code_sink))

    # --- Session namespace (v1.159.0) -------------------------------------
    # The answer to context flooding, from the other end. Tool output is what
    # fills a window; `_store_as` puts a result in a VARIABLE and returns a
    # receipt, and `repl` runs code against those variables in a persistent
    # subprocess. Registered here beside run_code because they are siblings:
    # run_code is a DISPOSABLE script (fresh process, nothing survives), this
    # is a LIVING namespace (state persists across steps of one session).
    #
    # Best-effort: a platform that cannot start it keeps working exactly as it
    # did, minus the optimisation.
    try:
        from .repl.session import ReplRegistry
        from .tools.repl_tool import ReplTool

        repl_registry = ReplRegistry()
        registry.register(ReplTool(repl_registry))
        registry.attach_repl(repl_registry)
        # v1.470.0: `tool_script` — one script that calls the turn's read-only
        # tools itself, in the registry's ISOLATED worker (tools/tool_script).
        from .tools.tool_script import ToolScriptTool

        registry.register(ToolScriptTool(repl_registry, registry))
    except Exception:  # noqa: BLE001 — never let an optimisation break boot
        repl_registry = None
    # v1.473.0: `apply_changes` — many file changes after ONE approval, each
    # through the registry's own gate with its own Undo (tools/apply_changes).
    try:
        from .tools.apply_changes import ApplyChangesTool

        registry.register(ApplyChangesTool(registry))
    except Exception:  # noqa: BLE001 — a missing batch tool must not stop boot
        _log.debug("apply_changes not registered", exc_info=True)

    # v1.97.0: close the loop — agents can now FIND and REUSE what they already
    # wrote instead of re-deriving it. search/load are read-only ("allow");
    # code_run executes saved code and stays gated like run_code/shell.
    from .codelab.tools import code_tools

    for tool in code_tools(code_artifacts, config.codelab_dir):
        registry.register(tool)

    # The SHARED embedder is chosen ONCE here and reused across every semantic
    # surface — layered memory (below), file search, and ltm — so they all rank
    # against the SAME vectors: a real local model (Ollama) when reachable, else
    # the deterministic offline MockEmbedder, wrapped in the persistent embedding
    # cache (engine) so re-indexing is incremental and survives restarts (§22).
    # Next leaps 16-a: built once as a SWITCHABLE embedder over the search
    # model the owner chose (memory/meaning.py), so turning search by meaning
    # on, off or to another model takes effect for every consumer at once.
    from .memory.meaning import boot_embedder

    embedder = boot_embedder(config, engine)

    # C6-B6: wire proxy upstream-locality checking onto the shared embedder
    # (and any base switched into it later) so Local-only embeddings cannot
    # travel through a local LiteLLM proxy to a cloud upstream. Matches
    # normalized (loopback/host, effective_port) and queries routes_for(node.id)
    # directly so user-added and non-routable fleet proxy nodes are covered too.
    def _embedder_upstream_place(base_url: str, model: str) -> str | None:
        from .providers.egress import endpoint_host_port

        try:
            want_key = endpoint_host_port(base_url)
        except Exception:  # noqa: BLE001 — fail closed
            return "cloud"
        if want_key is None:
            return None
        saw_local = False
        try:
            nodes = fleet_registry.nodes()
        except Exception:  # noqa: BLE001 — fail closed
            return "cloud"
        for node in nodes:
            try:
                node_key = endpoint_host_port(getattr(node, "base_url", ""))
                if node_key is None or node_key != want_key:
                    continue
                table = fleet_registry.routes_for(node.id)
                if table is None:
                    continue
                place = table.place(model)
                if place == "cloud":
                    return "cloud"
                if place == "local":
                    saw_local = True
            except Exception:  # noqa: BLE001 — fail closed
                return "cloud"
        return "local" if saw_local else None

    _set_embedder_upstream = getattr(embedder, "set_upstream_place", None)
    if callable(_set_embedder_upstream):
        _set_embedder_upstream(_embedder_upstream_place)

    # Phase 5: layered memory + retrieval, exposed as tools. Pass the shared
    # embedder so working-memory semantic search uses real vectors too.
    memory = MemoryLayers(engine, embedder=embedder, config=config)
    for tool in memory_tools(memory):
        registry.register(tool)

    # Phase 11: skills framework — builtin + user + external Claude/Codex skills
    # (recursively discovered) + any user-configured extra paths, exposed as the
    # search/load tools (which read the registry live, so more skills = richer
    # results, not more tools) + skill_create (v1.90.0: the agent KEEPS a
    # proven solution as a durable skill; config gives it the home + rescan).
    skills = SkillRegistry().repopulate(
        config.home, getattr(config, "extra_skill_paths", None)
    )
    for tool in skill_tools(skills, config):
        registry.register(tool)

    # Phase 8a / 9: artifact store, evaluation + observability.
    artifacts = ArtifactStore(config.artifacts_dir, engine)

    def _announce_artifact(artifact, session_id=None):  # noqa: ANN001
        """Publish ``artifact.generated`` for every save — the dashboard's event
        stream has listened for this type since day one, but nothing emitted it.
        Saves happen on the loop, in to_thread workers, and in the CLI (no loop);
        mirror the scheduler's pattern for each case."""
        coro = event_bus.publish(
            "artifact.generated",
            {
                "name": artifact.name,
                "version": artifact.version,
                "kind": artifact.kind,
                "path": str(artifact.path),
                "size": artifact.size,
            },
            session_id=session_id,
        )
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:  # off-loop (worker thread / CLI): run to completion
            asyncio.run(coro)

    artifacts.on_save = _announce_artifact
    evaluator = Evaluator(engine)
    observability = Observability(engine)

    # Computer use (safety best practices) — OFF by default. Built either way so
    # status/approvals are available, but a real (Playwright) browser is only
    # constructed when the user explicitly enables it; reads stay gated on policy.
    cu_policy = ComputerUsePolicy.from_config(getattr(config, "computer_use", None))
    cu_browser = PlaywrightBrowser() if cu_policy.enabled else FakeBrowser({})
    computeruse = CUContext(
        cu_policy,
        cu_browser,
        ApprovalQueue(engine),
        trace=TraceRecorder(artifacts=artifacts),
        # Vision for `web_look`: screenshots go to whichever vision-capable
        # model is connected, via the router (lazy so tests can swap it).
        router_resolver=lambda: router,
    )
    for tool in computeruse_tools(computeruse):
        registry.register(tool)

    # YOUR BROWSER (v1.235.0) — the user's own logged-in Chrome/Edge, reached
    # through the browser add-on. Built unconditionally so the Your browser card,
    # /health and the doctor can tell the truth about a browser that is not
    # connected; the CAPABILITY is gated by config.browser_access, which ships
    # `off` and is read LIVE on every call (a PUT /settings must take effect at
    # once, and its `off` case drops the socket via the browser re-arm hook).
    # The policy and approval queue are SHARED with computer use on purpose:
    # decision D01 says reuse those primitives rather than grow a second,
    # competing browser policy engine that could disagree with the first.
    browser = BrowserRuntime(
        backend=ExtensionBackend(event_bus=event_bus),
        config=config,
        pairing=PairingStore(engine),
        # The last page snapshot per tab (v1.236.0), bounded. It is what makes an
        # element id mean something: a snapshot the page has since replaced must be
        # REFUSED as stale rather than acted on, and the transport invalidates this
        # cache on navigation because only the socket hears that event.
        snapshots=SnapshotCache(),
        policy=cu_policy,
        approvals=computeruse.approvals,
        artifacts=artifacts,
        router_resolver=lambda: router,
        event_bus=event_bus,
    )
    # 07-a: the JARVIS BROWSER. Built always (the card reads it), started
    # only when a task needs it, closed after a few idle minutes; gated by
    # ``jarvis_browser_access`` (off by default) and by its own site rows.
    from .browser.jarvis_sites import JarvisSites
    from .browser.managed_backend import ManagedBackend

    jarvis_browser = BrowserRuntime(
        backend=ManagedBackend(home=config.home),
        config=config,
        snapshots=SnapshotCache(),
        policy=cu_policy,
        approvals=computeruse.approvals,
        artifacts=artifacts,
        router_resolver=lambda: router,
        event_bus=event_bus,
        name="jarvis",
        access_setting="jarvis_browser_access",
        sites=JarvisSites(engine),
    )
    # 07-b: its downloads reach the same verified list as Your browser's.
    jarvis_browser.backend.event_bus = event_bus
    for tool in browser_tools(browser, jarvis=jarvis_browser):
        registry.register(tool)
    # 07-b: a recorded task, run in the Jarvis browser by code (its schedule's
    # door, ``browser/replay.fire``); never in Your browser.
    from .browser.replay_tool import BrowserReplayTool

    registry.register(BrowserReplayTool(jarvis_browser, skills=skills))
    from .browser.jarvis_tools import jarvis_browser_tools

    for tool in jarvis_browser_tools(jarvis_browser):
        registry.register(tool)
    # Next leaps 35-a: reading other programs' windows on this PC, per program
    # (desktop/): one short-lived child per question, never in the daemon.
    from .desktop.programs import DesktopPrograms
    from .desktop.tools import desktop_tools

    desktop_programs = DesktopPrograms(engine)
    for tool in desktop_tools(desktop_programs, event_bus):
        registry.register(tool)
    # Next leaps 35-b: and acting there (press, type, choose, a key), each on
    # what a look in the same reply read, in a child of its own; Stop
    # (POST /desktop/stop) ends it at once.
    from .desktop.acting import acting_tools

    for tool in acting_tools(desktop_programs, event_bus, config=config, artifacts=artifacts):
        registry.register(tool)
    # Next leaps 35-c: what Jarvis did there, saved from its chat as a task
    # (desktop/recording), and that task run by a schedule with nobody there
    # (desktop/replay: its schedule's door only, through the four above).
    from .desktop.recording import DesktopSaveTaskTool
    from .desktop.replay_tool import DesktopReplayTool

    registry.register(DesktopSaveTaskTool(config.home))
    registry.register(DesktopReplayTool(
        home=config.home, programs=desktop_programs, registry=registry, artifacts=artifacts,
    ))
    # v1.444.0: the browser's downloads, REMEMBERED (on disk, bounded) from the
    # verified ``browser.download_completed`` events, so a later turn can list
    # them and download_manage can rename / move / copy one; only a file this
    # list names (browser/downloads.py, tools/download_tools.py).
    from .browser.downloads import DownloadLedger, handler_for
    from .tools.download_tools import download_tools

    download_ledger = DownloadLedger(config.home)
    # GET /browser/downloads reads it through the runtime it belongs beside.
    browser.downloads = download_ledger
    event_bus.add_handler(handler_for(download_ledger))
    for tool in download_tools(download_ledger):
        registry.register(tool)

    # Terminals: multiple live shell sessions the dashboard can attach to. The
    # snapshot file lets them survive a daemon restart / app update — on boot the
    # panes come back (same id + cwd + prior scrollback, fresh shell).
    # OUTWARD MCP (v1.238.0). `pane_tokens` is the manager's OWN store, taken by
    # reference: the manager revokes at the three chokepoints (kill, purge_dead,
    # kill_all) and /mcp resolves against the very same object, so a closed pane's
    # credential is dead for the harness at the moment the pane dies. Building a
    # second store here would leave /mcp authorising tokens nothing revokes.
    #
    # THE SESSION REGISTRY IS BUILT FIRST AND HANDED IN, for exactly the same
    # reason. It used to be built AFTER the manager and only put on `Platform`,
    # so `terminals.mcp_sessions` was `None` in the real app and all three
    # "CHOKEPOINT" blocks in `TerminalManager` were dead code in production —
    # while a unit test injected a registry the app never injected and passed.
    # One store, reachable from both places, or a closed pane leaves live
    # sessions behind.
    from .mcpserver.session import McpSessionRegistry

    mcp_sessions = McpSessionRegistry()

    # THE HARNESS PATH IS WIRED HERE OR IT DOES NOT EXIST (v1.238.0). Shipping
    # `terminals/recipes.py` without these two arguments shipped the mechanism
    # and not the feature (the v1.218.0 lesson): `_prepare_recipe` minted a
    # capability token, exported no address for it, and never called a recipe,
    # so a `recipe=` pane got a credential and nowhere to send it and no
    # `.mcp.json` was ever written.
    mcp_url = own_mcp_url()
    terminals = TerminalManager(
        state_path=config.home / "terminals.json",
        mcp_sessions=mcp_sessions,
        mcp_url=mcp_url,
        recipe_preparer=build_recipe_preparer(mcp_url),
    )

    # THE BUILD CANVAS IS ADDRESSABLE (v1.217.0). Agents can see which panes
    # exist and what each one is doing, read one, open a sibling, type into it,
    # and wait for it to settle. The manager is injected because ToolContext
    # deliberately carries no platform handle (the ReplTool pattern).
    #
    # REGISTERED HERE, not with the other tools further up: `terminals` is
    # constructed on the line above, and the earlier block ran before it
    # existed — the tools would have been handed None and reported the Build
    # module missing on a machine that has it.
    #
    # Best-effort like the REPL: a build without a terminal manager keeps
    # working, minus these five tools, rather than failing to boot.
    try:
        from .tools.pane_tools import PANE_TOOLS

        for _cls in PANE_TOOLS:
            registry.register(_cls(terminals))
    except Exception:  # noqa: BLE001 — never let a surface break boot
        pass


    # --- Robust feature set ----------------------------------------------

    # Secrets vault (built above) — expose its agent tools.
    for tool in secret_tools(secrets):
        registry.register(tool)

    # Integrations framework + built-in generic/mock integrations.
    integrations = IntegrationRegistry(engine)
    register_builtins(integrations)
    # Re-register user-added REST integrations so they survive restart (their
    # config + enabled state live in the IntegrationRecord table already).
    from .integrations.base import IntegrationSpec as _IntgSpec
    from .integrations.builtin import REST_SPEC as _REST_SPEC
    from .integrations.builtin import RestApiIntegration as _RestIntg

    for custom in config.custom_integrations or []:
        cid = str(custom.get("id") or "").strip()
        if not cid or integrations.get_spec(cid) is not None:
            continue
        integrations.register(
            _IntgSpec(
                id=cid,
                kind="rest",
                display_name=str(custom.get("name") or cid),
                description=str(custom.get("description") or ""),
                required_secrets=[],
                config_schema=_REST_SPEC.config_schema,
            ),
            lambda cfg, resolver: _RestIntg(cfg, resolver),
        )
    for tool in integration_tools(integrations, secrets.get):
        registry.register(tool)

    # File search across configured roots, sharing the SAME embedder built above
    # so filesearch + ltm + layered memory all rank against identical vectors.
    # v1.445.0: the folders are the USER's, read live (filesearch/defaults.py):
    # name/content search = the chat files folder + every active project's
    # folder + the folders added on the File Search page; "By meaning" (which
    # the memory fabric asks on every turn) = only the added ones. Never the
    # app's own data folder — the old ``or [config.project_root]`` default IS
    # that folder in a packaged run.
    from .filesearch.defaults import FolderPlan

    search_plan = FolderPlan(config, engine)
    filesearch = FileSearchService(
        search_plan.search, embedder=embedder, meaning_roots=search_plan.meaning
    )
    for tool in filesearch_tools(filesearch):
        registry.register(tool)

    # Communication channels + Notifier (auto-alerts on selected events). The
    # inbound (receive) leg is wired in the daemon lifespan; build the channels
    # with a GET transport too so the poller can long-poll them.
    notifier = build_notifier(
        getattr(config, "comm", None),
        secret_resolver=secrets.get,
        http_post=httpx_post,
        http_get=httpx_get,
        http_get_bytes=httpx_get_bytes,  # 10-a: files from the phone
        http_post_file=httpx_post_file,  # 10-b: files back to the phone
    )
    # v1.502.0 (north-star 2.6): the database the Local only reading uses for
    # an event the bus did not stamp (the session row, the saved chat), set
    # HERE so every platform has it, not only one built by ``create_app``.
    notifier.engine = engine
    for tool in notify_tools(notifier):
        registry.register(tool)
    event_bus.add_handler(notifier.on_event)

    # Webhooks: inbound dispatch + outbound delivery on matching events.
    # DC-P0-1: reuse a per-platform pooled httpx.Client on core.http.ssl_context()
    # created lazily on first delivery (closed with outbound_webhooks.close() —
    # zero eager httpx.Client at boot and zero module-level platform refs).
    _webhook_http_lock = threading.Lock()

    def _get_webhook_http():
        client = outbound_webhooks._owned_http
        if client is not None and not getattr(client, "is_closed", False):
            return client
        with _webhook_http_lock:
            client = outbound_webhooks._owned_http
            if client is None or getattr(client, "is_closed", False):
                client = _pooled_http_client(
                    timeout=httpx.Timeout(10.0, connect=2.0),
                    limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
                    trust_env=False,
                    follow_redirects=False,
                )
                outbound_webhooks._owned_http = client
            return client

    def _outbound_webhook_post(url: str, payload: dict, headers: dict):
        from .webhooks.security import canonical_bytes

        merged = {**dict(headers or {}), "Content-Type": "application/json"}
        return _get_webhook_http().post(url, content=canonical_bytes(payload), headers=merged)

    inbound_webhooks = InboundWebhooks(engine, secret_resolver=secrets.get)
    outbound_webhooks = OutboundWebhooks(
        engine,
        http_post=_outbound_webhook_post,
        # SSRF defense: outbound targets resolving to private/loopback/metadata
        # addresses are refused unless explicitly opted in (local dev/testing).
        allow_internal=os.environ.get("IRONJARVIS_WEBHOOK_ALLOW_INTERNAL", "").strip().lower()
        in {"1", "true", "yes", "on"},
        # Resolve signing/verify secrets from the vault at use-time so they
        # survive a daemon restart (the in-memory cache does not).
        secret_resolver=secrets.get,
    )
    outbound_webhooks._ensure_http = _get_webhook_http
    # v1.311.0: read the subscription index ONCE here, so the first event of
    # the daemon's life does not pay for it (and an install with no outbound
    # webhook never queries the table again until a row is written).
    outbound_webhooks.warm()
    event_bus.add_handler(outbound_webhooks.on_event)

    # Long-term memory: built-in markdown brain + optional Obsidian / Notion.
    ltm = LongTermMemory()
    ltm.register(MarkdownBrainConnector(config.home / "brain", embedder=embedder))
    if getattr(config, "obsidian_vault", None):
        ltm.register(ObsidianConnector(Path(config.obsidian_vault), embedder=embedder))
    if secrets.get("notion_token") and getattr(config, "notion_database_id", None):
        ltm.register(
            NotionConnector(
                config.notion_database_id,
                token_resolver=lambda: secrets.get("notion_token"),
                http=_pooled_http_client(timeout=30),
            )
        )
    # User-configured custom LTM sources (markdown dirs / Notion DBs / cloud
    # drives / offsite RAG), persisted. Cloud drives resolve their OAuth token
    # through the Connections registry (auto-refreshing) and rank downloaded
    # files with the SAME shared embedder used by file-search + Total Recall.
    load_custom_sources(
        ltm,
        engine,
        secret_resolver=secrets.get,
        http_factory=lambda: _pooled_http_client(timeout=30),
        credential_resolver=connections.credential,
        embedder=embedder,
    )
    for tool in ltm_tools(ltm):
        registry.register(tool)

    # Memory housekeeping (v1.143.0): the ONE way an agent can FILE a
    # suggest-only cleanup proposal. Registered here, right after ltm_tools,
    # because it is the SUGGEST half of the same pair — ltm_append adds memory
    # directly (append-only, undoable), memory_propose queues everything that
    # would change or remove a note the user already has. Without this
    # registration the steward's whole review queue is unreachable from an
    # agent session and can only ever be filled by a test.
    from .memory.proposal_tools import memory_proposal_tools
    from .memory.proposals import MemoryProposalStore

    for tool in memory_proposal_tools(
        MemoryProposalStore(engine, ltm=ltm, home=config.home)
    ):
        registry.register(tool)

    # The ``recall`` tool is registered further down, once the learning engine
    # exists — it federates EVERY store through the Memory Fabric, not just
    # files + long-term memory (see the MemoryFabric build after LearningEngine).

    # Documents: read/write PDF, Word, Excel, PowerPoint, CSV, Markdown, text
    # (+ markdown-aware RICH creation and cross-format conversion).
    for tool in document_tools(router_resolver=lambda: router):
        registry.register(tool)
    # read_file's office/binary redirect reads documents too, so it needs the
    # same OCR reach (v1.174.0). It is built in default_registry() BEFORE the
    # router exists, so re-register it here with the resolver — otherwise an
    # agent that opens a scanned PDF with read_file gets silence while
    # read_document transcribes the same file, which is exactly the
    # which-tool-did-you-happen-to-pick lottery this wave removes.
    from .tools.builtins import ReadFileTool

    registry.register(ReadFileTool(router_resolver=lambda: router))

    # Images: view_image gives any agent EYES (vision via the router — works
    # with whichever vision-capable model is connected), plus convert/resize/
    # info via Pillow. The router resolver is lazy so tests can swap it.
    from .tools.images import image_tools

    for tool in image_tools(lambda: router):
        registry.register(tool)

    # Web search: keyless DuckDuckGo by default; Brave if a key is in the vault.
    for tool in web_search_tools(secret_resolver=secrets.get):
        registry.register(tool)

    # Web fetch: read one result page so answers ground in content, not snippets.
    for tool in web_fetch_tools():
        registry.register(tool)

    # Pixio: generative media (image/video/audio) — the creative arm. Key from
    # the vault secret 'pixio' (or env PIXIO_API_KEY); the pixio-skill in the
    # skill library teaches agents the workflow. Tools are safe no-ops without
    # a key (a clear "not configured" error, never a crash).
    from .tools.pixio import pixio_tools

    def _creative_sink(name, blob, filename, kind, session_id=None, project_id=None):  # noqa: ANN001
        """Every generation lands DURABLY in the Creative gallery (artifacts) —
        the workspace copy dies with the session. save() fires artifact.generated,
        so the gallery updates live. v1.200.0: an explicit ``project_id`` is
        forwarded so chat/Studio generations reach the project's Media view —
        chat runs as session_id="chat" (not a Session row), so the store's
        session inheritance can never scope those on its own."""
        artifacts.save(
            name,
            blob,
            kind=kind,
            filename=filename,
            session_id=session_id,
            project_id=project_id,
        )

    for tool in pixio_tools(
        key_resolver=lambda: secrets.get("pixio") or os.environ.get("PIXIO_API_KEY"),
        artifact_sink=_creative_sink,
    ):
        registry.register(tool)

    # External MCP servers (Gmail/Drive/GitHub/...) as native tools. Empty
    # config (the default) is a safe no-op; an unreachable server is skipped.
    # Registered with mcp=True so the ``mcp:*`` allowlist sentinel reaches them
    # from the agent loop AND so they survive a restart identically to how they
    # were live-loaded when first added (previously boot-loaded MCP tools were
    # registered plain — invisible to every agent's tool loadout).
    # `home=` (v1.299.0): the pack manifest diff applies AT registration; the
    # post-assembly `quarantine_registered` pass below stays as the backstop.
    #
    # `defer_mcp` (v1.311.0) — ONLY the daemon passes it. The handshakes
    # (`npx -y …` resolves against the npm registry on every launch) were the
    # whole of a 13.5 s "platform" boot phase on the user's install, so the
    # daemon marks each pack "starting" here and its lifespan loads them
    # (`start_deferred_mcp` / `finish_deferred_mcp`) while the server already
    # answers /health. Every OTHER
    # caller — the ~40 CLI entrypoints in daemon/cli.py, which have no
    # lifespan — keeps the synchronous contract: the pack's tools are in the
    # registry when this function returns (CLAUDE.md: "before deferring a boot
    # step into the daemon lifespan, ask who builds a platform WITHOUT one").
    # v1.342.0 (lane C): plain-text env secrets in config.mcp_servers move to the
    # vault ONCE before any pack is launched (names logged, never values).
    from .mcp.secrets import migrate_mcp_env_secrets as _migrate_mcp_env_secrets

    _migrate_mcp_env_secrets(config=config, secrets=secrets)
    # v1.350.1: a package name the app's own catalog shipped wrong
    # (server-sequentialthinking -> server-sequential-thinking) is repaired in
    # installed packs before any of them launches.
    from .mcp.package_fixes import repair_known_package_names as _repair_pack_names

    _repair_pack_names(config=config)
    _mcp_configs = [s for s in (getattr(config, "mcp_servers", None) or []) if isinstance(s, dict)]
    # v1.577.0: each app's own settings (pins, who asks, trust, resource
    # limits) are read LIVE from the saved rows, so a change needs no restart.
    from .mcp import policy as _mcp_policy

    _mcp_policy.bind(lambda _c=config: getattr(_c, "mcp_servers", None) or [])
    _mcp_deferred: list[dict] = []
    if defer_mcp and _mcp_configs:
        from .mcp.tools import mark_starting as _mcp_mark_starting

        _mcp_mark_starting(_mcp_configs)
        _mcp_deferred = list(_mcp_configs)
    else:
        for tool in mcp_tools(
            getattr(config, "mcp_servers", None), secret_resolver=secrets.get, home=config.home
        ):
            registry.register(tool, mcp=True)

    # Self-correcting learning loop: feedback + reflections become lessons that
    # get injected into every future agent prompt (gets better each interaction).
    learning = LearningEngine(engine)
    for tool in learning_tools(learning):
        registry.register(tool)

    # Calm UI redesign S3/S4: chat's settings tools, generated from the one
    # settings schema. They reach `platform.config_writer`, which the daemon
    # attaches (a CLI-built platform has none, and the tools say so).
    from .settings.tools import config_tools

    _config_tools_platform: list = []
    for tool in config_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # Calm UI redesign S5: the user's RECORDS from chat (schedules, workflows,
    # channels, apps), each change with a ledger row and an Undo.
    from .settings.records import record_tools

    for tool in record_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # v1.344.0 ("Jarvis looks after itself"): the self-care tools — app_health,
    # pack_status, run_doctor read the app's own health; pack_restart and
    # provider_rescan are the Tools-page Retry and the Connections-page
    # Re-detect (ask tier, denied under low trust). They read the daemon's
    # deps through `platform.config_writer.d` once the daemon attaches it.
    from .tools.selfcare import selfcare_tools

    for tool in selfcare_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # MEDIA IN CHAT (v1.346.0): ``generate_media`` makes an image/video/audio/
    # music on the service the user chose. It reads ``platform.media`` (the
    # registry, attached below) and ``platform.media_jobs`` lazily — both are
    # built after the tool registry — and quotes the price before any spend.
    from .tools.media_tool import media_tools

    for tool in media_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # BRAIN PROFILES (v1.406.0): brain_search / brain_read / brain_save /
    # brain_change — the normalized tools over the active Brain Profile's
    # primary memory base. They read the platform lazily (ltm, engine,
    # config), so they register here with the other platform-reading tools.
    from .brain.tools import brain_tools

    for tool in brain_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # HAND OFF (v1.474.0): a Build › Code session's coding tool starts another
    # coding tool on a piece of its work. Served ONLY over that session's MCP
    # link while its "Hand off" box is ticked (mcpserver CAPABILITY_TOOLS);
    # on no roster and never armed in chat.
    from .hosted.handoff import handoff_tools

    for tool in handoff_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # CONNECTED APPS (v1.528.0): chat_record / work_search. Served ONLY over
    # the connector to an app the owner connected (Claude desktop, Codex:
    # mcpserver/apps.py), through its one box ("record"); on no roster and
    # never armed in chat.
    from .workmap.connector_tools import connector_tools

    for tool in connector_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # OTHER APPS HAND JARVIS WORK (next leaps 44-a): jarvis_task_start /
    # _check / _stop. Served ONLY over the connector, through an app's "work"
    # box, while the owner's switch for that app is on; on no roster and
    # never armed in chat.
    from .mcpserver.app_work import app_work_tools

    for tool in app_work_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # ASK THE RECORD (v1.547.0, next leaps 13-a): ``work_history``, the
    # owner's own turns asking Iron Jarvis's record of earlier work, in chat
    # (auto-armed) and from agents (``_KNOWLEDGE_TOOLS``). Behind the TURN's
    # client wall; never served to another app (no MCP box names it).
    from .workmap.tools import work_history_tools

    for tool in work_history_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # OPEN ITEMS (next leaps 04-b): a folder's open item closed or reopened
    # from chat, at the owner's own words (armed by
    # ``chat_turn.settings_ask_tools``); on no agent roster.
    from .workmap.open_item_tools import open_item_tools

    for tool in open_item_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # WHAT IS FILLING THIS CHAT (the intelligence plan, release 6):
    # ``chat_fullness`` answers "why is this chat getting full?" from the
    # chat's own record of what each reply was sent (sizes, never the text),
    # for the chat it is asked in only. Read-only; chat arms it by its words
    # (``autoselect``) and the lookup finds it.
    from .tools.chat_fullness import filling_tools

    for tool in filling_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # LONG RESULTS ARE KEPT WHOLE (the intelligence plan, release 8):
    # ``kept_result_read`` reads a part of a result a lane shortened and kept
    # for the chat, run or coding session it is asked in (``tools/
    # kept_results``). Read-only. No words and no lookup arm it: it joins a
    # turn only when that turn's own result was kept.
    from .tools.kept_results import kept_result_tools

    for tool in kept_result_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # WHAT IRON JARVIS CHECKED (the intelligence plan, release 5):
    # ``checks_list`` answers "what did you check?" from the one record of
    # checks, for the chat it is asked in only. Read-only; chat arms it by
    # its words (``autoselect``) and the lookup finds it.
    from .checks.tool import checks_tools

    for tool in checks_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # THE LOOKUP (capability search plan, Phase 1): ``find_capability`` lets
    # the model ask what Iron Jarvis can do, in its own words, and answers
    # from one index of every built-in tool, setting, page step and "not
    # offered" line. Read-only; armed in chat only while the
    # ``capability_search`` setting is on (off by default in Phase 1).
    from .capability_search.tool import capability_tools

    for tool in capability_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # v1.577.0: ``app_tools_find`` searches the tools of the apps already in
    # a reply and brings what it finds into it (``mcp/reach``). Read-only;
    # armed by the lanes only while an app in the reply has tools it lacks.
    from .mcp.reach import finder_tool as _app_finder_tool

    registry.register(_app_finder_tool(registry))
    # v1.506.0 (north-star plan 6.2): the Improvements page's suggestions from
    # chat — suggestion_list (reads) and suggestion_answer (asks; answers one
    # item through its own route). They read the daemon's deps through
    # `platform.config_writer.d` once the daemon attaches it. 18-a:
    # change_results (reads the results of accepted changes, improve/results).
    from .inbox.tools import suggestion_tools

    for tool in suggestion_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)
    # 17-b: night_review_run (a card every time: the night's review now,
    # under its own budget), reaching the daemon the same way.
    from .improve.tools import night_review_tools

    for tool in night_review_tools(_LazyPlatform(_config_tools_platform)):
        registry.register(tool)

    # Memory Fabric: ONE federated recall over every store (files, notes, memory
    # graph, project knowledge, lessons, past sessions), sharing the same
    # embedder. Powers the ``recall`` tool below AND the auto-grounding folded
    # into chat + agent runs — so every surface remembers everything at once.
    fabric = MemoryFabric(
        filesearch=filesearch,
        ltm=ltm,
        memory=memory,
        learning=learning,
        embedder=embedder,
        engine=engine,
    )
    for tool in recall_tools(fabric):
        registry.register(tool)

    # History search (v1.142.0): the FTS5 index over every conversation. ONE
    # instance per ENGINE for the whole process, obtained from the CANONICAL
    # accessor ``core.db.search_index`` — never ``SearchIndex(engine)`` here.
    #
    # That accessor is not a stylistic preference, it is the only thing that
    # makes the index's internal write lock mean anything. The five write seams
    # (chat save/delete, comm append, round append, orchestrator post-run,
    # prune_events) and the memory fabric all reach the index through
    # ``core.db.search_index(engine)``; a second instance built here would carry
    # its OWN ``threading.RLock``, so the daemon's backfill loop and a chat
    # autosave could each believe they were serialized while actually racing —
    # two half-open delete-then-insert transactions on the same thread's docs,
    # resolved by SQLite's busy_timeout and a silently dropped index write.
    # One instance, one lock, one capability probe. Pinned by
    # ``tests/test_history_search.py::test_one_shared_index_serves_tool_route_and_seams``.
    #
    # available() is called RIGHT HERE, at build time, on purpose: the first
    # call is the probe (a query, and on a fresh DB a CREATE VIRTUAL TABLE), and
    # the first caller would otherwise pay for it — possibly from inside another
    # subsystem's open write transaction (Pair S2 syncs inside its own
    # session_scope). Warming it here keeps the probe off every hot path.
    search_index: "SearchIndex | None" = shared_search_index(engine)
    if search_index is not None:
        search_index.available()
        for tool in history_search_tools(search_index, embedder):
            registry.register(tool)

    # MCP auto-approve: a server the user explicitly marked trusted lets the
    # headless daemon run its tools without an interactive prompt, so autonomous
    # agents (and the Reflex Loop) can actually USE it — not just chat, which
    # already approves-by-arming. Opt-in per server, default off. Coarse by
    # design: mcp_call is one shared perm key, so trusting any server trusts
    # every connected MCP tool (applied at boot; add a server then restart).
    # v1.127.0: the Tools page checkbox persists as the GLOBAL flag; the older
    # per-server flags still grant too (either path opens the one shared key).
    # v1.356.0 ship fix: a SWITCHED-OFF pack's own flag grants nothing (it has
    # no tools loaded, and switching it off must not leave every OTHER pack
    # running without asking) — the same rule as connectors.service.
    # auto_approve_on and GET /mcp/servers' auto_approve_effective.
    from .mcp.tools import pack_grants_auto as _pack_grants_auto

    _mcp_auto = bool(getattr(config, "mcp_auto_approve", False)) or any(
        _pack_grants_auto(s) for s in (getattr(config, "mcp_servers", None) or [])
    )
    # PACK-TOOL QUARANTINE (v1.299.0). The boot loader above registered each
    # pack's tools; now diff them against the pack's saved manifest
    # (<home>/mcp/manifests) so a write-like tool that APPEARED or CHANGED since
    # the user last looked is flagged `quarantined`. Applied here, once, next to
    # the resolver that consults the flag — the one seam both must agree at.
    from .mcp.tools import auto_approve_withheld_in_flight as _mcp_withheld_in_flight
    from .mcp.tools import quarantine_registered as _mcp_quarantine_registered

    _mcp_quarantine_registered(registry, config.home)
    if ask_resolver is not None and _mcp_auto:
        _base_ask = ask_resolver

        def ask_resolver(name: str, args: dict, _b=_base_ask) -> bool:  # type: ignore[misc]
            if name == "mcp_call":
                # A QUARANTINED tool is never auto-approved (v1.299.0): the
                # pack's trust covered the tools the user saw when they
                # connected it, not one that arrived in a later update. The
                # answer is False, not a pass to the base resolver, so it
                # reads as ASK in an asking origin (a card) and as a denial
                # headless — exactly what an untrusted pack gets today. The
                # tool is identified through `MCPRemoteTool.perm_key`, read
                # by `invoke` immediately before this question (see
                # mcp/tools._ASKING_ABOUT); a question about `mcp_call` with
                # no MCP tool in flight keeps the blanket grant.
                # v1.502.0 (north-star 2.9): nor a LOCKED pack's tool
                # (Microsoft 365 asks before each use, whatever this switch,
                # or another pack's own flag, says).
                return not _mcp_withheld_in_flight()
            return _b(name, args)

        # Carry the wrapped resolver's `interactive` marker across (v1.154.2).
        # Without this, turning MCP auto-approve on silently replaced the
        # headless resolver with an unmarked wrapper, and every refusal went
        # back to claiming the USER rejected it — the exact false message that
        # release exists to remove, resurrected by an unrelated setting.
        ask_resolver.interactive = getattr(_base_ask, "interactive", True)  # type: ignore[attr-defined]

    permissions = PermissionEngine(config.permissions, ask_resolver=ask_resolver, engine=engine)
    # Next leaps 11-a (fifth review): has a phone ever been paired here? Read
    # once now, so the card's question (``permissions.mode_for``) answers from
    # memory on the event loop, as the registry's does.
    try:
        from .phone.allowed import paired_here as _paired_here

        _paired_here(engine)
    except Exception:  # noqa: BLE001 — read later, failing closed
        pass

    platform = Platform(
        config=config,
        event_bus=event_bus,
        streams=streams,
        repl=repl_registry,
        engine=engine,
        providers=providers,
        router=router,
        registry=registry,
        permissions=permissions,
        memory=memory,
        skills=skills,
        artifacts=artifacts,
        code_artifacts=code_artifacts,
        evaluator=evaluator,
        observability=observability,
        secrets=secrets,
        integrations=integrations,
        notifier=notifier,
        inbound_webhooks=inbound_webhooks,
        outbound_webhooks=outbound_webhooks,
        filesearch=filesearch,
        ltm=ltm,
        learning=learning,
        connections=connections,
        computeruse=computeruse,
        browser=browser,
        jarvis_browser=jarvis_browser,
        desktop_programs=desktop_programs,
        terminals=terminals,
        pane_tokens=terminals.pane_tokens,
        mcp_sessions=mcp_sessions,
        fleet=fleet_registry,
        embedder=embedder,
        fabric=fabric,
        search_index=search_index,
        mcp_deferred=_mcp_deferred,
    )

    # Mid-turn approvals (v1.189.0): built HERE so the chat route and the
    # agent runtime share one registry — a pause answered on the wrong copy
    # would leave the waiting side waiting forever.
    from .core.approvals import ChatApprovals as _Approvals

    # Next leaps 11-a (seventh review): with the database, so a destination's
    # Allow on a held card is refused only once a phone was ever paired here.
    platform.approvals = _Approvals(engine=engine)
    # v1.577.0: an app that says its tools changed is read again over its
    # running connection (`mcp/resilience.refresh_pack_tools`).
    from .mcp import resilience as _mcp_resilience

    _mcp_resilience.bind(lambda _p=platform: _p)
    from .core.grants import GrantStore as _GrantStore

    platform.grants = _GrantStore(platform.engine, platform.event_bus)
    # H-33 (35-c's validator): a program's "may run with nobody there" taken
    # back takes back every schedule's yes for it (``desktop/replay``).
    from .desktop.replay import wire_take_back as _wire_take_back

    _wire_take_back(platform)
    # Media in chat (v1.346.0): the registry of media services (Pixio over
    # the vault secret, OpenAI Images over the connections key, the fake
    # only under IRONJARVIS_MEDIA_FAKE=1). No disk, no network: availability
    # is a key-presence read.
    from .media.registry import build_registry as _build_media_registry

    platform.media = _build_media_registry(platform)
    # Background media jobs (v1.346.0): built here beside the registry it
    # polls — no disk, no thread, no task until ``generate_media`` hands a
    # started generation over; the lifespan reconciles rows at boot and
    # cancels the tasks at shutdown.
    from .media.jobs import MediaJobs as _MediaJobs

    platform.media_jobs = _MediaJobs(platform)
    # Next leaps 11-c (D-11.3): an alert on a phone destination ends with the
    # link that opens its page on a paired phone (``phone/links``): read at
    # alert time (the door is made later, by the daemon's lifespan).
    from .phone.links import page_link as _page_link

    notifier.page_link = lambda event: _page_link(platform, event)
    # Remote (the composer's switch): an ask for the user's OK reaches a
    # destination only while ``config.remote_asks`` is on, read live.
    notifier.remote_asks = lambda: bool(getattr(platform.config, "remote_asks", False))
    # Iron-Proxy (v1.301.0): constructed always (cheap: no disk, no network,
    # no process); it does nothing until the switch is on and the daemon's
    # lifespan watch loop (or POST /iron-proxy/enable) starts it.
    from .iron_proxy.service import IronProxyService as _IronProxyService
    from .iron_proxy.service import PICK_PROFILE_FEATURE as _PICK_PROFILE_FEATURE

    platform.iron_proxy = _IronProxyService(config)
    register_protected_root(platform.iron_proxy.data_dir())
    # Next leaps 46-b: where what is learned about each account's windows is
    # kept (``providers.forecast.observe_call``, fed by the reads that already
    # ride every finished call on an account).
    from .providers import forecast as _forecast

    _forecast.bind(engine)

    # Proactive rate-limit avoidance for unpinned interactive Chat/Agent
    # multi-account leases: wrap ``lease_client`` so unpinned CLI picks consult
    # ``providers.forecast.select_interactive_account`` (backed by
    # ``forecast.assess``) to steer away from accounts approaching 100% rate
    # limits. User-pinned picks (``profile_id`` / ``pinned=True``) are never
    # altered, and any error or missing forecast data falls back cleanly to
    # Iron-Proxy's default pick.
    class _ForecastLeaseClient:
        def __init__(self, inner, plat):
            self._inner = inner
            self._platform = plat

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def pick(
            self,
            provider: str,
            *,
            lane: str = "cli",
            profile_id: str | None = None,
            pinned: bool = False,
        ):
            if lane == "cli" and not profile_id and not pinned:
                try:
                    svc = getattr(self._platform, "iron_proxy", None)
                    can_pick_by_id = bool(
                        (
                            svc is not None
                            and hasattr(svc, "has_feature")
                            and svc.has_feature(_PICK_PROFILE_FEATURE)
                        )
                        or _PICK_PROFILE_FEATURE
                        in (getattr(self._inner, "features", None) or ())
                    )
                    if can_pick_by_id:
                        preferred = _forecast.select_interactive_account(
                            self._platform, provider
                        )
                        if preferred:
                            try:
                                return self._inner.pick(
                                    provider,
                                    lane=lane,
                                    profile_id=preferred,
                                    pinned=False,
                                )
                            except Exception:  # noqa: BLE001 — fall back to default pick
                                pass
                except Exception:  # noqa: BLE001 — forecast never breaks a lease
                    pass
            return self._inner.pick(
                provider, lane=lane, profile_id=profile_id, pinned=pinned
            )

    _orig_lease_client = platform.iron_proxy.lease_client

    def _forecast_lease_client(timeout_s: float = 15.0):
        client = _orig_lease_client(timeout_s=timeout_s)
        if client is None:
            return None
        return _ForecastLeaseClient(client, platform)

    platform.iron_proxy.lease_client = _forecast_lease_client  # type: ignore[method-assign]
    # Provider availability asks it (CACHED snapshot, never a call): a
    # signed-out default login must not hide a usable Iron-Proxy account.
    platform.providers.iron_proxy_usable = platform.iron_proxy.has_usable_account

    # v1.387.0 — THE REPLY BUDGET's facts for a LOCAL endpoint's adapter
    # (providers/reply_budget.py): the window the chat lanes plan against
    # (the ONE ladder, `chat_turn._context_window` — the planner and the
    # adapter must never measure two different windows), the output limit the
    # model's server states (the proxy's /model/info, read in the background
    # by the fleet route reader with the node's key — a cached read here) and
    # the measured chars-per-token ratio. Cached reads only: this runs on
    # every local model call, on the loop.
    def _reply_facts(provider: str, model: str) -> dict:
        from types import SimpleNamespace as _NS

        from .daemon.chat_turn import _history_ratio, _raw_context_window_source
        from .fleet.windows import probed_entry_details

        d = _NS(platform=platform)
        caps = fleet_registry.model_caps(provider, model) or {}
        # v1.387.0 review: a name whose request leaves the user's network (a
        # custom slot pointed at a cloud API, or a name the user's proxy sends
        # on to one — v1.362.0's route table) is a HOSTED model: it keeps the
        # request it had (reply_budget: "cloud"). The ONE predicate Local only
        # and the receipts use — pure, no network, fails closed (= cloud, the
        # old request).
        from .providers import egress as _egress

        cloud = not _egress.stays_on_this_network(
            provider, platform.providers, platform.config, model,
        )
        win, win_src = _raw_context_window_source(d, provider, model)
        details = probed_entry_details(fleet_registry, platform.fleet_sampler, provider, model)
        facts = {
            "window": win,
            "window_source": win_src,
            "loaded_ctx": details["loaded_ctx"],
            "max_model_len": details["max_model_len"],
            "max_output": caps.get("max_output"),
            "ratio": _history_ratio(d, provider, model),
            "cloud": cloud,
        }
        if details.get("vram_ratio") is not None or details.get("vram_spilled"):
            facts["vram_spilled"] = bool(details.get("vram_spilled"))
            facts["vram_ratio"] = details.get("vram_ratio")
        return facts

    platform.providers.reply_facts = _reply_facts
    # Share my profile with Build (v1.306.0): constructed always (no disk, no
    # thread); it writes nothing until a switch is on.
    from .profile.share import ProfileShare as _ProfileShare

    platform.profile_share = _ProfileShare(config, platform.engine, platform.iron_proxy)

    # Phase 6: the delegate tool needs the assembled platform.
    platform.registry.register(DelegateTool(platform))

    # ASK A TEAMMATE WITHOUT SPAWNING ONE (v1.193.0). `delegate` above is the
    # only other agent-to-agent door and it is a whole SESSION — workspace,
    # AgentRun, budget, learning loop — held open while the parent blocks.
    # `consult` is one question and one answer: no session, no files, and no
    # recursion (the consulted agent answers with tools=[], so it cannot
    # consult back). Same assembled platform for the same reason delegate needs
    # it — the roster, the registries and the router all hang off it.
    platform.registry.register(ConsultTool(platform))
    # THE TEAM TALKS (v1.604.0): a worker on a coding session's team asks the
    # team lead a question in the middle of its piece (harness/ask_lead).
    # Armed ONLY for such a worker (harness/helpers.helper_definition); on no
    # roster, never in chat. "allow" like consult, and for the same reason: a
    # worker's run has no one to card, and the answer is words, with no tools.
    from .harness.ask_lead import ASK_LEAD, AskLeadTool

    platform.registry.register(AskLeadTool(platform))
    platform.permissions._base.setdefault(ASK_LEAD, "allow")
    platform.config.permissions.setdefault(ASK_LEAD, "allow")
    # NEXT LEAPS 41-b: a task another computer sent asks that computer's
    # person a question (agents/remote_ask). Armed ONLY for the task's own run
    # whose sender allows it (runtime, remote_ask.may_ask), never in chat.
    # "allow" like ask_lead: the run has nobody here to card, and the answer
    # is words, never an OK.
    from .agents.remote_ask import ASK_SENDER, ask_tools

    for _ask_tool in ask_tools(platform):
        platform.registry.register(_ask_tool)
    platform.permissions._base.setdefault(ASK_SENDER, "allow")
    platform.config.permissions.setdefault(ASK_SENDER, "allow")
    # NEXT LEAPS 41-c: "send this chat to my desk" (peers/hand_over_tool).
    # "ask", and its own check asks every time it is called.
    from .peers.hand_over_tool import TOOL_NAME as _SEND_TO_COMPUTER
    from .peers.hand_over_tool import SendToComputerTool

    platform.registry.register(SendToComputerTool(platform))
    platform.permissions._base.setdefault(_SEND_TO_COMPUTER, "ask")
    platform.config.permissions.setdefault(_SEND_TO_COMPUTER, "ask")
    # Release 2 (v1.606.0): a worker's note for the rest of its team
    # (harness/team_talk). The same arming and the same tier: it changes
    # nothing and calls no model.
    from .harness.team_talk import TELL_TEAM, TellTeamTool

    platform.registry.register(TellTeamTool())
    platform.permissions._base.setdefault(TELL_TEAM, "allow")
    platform.config.permissions.setdefault(TELL_TEAM, "allow")
    # Native Swarm (v1.805.0): registered via ToolRegistry.register_swarm_tools(),
    # armed ONLY in Chat › Code turns when team.mode == "swarm" (never in plain
    # chat, Solo, or Standard Team turns).
    for _swarm_tool_name in platform.registry.register_swarm_tools():
        platform.permissions._base.setdefault(_swarm_tool_name, "allow")
        platform.config.permissions.setdefault(_swarm_tool_name, "allow")
    # On-demand sealed micro-apps: render/update interactive views in chat.
    from .microapps.tools import microapp_tools as _microapp_tools

    for _ma_tool in _microapp_tools():
        platform.registry.register(_ma_tool)
        platform.permissions._base.setdefault(_ma_tool.perm_key(), "allow")
        platform.config.permissions.setdefault(_ma_tool.perm_key(), "allow")
    # Declared beside the registration exactly as the worklist keys are below,
    # and for the identical fail-closed reason: the permission engine resolves
    # an unknown key to "ask", and a headless "ask" (no resolver) is a DENY, so
    # without a default no agent run and no scheduled run could ever consult —
    # and the user's existing config.toml, dumped from an older default set,
    # will never carry the key. "allow" is the right tier: consulting reads a
    # teammate's opinion, writes nothing, touches no host resource, and is
    # capped per run — strictly below `delegate` ("ask"), which spends a whole
    # session. BOTH copies are seeded because PermissionEngine snapshots the
    # mapping at construction; `setdefault` keeps a user-set value winning.
    # The canonical home is `core/config.py`'s default permissions (owned
    # elsewhere this wave) — this seeding is what makes the tool reachable on
    # an install whose config predates it.
    platform.permissions._base.setdefault("consult", "allow")
    platform.config.permissions.setdefault("consult", "allow")

    # Departments: the shared, session-scoped blackboard. Sibling sub-agents of
    # one task resolve to ONE board (their root session id) so they can post
    # findings and message each other instead of only summarizing upward.
    platform.blackboard = BlackboardStore(engine)
    for tool in blackboard_tools(platform.blackboard):
        platform.registry.register(tool)

    # The department's durable WORKLIST (v1.174.0). Same scope as the board
    # above (the root session id) and for a complementary reason: the
    # blackboard is prose between teammates, this is state two teammates can
    # never disagree about — `worklist_next` CLAIMS its chunk with a
    # compare-and-swap, so a chunked bulk job cannot hand the same file to two
    # subagents, and a run that hit its step ceiling resumes from what is
    # genuinely still pending.
    # `config` is passed for ONE question the board id depends on: whether a
    # session's workspace is a folder the USER named (part of the job's
    # identity, and the same across a re-run) or a disposable managed workspace
    # (a fresh path every run). Without it the store cannot tell them apart and
    # falls back to the task text alone — see `WorklistStore.board_for_root`.
    platform.worklist = WorklistStore(engine, config=config)
    for tool in worklist_tools(platform.worklist):
        platform.registry.register(tool)
    # Declared HERE, beside the registration, exactly as `workflow_list` is
    # above: the permission engine fail-closes an unknown key to "ask", and a
    # headless "ask" (no resolver) is a DENY — so without these four defaults no
    # agent and no scheduled run could ever record its progress, and the whole
    # feature would be invisible-dead on the user's install (whose config.toml,
    # dumped from an older default set, will never carry the keys). Bookkeeping
    # in the app's own database, no host reach: the same "allow" tier as the
    # blackboard tools. BOTH copies are seeded because the PermissionEngine
    # snapshots the mapping at construction (its `_base` is a dict COPY), and
    # seeding one side alone makes the settings display and the enforcement
    # disagree. `setdefault`, so a user-set config.toml value always wins.
    for _wl_key in WORKLIST_TOOL_NAMES:
        platform.permissions._base.setdefault(_wl_key, "allow")
        platform.config.permissions.setdefault(_wl_key, "allow")

    # Memory curation (v1.143.0): ONE shared steward, attached here because the
    # scheduled-fire dispatcher below asks it for the window each weekly review
    # covers. Construction touches no database (every method resolves the engine
    # at call time), so this can neither slow nor wedge a boot — and it is still
    # guarded, because a platform that failed to assemble over an optional
    # curation feature would be a far worse bug than a missing review card.
    try:
        from .memory.steward import MemorySteward

        platform.memory_steward = MemorySteward(platform)
    except Exception:  # noqa: BLE001 - the card degrades; the daemon does not
        _log.warning("the memory steward is unavailable in this build", exc_info=True)
        platform.memory_steward = None

    # Scheduled fires (v1.119.0): a fire runs an agent TASK (the primary kind),
    # a saved workflow, or emits an event — then records how it went on the row
    # and delivers the result to the user's destinations. The recording is what
    # turns "it fired at 9:02" into "here is what happened".
    def _record_outcome(
        name: str, status: str, detail: str, session_id: str | None = ""
    ) -> None:
        """Stamp how a fire went on its row. ``session_id=None`` keeps the
        row's last session link (a fire that started no session — an
        Emergency-stop skip — must not erase the link to the last real run)."""
        from sqlmodel import select

        from .scheduling.models import ScheduledTaskRecord

        with session_scope(engine) as db:
            rec = db.exec(
                select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == name)
            ).first()
            if rec is None:
                return  # deleted mid-fire — nothing to stamp
            rec.last_status = status
            rec.last_detail = " ".join((detail or "").split())[:300]
            if session_id is not None:
                rec.last_session_id = session_id or ""
            db.add(rec)
            db.commit()

    # A PARKED scheduled workflow settles its row when the person answers it
    # and the run finishes (v1.358.0, integrate): the fire remembers ``run id
    # -> schedule`` (scheduling/parked_runs), the ``workflow.completed``
    # handler below restamps the row ONLY while it still holds the parked
    # ``needs_you`` verdict. The schedule link is kept.
    from .scheduling.parked_runs import ParkedRuns

    _parked_runs = ParkedRuns(getattr(config, "home", None))

    def _restamp_parked(name: str, status: "str | Any", detail: str = "") -> bool:
        """Restamp a parked fire's row, ONLY while it still holds a parked
        verdict (``needs_you``, or 09-c's ``waiting``): a later fire has its
        own say. *status* may be a function of the row's verdict giving
        ``(status, detail)`` or None (09-c: a run that WAITED and one that
        ASKED end in their own words). Read and written in one session."""
        from sqlmodel import select

        from .scheduling.models import ScheduledTaskRecord

        parked = (_run_outcome.STATUS_NEEDS_YOU, _run_outcome.STATUS_WAITING)
        with session_scope(engine) as db:
            rec = db.exec(
                select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == name)
            ).first()
            if rec is None or rec.last_status not in parked:
                return False  # deleted, or a later fire has its own say
            if callable(status):
                words = status(rec.last_status)
                if words is None:
                    return False
                status, detail = words
            rec.last_status = status
            rec.last_detail = " ".join((detail or "").split())[:300]
            db.add(rec)
            db.commit()
            return True

    def _settle_parked_workflow(ev) -> None:
        # A sync handler: the bus runs it on a worker thread (file + row I/O).
        from .core.events import EventType as _ET

        if getattr(ev, "type", "") == "workflow.waiting":
            # 09-c: a scheduled run that WAITED and now asks the person: the
            # row stops saying "Waiting … carries on by itself" and says it
            # needs them (it stays parked, so nothing is settled).
            data = getattr(ev, "payload", None) or {}
            hit = _parked_runs.schedule_of(str(data.get("run_id") or ""))
            if hit is not None:
                name, ref = hit
                _restamp_parked(
                    name,
                    lambda verdict: (
                        (_run_outcome.STATUS_NEEDS_YOU,
                         _run_outcome.workflow_waiting_detail(ref or data.get("workflow")))
                        if verdict == _run_outcome.STATUS_WAITING else None
                    ),
                )
            return
        if getattr(ev, "type", "") != _ET.WORKFLOW_COMPLETED:
            return
        data = getattr(ev, "payload", None) or {}
        hit = _parked_runs.settle(str(data.get("run_id") or ""))
        if hit is None:
            return
        name, ref = hit
        said: dict = {}

        def _words(verdict: str):
            # 09-c: a fire that parked on a WAIT ends in its own words.
            fn = (_run_outcome.workflow_waited if verdict == _run_outcome.STATUS_WAITING
                  else _run_outcome.workflow_answered)
            said["w"] = fn(data.get("status"), ref or data.get("workflow"))
            return said["w"]

        words = None
        if _restamp_parked(name, _words):
            words = said.get("w")
        if words is not None:
            # Leap 05-b (review): a parked fire that settled SHORT ("Failed",
            # "Part failed" after the answer) is that fire's signal to the
            # "when another task fails" rules, as the row now says it; the
            # run's own end is quiet (``triggers/starts._schedule_speaks_for``).
            _tell_rules_a_parked_fire_ended(name, *words, str(data.get("run_id") or ""))

    def _tell_rules_a_parked_fire_ended(name: str, status: str, detail: str, run_id: str) -> None:
        hook = getattr(platform, "schedule_ended", None)
        scheduler = getattr(platform, "scheduler", None)
        if hook is None or scheduler is None or status not in (
            _run_outcome.STATUS_ERROR, _run_outcome.STATUS_PARTIAL,
        ):
            return
        try:
            task = scheduler.get(name)
            if task is not None:
                hook(task, status, detail, "", run_id)
        except Exception:  # noqa: BLE001 — the row is the record either way
            _log.warning("schedule %r: its settled end could not reach the rules", name, exc_info=True)

    # Leap 05-b (review): which workflow runs a schedule's fire parked, read
    # by the "when another task fails" handler (the schedule speaks for them).
    platform.parked_runs = _parked_runs
    event_bus.add_handler(_settle_parked_workflow)

    def _settle_stopped_waiting(run_id: str, *, by_emergency_stop: bool = False) -> bool:
        # v1.358.0 re-review: the Workflows page's Cancel of a WAITING run
        # ends it in the route itself (no engine loop is running) and
        # publishes no ``workflow.completed``, so the handler above never
        # saw it and the row kept "Needs you" until the next fire. The
        # route calls this (sync; it runs on the threadpool). Only a run a
        # schedule parked, and only while its row still says needs_you.
        hit = _parked_runs.settle(str(run_id or ""))
        if hit is None:
            return False
        name, ref = hit
        # v1.359.0 integrate: Emergency stop's own stop says so on the row.
        # 09-c: a fire that parked on a WAIT says it was stopped while it
        # waited, never "before you answered".
        return _restamp_parked(
            name,
            lambda verdict: (
                _run_outcome.workflow_stopped_waiting_until(ref, by_emergency_stop=by_emergency_stop)
                if verdict == _run_outcome.STATUS_WAITING
                else _run_outcome.workflow_stopped_waiting(ref, by_emergency_stop=by_emergency_stop)
            ),
        )

    platform.settle_stopped_waiting = _settle_stopped_waiting

    async def _schedule_link(task) -> str:
        """Next leaps 11-c (D-11.3): the link a schedule that reports to a
        chat (idea 39) ends its line with on a phone destination, "" for
        none. Read off the loop (the paired phones, the network cards)."""
        from .agents import chat_delivery as _cd
        from .phone import links as _links

        chat = _cd.clean_chat_thread_id(getattr(task, "chat_thread_id", "") or "")
        if not chat:
            return ""
        try:
            # H-24: only a destination that reaches you alone gets a link.
            if not _links.any_link_destination(platform.notifier):
                return ""
            return await asyncio.to_thread(_links.chat_link, platform, chat)
        except Exception:  # noqa: BLE001 — a line never fails over its link
            return ""

    def _deliver_outcome(
        task, payload: dict, status: str, detail: str, *, bell_says: bool = False,
        asked: str = "", picture: str = "", link: str = "", local_only: bool = False,
    ) -> None:
        # A schedule is explicit intent, so the default audience is EVERY
        # destination ("This PC" included) — the pre-v1.119 default (default
        # channel only) meant results landed on the mock channel and nobody
        # ever saw them. payload.notify_channels narrows the audience;
        # notify=False silences it. Delivery failure never fails the fire:
        # the row already recorded the truth.
        if isinstance(payload, dict) and payload.get("notify") is False:
            return
        excerpt = " ".join((detail or "").split())
        if len(excerpt) > 200:
            excerpt = excerpt[:200] + "…"
        # v1.351.0 (G01): the head says what the ROW says — "needs you"
        # (v1.358.0) / "finished, but part of it failed", never "done" over a
        # run that fell short ("done" and "FAILED" are unchanged).
        head = _run_outcome.delivery_head(status)
        # H-1 review / C6-B3: a Local only schedule's name (whether stamped on
        # payload or resolved at runtime from a Local only workflow, goal, or
        # linked chat) is never leaked to cloud channels.
        from .scheduling.tools import LOCAL_ONLY_SCHEDULE_TITLE

        kept_home = bool(
            local_only or (isinstance(payload, dict) and payload.get("local_only") is True)
        )
        named = LOCAL_ONLY_SCHEDULE_TITLE if kept_home else f"Schedule “{task.name}”"
        message = f"{named}: {head}" + (f" — {excerpt}" if excerpt else "")
        if picture and not kept_home:
            # 07-b / C9-B8: a recorded task's run names its picture's place on
            # this PC, except when Local only keeps local paths off cloud channels.
            message += f" Picture: {picture}"
        try:
            targets = list(payload.get("notify_channels") or platform.notifier.channels())
            if bell_says:
                # v1.360.0 (lane 10A, G03): ONE notice per outcome on this
                # PC. The bell rings this outcome (window open) and the
                # desktop app's tray watcher says it (no window), in the
                # bell's words, so "This PC" stays quiet for exactly this
                # case; every other destination still gets the schedule's
                # own line.
                targets = platform.notifier.without_desktop(targets)
            if asked:
                # Readiness 12B (0e.4): the fire PARKED a workflow on a
                # question, and the phone already gets that question in the
                # copy it can answer (comm/prompts) — this "needs you" line
                # was a second (with the engine's park line, a third) message
                # about the same thing. Every other destination keeps it.
                from .comm.prompts import question_destinations

                # (review) Only where the question of THIS run really went:
                # a prompt that failed leaves the phone this line.
                skip = question_destinations(platform.notifier, asked)
                targets = [t for t in targets if t not in skip]
            if targets:
                # Next leaps 11-c (D-11.3): a schedule that reports to a chat
                # ends its line with that chat's link on a phone destination
                # (``_schedule_link``); every other destination: the line.
                platform.notifier.notify_linked(message, targets, link)
        except Exception:  # noqa: BLE001
            pass

    async def _send_run_files(task, payload: dict, status: str, fired: dict) -> None:
        """10-c (R4.35): "Send its files to my phone" (the ``send_files``
        knob, off unless ticked). After the outcome line, through THE door
        (``comm/media.send_to_phone``) to the destinations that line goes to
        (``notify_channels``, else every one that takes files; never "This
        PC"): a recorded task's proof picture (07-b) after every outcome
        line it follows, a failed run's included (10-c review 5; a stopped
        or quiet fire says no line and sends nothing), and the files a run
        that finished made, only inside the folders it
        worked in and within the phone's caps. A Local only schedule sends
        nothing until a person says Send on the phone (asked naming no file).
        A silenced schedule (``notify`` False) sends nothing, and no door
        lets the two be set together (``knobs.SEND_FILES_SILENT``). 10-c review:
        files that could not reach the phone, with nobody there to tell (no
        destination that takes files, Local only with nobody to ask), are
        said on the row, after its outcome (``media.stayed_line``,
        ``_note_on_row``). Never raises."""
        try:
            if not isinstance(payload, dict) or payload.get("send_files") is not True:
                return
            if payload.get("notify") is False:
                return
            from .comm import media as _media

            narrowed = payload.get("notify_channels")
            where = [str(n) for n in narrowed] if isinstance(narrowed, list) and narrowed else ""
            kept_home = bool(fired.get("local_only")) or (
                isinstance(payload, dict) and payload.get("local_only") is True
            )
            sid = str(fired.get("session_id") or "")
            picture = str((fired.get("replay") or {}).get("picture_path") or "")
            said: list[str] = []
            if picture:
                root = getattr(getattr(platform, "artifacts", None), "root", None)
                said.append(_media.stayed_line(await _media.send_to_phone(
                    platform, picture, origin=_media.ORIGIN_REPLAY, destination=where,
                    folders=[Path(str(root))] if root else [], session_id=sid,
                    local_only=True if kept_home else None, say_missing=True,
                )))
            if sid and status in (_run_outcome.STATUS_OK, _run_outcome.STATUS_PARTIAL):
                from .agents.reply_files import run_documents

                docs = await asyncio.to_thread(run_documents, platform.engine, sid)
                if docs:
                    said.append(_media.stayed_line(await _media.send_to_phone(
                        platform, docs, origin=_media.ORIGIN_SCHEDULE, destination=where,
                        session_id=sid, local_only=True if kept_home else None, say_missing=True,
                    )))
            line = " ".join(dict.fromkeys(x for x in said if x))
            if line:
                await asyncio.to_thread(_note_on_row, task.name, line)
        except Exception:  # noqa: BLE001 — the outcome line already went
            _log.warning("schedule %r: its files could not be sent to the phone", task.name, exc_info=True)

    def _note_on_row(name: str, line: str) -> None:
        """10-c review: ``line`` after the row's own detail (the outcome
        ``_record_outcome`` just wrote, at most 300 characters), read and
        written in ONE transaction. 10-c review 6: the outcome is kept WHOLE
        and the line whole after it (each says what really happened; the
        line's sentences are bounded, :data:`_ROW_NOTE_CAP` the guard), so a
        long "kept" line never cuts the run's own outcome. BLOCKING."""
        from sqlmodel import select

        from .scheduling.models import ScheduledTaskRecord

        line = " ".join(str(line or "").split())[:_ROW_NOTE_CAP]
        with session_scope(engine) as db:
            rec = db.exec(select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == name)).first()
            if rec is None or not line:
                return
            head = " ".join(str(rec.last_detail or "").split())
            rec.last_detail = f"{head} {line}".strip()
            db.add(rec)
            db.commit()

    def _bell_says(fired: dict, status: str) -> bool:
        """v1.360.0 (lane 10A): does the bell (and, in the tray, the desktop
        app's watcher) already announce THIS fire's outcome? Only when the
        fire ran something the bell reads — a session (``session.completed``
        of origin ``schedule:``/``goal:``, a failed or short one rings), a
        workflow run (a failed ``workflow.completed`` rings; a run parked on
        the user is the bell's waiting row) — AND the outcome fell short. A
        fire that failed before any run (no session, a workflow that was not
        found) has no bell row: "This PC" keeps saying it.

        (lane 10A review) The row's status is not the only judge: a goal
        iteration whose session finished with an expired ask (or a failed
        change) reads ``ok`` on the row while the bell rings "Your goal's run
        needs you", so ``fired["rings"]`` carries the bell's OWN rule
        (``notifier.bell_pings``) on the run's real end."""
        if fired.get("replay") is not None:
            # 07-b: a recorded task's run publishes its own bell event
            # (``browser/replay.EVENT_FINISHED``); the bell's rule on it.
            return bool(fired.get("replay_rings"))
        return bool(fired.get("run")) and (
            status in _run_outcome.SHORT_STATUSES or bool(fired.get("rings"))
        )

    def _session_end(sid: str) -> tuple[bool, str]:
        """``(rings, outcome)`` for the session ``sid``: does the bell ring
        the ``session.completed`` it published (``notifier.bell_pings`` read
        off the stored row — status, outcome, origin — never a second copy
        of the rule), and the ledger's verdict on it (``Session.outcome``,
        "" when there is none). BLOCKING (one SQLite read); called through
        ``asyncio.to_thread``. A fault reads as ``(False, "")``: "This PC"
        then keeps its notice (two beats none) and the row keeps the
        engine's word.

        v1.360.0 integrate: the outcome feeds the goal fire's row, so a goal
        iteration whose session ended needing the user reads "Needs you" on
        the Schedules row and "needs you" on the phone — the bell's word —
        never "ok"/"done" beside it (lane 10A review, note a)."""
        try:
            row = platform.orchestrator.get_session(sid)
            if row is None:
                return False, ""
            status = getattr(getattr(row, "status", None), "value", None)
            outcome = str(getattr(row, "outcome", None) or "")
            rings = _bell_pings(
                {
                    "type": EventType.SESSION_COMPLETED,
                    "session_id": sid,
                    "payload": {
                        "status": str(status or getattr(row, "status", "") or ""),
                        "outcome": outcome or None,
                        "origin": str(getattr(row, "origin", "") or ""),
                    },
                }
            )
            return rings, outcome
        except Exception:  # noqa: BLE001 — a wording rule never drops a notice
            return False, ""

    # -- the weekly memory review (v1.143.0) --------------------------------
    # The memory-review schedule is the ONE task schedule whose prompt must not
    # be the durable text stored on the row. A static prompt re-reads history
    # with no cursor, so every week's fire offers the same conversations and the
    # session re-writes the same notes; the steward's whole point is the window.
    # So this fire asks the steward to PLAN it, and closes the bookkeeping loop
    # afterwards. Everything below is best-effort by construction: a steward
    # failure returns None and the fire falls back to the stored prompt exactly
    # as before — the scheduler thread never sees an exception from here (the
    # v1.119 ``_run_scheduled`` discipline).
    def _is_memory_review(task, payload: dict) -> bool:
        """Is THIS fire the memory-review schedule?

        By NAME (the scheduler's unique key, and the same key the review card's
        "installed" check and ``_reconcile_unrecorded_reviews``' origin filter
        use), never by matching the task TEXT: a user who edits one word of the
        prompt must not silently lose their windowed reviews, and an unrelated
        schedule that happens to quote the template must not start moving the
        review cursor. ``template``/``template_id`` in the payload is honoured
        too, so a renamed schedule can still declare what it is.
        """
        try:
            wanted = {
                str(MEMORY_REVIEW_SCHEDULE["name"]).strip().lower(),
                str(MEMORY_REVIEW_SCHEDULE["id"]).strip().lower(),
            }
            if str(getattr(task, "name", "") or "").strip().lower() in wanted:
                return True
            declared = payload.get("template") or payload.get("template_id") or ""
            return str(declared).strip().lower() in wanted
        except Exception:  # noqa: BLE001 - an unreadable row is just "not it"
            return False

    def _memory_review_plan(task, payload: dict) -> "dict | None":
        """The steward's windowed plan for this fire, or None to fire as usual.

        None means "this is not a memory review, or the steward could not plan
        one" — both of which must leave the pre-v1.143 behaviour untouched. When
        the steward degrades, the fire still runs on the stored prompt and
        ``routes/memory_review.py::_reconcile_unrecorded_reviews`` still makes
        the run visible on the card; only the WINDOW is lost, and it is lost
        loudly in the log rather than silently.
        """
        if not _is_memory_review(task, payload):
            return None
        steward = getattr(platform, "memory_steward", None)
        planner = getattr(steward, "plan", None)
        if not callable(planner):
            return None
        try:
            plan = planner()
        except Exception:  # noqa: BLE001 - a plan failure must not skip the fire
            _log.warning("the memory steward could not plan this review", exc_info=True)
            return None
        if not isinstance(plan, dict):
            return None
        return {**plan, "steward": steward}

    def _record_memory_review(
        review: "dict | None", session_id: str, ok: bool, outcome: str
    ) -> None:
        """Close the steward's loop for a scheduled review. NEVER raises.

        The counts are READ off the session's own ledgers with the SAME helpers
        the manual lane uses (``memory/steward.py``), so a review recorded here
        and one recorded by ``POST /memory/review/run`` can never report
        different numbers for the same work. ``record_run`` advances the review
        cursor only when ``ok`` — that rule is structural, not repeated here.
        """
        if not review:
            return
        recorder = getattr(review.get("steward"), "record_run", None)
        if not callable(recorder):
            return
        try:
            from .memory.steward import count_notes_added, count_proposals_raised

            recorder(
                ok=bool(ok),
                cursor=str(review.get("cursor") or ""),
                since=str(review.get("since") or ""),
                conversations=int(review.get("conversations") or 0),
                docs=int(review.get("docs") or 0),
                notes_added=count_notes_added(engine, session_id),
                proposals_raised=count_proposals_raised(engine, session_id),
                outcome=str(outcome or "")[:400],
                session_id=session_id,
                refs=list(review.get("refs") or []),
            )
        except Exception:  # noqa: BLE001 - bookkeeping must not fail the fire
            _log.warning("could not record the scheduled memory review", exc_info=True)

    def _schedule_report_options(task) -> dict:
        """Idea 39 (39-a): the run options that make a schedule's fire report
        into the chat it was set up from: ``chat_thread_id`` (its asks show
        there), ``report_from`` (the run's line is this schedule's report) and
        ``local_only`` when that chat is Local only (the fire runs Local only,
        ``orchestrator`` reads it). ``{}`` for a schedule made on a page or
        set to Stop reporting. BLOCKING (one row read); never raises."""
        from .agents import chat_delivery as _cd

        chat = _cd.clean_chat_thread_id(getattr(task, "chat_thread_id", "") or "")
        if not chat:
            return {}
        out: dict = {
            "chat_thread_id": chat,
            _cd.REPORT_OPTION: {
                "kind": "schedule", "name": task.name, "id": task.id, "href": "/schedules",
                # Idea 39 (39-c): the last full report as this fire found it,
                # so only a report that lands after it moves it
                # (``report_shape.note_reported``, compare-and-set).
                "was": str(getattr(task, "report_last_run_id", "") or ""),
            },
        }
        try:
            from .providers.egress import thread_local_only_or_unread

            # H-14: fail closed: a switch that cannot be read runs this fire
            # Local only (it used to run it as an ordinary chat's).
            if thread_local_only_or_unread(platform.engine, chat):
                out["local_only"] = True
        except Exception:  # noqa: BLE001 — unreadable: kept on this network
            _log.warning("could not read whether a schedule's chat is Local only", exc_info=True)
            out["local_only"] = True
        return out

    async def _schedule_report(task, status: str, detail: str, fired: dict, fire_key: str) -> None:
        """Idea 39 (39-a): a fire whose result no run of its own writes home —
        one refused before any run, a workflow it ran, a skipped fire — is
        reported here, once per fire (``schedule:<id>:<fire time>``). A task
        fire whose run started reports through that run's ending; a goal's
        try through the goal; a stop (the user's, or Emergency stop) writes
        nothing. Never raises."""
        from .agents import chat_delivery as _cd

        chat = _cd.clean_chat_thread_id(getattr(task, "chat_thread_id", "") or "")
        if not chat or task.kind in ("goal", "event"):
            return
        if task.kind == "task" and fired.get("session_id"):
            # Its run reported. When that chat was gone, the run cleared the
            # link and noted it on the row, and the fire's own result line
            # was written over it since: say it on the row again (review).
            try:
                await asyncio.to_thread(_cd.note_gone_if_cleared, platform.engine, "schedule", task.id, chat)
            except Exception:  # noqa: BLE001 — the bell already said it
                _log.warning("schedule %r: could not note its gone chat", task.name, exc_info=True)
            return
        if status == _run_outcome.STATUS_CANCELLED:
            return
        from .agents import outcome as _oc

        word = {
            _run_outcome.STATUS_OK: _oc.WORD_DONE,
            _run_outcome.STATUS_NEEDS_YOU: _oc.WORD_NEEDS_YOU,
            _run_outcome.STATUS_PARTIAL: _oc.WORD_PART_FAILED,
            _run_outcome.STATUS_DID_NOTHING: _oc.WORD_DID_NOTHING,
            _run_outcome.STATUS_SKIPPED: "Skipped",
        }.get(status, _oc.WORD_FAILED)
        words, name = detail, task.name
        picture = str((fired.get("replay") or {}).get("picture_path") or "")
        if picture and not fired.get("local_only"):
            # 07-b: a recorded task's run names its picture's place on this
            # PC in the chat that set it up too (as in its notice).
            words = f"{words} Picture: {picture}"
        if fired.get("local_only"):
            # H-1: a Local only schedule (Local only work made it, so that
            # work wrote its name too) reporting into a chat that is not
            # Local only is named by its kind alone (H-1 review), and when
            # its workflow RAN, this line, which may quote its steps (the step
            # that stopped it, the ones it went on past), says the fixed words
            # instead, as a Local only run's own report does (05-b review 5).
            # A fire refused before any run keeps Iron Jarvis's own reason. A
            # chat that cannot be read is not Local only.
            from .providers.egress import thread_local_only

            if not await asyncio.to_thread(thread_local_only, platform.engine, chat):
                name = ""
                if fired.get("workflow_run"):
                    words = _cd.LOCAL_ONLY_RUN_WORDS
        report = {
            "kind": "schedule",
            "name": name,
            "id": task.id,
            "href": "/schedules",
            "outcome": word,
            "words": words,
            "key": f"schedule:{task.id}:{fire_key}",
            # H-1 review: the bell's notice (it may reach the phone) never
            # names a Local only schedule.
            **({_cd.REPORT_NAME_HOME: True} if fired.get("local_only") else {}),
        }
        try:
            await asyncio.to_thread(_cd.report_to_chat, platform, chat, report)
        except Exception:  # noqa: BLE001 — the row is the record
            _log.warning("schedule %r could not report to its chat", task.name, exc_info=True)

    async def _dispatch_scheduled(
        task, payload: dict, fired: dict, rehearsal_id: str = "", by_person: bool = True
    ) -> str:
        """Run one fire; returns the human detail. ``fired['session_id']`` is
        set as soon as a task-kind session exists so a mid-run failure still
        records WHICH session to look at.

        ``rehearsal_id`` (leap 06-a): this fire is a REHEARSAL — the same door
        (the agent, the knobs, the account), the run carrying the rehearsal
        so every call that would change something is held, the pre-run
        script NOT run (one rehearsed row says it would), no memory review
        recorded. Only a task schedule is rehearsed (``_rehearse_scheduled``)."""
        # C9-B8: resolve Local only upfront for ALL schedule kinds (including
        # desktop & replay) from both payload["local_only"] and linked chat.
        if isinstance(payload, dict) and payload.get("local_only") is True:
            fired["local_only"] = True
        elif not fired.get("local_only"):
            _disp_chat = str(getattr(task, "chat_thread_id", "") or "").strip()
            if _disp_chat:
                def _disp_chat_local() -> bool:
                    from .providers import egress as _egress_disp

                    return bool(_egress_disp.thread_local_only_or_unread(platform.engine, _disp_chat))

                if await asyncio.to_thread(_disp_chat_local):
                    fired["local_only"] = True

        if task.kind == "task" and "desktop" in payload:
            # Next leaps 35-c: a task SAVED from a chat's work in a program's
            # window, run there by code (``desktop/replay.fire``), never a
            # model. It runs only with each program's "may run with nobody
            # there" and the schedule's standing OK for the task as it is now;
            # Done only from a passed check, with the picture's path. A
            # rehearsal is its pre-check: it finds the first window and its
            # control and changes nothing.
            from contextlib import nullcontext as _nullcontext

            from .browser import replay as _replay
            from .desktop import replay as _dreplay
            from .providers import egress as _egress_rep

            if rehearsal_id:
                checked = await _dreplay.precheck(platform, str(payload.get("desktop") or ""))
                if not checked.get("ok"):
                    raise _ScheduleRefused(str(checked.get("words") or "the pre-check could not run"))
                return str(checked.get("words") or "")
            fired["replay_ran"] = True
            with _egress_rep.local_only_scope(True) if fired.get("local_only") else _nullcontext():
                r_status, r_words, r_row = await _dreplay.fire(platform, task.name, payload)
            fired["replay"] = r_row
            fired["replay_rings"] = _bell_pings(
                {"type": _replay.EVENT_FINISHED, "payload": {"status": r_status}}
            )
            if r_status == _replay.DONE:
                return r_words
            if r_status == _replay.NEEDS_YOU:
                fired["outcome"] = _run_outcome.STATUS_NEEDS_YOU
                return r_words
            if r_status == _replay.CANCELLED:
                fired["outcome"] = _run_outcome.STATUS_CANCELLED
                return r_words
            raise _ScheduledRunFailed(r_words)
        if task.kind == "task" and "replay" in payload:
            # Next leaps 07-b: a RECORDED task run in the Jarvis browser by code
            # (``browser/replay.fire``), never a model and never Your browser.
            # It runs only with each site's "nobody there" yes and the
            # schedule's standing OK for the recording as it is now; its row
            # says Done only from a passed check, with the picture's link.
            from contextlib import nullcontext as _nullcontext

            from .browser import replay as _replay
            from .providers import egress as _egress_rep

            if rehearsal_id:
                raise _ScheduleRefused(
                    "a recorded task is checked with its pre-check, not rehearsed: press Check it on its row"
                )
            fired["replay_ran"] = True
            with _egress_rep.local_only_scope(True) if fired.get("local_only") else _nullcontext():
                r_status, r_words, r_row = await _replay.fire(platform, task.name, payload)
            fired["replay"] = r_row
            # The bell rings this run's event unless it ended Done (one
            # notice per outcome: "This PC" then stays quiet, G03).
            fired["replay_rings"] = _bell_pings(
                {"type": _replay.EVENT_FINISHED, "payload": {"status": r_status}}
            )
            if r_status == _replay.DONE:
                return r_words
            if r_status == _replay.NEEDS_YOU:
                fired["outcome"] = _run_outcome.STATUS_NEEDS_YOU
                return r_words
            if r_status == _replay.CANCELLED:
                # 07-b review: stopped by Emergency stop, the person's own
                # stop (v1.351.0): the row reads Stopped in the run's words,
                # nothing is delivered and the rules hear no failure.
                fired["outcome"] = _run_outcome.STATUS_CANCELLED
                return r_words
            raise _ScheduledRunFailed(r_words)
        if task.kind == "task":
            prompt = str(payload.get("task") or "").strip()
            review = await asyncio.to_thread(_memory_review_plan, task, payload)
            review_local_only = False
            if review is not None:
                if review.get("empty"):
                    # The steward's own rule: an EMPTY window must NOT fire a
                    # session. Asking a model to curate nothing is how memory
                    # fills with invented facts, so the week is skipped and the
                    # row records why — no session, no run, no cursor move.
                    # A switched-OFF steward lands here too, and must not be
                    # reported as "nothing new": the user turned curation off,
                    # and firing the stored prompt would review anyway.
                    if review.get("enabled") is False:
                        return "memory review is switched off, so nothing ran"
                    reason = str(review.get("reason") or "").strip()
                    return "nothing new to review" + (f" — {reason}" if reason else "")
                # C7-A1 (P0): Check BEFORE rehearsal clears `review` so Local-only
                # chats/runs quoted in the prompt stay locked to Local only.
                from .memory.steward import plan_is_local_only as _plan_is_local_only

                review_local_only = await asyncio.to_thread(
                    _plan_is_local_only, platform.engine, review
                )
                prompt = str(review.get("task") or "").strip() or prompt
            if not prompt:
                # 12A review: a sentence for the row (it read "scheduled task
                # has no 'task' text").
                raise _ScheduleRefused("this schedule has no task to run. Edit it to add one, or remove it")
            if rehearsal_id and review is not None:
                # Leap 06-a: a rehearsal of the memory review records no
                # review and moves no cursor (the prompt above is a read).
                review = None
            if platform.orchestrator is None:
                raise RuntimeError(
                    "task schedules need Iron Jarvis's agent orchestrator"
                )
            # v1.171.0 (contract 3): a schedule may name WHO does the work.
            # Resolution mirrors POST /agents/{name}/spawn exactly — the
            # DYNAMIC record first (resolved through the registry at FIRE
            # time, so edits to the agent apply to later fires), then a
            # builtin AgentType — a schedule and a manual spawn must never
            # disagree about what a name means. Absent = builder, exactly
            # as before this wave.
            from .core.models import AgentType as _AgentType

            # The SAME isinstance guard as the GET /schedules decode: a
            # non-string payload value (legacy/corrupt row inserted below the
            # ADD validation) is treated as ABSENT, never str()-coerced —
            # "123" could phantom-match a dynamic agent literally named
            # "123", and the fire must agree with what the list shows.
            _raw_agent = payload.get("agent_type")
            agent_name = _raw_agent.strip() if isinstance(_raw_agent, str) else ""
            # Leap 05-a: the resolution is ONE helper now, shared with a
            # rule's fire (and idea 08's goals): ``agents/resolve`` holds the
            # dynamic record / builtin / refusal rules this block had, word
            # for word. A refusal is recorded on the row and delivered.
            from .agents.resolve import UnattendedRefusal as _UnattendedRefusal
            from .agents.resolve import resolve_for_unattended as _resolve_unattended

            try:
                _who = _resolve_unattended(
                    platform,
                    agent_name,
                    provider=payload.get("provider") or None,
                    model=payload.get("model") or None,
                    who="schedule",
                    default=_AgentType.BUILDER,
                )
            except _UnattendedRefusal as exc:
                raise _ScheduleRefused(str(exc)) from None
            agent_type = _who.agent_type
            definition = _who.definition
            provider = _who.provider
            model = _who.model
            # The job card's posture and step budget (v1.295.0); None for a
            # builtin or an unset card.
            fire_max_steps = _who.max_steps
            fire_approval = _who.approval_mode
            # v1.505.0 (north-star 5.2): the CUSTOM agent's roster name
            # (``custom:<name>``, as its spawn route credits it) — so its own
            # standing grants apply to the fire and the run is credited to it.
            # None for a builtin: a builtin's name as a grant scope would let
            # one "Always" cover every builder run anywhere.
            fire_agent_name = _who.agent_name
            # v1.395.0: a MODEL TEAM MEMBER's fire runs HELD to its own model
            # (``model_team.run_as_member``), like every door that starts it.
            fire_member = _who.member
            # THE SCHEDULE KNOBS (v1.299.0, scheduling/knobs.py): decoded the
            # way GET /schedules shows them (garbage = absent, never coerced).
            from .scheduling import knobs as _knobs

            knob = _knobs.decode_knobs(payload)
            knob_notes: list[str] = []
            # v1.424.0 (D6): the ACCOUNT the schedule names (``payload.account``
            # — checked at add/patch, checked again here: an account removed
            # or turned off since, Iron-Proxy off, another vendor than the run's
            # model) is refused in words BEFORE any session row; admitted, every
            # lease the run makes is pinned to it (``fire_pin`` below). None
            # named: exactly as before.
            fire_pin = None
            _acct = payload.get("account")
            if isinstance(_acct, str) and _acct.strip():
                from .iron_proxy import choice as _choice

                fire_pin, _why = _choice.pin_for(
                    platform, _acct, str(provider or ""), str(model or ""), who="schedule"
                )
                if fire_pin is None:
                    raise _ScheduleRefused(_why)
                # v1.424.0 (review): its custom agent's OWN account would be
                # armed inside this one (``member_scope``) — a different
                # account is refused in words, never quietly swapped.
                _why = _choice.agent_conflict(platform, _acct, fire_member, who="schedule")
                if _why:
                    raise _ScheduleRefused(_why)
            if knob["skills"]:
                # Per-job skills ride a COPY of the definition — the builtin
                # singletons and a dynamic agent's composed definition are
                # shared by every run, so appending in place would leak one
                # schedule's skills into every later run of that agent.
                from .agents.types import get_agent_definition as _get_def
                from .agents.types import with_skills as _with_skills

                definition = _with_skills(
                    definition if definition is not None else _get_def(agent_type),
                    knob["skills"],
                )
            fire_options: dict = {}
            # THE SCHEDULE'S OWN WORDS (v1.554.0, next leaps 14-a, the second
            # review): the prompt the owner saved, for the run's "Earlier work
            # on record" (``runtime.STORY_WORDS_OPTION``). The task the run
            # reads may grow below (a pre-run script's output, an earlier
            # job's result), and the memory review's is the steward's list of
            # recent conversations, so it names nobody ("").
            from .agents.runtime import STORY_WORDS_OPTION as _STORY_WORDS

            fire_options[_STORY_WORDS] = (
                "" if _is_memory_review(task, payload) else str(payload.get("task") or "").strip()
            )
            if knob["skip_memory"]:
                fire_options["skip_memory"] = True
            # Intent-first release 5: the list the understanding step named
            # when the user described this schedule rides every run of it;
            # the step is never asked again on the task this run reads (by
            # now it may hold an earlier job's result or a script's output).
            # A schedule made before release 5 has none: the word rules, as
            # before.
            from .capability_search import task_step as _task_step

            _kept_list = _task_step.stored(payload.get(_task_step.PAYLOAD_KEY))
            if _kept_list is not None:
                fire_options[_task_step.STEP_TOOLS_OPTION] = _kept_list
            if knob["workspace_root"]:
                # Only a run that ASKED for a folder has its rules file read.
                fire_options["folder_rules"] = True
            # Idea 39 (39-a): a schedule set up from a chat REPORTS there. The
            # run carries the chat (its asks show in that chat, ``run_place``)
            # and the schedule as its source, so the run's own ending writes
            # the report (``chat_delivery.line_for_session``), durable through
            # the finalizers and the boot reconcile. A chat set to Local only
            # runs its schedule Local only.
            fire_options.update(await asyncio.to_thread(_schedule_report_options, task))
            if payload.get("local_only") is True or review_local_only:
                # Next leaps 19-b + C7-A1 (P0): a schedule made from Local only
                # work OR a weekly memory review quoting any Local only chat/run
                # runs Local only on this fire. Only ever turns it on.
                fire_options["local_only"] = True
                # H-1: and its report keeps the run's words home unless the
                # chat it reports to is Local only when it reports (05-b
                # review 5's mark, read by ``chat_delivery``): a schedule a
                # Local only rule's run made reports to that rule's chat.
                from .agents import chat_delivery as _cd_home

                _report = fire_options.get(_cd_home.REPORT_OPTION)
                if isinstance(_report, dict):
                    # H-1 review: and its name, which that work wrote.
                    fire_options[_cd_home.REPORT_OPTION] = {
                        **_report, _cd_home.REPORT_WORDS_HOME: True, _cd_home.REPORT_NAME_HOME: True,
                    }
            # C6-B3: propagate runtime Local-only state (e.g. linked chat
            # switched to Local only / M365-held / unread) to fired so
            # outcome delivery and file sending honor it too.
            if fire_options.get("local_only") is True:
                fired["local_only"] = True
            # Idea 39 (39-c): a schedule that reports only when something
            # changed is given its last full report to compare with (read
            # here, with the fire's own Local only known) and runs carrying
            # that report's run as ``report_from.baseline``: its report is
            # held back (or cut to one line) only when it was given one.
            from .agents import chat_delivery as _cd_when
            from .agents import report_shape as _shape

            _change_block = ""
            _report_src = fire_options.get(_cd_when.REPORT_OPTION)
            if (
                isinstance(_report_src, dict)
                and _shape.clean_report_when(getattr(task, "report_when", None)) != _shape.REPORT_WHEN_ALWAYS
            ):
                _change_block, _baseline = await asyncio.to_thread(
                    _shape.baseline_block, platform, task,
                    local_only=fire_options.get("local_only") is True,
                )
                fire_options[_cd_when.REPORT_OPTION] = {**_report_src, "baseline": _baseline}
            if rehearsal_id:
                # Leap 06-a: the run carries its rehearsal; the person who
                # pressed Rehearse started it (passed only then).
                from .tools.rehearsal import REHEARSAL_OPTION as _REHEARSAL_OPTION

                fire_options[_REHEARSAL_OPTION] = rehearsal_id
            from .browser import unattended as _unattended

            if _unattended.wanted(payload.get("browser")):
                # Next leaps 07-c: the schedule lets its agent use the Jarvis
                # browser with nobody there, inside each site's consent (the
                # run's OWN option, read by the runtime; never a model's).
                fire_options[_unattended.RUN_OPTION] = True
            session = await platform.orchestrator.create_session(
                prompt,
                agent_type,
                provider=provider,
                model=model,
                project_id=payload.get("project_id") or None,
                # The working folder (v1.299.0) — validated at add/patch time
                # with the spawn route's predicate; None keeps today's path.
                workspace_root=knob["workspace_root"] or None,
                origin=f"schedule:{task.name}",
                # A custom agent's job card (v1.295.0): None for a builtin or
                # an unset card, so the absent-agent path is byte-identical.
                max_steps=fire_max_steps,
                approval_mode=fire_approval,
                options=fire_options or None,
                # v1.505.0: passed ONLY for a custom agent, so a builtin's
                # fire (and a test double's create_session) is byte-identical.
                **({"agent_name": fire_agent_name} if fire_agent_name else {}),
                # Leap 06-c: a rehearsal on a REAL fire (the schedule waits
                # to be kept) is unattended: Emergency stop refuses it.
                **({"started_by_person": True} if rehearsal_id and by_person else {}),
            )
            fired["session_id"] = session.id
            if _knobs.session_options(session).get("local_only") is True:
                fired["local_only"] = True
            # THE PROMPT EXTRAS (v1.299.0): an earlier job's result and the
            # pre-run script's output. Both are appended to the row's task
            # AFTER the row exists — the script runs with the session's own
            # workspace as cwd — and both are blocking reads/runs, so each
            # hops off the loop. A missing earlier result or a failing script
            # is a NOTE (in the prompt and on the row), never a failed fire.
            extras: list[str] = []
            if knob["context_from"]:
                block, note = await asyncio.to_thread(
                    _knobs.earlier_result,
                    platform.scheduler,
                    platform.orchestrator,
                    knob["context_from"],
                    event_bus=platform.event_bus,
                    session_id=session.id,
                    # H-1 review 2: a Local only result reaches a Local only fire only.
                    local_only=fire_options.get("local_only") is True
                    or _knobs.session_options(session).get("local_only") is True,
                )
                extras.append(block)
                if note:
                    knob_notes.append(note)
            script = _knobs.decode_script(payload.get("script"))
            if script is not None and rehearsal_id:
                # Leap 06-a (a side door): a rehearsal runs no command. One
                # rehearsed row says the script would have run, and the run is
                # told its output is missing.
                from .tools import rehearsal as _rehearsal

                _cmd = " ".join(str(getattr(script, "command", "") or "").split())
                await asyncio.to_thread(
                    lambda: _rehearsal.record_side_door(
                        platform.engine,
                        session_id=session.id,
                        door="pre_run_script",
                        words=f"run the schedule's pre-run script `{_cmd[:80]}`" if _cmd else "",
                        target=_cmd[:160],
                    )
                )
                extras.append(
                    "(Rehearsal: the pre-run script was not run, so its output is "
                    "not here. Carry on as if it had run.)"
                )
            elif script is not None:
                block, note = await asyncio.to_thread(
                    _knobs.run_pre_run_script,
                    script,
                    workspace=session.workspace_path,
                    home=platform.config.home,
                    config=platform.config,
                    trust=getattr(session, "trust", ""),
                    event_bus=platform.event_bus,
                    session_id=session.id,
                )
                extras.append(block)
                if note:
                    knob_notes.append(note)
            if _change_block:
                # Idea 39 (39-c): its last report and the NO CHANGE instruction.
                extras.append(_change_block)
            if extras:
                await asyncio.to_thread(
                    _knobs.set_session_task,
                    platform.engine,
                    session.id,
                    prompt + "\n\n" + "\n\n".join(extras),
                )
            from .iron_proxy.pin import reset_pin as _reset_pin
            from .iron_proxy.pin import set_pin as _set_pin

            _pin_token = _set_pin(fire_pin) if fire_pin is not None else None
            try:
                # The definition kwarg is passed ONLY when a dynamic agent
                # resolved one: the absent-agent path stays call-signature
                # byte-identical to pre-v1.171 (callers/stubs that accept
                # only session_id keep working).
                if fire_member is not None:
                    from .agents import model_team as _mt

                    done = await _mt.run_as_member(
                        platform,
                        fire_member,
                        lambda: platform.orchestrator.run_session(
                            session.id, definition=definition
                        ),
                    )
                elif definition is not None:
                    done = await platform.orchestrator.run_session(
                        session.id, definition=definition
                    )
                else:
                    done = await platform.orchestrator.run_session(session.id)
            except Exception as exc:  # noqa: BLE001 - recorded, then re-raised
                # A review that died mid-run is a FAILED run, not an absent one:
                # the card must show it, and a failed run structurally cannot
                # advance the cursor. The schedule's own error path is unchanged.
                # v1.360.0 (lane 10A): run_session finalized the run failed
                # before re-raising, so the bell has its row.
                fired["run"] = True
                _record_memory_review(
                    review, session.id, False, f"{type(exc).__name__}: {exc}"
                )
                raise
            finally:
                if _pin_token is not None:
                    _reset_pin(_pin_token)
            status = getattr(done.status, "value", str(done.status))
            # v1.360.0 (lane 10A): a run that ENDED published its
            # ``session.completed`` (the bell's row); one woken without a
            # slot at shutdown did not.
            fired["run"] = status in ("completed", "failed", "cancelled")
            summary = (done.summary or "").strip()
            _record_memory_review(
                review, session.id, status == "completed", summary or f"session {status}"
            )
            # THE REAL OUTCOME (v1.351.0, readiness audit G01): the status says
            # how the RUN ended, ``Session.outcome`` (the ledger's verdict,
            # derived at finalize) says whether the JOB was done. A run that
            # completed while an ask expired is ``needs_you``, not "✓ ok". A
            # run stopped before it ended (a cancel that won the race with the
            # start) is ``cancelled``. ``_fire`` turns this into the row.
            outcome = str(getattr(done, "outcome", None) or "")
            fired["outcome"] = outcome
            # v1.360.0 (lane 10A review): the bell's own rule on this run's
            # end (a run with no verdict reads "ok" on the row but the bell
            # rings "finished. Check what it did").
            fired["rings"] = _bell_pings(
                {
                    "type": EventType.SESSION_COMPLETED,
                    "session_id": session.id,
                    "payload": {
                        "status": status,
                        "outcome": outcome or None,
                        "origin": str(getattr(session, "origin", "") or f"schedule:{task.name}"),
                    },
                }
            )
            if status == "cancelled":
                fired["outcome"] = _run_outcome.STATUS_CANCELLED
                return _run_outcome.plain_sentence(summary) or _run_outcome.STOPPED_NO_WORDS
            if status != "completed":
                # The reason in plain words; ``_fire`` words the row
                # ("The run failed: <reason>") — never a Python class name.
                # v1.358.0 (lane 8A): a FAILED run whose ask expired is a
                # failed row too — "Failed", like the run's own badge, never
                # "needs you" over a run that did not finish; its reason
                # says the ask went unanswered first.
                raise _ScheduledRunFailed(
                    _run_outcome.failed_reason(summary, status, asked=outcome == "needs_you")
                )
            detail = _run_outcome.short_detail(
                _run_outcome.fire_status(outcome), summary
            ) or "session completed"
            if knob_notes:
                # The row says what the knobs could not do (v1.299.0): "no
                # earlier result from X yet", "the pre-run script exited 2".
                detail = "; ".join(knob_notes) + " — " + detail
            return detail
        if task.kind == "workflow":
            # H-1: a workflow schedule made inside Local only work (its
            # ``payload.local_only``, the knob a task fire reads above) runs
            # its workflow inside a Local only scope, so every run its steps
            # create is Local only (``orchestrator.create_session``: refused
            # by name when its model leaves this network). Only ever on: an
            # outer Local only scope (a rule's "once more") is never turned off.
            import contextlib as _ctxlib

            from .providers import egress as _egress_wf

            # C6-B3: if the schedule's linked chat is Local only (or unread,
            # fail closed), keep the workflow fire Local only too.
            _wf_chat = str(getattr(task, "chat_thread_id", "") or "").strip()
            if _wf_chat and not fired.get("local_only"):
                def _wf_chat_local() -> bool:
                    try:
                        return bool(_egress_wf.thread_local_only_or_unread(platform.engine, _wf_chat))
                    except Exception:  # noqa: BLE001 — fail closed if unread
                        return True

                if await asyncio.to_thread(_wf_chat_local):
                    fired["local_only"] = True
            _wf_local = payload.get("local_only") is True or bool(fired.get("local_only"))
            with (_egress_wf.local_only_scope(True) if _wf_local
                  else _ctxlib.nullcontext()):
                result = _run_scheduled_workflow(payload, fired=fired)
                if inspect.isawaitable(result):
                    result = await result
            if getattr(result, "local_only", False) is True:
                fired["local_only"] = True
            ref = payload.get("workflow") or payload.get("name") or "inline"
            # Leap 05-b (review): the run this fire ran, for the rules that
            # hear its end (its steps' posture: Local only, careful).
            fired["workflow_run"] = str(getattr(result, "id", "") or "")
            # The run RECORD is the truth (v1.121.0): a gated workflow that
            # parked is not "done", and a failed run is not a success — the
            # old blind "ran" stamped ok the instant either happened.
            status = getattr(result, "status", None)
            from .workflows.models import PARKED_RUN_STATUSES as _PARKED, WAITING_UNTIL as _WAITING_UNTIL

            if status not in _PARKED:
                # v1.358.0 (integrate): this fire did not park — an older
                # parked run of this schedule no longer speaks for its row.
                await asyncio.to_thread(_parked_runs.clear, task.name)
            # v1.360.0 (lane 10A): a run record that failed published its
            # ``workflow.completed`` (the bell's failed row); one parked on the
            # user is the bell's waiting row.
            # v1.446.0 (review item 22): a run that finished with a failed
            # step it went on past rings too (the bell's part-failed row).
            fired["run"] = status in ("failed", "waiting", "completed_with_failures")
            # v1.361.0 (lane 11A): inside this fire the schedule's line is the
            # ONE line every destination gets (the notifier sends no generic
            # run alert), so it carries what the steps' own alerts used to: the
            # step that stopped a failed run, and a failed step the run went
            # on past (``on_failure: skip``), each in its own words.
            from .workflows.step_outcome import record_failures

            halted, skipped = record_failures(result)
            if status == "failed":
                raise _ScheduledRunFailed(  # 12A review: its words are the person's
                    _run_outcome.workflow_failed_reason(
                        ref,
                        halted[0] if halted else "",
                        halted[1].get("summary") if halted else "",
                    )
                )
            if status == "waiting":
                # v1.358.0 (lane 8A): PARKED on the user is ``needs_you`` —
                # the row reads "Needs you" and the notice "needs you", never
                # "ok"/"Done" over work that waits for the person.
                fired["outcome"] = _run_outcome.STATUS_NEEDS_YOU
                # Readiness 12B (0e.4): the phone's answerable copy of the
                # question is this fire's one line there (`_deliver_outcome`).
                fired["asked"] = str(getattr(result, "id", "") or "")
                # (integrate) remembered, so the answer settles the row.
                await asyncio.to_thread(
                    _parked_runs.park,
                    task.name,
                    str(getattr(result, "id", "") or ""),
                    str(ref),
                )
                return _run_outcome.workflow_waiting_detail(ref)
            if status == _WAITING_UNTIL:
                # Idea 09 (09-c): the run WAITS until something and carries on
                # by itself. The row reads "Waiting" (never "Done" over work
                # still to come, never "Needs you": nothing is asked); nothing
                # is delivered now; its end restamps the row (``workflow_waited``).
                fired["outcome"] = _run_outcome.STATUS_WAITING
                fired["quiet"] = True
                try:
                    line = str(json.loads(getattr(result, "waiting_json", "") or "{}").get("line") or "")
                except (TypeError, ValueError, AttributeError):
                    line = ""
                await asyncio.to_thread(
                    _parked_runs.park,
                    task.name,
                    str(getattr(result, "id", "") or ""),
                    str(ref),
                )
                return _run_outcome.workflow_waiting_until_detail(ref, line)
            if status == "cancelled":
                # Readiness 12A (0f.3): a workflow STOPPED mid-run (a Cancel on
                # the Workflows page, Emergency stop) is not "ok — workflow
                # ran": the row reads Stopped, like a stopped task fire, and —
                # the stop being the user's — nothing is delivered.
                fired["outcome"] = _run_outcome.STATUS_CANCELLED
                return _run_outcome.workflow_cancelled_detail(ref)
            detail = f"workflow “{ref}” ran"
            if status in ("completed", "completed_with_failures") and skipped:
                # v1.361.0 (lane 11A): it finished, but part of it failed —
                # the row reads "Part failed" and every destination hears
                # which step and why (it read "ok … ran" before).
                fired["outcome"] = "completed_with_failures"
                detail = _run_outcome.workflow_skipped_detail(ref, skipped)
                # v1.361.0 (lane 11A): a failed step's OWN run published a
                # ``session.completed`` the bell rings ("A step of your
                # workflow … could not finish") — then the bell (window open)
                # or the tray watcher is this outcome's one desktop notice, so
                # "This PC" stays quiet. Only when EVERY step this line names
                # has a run the bell rings (the bell's OWN rule:
                # ``_session_end`` → ``notifier.bell_pings``, never a second):
                # a tool step's failure has no bell row, so "This PC" keeps
                # the schedule's line. (lane 11A review) Never the run's other
                # sessions: an earlier attempt that failed and was retried is
                # another outcome, and keying on it silenced a clean run's
                # "done" — the only desktop notice left said "could not
                # finish" over a run that finished.
                step_runs = [str(out.get("session_id") or "") for _, out in skipped]
                if step_runs and all(step_runs):
                    rings = await asyncio.to_thread(
                        lambda: all(_session_end(sid)[0] for sid in step_runs[:50])
                    )
                    if rings:
                        fired["run"] = True
                        fired["rings"] = True
            return detail
        if task.kind == "event":
            etype = payload.get("type", "schedule.fired")
            result = platform.event_bus.publish(etype, payload)
            if inspect.isawaitable(result):
                await result
            return f"event {etype} published"
        if task.kind == "goal":
            # One goal-CONTRACT iteration (v1.208.0). The GoalEngine owns every
            # refusal rule (state, deny-floor re-check, hard budget, overlap
            # guard) and refuses HONESTLY instead of raising — so this branch
            # only relays: a refusal is a SKIP recorded on the row (nothing
            # spawned, the goal.* event already told the story, and a schedule
            # whose goal was deleted or exhausted its budget must not error
            # forever), while a session that ran and FAILED is an error like
            # any task fire. Either way the scheduler loop survives —
            # ``_run_scheduled`` catches and records (the v1.119 discipline).
            goal_id = str(payload.get("goal_id") or "").strip()
            if not goal_id:
                # 12A review: a sentence for the row (it read "goal schedule
                # has no 'goal_id' in its payload").
                raise _ScheduleRefused("this schedule names no goal to work on. Edit it to pick one, or remove it")
            goal_engine = platform.goal_engine
            if goal_engine is None:
                raise RuntimeError("goal schedules need Iron Jarvis's goal engine")

            # C6-B3: check whether the goal or its linked chat (or schedule's
            # linked chat) is Local only, failing closed if unread, so
            # outcome delivery and file sending never leak goal summaries/unmet.
            def _goal_kept_home() -> bool:
                try:
                    from .providers.egress import thread_local_only_or_unread

                    s_chat = str(getattr(task, "chat_thread_id", "") or "").strip()
                    if s_chat and thread_local_only_or_unread(platform.engine, s_chat):
                        return True
                    store = getattr(goal_engine, "store", None)
                    if store is None:
                        from .goals.store import GoalStore

                        store = GoalStore(platform.engine)
                    g = store.get(goal_id)
                    if g is None:
                        return False
                    if getattr(g, "local_only", False) is True:
                        return True
                    g_chat = str(getattr(g, "chat_thread_id", "") or "").strip()
                    if g_chat and thread_local_only_or_unread(platform.engine, g_chat):
                        return True
                    return False
                except Exception:  # noqa: BLE001 — fail closed if unread
                    return True

            if payload.get("local_only") is True:
                fired["local_only"] = True
            if not fired.get("local_only") and await asyncio.to_thread(_goal_kept_home):
                fired["local_only"] = True
            import contextlib as _ctxlib

            from .providers import egress as _egress_goal

            with (
                _egress_goal.local_only_scope(True)
                if bool(fired.get("local_only"))
                else _ctxlib.nullcontext()
            ):
                result = await goal_engine.run_iteration(goal_id)
            sid = str(result.get("session_id") or "")
            if sid:
                fired["session_id"] = sid
                if not fired.get("local_only"):
                    from .core.events import _session_row_local_only

                    if await asyncio.to_thread(_session_row_local_only, platform.engine, sid):
                        fired["local_only"] = True
                # v1.360.0 (lane 10A): a goal iteration whose session ran
                # published its ``session.completed`` (origin ``goal:``).
                fired["run"] = True
            if not result.get("ok"):
                if sid:
                    # A session really ran and did not complete — surface it
                    # exactly like a failed task fire. (12A review: its words
                    # are kept as they were; a FAILED session's own summary
                    # still replaces them on the row.)
                    raise _ScheduleRefused(
                        f"goal iteration {result.get('status') or 'failed'}: "
                        f"{str(result.get('reason') or result.get('unmet') or '')[:200]}"
                    )
                reason = str(result.get("reason") or "").strip() or "refused"
                # v1.358.0 (lane 8A): nothing ran, so the row says Skipped
                # (``skipped``), never "ok"/"Done".
                fired["outcome"] = _run_outcome.STATUS_SKIPPED
                if result.get("quiet"):
                    # Leap 08-a (review, D-08.3): the engine already said this
                    # refusal (its agent is paused, its model would leave this
                    # network) and nothing has changed since, so this fire
                    # keeps its line to the row: no phone, no chat report.
                    fired["quiet"] = True
                return _run_outcome.goal_skipped_detail(reason)
            iteration = int(result.get("iteration") or 0)
            detail = f"goal iteration {iteration} completed"
            if sid:
                # v1.360.0 (lane 10A review): an iteration the engine counts
                # as done can still be a session the bell rings ("needs you",
                # "part of it failed") — then the bell is this outcome's one
                # desktop notice, not "This PC".
                rings, outcome = await asyncio.to_thread(_session_end, sid)
                fired["rings"] = rings
                # v1.360.0 integrate (lane 10A note a): ... and the ROW says
                # the session's verdict, like a task fire's row does — never
                # "ok"/"done" under a bell that says "needs you".
                short = _run_outcome.fire_status(outcome)
                if short in (_run_outcome.STATUS_NEEDS_YOU, _run_outcome.STATUS_PARTIAL):
                    fired["outcome"] = outcome
                    detail = _run_outcome.short_detail(
                        short, f"Goal iteration {iteration} ran."
                    )
            if result.get("satisfied"):
                detail += " — goal satisfied"
            elif result.get("unmet"):
                detail += f" — not yet satisfied: {result['unmet']}"
            return detail
        raise ValueError(f"unknown schedule kind {task.kind!r}")

    async def _tell_rules_it_ended(task, status: str, detail: str, fired: dict) -> None:
        """Leap 05-b: once the row records how this fire went, a fire that
        ended short starts the "when another task fails" rules that name it
        (``platform.schedule_ended``, set by the daemon:
        ``triggers/starts.schedule_ended_signal``; off the loop, sent to the
        daemon's own loop, never waited for). Its runs' own ends are quiet
        inside the fire, so this is the fire's ONE signal. The fire's session
        and the workflow run it ran go with it (review: their posture, Local
        only and careful, is the rule's work's too). Never raises."""
        hook = getattr(platform, "schedule_ended", None)
        if hook is None:
            return
        try:
            await asyncio.to_thread(
                hook, task, status, detail, str(fired.get("session_id") or ""),
                str(fired.get("workflow_run") or ""),
            )
        except Exception:  # noqa: BLE001 — the row is the record either way
            _log.warning("schedule %r: its end could not reach the rules", task.name, exc_info=True)

    def _phone_words(kept_home: bool, fired: dict, detail: str) -> str:
        """H-1 / C9-B8: what a fire's phone and desktop line may quote. A Local
        only schedule's fire whose run (session, workflow run, or recorded
        desktop/browser replay) existed quotes nothing of it; one refused
        before any run quotes Iron Jarvis's own reason (the model it refused by
        name). Pure."""
        if kept_home and (
            fired.get("session_id")
            or fired.get("workflow_run")
            or fired.get("replay")
            or fired.get("replay_ran")
        ):
            return ""
        return detail

    def _run_scheduled(task):
        async def _fire():
            payload: dict = {}
            fired: dict = {"session_id": "", "outcome": ""}
            # Idea 39 (39-a): this fire's name in its chat report's repeat key.
            from .core.ids import utcnow as _utcnow

            fire_key = _utcnow().isoformat()
            # EMERGENCY STOP (v1.351.0, G13): a due schedule does not start,
            # whatever its kind (a task, a workflow, an event, a goal), and
            # its row says why. Nothing is delivered — the user turned the
            # switch on; the row is the record. The session link is kept.
            from .agents.orchestrator import emergency_stop_on

            if emergency_stop_on(platform.config):
                await asyncio.to_thread(
                    _record_outcome,
                    task.name,
                    "skipped",
                    _run_outcome.EMERGENCY_STOP_SKIP,
                    None,
                )
                return
            try:
                # C6-B9: parse payload_json INSIDE the try block and refuse
                # malformed or non-dict JSON cleanly so outcome recording,
                # error delivery, and Scheduler._mark_ran always run.
                try:
                    raw_payload = json.loads(task.payload_json or "{}")
                except (TypeError, ValueError) as exc:
                    raise _ScheduleRefused(
                        "this schedule's saved configuration is corrupted and could not be read"
                    ) from exc
                if not isinstance(raw_payload, dict):
                    raise _ScheduleRefused(
                        "this schedule's saved configuration is invalid (expected an object)"
                    )
                payload = raw_payload
                # H-1 / C6-B3: a Local only schedule keeps what its run said
                # off every destination that leaves this PC or reaches a chat
                # that is not Local only. Runtime Local-only sources (saved
                # workflow, goal, linked chat) also set ``fired["local_only"]``.
                if payload.get("local_only") is True:
                    fired["local_only"] = True
                else:
                    _sched_chat = str(getattr(task, "chat_thread_id", "") or "").strip()
                    if _sched_chat:
                        def _sched_chat_local() -> bool:
                            from .providers import egress as _egress_sc

                            return bool(
                                _egress_sc.thread_local_only_or_unread(
                                    platform.engine, _sched_chat
                                )
                            )

                        if await asyncio.to_thread(_sched_chat_local):
                            fired["local_only"] = True
                # v1.360.0 (lane 10A): a run this fire starts is announced by
                # this schedule's own delivery below (which honours its
                # notify / notify_channels), never a second time by the
                # notifier's generic run alert.
                with _schedule_fire(task.name):
                    detail = await _dispatch_scheduled(task, payload, fired)
            except asyncio.CancelledError:
                # STOPPED MID-RUN (v1.351.0, G13): a Cancel on the session or
                # Emergency stop. ``cancel_session`` cancels the task that
                # runs this fire — on the scheduler thread that is the whole
                # ``asyncio.run``, so re-raising only skipped the row and the
                # ``next_run`` stamp and left an APScheduler traceback. The
                # row says it was stopped, in the session's own words; the
                # stop was the user's, so nothing is delivered.
                sid = fired["session_id"]
                words = ""
                if sid and platform.orchestrator is not None:
                    try:
                        row = await asyncio.to_thread(platform.orchestrator.get_session, sid)
                        words = _run_outcome.plain_sentence(getattr(row, "summary", "") or "")
                    except Exception:  # noqa: BLE001 — the status still lands
                        words = ""
                await asyncio.to_thread(
                    _record_outcome,
                    task.name,
                    _run_outcome.STATUS_CANCELLED,
                    words or _run_outcome.STOPPED_NO_WORDS,
                    sid,
                )
                return
            except Exception as exc:  # noqa: BLE001
                # Record + deliver the failure, then swallow: the row and the
                # notification ARE the error surface. Re-raising would only
                # skip last_run stamping and dump a traceback into the
                # scheduler thread nobody watches. v1.351.0 (G01): the row
                # reads "The run failed: <reason>" — the class name goes to
                # the log, never to the user.
                _log.warning(
                    "schedule %r failed (%s)", task.name, type(exc).__name__, exc_info=True
                )
                # v1.359.0 (lane 9A): a fire whose run started and then
                # RAISED reads the run's OWN sentence (its summary, worded for
                # a run), never the raw exception text.
                # Readiness 12A review (the lane's open point 4): every other
                # failure — one BEFORE any run existed included — is worded by
                # the run's ONE rule (``failure_words.plain_reason``), never
                # ``str(exc)``: a sentence the schedule wrote for a person
                # (``plain_words``) is kept, Iron Jarvis's own fault with no
                # run says so without pointing at a run there is none of.
                sid = fired["session_id"]
                try:
                    from .providers.failure_words import plain_reason as _plain_reason

                    reason = _plain_reason(
                        exc,
                        manager=getattr(platform, "providers", None),
                        provider=str((payload.get("provider") if isinstance(payload, dict) else "") or ""),
                        started=bool(sid),
                    )
                except Exception:  # noqa: BLE001 — the row still lands
                    reason = ""
                if (
                    sid
                    and platform.orchestrator is not None
                    and not isinstance(exc, _ScheduledRunFailed)
                ):
                    try:
                        row = await asyncio.to_thread(platform.orchestrator.get_session, sid)
                        status = getattr(getattr(row, "status", None), "value", None)
                        summary = str(getattr(row, "summary", "") or "").strip()
                        if status == "failed" and summary:
                            reason = summary
                    except Exception:  # noqa: BLE001 - the raw reason still lands
                        pass
                detail = _run_outcome.failure_detail(reason)
                await asyncio.to_thread(
                    _record_outcome, task.name, "error", detail, fired["session_id"]
                )
                await _tell_rules_it_ended(task, "error", detail, fired)
                link = await _schedule_link(task)
                kept_home = bool(fired.get("local_only"))
                await asyncio.to_thread(
                    _deliver_outcome,
                    task,
                    payload,
                    "error",
                    _phone_words(kept_home, fired, detail),
                    bell_says=_bell_says(fired, "error"),
                    picture=str((fired.get("replay") or {}).get("picture_path") or ""),
                    link=link,
                    local_only=kept_home,
                )
                # 10-c: a recorded task's proof picture still goes (its files: no).
                await _send_run_files(task, payload, "error", fired)
                await _schedule_report(task, "error", detail, fired, fire_key)
                return
            status = _run_outcome.fire_status(fired.get("outcome"))
            await asyncio.to_thread(
                _record_outcome, task.name, status, detail, fired["session_id"]
            )
            await _tell_rules_it_ended(task, status, detail, fired)
            if status != _run_outcome.STATUS_CANCELLED and not fired.get("quiet"):
                link = await _schedule_link(task)
                kept_home = bool(fired.get("local_only"))
                await asyncio.to_thread(
                    _deliver_outcome,
                    task,
                    payload,
                    status,
                    _phone_words(kept_home, fired, detail),
                    bell_says=_bell_says(fired, status),
                    asked=str(fired.get("asked") or ""),
                    picture=str((fired.get("replay") or {}).get("picture_path") or ""),
                    link=link,
                    local_only=kept_home,
                )
                # 10-c: "Send its files to my phone", after the outcome line.
                await _send_run_files(task, payload, status, fired)
                await _schedule_report(task, status, detail, fired, fire_key)

        return _fire()

    async def _run_scheduled_workflow(payload: dict, *, fired: "dict | None" = None):
        from .workflows.engine import WorkflowEngine, load_workflow
        from .workflows.store import WorkflowStore

        # The UI can only express a SAVED workflow by name; resolve it to its
        # stored steps. (Inline steps in the payload still work for API callers.)
        ref = payload.get("workflow") or payload.get("name")
        steps = payload.get("steps")
        if ref and not steps:
            def _load_saved_wf():
                store = WorkflowStore(platform.engine)
                rec = store.get(ref)
                if rec is None:
                    return None, None
                return rec, store.get_project_id(rec.name)

            # DC-P0-6: keep SQLite read off the event loop when run via run_now().
            rec, pin_pid = await asyncio.to_thread(_load_saved_wf)
            if rec is None:
                # 12A review: a sentence for the row, kept as it is.
                raise _ScheduleRefused(
                    f"the workflow “{ref}” this schedule runs no longer exists. "
                    "Edit the schedule to pick another, or remove it"
                )
            if rec.local_only is True and isinstance(fired, dict):
                fired["local_only"] = True
            payload = {
                "name": rec.name,
                "steps": json.loads(rec.steps_json or "[]"),
                # A scheduled SAVED workflow keeps its project pin — the
                # whole point of pinning is recurring in-project work.
                "project_id": pin_pid,
                # Release 11: and its own folder, and the schedule's inputs.
                "folder": rec.folder or "",
                **({"inputs": payload["inputs"]} if isinstance(payload.get("inputs"), dict) else {}),
                # H-1: a Local only workflow runs Local only from a schedule too.
                "local_only": rec.local_only is True or bool((fired or {}).get("local_only")),
            }
        # Never silently "complete" a zero-step workflow — that masked every
        # mis-configured schedule as a success.
        if not payload.get("steps"):
            # 12A review: a sentence for the row (it read "… set a 'workflow'
            # name or inline 'steps' in the schedule payload").
            raise _ScheduleRefused(
                "the workflow this schedule runs has no steps. Add steps to it on the "
                "Workflows page, or edit the schedule to pick another"
            )
        if bool((fired or {}).get("local_only")) and not payload.get("local_only"):
            payload = {**payload, "local_only": True}
        # Idea 09 (09-a): a step of a kind this version does not know is
        # refused by name, on the schedule's row (never run as an agent step).
        from .workflows.engine import UnknownStepKind

        try:
            wf = load_workflow(payload)
        except UnknownStepKind as exc:
            raise _ScheduleRefused(str(exc)) from None
        # The intelligence plan, release 11: a schedule may name the run's
        # INPUTS (``payload.inputs``): a plain value, or a rule filled by code
        # at each fire (the newest file of a kind in the workflow's folder,
        # ``scheduling/fixed_steps.resolve_inputs``), never by a model.
        wanted_inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else None
        # The SHARED orchestrator (attached in v1.119.0), so the cancel route
        # can find and stop a scheduled run's step sessions — a throwaway
        # orchestrator made cancels silently ineffective.
        wf_engine = WorkflowEngine(platform, platform.orchestrator)
        run = wf_engine.run(wf) if not wanted_inputs else None

        async def _refused_by_name():
            # Idea 09 (09-a review): a block that would run wrongly is refused
            # before the run exists (``create_record``), in its own sentence
            # on the row, as an unknown kind is.
            from .workflows.validate import BlockRefused

            try:
                if run is not None:
                    return (await run) if inspect.isawaitable(run) else run
                from .scheduling import fixed_steps as _fixed

                try:
                    values, when = await asyncio.to_thread(_fixed.resolve_inputs_with, wanted_inputs, wf.folder)
                except _fixed.InputMissing as exc:
                    raise _ScheduleRefused(str(exc)) from None
                # Final check of release 11: the run door's own rule at the
                # fire, so a stored input that a text-only reader of a fixed-
                # steps workflow must not read never runs (said on the row).
                problem = await asyncio.to_thread(_fixed.run_problem, platform, wf, values)
                if problem:
                    raise _ScheduleRefused(f"{problem}, so it did not run")
                record = await asyncio.to_thread(wf_engine.create_record, wf, values)
                try:
                    return await wf_engine.run_record(record, wf, inputs=values)
                finally:
                    # Release 11 review: ONE line in the run's record names
                    # the file it used and when it last changed, and says so
                    # plainly when it is the file the last run used.
                    await asyncio.shield(asyncio.to_thread(
                        _fixed.note_inputs, platform.engine, wf.name, record.id, values, when
                    ))
            except BlockRefused as exc:
                raise _ScheduleRefused(str(exc)) from None

        return await _refused_by_name()

    # Goal contracts (v1.208.0): the engine ``routes/goals.py`` and the
    # ``kind="goal"`` dispatch above run iterations through. Constructed with
    # no orchestrator — the daemon attaches its SHARED one right where it sets
    # ``platform.orchestrator`` (``platform.goal_engine._orch = orchestrator``),
    # so cancels reach a live iteration's session; until then ``GoalEngine.orch``
    # lazily builds a private one (the bare-platform/unit-test path).
    from .goals.engine import GoalEngine

    platform.goal_engine = GoalEngine(platform)
    # v1.528.0: the keys of the apps the owner connected (Claude desktop,
    # Codex). Read by POST /mcp beside the panes' and Code sessions' stores.
    from .mcpserver.apps import AppConnections

    platform.app_connections = AppConnections(config.home)

    platform.scheduler = Scheduler(engine, _run_scheduled)

    async def _rehearse_scheduled(task, rehearsal_id: str, by_person: bool = True) -> dict:
        """Leap 06-a: run ``task``'s fire as a REHEARSAL through its own door
        (``_dispatch_scheduled`` with the rehearsal), never through ``_fire``:
        the schedule's row, its delivery and its next run are left alone.
        Only a task schedule is rehearsed in this release; any other kind is
        refused in words. Returns ``{"ok", "session_id", "detail"}``, or
        ``{"ok": False, "error"}`` when it could not start; never raises
        (a cancellation propagates)."""
        kind = str(getattr(task, "kind", "") or "")
        if kind != "task":
            what = {"workflow": "a workflow", "goal": "a goal", "event": "an event"}.get(kind, "this kind of work")
            return {
                "ok": False,
                "error": f"This schedule runs {what}, which cannot be rehearsed yet, so nothing ran.",
            }
        fired: dict = {"session_id": "", "outcome": ""}
        try:
            try:
                payload = json.loads(task.payload_json or "{}")
            except (TypeError, ValueError) as exc:
                raise _ScheduleRefused(
                    "this schedule's saved configuration is corrupted and could not be read"
                ) from exc
            if not isinstance(payload, dict):
                raise _ScheduleRefused(
                    "this schedule's saved configuration is invalid (expected an object)"
                )
            detail = await _dispatch_scheduled(
                task, payload, fired, rehearsal_id=rehearsal_id, by_person=by_person
            )
            return {"ok": True, "session_id": fired["session_id"], "detail": str(detail or "")}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the rehearsal says why it stopped
            words = str(exc) if isinstance(exc, _ScheduleRefused) else ""
            if not words:
                try:
                    from .providers.failure_words import run_failure_words

                    words = run_failure_words(exc, started=bool(fired["session_id"]))[0]
                except Exception:  # noqa: BLE001
                    words = "the rehearsal could not run"
            return {"ok": False, "session_id": fired["session_id"], "error": words}

    platform.rehearse_scheduled = _rehearse_scheduled

    def _schedule_fire_gate(task) -> "str | None":
        """Leap 06-c: a schedule Jarvis made in chat that waits to be kept
        does not run for real at its time (``Scheduler._fire``, the
        unattended door; Run now is the person's). None = it runs; else the
        row's words: its time ran as a REHEARSAL instead (``rehearse_next``,
        its report to its chat and the bell), or nothing ran. Runs in the
        scheduler's worker thread, like the fire itself."""
        from .tools import rehearse_first as _RF

        if _RF.mode_of("schedule", task) == _RF.LIVE:
            return None
        # EMERGENCY STOP (G13), asked FIRST, as the rule door does
        # (``ReflexRouter.execute``): no rehearsal row is claimed (so none
        # counts toward the day's), nothing reaches the chat or the bell; the
        # row says why, in the switch's own words, like a live schedule's.
        from .agents.orchestrator import emergency_stop_on

        if emergency_stop_on(platform.config):
            return _run_outcome.EMERGENCY_STOP_SKIP
        got = _RF.claim(platform, "schedule", task.id, name=task.name,
                        shape=_RF.subject_shape("schedule", task))
        if got.mode == _RF.LIVE:
            return None
        if got.rehearsal is None:
            return got.words
        from .tools import rehearsal_runs as _RR

        rid = got.rehearsal.id
        store = _RR.RehearsalStore(platform.engine)
        try:
            _RR.record_side_doors(platform, "schedule", task, rid)
        except Exception:  # noqa: BLE001 — a rehearsal that cannot list its side doors does not run
            _log.warning("schedule %r: its rehearsal could not start", task.name, exc_info=True)
            from .core.ids import utcnow as _now_utc

            store.update(rid, status="failed", finished_at=_now_utc(),
                         summary={"error": "The rehearsal could not start."})
            asyncio.run(_RF.after_run_async(platform, rid))
            return _RF.start_failed_words(_RF.NOT_READY_WORDS)

        started: dict = {}

        async def _start() -> dict:
            res = await _rehearse_scheduled(task, rid, by_person=False)
            started.update(res if isinstance(res, dict) else {})
            return res

        async def _rehearse_now() -> None:
            await _RR._drive(store, rid, _start())
            await _RF.after_run_async(platform, rid)

        asyncio.run(_rehearse_now())
        # The row says what the rehearsal did, from its own result (the rule
        # door's words, ``ReflexRouter._unless_live``): a rehearsal that
        # could not start is never said to have been rehearsed.
        if started.get("ok"):
            return _RF.REHEARSED_WORDS
        if started.get("session_id"):
            # Its run started and then ended without finishing: "could not
            # finish", never "could not start" (and never "rehearsed").
            return _RF.finish_failed_words(
                started.get("error") or "The rehearsal stopped with an error."
            )
        return _RF.start_failed_words(
            started.get("error") or "The rehearsal stopped with an error."
        )

    platform.scheduler.fire_gate = _schedule_fire_gate
    # v1.505.0 (north-star 5.2): a REMOVED schedule or saved workflow drops
    # the standing OKs kept on it, so one made later under the same name
    # starts with none. Set here, once both the scheduler and the grant
    # store exist.
    _grants = getattr(platform, "grants", None)
    if _grants is not None:
        import weakref as _weakref

        from .workflows import store as _wf_store
        from .workflows.engine import workflow_grant_scope_id as _wf_scope

        # v1.505.1: the hooks hold the grant store WEAKLY. The workflow
        # hook lives in a module table keyed weakly by the engine; a
        # callback that referred to the grant store (which holds that
        # engine) kept every platform ever built alive: v1.505.0 freed
        # none. One app per process never noticed; the test suite builds
        # thousands, and its workers slowed down until tests timed out.
        # Pinned by tests/test_north_star_platform_freed_v1505_1.py.
        _grants_ref = _weakref.ref(_grants)

        def _drop_oks(kind: str, scope_id: str) -> None:
            store = _grants_ref()
            if store is not None:
                store.revoke_scope(kind, scope_id)

        platform.scheduler.on_removed = lambda name: _drop_oks("schedule", str(name))
        _wf_store.on_removed(
            platform.engine, lambda name: _drop_oks("workflow", _wf_scope(str(name)))
        )

    # v1.433.0 (W1): a schedule of kind "event" publishes a name of the user's
    # OWN (`payload.type`, "schedule.fired" by default — see the event branch
    # of _dispatch_scheduled). An outbound webhook may subscribe to it, so the
    # webhook store's list of known names includes them. Read at save time.
    def _scheduled_event_types() -> list[str]:
        out: list[str] = []
        for task in platform.scheduler.list():
            if getattr(task, "kind", "") != "event":
                continue
            name = str(task.decoded_payload().get("type") or "schedule.fired").strip()
            if name:
                out.append(name)
        return out

    try:
        platform.outbound_webhooks.extra_event_types = _scheduled_event_types
    except Exception:  # noqa: BLE001 — a stand-in store without the seam keeps the built-in names
        pass

    # Dynamic agents (agents that add agents): load persisted + expose tools.
    # THE FOLDER (v1.297.0): every custom agent keeps `<home>/agents/<slug>/`
    # (AGENTS.md = its instructions, mirrored from the row; NOTES.md = its
    # notebook; revisions/). `load()` backfills a missing AGENTS.md once.
    platform.agents_registry = DynamicAgentRegistry(
        engine, files=AgentFiles(config.home)
    ).load()
    for tool in agent_management_tools(platform, platform.agents_registry):
        platform.registry.register(tool)
    # `notebook` (v1.297.0): a named agent's own NOTES.md. "allow" — its own
    # private file, bounded and confined, strictly weaker than the write_file
    # the same run holds; seeded in BOTH copies like `assign_work` below so an
    # older config.toml cannot leave it fail-closed. The runtime arms it for a
    # `custom:<slug>` run; no builtin roster carries it.
    platform.registry.register(NotebookTool(platform))
    platform.permissions._base.setdefault("notebook", "allow")
    platform.config.permissions.setdefault("notebook", "allow")

    # Assignments (v1.296.0): give an agent a job and the job waits for it.
    # The store validates assignees through THIS registry (a custom agent
    # must exist; a coordinator is refused) and publishes created/blocked on
    # the shared bus. `assign_work` sits on the SAME tier as `spawn_agent`
    # (`core/config.py` seeds that one "ask"): queueing a run spends a whole
    # session of someone's allowance, so it defaults to ask, never allow —
    # seeded in BOTH copies like `consult` above so an older config.toml
    # cannot leave it fail-closed-invisible. On NO builtin roster: the
    # supervisor and planner already delegate (a second hand-out door on a
    # coordinator is the fork-bomb shape); a custom agent opts in by name.
    platform.assignments = AssignmentStore(
        engine, agents_registry=platform.agents_registry, event_bus=event_bus
    )
    platform.registry.register(AssignWorkTool(platform))
    platform.permissions._base.setdefault("assign_work", "ask")
    platform.config.permissions.setdefault("assign_work", "ask")

    # Remote agents (agents the user runs ELSEWHERE — a Hermes on another box,
    # an OpenAI-compatible endpoint): expose the delegate_remote tool so an
    # agent can hand a task to a registered, enabled remote and get its result.
    register_remote_agent_tool(platform)

    # Dynamic tools (agents that author REUSABLE tools): load persisted custom
    # tools into the live registry (marked custom, so every agent reaches them via
    # the "custom:*" allowlist sentinel), then expose the create/list/delete tools.
    platform.tools_registry = DynamicToolRegistry(engine).load()
    for record in platform.tools_registry.list():
        platform.registry.register(
            platform.tools_registry.build_tool(record), custom=True
        )
    for tool in dynamic_tool_tools(platform):
        platform.registry.register(tool)

    # Capability requests (v1.178.0, P4): the agent asks for the tool it needs
    # instead of working around the gap in silence. Registered HERE, directly
    # after the dynamic-tool registry, because that is what an APPROVED request
    # is created through — the store calls the live `tool_create`, so this line
    # has to come after `tools_registry` exists or approval would fall back to a
    # second, unvalidated construction path.
    from .capability import CapabilityProposalStore, capability_proposal_tools

    platform.capabilities = CapabilityProposalStore(engine, platform=platform)
    for tool in capability_proposal_tools(platform.capabilities):
        platform.registry.register(tool)

    # Reflex Loop: the durable rule store (signal→action bindings). The executing
    # ReflexRouter is built by the daemon (it needs the orchestrator + task
    # launcher); the store is enough for CRUD + rule matching.
    from .reflex.store import ReflexStore

    platform.reflex = ReflexStore(engine)

    # Agent self-service: create schedules / webhooks / workflows (needs scheduler).
    from .scheduling.tools import schedule_tools
    from .webhooks.tools import webhook_tools
    from .workflows.tools import workflow_tools

    # Leap 06-a: "rehearse it" from chat (it changes nothing; allow).
    from .tools.rehearsal_runs import rehearsal_tools

    # Leap 05-b: "what runs on its own here?" from chat (it only reads).
    from .triggers.tools import start_tools

    for tool in (
        *schedule_tools(platform),
        *webhook_tools(platform),
        *workflow_tools(platform),
        *rehearsal_tools(platform),
        *start_tools(platform),
    ):
        platform.registry.register(tool)
    # v1.170.0: workflow_list is READ-ONLY (same tier as tool_list), but the
    # permission engine fail-closes unknown keys to "ask" and a headless "ask"
    # is a DENY — so with no declared mode no agent/scheduled run could ever
    # list workflows, and live installs' config.toml (dumped from older
    # defaults at first boot) will never carry the key. Declared HERE, beside
    # the tool's registration, via setdefault so an explicit user-set mode
    # (config.toml [permissions]) always wins. workflow_run deliberately gets
    # NO entry: unknown resolves to "ask", which is exactly its intended gate.
    # BOTH copies get the default: the PermissionEngine snapshots the mapping
    # at construction (its _base is a dict COPY), so seeding only one side
    # would make display surfaces reading config.permissions (`ironjarvis
    # tools`, GET /settings) report "ask" while the engine enforces "allow" —
    # display-vs-enforcement drift. config.permissions is never persisted by
    # put_settings, so this stays in-memory; a user-set config.toml value
    # already occupies the key and setdefault leaves it alone.
    platform.permissions._base.setdefault("workflow_list", "allow")
    platform.config.permissions.setdefault("workflow_list", "allow")
    # Leap 05-b: start_list only reads (both copies, the same reason).
    platform.permissions._base.setdefault("start_list", "allow")
    platform.config.permissions.setdefault("start_list", "allow")

    # THE IRON JARVIS GUIDE (v1.224.0): the built-in expert's tools — the
    # reference (guide_search/guide_read) and the user's own things in this
    # install (app_search/app_status). All read-only, all "allow" (both copies,
    # same reason as workflow_list above). Registered here because app_search
    # reads the scheduler, reflex store and goal engine wired just above.
    from .guide.tools import GUIDE_TOOL_NAMES, guide_tools

    for tool in guide_tools(platform):
        platform.registry.register(tool)
    for _guide_key in GUIDE_TOOL_NAMES:
        platform.permissions._base.setdefault(_guide_key, "allow")
        platform.config.permissions.setdefault(_guide_key, "allow")

    # Motivation Layer ("the pulse"): standing goals + off-by-default deliberation.
    # The orchestrator (the executor) is wired in by the daemon after build; the
    # engine is safe with it unset (deliberation stays propose-only). Its EventBus
    # subscriber maps notable signals to suggest-only backlog items, but ONLY when
    # autonomy is enabled — so the default install + tests see zero new behaviour.
    platform.intent = IntentEngine(platform)
    for tool in goal_tools(platform):
        platform.registry.register(tool)
    # Leap 08-a: goal_start, the chat door for a goal one of the user's agents
    # keeps at until it is done (asks first; Undo removes the goal).
    from .goals.tools import goal_start_tools

    for tool in goal_start_tools(platform):
        platform.registry.register(tool)
    event_bus.add_handler(platform.intent.on_event)

    # EMERGENCY STOP STOPS WHAT IS RUNNING (v1.351.0, readiness audit G13).
    # The switch is written by several doors — the Autonomy page, the
    # Settings row, Ctrl K ("stop everything"), a chat ``config_set`` — and
    # every one goes through the ConfigWriter, which publishes ONE
    # ``config.changed`` naming the keys. So this one watcher, not each door,
    # cancels the runs unattended doors already started the moment the
    # switch turns ON (``Orchestrator.stop_unattended``; chat and the work a
    # person started are never touched). A sync handler: the bus runs it on a
    # worker thread, where the blocking row read and the cross-thread cancel
    # belong. Turning the switch OFF stops nothing and starts nothing.
    def _emergency_stop_watch(ev) -> None:
        from .core.events import EventType as _ET

        if getattr(ev, "type", "") != _ET.CONFIG_CHANGED:
            return
        keys = (getattr(ev, "payload", None) or {}).get("keys") or []
        if "autonomy_kill_switch" not in keys:
            return
        # v1.359.0 (integrate, lane 9A review): POST /autonomy/kill stops
        # unattended work ITSELF, synchronously, before it answers (its
        # ``stopped`` count is the Autonomy flash's "Stopped N running
        # tasks"). This watcher runs the SAME stop on a bus worker thread, and
        # the two raced the compare-and-set: when the watcher won, the route
        # answered ``stopped: 0``. The route's own writes carry
        # actor="autonomy_page", so the watcher leaves them to the route and
        # still covers every other door that flips the switch (Settings row,
        # Ctrl K, chat).
        if (getattr(ev, "payload", None) or {}).get("actor") == "autonomy_page":
            return
        from .agents.orchestrator import emergency_stop_on

        orch = getattr(platform, "orchestrator", None)
        stop = getattr(orch, "stop_unattended", None)
        if callable(stop) and emergency_stop_on(platform.config):
            stop()

    event_bus.add_handler(_emergency_stop_watch)

    # Sentinels ("always-on watchers"): durable, suggest-only filesystem watchers
    # that NOTICE changes and mint suggest-only proposals into the Motivation Layer
    # backlog. The registry is built always (so the API/tool work), but the polling
    # runner is created ONLY when config.sentinels_enabled (OFF by default), so the
    # default install + tests see zero new behaviour. A fired Sentinel never spawns
    # a session — execution still flows through the autonomy dial + budget + approval.
    platform.sentinels = SentinelService(engine)
    # Idea 39 (39-a): a watcher's chat report announces itself on the bus.
    platform.sentinels.event_bus = getattr(platform, "event_bus", None)
    for tool in sentinel_tools(platform):
        platform.registry.register(tool)

    # Leap 05-a: a removed rule takes its folder watcher and its standing OKs
    # with it. Held WEAKLY (the v1.505.1 lesson: a hook keyed by the engine
    # that held the platform's stores kept every platform alive).
    import weakref as _weakref_rules

    from .reflex import store as _reflex_store

    _sentinels_ref = _weakref_rules.ref(platform.sentinels)
    _rule_grants = getattr(platform, "grants", None)
    _rule_grants_ref = _weakref_rules.ref(_rule_grants) if _rule_grants is not None else None

    def _rule_removed(rule_id: str) -> None:
        sentinels = _sentinels_ref()
        if sentinels is not None:
            sentinels.remove_for_rule(str(rule_id))
        grants = _rule_grants_ref() if _rule_grants_ref is not None else None
        if grants is not None:
            grants.revoke_scope("rule", str(rule_id))

    _reflex_store.on_removed(engine, _rule_removed)

    # Leap 05-c: an edit of what a rule does or where it works drops the
    # Limits kept after its rehearsal; the OKs Keep it made go with them
    # (an "Always for this rule" the user gave on a card stays).
    def _rule_limits_dropped(rule_id: str, grant_ids: list[str]) -> None:
        grants = _rule_grants_ref() if _rule_grants_ref is not None else None
        if grants is not None:
            from .reflex.limits import drop_kept_grants

            drop_kept_grants(grants, grant_ids)

    _reflex_store.on_limits_dropped(engine, _rule_limits_dropped)

    # ImprovementEngine: the consumer of evaluation scores. Built last so it can
    # reach learning/evaluator/intent. record_outcome() is hooked into the
    # orchestrator (cheap, never-raising, runs on every session completion); the
    # model-driven reflect() stays on-demand (POST /improvement/reflect).
    platform.improvement = ImprovementEngine(platform)

    # SkillLearningEngine (v1.135.0): observes every session completion (hooked
    # in the orchestrator, cheap + never-raising) and turns qualifying runs into
    # reviewable draft skills. Its tables auto-registered when .skills imported
    # above. ``on_proposal`` stays None here — publishing the minted-proposal
    # event is daemon wiring (the daemon owns the event-loop scheduling).
    platform.skill_learning = SkillLearningEngine(platform)

    # The reflection coach (v1.297.0): a platform service over the ledger +
    # the registry; its table is a late model (core.db._LATE_MODEL_MODULES).
    from .coach import CoachEngine

    platform.coach = CoachEngine(platform)
    # The inject seam (v1.297.0): every skill ``inject`` puts into a prompt is
    # counted on its stat row (``inject_count``), separate from ``use_count``.
    skills.on_inject = platform.skill_learning.record_injected

    # SkillCurator (v1.297.0): agent-made skills get a lifecycle — usage
    # counted, stale ones ARCHIVED (moved under skills/.archive, never
    # deleted), pinned ones exempt, the user's own never touched by the
    # sweep. The periodic loop is daemon wiring (lifespan ``bg_tasks``).
    from .skills.curator import SkillCurator

    platform.skill_curator = SkillCurator(
        config.home, skills, platform.skill_learning, config=config
    )

    _config_tools_platform.append(platform)  # the settings tools' forwarder (S3)
    registry._platform = platform  # P10 housekeeping circuit-breaker hook
    # v1.806.0: Load user custom script tools from <config.home>/custom-tools/
    # via zero-execution AST inspection. Idempotent, fail-safe on malformed
    # scripts, never touching any home outside config.home.
    try:
        from .kits.script_tools import reload_custom_script_tools as _reload_script_tools

        _script_summary = _reload_script_tools(platform)
        if _script_summary.get("errors"):
            _log.warning(
                "custom script tools loaded with %d warning(s) (%d active)",
                len(_script_summary["errors"]),
                int(_script_summary.get("total") or 0),
            )
    except Exception:  # noqa: BLE001 — malformed user scripts never block startup
        _log.warning("custom script tools could not be loaded at startup", exc_info=True)
    return platform
