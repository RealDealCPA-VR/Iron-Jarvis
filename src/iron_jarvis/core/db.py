"""SQLite persistence (§22 default backend).

Synchronous SQLModel engine. SQLite operations are local and fast, so the async
runtime calls these directly; swapping to Postgres+pgvector is an engine-URL
change.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import sys
import threading
import time
import weakref
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, URL, event, text
from sqlmodel import Session, SQLModel, create_engine

from .events import Event
from .models import EventRecord

logger = logging.getLogger("iron_jarvis.db")


#: How long SQLite waits for the single writer before raising "database is
#: locked" (``PRAGMA busy_timeout``, milliseconds).
BUSY_TIMEOUT_MS = 30_000


def pool_timeout_for(busy_timeout_ms: int) -> float:
    """The pool's connection wait for a given busy_timeout — ABOVE it, always.

    CL6 (v1.232.0, audit Wave 6): SQLAlchemy's QueuePool default is 30 s, the
    same as ``busy_timeout``. Measured with 30 writers behind a 32 s external
    lock: the 15 holding a connection failed with "database is locked" while
    the 15 queued behind them failed with "QueuePool limit of size 5 overflow
    10 reached, connection timed out" — a pool message that sends the reader
    hunting for a connection leak when the disease is ONE stuck writer. With
    the pool waiting 5 s longer, the holders time out first, hand their
    connections on, and every caller that fails says "database is locked".
    """
    return busy_timeout_ms / 1000 + 5


def make_engine(db_path: str | Path, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> Engine:
    path = Path(db_path)
    is_memory = str(db_path) == ":memory:"
    if not is_memory:
        path.parent.mkdir(parents=True, exist_ok=True)
    url: str | URL = "sqlite://" if is_memory else URL.create("sqlite", database=str(path))
    # In-memory engines use a thread-local pool that takes no timeout.
    # v1.837.0: right-size the file-backed pool (4 warm + 24 overflow = 28 max
    # concurrency, same peak capacity as before, with 1800 s recycle) so idle
    # daemons retain far fewer per-connection SQLite page caches in RAM.
    pool_kw: dict[str, Any] = (
        {}
        if is_memory
        else {
            "pool_size": 4,
            "max_overflow": 24,
            "pool_recycle": 1800,
            "pool_timeout": pool_timeout_for(busy_timeout_ms),
        }
    )
    engine = create_engine(url, connect_args={"check_same_thread": False}, **pool_kw)

    # Harden SQLite for a long-lived daemon with a background-scheduler thread
    # and the async loop both writing: WAL lets readers not block writers, and a
    # generous busy_timeout makes a brief lock wait instead of raising
    # "database is locked" (which EventBus would otherwise swallow, silently
    # dropping a persisted event). In-memory DBs can't use WAL.
    wal_initialized = False

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _rec):  # pragma: no cover - exercised at runtime
        nonlocal wal_initialized
        cur = dbapi_conn.cursor()
        try:
            # DC-P0-4: busy_timeout MUST run FIRST so PRAGMA journal_mode=WAL
            # waits for a contended writer instead of failing immediately with
            # "database is locked" (default timeout=0).
            cur.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            if not is_memory:
                if not wal_initialized:
                    cur.execute("PRAGMA journal_mode=WAL")
                    wal_initialized = True
                # v1.837.0 RAM guardrail: cache_size is PER CONNECTION (up to 28
                # in QueuePool), so cap at -4000 (4 MB) to cut idle SQLite page
                # cache footprint in half while keeping warm reads fast; skip
                # for :memory:.
                cur.execute("PRAGMA cache_size=-4000")
                cur.execute("PRAGMA temp_store=MEMORY")
                # Keep mmap_size off on Windows (avoids virtual-address bloat
                # and Win32 file-replace/restore lock hazards).
                if sys.platform != "win32":
                    try:
                        cur.execute("PRAGMA mmap_size=268435456")
                    except Exception:  # noqa: BLE001 — platforms/FS that disallow mmap
                        pass
            cur.execute("PRAGMA synchronous=NORMAL")
        finally:
            cur.close()

    # A writer stuck past busy_timeout is logged ONCE per engine (CL6): SQLite
    # cannot name the holder, so the waiter and its statement are the clue —
    # every later caller fails the same way and would only repeat the line.
    locked_logged = False

    @event.listens_for(engine, "handle_error")
    def _note_stuck_writer(ctx):  # pragma: no cover - exercised at runtime
        nonlocal locked_logged
        if (
            locked_logged
            or getattr(_EVENT_FLUSH_TLS, "short_probe", False)
            or "database is locked" not in str(ctx.original_exception)
        ):
            return
        locked_logged = True
        logger.warning(
            "SQLite writer stuck past busy_timeout (%.0f s): %s waited on %r — "
            "one writer holds the database; later lock errors are not logged again",
            busy_timeout_ms / 1000,
            threading.current_thread().name,
            (ctx.statement or "")[:120],
        )

    return engine


#: Bump when a NON-additive migration is added to ``_MIGRATIONS``. Additive
#: column changes self-heal via ``_reconcile_additive_columns`` and need no bump.
SCHEMA_VERSION = 1

#: version -> migration callable(engine). Empty today (additive changes are
#: handled automatically); the runner exists so future non-additive migrations
#: can be applied in order at boot instead of bricking an existing DB.
_MIGRATIONS: dict[int, "callable"] = {}


#: Hot ordering/filter columns that lack an index (the *_id columns are already
#: indexed in the models). Backs the event feed + prune (created_at), list_sessions
#: ordering, and transcript queries — unindexed they full-scan a growing table.
_HOT_INDEXES = (
    ("ix_eventrecord_created_at", "eventrecord", "created_at"),
    ("ix_session_created_at", "session", "created_at"),
    ("ix_agentrun_created_at", "agentrun", "created_at"),
    ("ix_memoryrecord_created_at", "memoryrecord", "created_at"),
    # TX-01 audit timeline queries order/filter tool invocations by time over a
    # table that was previously unbounded + unindexed on created_at.
    ("ix_toolinvocation_created_at", "toolinvocation", "created_at"),
    # v1.296.0: the dispatcher reads "queued for <agent>" every tick and the
    # project Board asks "what waits in this project".
    ("ix_assignment_assignee_status", "assignment", "assignee, status"),
    ("ix_assignment_project_status", "assignment", "project_id, status"),
    # v1.304.0: a project world asks "which rooms belong to this project" and
    # the General world "which belong to none". The model declares
    # ``index=True``, but the reconciler adds a column to an EXISTING table
    # without its index — this line gives an old install the same index a
    # fresh one gets (same name as SQLModel's, so a fresh DB is a no-op).
    ("ix_agentthreadrecord_project_id", "agentthreadrecord", "project_id"),
    # v1.311.0: the chat sidebar re-lists threads after EVERY autosave, newest
    # first with a LIMIT (GET /chat/threads). Without this index SQLite builds a
    # temp B-tree over every thread on each reply; with it, the LIMIT reads the
    # newest N rows straight off the index (contract W3-3).
    ("ix_chatthreadrecord_updated_at", "chatthreadrecord", "updated_at"),
    # v1.333.0: the home's status line (GET /ui/status-line) and the bell's
    # GET /sessions/interrupted ask "which jobs did a restart cut off in the
    # last 3 days", newest first, on every poll. Without this index SQLite
    # scanned every session row each time; with it, the range and the ORDER BY
    # read straight off the index (routes/sessions.interrupted_rows).
    ("ix_session_interrupted_at", "session", "interrupted_at"),
    # v1.335.0: a chat's own usage (GET /chat/threads/{id}/usage) sums the
    # session_id="chat" run rows stamped with that thread.
    ("ix_agentrun_thread_id", "agentrun", "thread_id"),
    # v1.529.0: a chat hand-off asks "did this turn already start a run" on
    # every create that names one (``agents.hand_off_guard``). Same name as
    # SQLModel's, so a fresh DB is a no-op.
    ("ix_session_handed_from_turn", "session", "handed_from_turn"),
    # Idea 39 (39-a): the chat a record set up from a chat reports to. The
    # models declare ``index=True``; an older table gets the column from the
    # reconciler and its index here (same names as SQLModel's).
    ("ix_scheduledtaskrecord_chat_thread_id", "scheduledtaskrecord", "chat_thread_id"),
    ("ix_sentinelrecord_chat_thread_id", "sentinelrecord", "chat_thread_id"),
    ("ix_goalcontract_chat_thread_id", "goalcontract", "chat_thread_id"),
    ("ix_workflowrunrecord_chat_thread_id", "workflowrunrecord", "chat_thread_id"),
    ("ix_nighttaskrecord_chat_thread_id", "nighttaskrecord", "chat_thread_id"),
    # Leap 05-a: a rule made in a chat reports there too, and a rule-mode
    # watcher names the rule it starts.
    ("ix_reflexrule_chat_thread_id", "reflexrule", "chat_thread_id"),
    ("ix_sentinelrecord_rule_id", "sentinelrecord", "rule_id"),
    # Next leaps 03-a: a suggestion from the owner's own record is looked up
    # by its kind and by what it is about (motivation/notices).
    ("ix_proposalrecord_kind", "proposalrecord", "kind"),
    ("ix_proposalrecord_subject_key", "proposalrecord", "subject_key"),
    # S4: /routing/quality filters AgentRun by local provider names/prefixes.
    ("ix_agentrun_provider", "agentrun", "provider"),
    # Wave 2 hot-path indexes: eliminate full table scans on undo prune, older
    # message paging, session-scoped event feeds, session status/agent filters,
    # and durable chat turn boot reconciliation.
    ("ix_undojournal_created_at", "undojournal", "created_at"),
    ("ix_chatoldermessage_thread_seq", "chatoldermessage", "thread_id, seq"),
    ("ix_eventrecord_session_created", "eventrecord", "session_id, created_at"),
    ("ix_eventrecord_type_created", "eventrecord", "type, created_at"),
    ("ix_chatturnrecord_status", "chatturnrecord", "status"),
    ("ix_chatturnrecord_home_started", "chatturnrecord", "home, started_at"),
    # DC-P0-3: composite indexes for slim workflow polls, durable turn cleanup,
    # tool-scoped queries, project-scoped session listings, and origin queries.
    ("ix_workflowrunrecord_status_started", "workflowrunrecord", "status, started_at"),
    ("ix_chatturnrecord_status_updated", "chatturnrecord", "status, updated_at"),
    ("ix_toolinvocation_tool_created", "toolinvocation", "tool, created_at"),
    ("ix_session_project_created", "session", "project_id, created_at"),
    ("ix_session_origin_created", "session", "origin, created_at"),
)

#: Partial hot indexes (WHERE clause). Kept separate from ``_HOT_INDEXES`` so
#: tests iterating 3-tuples over ``_HOT_INDEXES`` stay compatible.
#: - ``ix_agentrun_parent_id_not_null`` (DC-P1-3): backs ``GET /sessions/teams``
#:   and ``interrupted_rows`` EXISTS checks without indexing solo runs.
#: - ``ix_session_live_status`` (DC-P0-3): backs active/queued session counts
#:   while leaving ``status = 'FAILED'`` on ``ix_session_interrupted_at``.
_PARTIAL_HOT_INDEXES = (
    (
        "ix_agentrun_parent_id_not_null",
        "agentrun",
        "parent_id, created_at",
        "parent_id IS NOT NULL",
    ),
    (
        "ix_session_live_status",
        "session",
        "status",
        "status IN ('ACTIVE', 'QUEUED')",
    ),
)


def _ensure_indexes(engine: Engine) -> None:
    """Create the hot-column indexes if missing (idempotent — runs every boot;
    create_all won't add a new index to an already-existing table)."""
    with engine.begin() as conn:
        for name, table, column in _HOT_INDEXES:
            try:
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})"))
            except Exception:  # noqa: BLE001 — a missing table/column must never brick boot
                pass
        for name, table, column, predicate in _PARTIAL_HOT_INDEXES:
            try:
                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column}) "
                        f"WHERE {predicate}"
                    )
                )
            except Exception:  # noqa: BLE001 — a missing table/column must never brick boot
                pass


#: Next leaps 40-b: the reply's stamp on every tool call
#: (``ToolInvocation.turn_id`` / ``thread_id``). NOT in :data:`_HOT_INDEXES`:
#: building an index reads the WHOLE table, and the tool-call table is the
#: largest one an old install has (measured: 1.5 s for 300,000 rows, more
#: from a cold disk), so ``init_db`` never builds them and start-up is never
#: held up. The daemon builds them beside start-up, on a worker thread
#: (``daemon/app._turn_stamp_indexes_boot``). PARTIAL (``WHERE … IS NOT
#: NULL``): every row an older version wrote has no stamp, so nothing of the
#: old table is written into them, and ``turn_id = ?`` / ``IN (…)`` still
#: use them. Until they exist a reply's changes are read without them.
TURN_STAMP_INDEXES = (
    ("ix_toolinvocation_turn_id", "toolinvocation", "turn_id"),
    ("ix_toolinvocation_thread_id", "toolinvocation", "thread_id"),
)


def ensure_turn_stamp_indexes(engine: Engine) -> list[str]:
    """Build the missing :data:`TURN_STAMP_INDEXES`; returns the names it
    built (``[]`` when they were there). BLOCKING (one read of the table per
    missing index): callers run it on a worker thread, never on the event
    loop and never in ``init_db``. Never raises."""
    built: list[str] = []
    try:
        with engine.connect() as conn:
            have = {
                str(r[0])
                for r in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'toolinvocation'")
                )
            }
        for name, table, column in TURN_STAMP_INDEXES:
            if name in have:
                continue
            try:
                with engine.begin() as conn:
                    conn.execute(
                        text(
                            f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column}) "
                            f"WHERE {column} IS NOT NULL"
                        )
                    )
                built.append(name)
            except Exception:  # noqa: BLE001 — a reply's changes are still read without it
                logger.warning("could not build the index %s", name, exc_info=True)
    except Exception:  # noqa: BLE001
        logger.warning("could not check the reply-stamp indexes", exc_info=True)
    return built


#: The FTS5 virtual table behind history search (``src/iron_jarvis/search/``).
#: Deliberately created with RAW DDL and deliberately NOT a SQLModel
#: ``table=True`` model: ``_reconcile_additive_columns`` walks
#: ``SQLModel.metadata.tables`` and would try to ``ALTER`` a *virtual* table on
#: every boot. Leaving it unmapped is what keeps the reconciler away from it.
#: Own-content (not ``content='...'`` external-content) so a delete is a plain
#: ``DELETE ... WHERE rowid IN (...)`` that no other subsystem's bulk delete can
#: corrupt — see ``search/index.py``'s module docstring for the full rationale.
_FTS_TABLE = "searchdoc_fts"
_FTS_DDL = (
    f"CREATE VIRTUAL TABLE IF NOT EXISTS {_FTS_TABLE} "
    "USING fts5(text, title, tokenize='porter unicode61')"
)


def _register_search_models() -> None:
    """Put ``searchdocrecord`` into ``SQLModel.metadata`` BEFORE ``create_all``
    and ``_reconcile_additive_columns`` run.

    Nothing else imports ``search.models`` at daemon boot, so without this the
    doc table is absent from the metadata while the reconciler walks it — and a
    future ADDITIVE column on :class:`~iron_jarvis.search.models.SearchDocRecord`
    would then never self-heal on an existing ``.ironjarvis`` DB. Creating the
    table later (in :func:`_ensure_fts`) does not help: ``checkfirst=True`` sees
    a table that already exists and adds nothing. The failure is SILENT — index
    writes swallow their exceptions, so history search would just quietly index
    nothing forever. Pinned by
    ``tests/test_search_index.py::test_search_doc_table_is_registered_before_the_reconciler``.
    """
    try:
        from ..search import models as _search_models  # noqa: F401
    except Exception:  # noqa: BLE001 — search is additive; never brick boot
        logger.warning("history-search models unavailable", exc_info=True)


def _register_profile_models() -> None:
    """Put ``userprofilerecord`` into ``SQLModel.metadata`` BEFORE ``create_all``
    and ``_reconcile_additive_columns`` run — same reason as
    :func:`_register_search_models`.

    The profile is read by the prompt seams through ``ProfileStore``, which is
    imported LAZILY inside those seams (they must not pay for the package on a
    turn that has no profile). So at boot nothing has imported
    ``profile.models`` yet, the table would be missing from the metadata while
    the reconciler walks it, and a future additive column on
    :class:`~iron_jarvis.profile.models.UserProfileRecord` would never self-heal
    on an existing ``.ironjarvis`` DB — silently, since every seam swallows its
    own errors. v1.145.0 adds exactly such a column (the voice card's
    provenance), so this is load-bearing, not defensive. Pinned by
    ``tests/test_profile_v1144.py::test_profile_table_is_registered_before_the_reconciler``.
    """
    try:
        from ..profile import models as _profile_models  # noqa: F401
    except Exception:  # noqa: BLE001 — the profile is additive; never brick boot
        logger.warning("user-profile models unavailable", exc_info=True)


#: Modules whose SQLModel tables are created LAZILY — by a store's ``__init__``
#: calling ``__table__.create(checkfirst=True)`` when a route first constructs
#: it — rather than by ``create_all`` at boot.
#:
#: Every one of them is a silent-migration bug waiting to happen, and v1.151.2
#: is the third time this has bitten. The shape is always the same:
#:
#: * a FRESH database works, because the lazy ``create`` builds the table with
#:   whatever columns the model currently has — so tests, which mint a new DB
#:   per case, are green;
#: * an EXISTING database does not, because ``checkfirst=True`` sees the table
#:   and adds nothing, while ``_reconcile_additive_columns`` never had a chance
#:   to ALTER it — it walks ``SQLModel.metadata.tables``, and nothing had
#:   imported the module at boot, so the table simply was not there to walk.
#:
#: The user's daemon hit this on ``agentthreadrecord.chat_thread_id`` (v1.150.0):
#: "no such column" on every @mention, while the whole suite passed.
#:
#: Importing the module here puts its table in the metadata BEFORE create_all
#: and the reconciler run. Pinned generally by
#: ``tests/test_lazy_table_migrations.py`` — which asserts that no table in a
#: freshly-built DB is missing from the metadata, so a FOURTH one cannot
#: reintroduce this quietly.
#: ``agents.remote`` is here even though ``platform.py`` happens to import it at
#: module load: relying on that is relying on an UNRELATED module's import list
#: never changing. This module is the one that has to reconcile these tables, so
#: it takes responsibility for registering them.
_LATE_MODEL_MODULES = (
    "..agents.threads",       # AgentThreadRecord — the panel/round-table store
    "..agents.remote",        # RemoteAgentRecord
    "..memory.proposals",     # MemoryProposalRecord — the steward's queue
    "..workflows.store",      # WorkflowPinRecord
    "..context.store",        # CompactionRecord — the compaction cache
    "..worklist.models",      # WorklistItem — durable per-item checkpoints
    "..capability.models",    # CapabilityProposalRecord — the agent's asks
    "..goals.models",         # GoalContractRecord — goal contracts (v1.208.0)
    "..browser.models",       # BrowserPairing — the paired browser (v1.235.0)
    "..assignments.models",   # AssignmentRecord — a job that waits for its agent (v1.296.0)
    "..coach.models",         # CoachProposalRecord — the reflection coach's queue (v1.297.0)
    "..core.grants",          # StandingGrantRecord — approvals remembered by arguments (v1.299.0)
    "..media.models",         # MediaJobRecord — a generation finishing in the background (v1.346.0)
    "..harness.library_models",  # HarnessLibraryRecord — a folder's lessons + harness edits (v1.370.0)
    "..agents.team_record",   # TeamRoleRun — the model team's record per (member, role) (v1.395.0)
    "..harness.attempt_spend",  # AttemptSpendRecord — an attempt's metered spend (v1.397.0)
    "..harness.night",        # NightTaskRecord — a coding task queued for the night (v1.398.0)
    "..harness.night_morning",  # NightSummaryRecord — one night's Last night summary (v1.399.0)
    "..brain.models",         # BrainProfileRecord + BrainPendingWrite — the durable brain (v1.406.0)
    "..harness.ci_fix",       # CiWatchRecord — a pull request's checks watched and fixed (v1.406.0)
    "..harness.pr_comments",  # PrCommentRecord — a pull request's review comments (26-a)
    "..harness.github_issues",  # GithubWatchRecord + GithubIssueRecord — issues labelled for Tonight (26-c)
    "..harness.pr_comments_night",  # NightAnswerRecord — review comments answered overnight (26-d)
    "..hosted.models",        # HostedSessionRecord — a Code-view session (Build, v1.409.0)
    "..agents.team_findings",  # TeamFinding — a reviewer's finding and what became of it (v1.423.0)
    "..agents.team_notes",    # TeamNote + TeamNoteState — a member's accepted working habits (v1.423.0)
    "..workmap.models",       # WorkEntry — the work record: what was done, in which folder (v1.491.0)
    "..peers.models",         # PeerRecord — another computer paired with this one (v1.497.0)
    "..context.older_messages",  # ChatOlderMessage — messages past a live window (v1.499.3, 48-b)
    "..documents.source_store",  # SourceMark — where each figure a chat read sits (v1.549.0)
    "..improve.models",       # NightReviewRecord — what one night's review did (17-a)
    "..improve.outcome_models",  # OutcomeRecord + LessonStatRecord + AgentStatRecord (moved from improvement/)
    "..fleet.pull_models",    # ModelDownload — a model downloaded from the library (next leaps 43-a)
    "..tools.rehearsal_store",  # RehearsalRecord — a rehearsal of a rule or a schedule (leap 06-a)
    "..capability_search.miss_models",  # CapabilityMiss + MissGroup — what you asked for that Iron Jarvis can't do yet (20-a)
    "..capability_search.learned_models",  # WentWrong + WentWrongGroup + AskedExample — what replies teach (intent-first release 6)
    "..harness.scoreboard",   # CodingOutcome — what became of each piece of coding work (leap 28-a)
    "..checks.record",        # CheckRecord — what Iron Jarvis itself checked (intelligence plan, release 5)
    "..daemon.chat_kept",     # ChatKept — what a chat keeps between replies (intelligence plan, release 7)
    "..scheduling.offers",   # ScheduleOfferRecord — an offer to run a repeated task by itself (next leaps 19-b)
    "..learning.repeat_line",  # RepeatWatchRecord — a task done one time short of a repeat (next leaps 19-c)
    "..harness.landing",      # LandRecord — one press of Merge all that passed (25-a)
    "..improve.report_models",  # ProblemReportRecord — a problem Iron Jarvis could send to its team (problem reports 2c)
    "..agents.run_notes",     # RunNote — a note sent to a run while it works (next leaps 39-b)
    "..documents.versions",   # DocVersion — a version of a document changed on the canvas (next leaps 34-a)
    "..memory.excluded",      # MemoryExcluded — what not to bring up again (next leaps 15-b)
    "..browser.jarvis_sites",  # JarvisBrowserSite — the sites the Jarvis browser may open (next leaps 07-a)
    "..providers.forecast",   # AccountRate — how much of a window an account's tokens take (next leaps 46-b)
    "..desktop.programs",  # DesktopApp + DesktopNever — the programs Jarvis may read (next leaps 35-a)
    "..browser.replay",  # JarvisReplayRun — a recorded task's runs in the Jarvis browser (next leaps 07-b)
    "..desktop.replay",  # DesktopReplayRun — a saved desktop task's runs (next leaps 35-c)
    "..phone.models",         # PhoneDevice — a phone paired with this PC (next leaps 11-a)
    "..memory.meaning_history",  # MeaningVector — past chats and past work found by meaning (next leaps 16-c)
    "..microapps.models",     # MicroAppRecord — on-demand sealed micro-apps in chat side canvas
)


def _register_late_models() -> None:
    """Import the lazily-created tables so the reconciler can see them."""
    import importlib

    for mod in _LATE_MODEL_MODULES:
        try:
            importlib.import_module(mod, package=__package__)
        except Exception:  # noqa: BLE001 — never brick boot over a table import
            logger.warning("late model %s unavailable", mod, exc_info=True)


def _ensure_fts(engine: Engine) -> None:
    """Create or migrate the history-search substrate (idempotent, every boot).

    Two halves, both best-effort:

    1. ``searchdocrecord`` — the ordinary mapped row table. Belt-and-braces:
       :func:`_register_search_models` already imported the module so
       ``create_all`` built it, but the explicit ``create(checkfirst=True)``
       covers a DB where that step was skipped, so the substrate is never one
       missing import away from silently not existing.
    2. ``searchdoc_fts`` — the 2-column ``(text, title)`` FTS5 virtual table
       (see ``_FTS_DDL`` and ``search.index.ensure_fts_schema``). Migrates an
       existing 1-column ``(text)`` table atomically at ``init_db`` so
       ``SearchIndex._probe()`` stays strictly read-only in steady state
       (``DECISION 4``). A SQLite build WITHOUT FTS5 raises here; that is
       expected and swallowed, and ``SearchIndex.available()`` then degrades
       search to a LIKE scan with an honest ``mode: "basic"`` rather than 500ing.

    Same bare-``try`` discipline as ``_ensure_indexes``: a missing table must
    never brick boot.
    """
    try:
        from ..search.models import SearchDocRecord  # registers the mapped table

        SearchDocRecord.__table__.create(bind=engine, checkfirst=True)
    except Exception:  # noqa: BLE001 — search is additive; never brick boot
        logger.warning("history-search doc table unavailable", exc_info=True)
    try:
        from ..search.index import ensure_fts_schema

        if ensure_fts_schema(engine):
            return
    except Exception:  # noqa: BLE001 — search index unavailable; fall back to raw DDL
        logger.debug("ensure_fts_schema unavailable; falling back to raw FTS5 DDL", exc_info=True)
    try:
        with engine.begin() as conn:
            conn.execute(text(_FTS_DDL))
    except Exception:  # noqa: BLE001 — no FTS5 in this SQLite build
        logger.warning("FTS5 unavailable; history search will use the LIKE fallback")


#: Where the shared :class:`~iron_jarvis.search.SearchIndex` is parked: ON THE
#: ENGINE OBJECT itself, not in a module-level map.
#:
#: A ``WeakKeyDictionary[Engine, SearchIndex]`` was tried first and is a TRAP
#: here: ``SearchIndex`` holds ``self.engine``, so the dictionary's (strong)
#: value keeps its own (weak) key alive and the entry can never expire —
#: measured: 5 of 5 engines still reachable after every external reference was
#: dropped and ``gc.collect()`` ran twice. That immortalizes every engine ever
#: built, with its connection pool and open SQLite file handles, across a
#: 2000-test suite that mints one per daemon. Hanging the index off the engine
#: makes the lifetimes exactly identical with no global state at all.
#: Pinned by ``tests/test_search_sync.py::test_the_index_cache_does_not_pin_engines``.
_SEARCH_INDEX_ATTR = "_ironjarvis_search_index"
_SEARCH_INDEX_LOCK = threading.Lock()

#: ONE lock for every conversation write — ``PUT``/``DELETE /chat/threads/{id}``,
#: ``CommThreadStore.append`` and ``AgentThreads._append``.
#:
#: These were three independent locks until v1.142.0, which was fine while each
#: seam only touched its own row. It stopped being fine the moment all three also
#: wrote the shared history index: ``SearchIndex`` holds an internal lock across
#: its statements, so seam A (already holding SQLite's single writer) waiting for
#: the index lock, while seam B holds the index lock and waits for the writer, is
#: a genuine deadlock. It resolves only when ``busy_timeout`` fires 30s later —
#: and the failed flush then leaves B's Session unusable, so B's ``commit()``
#: raises ``PendingRollbackError`` and the user's message is GONE. Measured on
#: 12 concurrent writers: 30ms / 0 errors before the index, 66s / 2 LOST WRITES
#: with three locks, 30ms / 0 errors with one.
#:
#: Serializing all three costs nothing real — SQLite admits ONE writer anyway, and
#: a global chat lock measured FASTER than lock-free (8 concurrent PUTs to 8
#: threads: 59ms vs 153ms wall) because it replaces busy-wait retries with a
#: clean queue. RLock so a seam may nest (a route that appends and then saves).
#: Pinned by ``tests/test_search_sync.py::test_the_three_write_locks_never_deadlock_each_other``.
CONVERSATION_WRITE_LOCK = threading.RLock()

#: Ids read per keyset page when ``prune_events`` expires history-search docs.
#: Bounded on purpose — a boot prune over a large backlog must stay O(page),
#: not O(backlog). Small enough that a test can page it, big enough that a real
#: prune issues a handful of statements.
_PRUNE_ID_PAGE = 1000


def search_index(engine: Engine) -> Any:
    """The shared history-search index for *engine* — or ``None`` if the search
    package can't be imported at all.

    Lives HERE rather than in ``search/`` because the five write seams that need
    it span four packages (``daemon/routes``, ``comm``, ``agents``, and this
    module) and all of them already import ``core.db``; a per-call
    ``SearchIndex(engine)`` would instead re-run the FTS5 capability probe on
    every chat autosave, every phone message, and every round entry. The import
    is deliberately LAZY (function-local): ``search.index`` imports
    ``session_scope`` from this module, so a module-level import would close the
    cycle.

    Never raises — a caller that gets ``None`` simply skips indexing, exactly
    like every other seam guard.
    """
    try:
        index = getattr(engine, _SEARCH_INDEX_ATTR, None)
        if index is not None:
            return index
        with _SEARCH_INDEX_LOCK:
            index = getattr(engine, _SEARCH_INDEX_ATTR, None)
            if index is None:
                from ..search import SearchIndex  # lazy: breaks the import cycle

                index = SearchIndex(engine)
                try:
                    setattr(engine, _SEARCH_INDEX_ATTR, index)
                except Exception:  # noqa: BLE001 — a slotted/mock engine
                    # Un-cacheable engine (a test double with __slots__): still
                    # hand back a working index, just an unshared one.
                    logger.debug("engine will not hold the search index", exc_info=True)
            return index
    except Exception:  # noqa: BLE001 — search is additive; never break a caller
        logger.warning("history-search index unavailable for this engine", exc_info=True)
        return None


#: Metadata key holding ``<schema_fingerprint>:<sqlite_schema_version>`` (S4).
#: When both the Python metadata/index/migration signature AND SQLite's own
#: ``PRAGMA schema_version`` (auto-bumped by SQLite on any DDL — CREATE, ALTER,
#: DROP) still match the stamp, an unchanged restart skips ``create_all`` and
#: 70+ ``PRAGMA table_info`` scans in ``init_db``.
SCHEMA_STAMP_KEY = "schema_stamp"


def _schema_fingerprint() -> str:
    """Deterministic digest of every registered table/column, hot index, FTS
    DDL, and migration version. Any model/index/migration change invalidates
    the stamp and triggers the full ``init_db`` DDL & reconcile pass."""
    sig = {
        "v": SCHEMA_VERSION,
        "m": sorted(int(k) for k in _MIGRATIONS),
        "t": [
            (tname, [(c.name, str(c.type)) for c in tbl.columns])
            for tname, tbl in sorted(SQLModel.metadata.tables.items())
        ],
        "ix": list(_HOT_INDEXES),
        "pix": list(_PARTIAL_HOT_INDEXES),
        "fts": (_FTS_TABLE, _FTS_DDL),
    }
    raw = json.dumps(sig, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _schema_stamp_matches(engine: Engine, fp: str) -> bool:
    """True iff *engine* already matches *fp* and SQLite's ``PRAGMA
    schema_version`` is unchanged since ``init_db`` stamped it (meaning zero
    out-of-band DDL — including ``ALTER TABLE DROP COLUMN`` or ``DROP TABLE`` —
    has occurred). Any read error returns False so full init runs safely."""
    try:
        with engine.connect() as conn:
            sv_row = conn.execute(text("PRAGMA schema_version")).first()
            if not sv_row:
                return False
            db_sv = int(sv_row[0])
            rows = dict(
                conn.execute(
                    text(
                        "SELECT key, value FROM _ironjarvis_meta "
                        "WHERE key IN (:k_stamp, 'schema_version', :k_older)"
                    ),
                    {"k_stamp": SCHEMA_STAMP_KEY, "k_older": OLDER_KEPT_SINCE_KEY},
                ).all()
            )
        return (
            rows.get(SCHEMA_STAMP_KEY) == f"{fp}:{db_sv}"
            and rows.get("schema_version") == str(SCHEMA_VERSION)
            and bool(rows.get(OLDER_KEPT_SINCE_KEY))
        )
    except Exception:  # noqa: BLE001 — fresh/uninitialized DB or missing meta table
        return False


def _write_schema_stamp(engine: Engine, fp: str) -> None:
    """Record ``<fp>:<sqlite_schema_version>`` after full ``init_db`` succeeds.
    Pure DML (never bumps ``PRAGMA schema_version``). Never raises."""
    try:
        _ensure_meta(engine)
        with engine.begin() as conn:
            sv_row = conn.execute(text("PRAGMA schema_version")).first()
            if not sv_row:
                return
            stamp = f"{fp}:{int(sv_row[0])}"
            conn.execute(
                text(
                    "INSERT INTO _ironjarvis_meta(key,value) VALUES(:k,:v) "
                    "ON CONFLICT(key) DO UPDATE SET value=:v"
                ),
                {"k": SCHEMA_STAMP_KEY, "v": stamp},
            )
    except Exception:  # noqa: BLE001 — a boot never fails on the fast-path stamp
        logger.debug("could not write schema stamp", exc_info=True)


def init_db(engine: Engine) -> None:
    _register_search_models()  # MUST precede create_all + the reconciler
    _register_profile_models()  # ...and so must this one (same failure mode)
    _register_late_models()  # ...and every lazily-created table (v1.151.2)
    fp = _schema_fingerprint()
    if _schema_stamp_matches(engine, fp):
        return
    SQLModel.metadata.create_all(engine)
    _reconcile_additive_columns(engine)
    _ensure_indexes(engine)
    _ensure_fts(engine)
    run_migrations(engine)
    note_older_kept_since(engine)
    _write_schema_stamp(engine, fp)


#: 48-b (idea 48, "Scroll back forever"): when THIS database was first opened
#: by a version that keeps the oldest messages of phone chats, coding sessions
#: and round-tables. Before it they were cut at their caps (200, 200, 400),
#: and nothing on disk says whether one was: a conversation of those kinds
#: made since this moment lost nothing; one made before may have. Written
#: once by :func:`init_db`, never moved; read by ``daemon.chat_append``.
OLDER_KEPT_SINCE_KEY = "older_kept_since"


def note_older_kept_since(engine: Engine) -> None:
    """Write :data:`OLDER_KEPT_SINCE_KEY` (now, UTC) unless it is there.
    Never raises: a database that cannot take it reads as "not known"."""
    try:
        _ensure_meta(engine)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO _ironjarvis_meta(key,value) VALUES(:k,:v) "
                    "ON CONFLICT(key) DO NOTHING"
                ),
                {"k": OLDER_KEPT_SINCE_KEY, "v": datetime.now(timezone.utc).isoformat()},
            )
    except Exception:  # noqa: BLE001 — a start never fails on this stamp
        logger.warning("could not note when older messages started being kept", exc_info=True)


def older_kept_since(engine: Engine) -> datetime | None:
    """:data:`OLDER_KEPT_SINCE_KEY` as an aware UTC time, or None when it is
    missing or unreadable (then nothing older is claimed). BLOCKING."""
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT value FROM _ironjarvis_meta WHERE key=:k"), {"k": OLDER_KEPT_SINCE_KEY}
            ).first()
        if not row or not row[0]:
            return None
        when = datetime.fromisoformat(str(row[0]))
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001 — unsure is "not known"
        return None


#: v1.504.0 (north-star plan 4.3): the file that says a database was set aside
#: (which file, when, why) — beside the database, in the home. It stays until
#: the owner ANSWERS it (restores a backup, or keeps the fresh start); while it
#: is unanswered the backup rotation keeps every archive older than it
#: (``maintenance.prune_backups``), and Everything › Status, Settings and
#: ``ironjarvis doctor`` say so.
SET_ASIDE_MARKER = "database-set-aside.json"


def set_aside_marker_path(home: str | Path) -> Path:
    return Path(home) / SET_ASIDE_MARKER


def write_set_aside_marker(home: str | Path, set_aside_as: str | Path, reason: str, *, at: Any = None) -> None:
    """Record that the database was set aside as ``set_aside_as`` (v1.504.0).
    An earlier unanswered marker is kept in ``earlier`` (the FIRST one is
    what the backups are held for). Atomic; never raises — a boot that has
    already set the file aside must still start."""
    from .ids import utcnow

    path = set_aside_marker_path(home)
    entry = {
        "file": str(set_aside_as),
        "at": (at or utcnow()).isoformat(timespec="seconds"),
        "reason": str(reason)[:400],
    }
    prior = read_set_aside_marker(home)
    data: dict[str, Any] = dict(entry)
    if prior is not None:
        data["earlier"] = [*prior.get("earlier", []), {k: prior[k] for k in ("file", "at", "reason") if k in prior}]
        data["first_at"] = prior.get("first_at") or prior.get("at")
    else:
        data["first_at"] = entry["at"]
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        logger.error("could not record that the database was set aside (%s)", set_aside_as, exc_info=True)


def read_set_aside_marker(home: str | Path) -> "dict[str, Any] | None":
    """The UNANSWERED set-aside marker, or None (none, answered, unreadable)."""
    try:
        data = json.loads(set_aside_marker_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("answered_at"):
        return None
    return data


def answer_set_aside_marker(home: str | Path, answer: str, *, backup: str = "") -> bool:
    """Mark the set-aside marker answered (``"restored"`` with the backup's
    name, or ``"kept_fresh"``). The file is KEPT with the answer, so what
    happened stays on record. Returns False when there was nothing to answer."""
    from .ids import utcnow

    data = read_set_aside_marker(home)
    if data is None:
        return False
    data["answered_at"] = utcnow().isoformat(timespec="seconds")
    data["answer"] = answer
    if backup:
        data["restored_from"] = backup
    path = set_aside_marker_path(home)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return False
    return True


def quarantine_db(db_path: str | Path, reason: str) -> "Path | None":
    """Rename a corrupt DB so a fresh one can take its place. Returns the
    quarantine path. The corrupt file is KEPT (never deleted) so data can be
    salvaged / restored later, and so are its -wal/-shm sidecars: they MOVE
    beside it as ``<dead>-wal`` / ``<dead>-shm`` (v1.499.3) — the WAL holds
    every transaction since the last checkpoint, and opening the quarantined
    copy replays it.

    v1.504.0 (north-star plan 4.3): the app then started EMPTY with only a log
    line, and within a week the backup rotation had pruned every archive that
    held the real data. A marker is now written beside the database
    (:func:`write_set_aside_marker`) so the owner is shown it with one press to
    restore, and the backups older than it are kept until it is answered."""
    from .ids import utcnow

    path = Path(db_path)
    try:
        stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    except Exception:  # noqa: BLE001
        stamp = "corrupt"
    dead = path.with_name(path.name + f".corrupt-{stamp}")
    try:
        moved = path.exists()
        if moved:
            path.replace(dead)
        for sfx in ("-wal", "-shm"):
            side = Path(str(path) + sfx)
            if side.exists():
                side.replace(Path(str(dead) + sfx))
    except OSError:
        return None
    if moved and str(db_path) != ":memory:":
        write_set_aside_marker(path.parent, dead, reason)
    logger.error(
        "QUARANTINED corrupt database %s -> %s (%s). Starting with a fresh DB; "
        "run `ironjarvis repair` to restore your latest backup.",
        path, dead, reason,
    )
    return dead


def _db_is_corrupt(db_path: str | Path) -> bool:
    """True ONLY if the file is a genuinely MALFORMED SQLite DB (vs a transient
    lock / disk-full / permission error). Uses a fresh raw connection so it never
    depends on a half-failed engine. A lock/busy is NOT corruption."""
    import sqlite3

    try:
        con = sqlite3.connect(str(db_path))
        try:
            row = con.execute("PRAGMA integrity_check(1)").fetchone()
        finally:
            con.close()
        return not row or row[0] != "ok"
    # OperationalError SUBCLASSES DatabaseError, so it must be caught FIRST
    # (v1.499.3): in the other order a locked or cannot-open file read as
    # corruption and a healthy database was quarantined.
    except sqlite3.OperationalError:
        return False  # locked / busy / cannot-open — environmental, NOT corruption
    except sqlite3.DatabaseError:
        return True  # "file is not a database" / header corruption


#: A valid SQLite database (or a 0-byte new file) begins with this 16-byte magic.
_SQLITE_MAGIC = b"SQLite format 3\x00"

#: In-memory pre-migrated blank SQLite file bytes keyed by ``_schema_fingerprint()``.
#: Holds ONLY raw bytes (never an Engine, connection, or Platform) so repeat
#: fresh-DB boots (e.g. ~12,000 tests) copy a ready schema in ~2 ms instead of
#: executing ~860 DDL/migration/index statements every time.
_TEMPLATE_LOCK = threading.Lock()
_BLANK_DB_TEMPLATES: dict[str, bytes] = {}
_BLANK_DB_TEMPLATE_MAX = 4
_ORIG_INIT_DB: Any = None
_ORIG_RECONCILE_ADDITIVE: Any = None
_ORIG_ENSURE_INDEXES: Any = None
_ORIG_ENSURE_FTS: Any = None
_ORIG_RUN_MIGRATIONS: Any = None
_ORIG_CREATE_ALL: Any = None


def _template_seed_allowed() -> bool:
    """True only when no DDL/migration helper has been monkeypatched by a test."""
    if _ORIG_INIT_DB is None:
        return False
    return (
        init_db is _ORIG_INIT_DB
        and _reconcile_additive_columns is _ORIG_RECONCILE_ADDITIVE
        and _ensure_indexes is _ORIG_ENSURE_INDEXES
        and _ensure_fts is _ORIG_ENSURE_FTS
        and run_migrations is _ORIG_RUN_MIGRATIONS
        and SQLModel.metadata.create_all == _ORIG_CREATE_ALL
    )


def _blank_db_bytes(fp: str) -> bytes | None:
    """Return (building once per schema fingerprint) a migrated blank SQLite file."""
    with _TEMPLATE_LOCK:
        cached = _BLANK_DB_TEMPLATES.get(fp)
    if cached is not None:
        return cached
    import tempfile

    with _TEMPLATE_LOCK:
        cached = _BLANK_DB_TEMPLATES.get(fp)
        if cached is not None:
            return cached
        with tempfile.TemporaryDirectory(prefix="ij_db_tpl_") as td:
            tpl_path = Path(td) / "template.db"
            tpl_eng = make_engine(tpl_path)
            try:
                init_db(tpl_eng)
                with tpl_eng.connect() as conn:
                    conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
                    conn.exec_driver_sql("PRAGMA journal_mode=DELETE")
            finally:
                tpl_eng.dispose()
            raw = tpl_path.read_bytes()
        if len(_BLANK_DB_TEMPLATES) >= _BLANK_DB_TEMPLATE_MAX:
            _BLANK_DB_TEMPLATES.clear()
        _BLANK_DB_TEMPLATES[fp] = raw
        return raw


def _seed_blank_db(path: Path) -> bool:
    """Seed a brand-new/empty DB path from the cached blank schema template."""
    if not _template_seed_allowed():
        return False
    try:
        if path.exists() and path.stat().st_size > 0:
            return False
    except OSError:
        return False
    try:
        _register_search_models()
        _register_profile_models()
        _register_late_models()
        fp = _schema_fingerprint()
        raw = _blank_db_bytes(fp)
        if not raw:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return True
    except Exception:  # noqa: BLE001 — fall back to standard create_all path
        return False


def open_db(db_path: str | Path) -> Engine:
    """Open + initialize the DB, self-healing a CONFIRMED-corrupt one so the daemon
    still boots — WITHOUT ever destroying a healthy DB.

    1. Cheap header precheck (16 bytes): a non-empty file that isn't a SQLite DB is
       quarantined BEFORE SQLAlchemy opens it (no lingering handle blocks the
       rename), then replaced with a fresh DB. This is the common "won't boot"
       header-corruption case.
    2. Otherwise try init_db. On failure, distinguish real corruption from a
       transient/environmental error (lock, disk full, read-only) via a raw
       ``integrity_check``: ONLY a confirmed-malformed file is quarantined; a
       lock/disk/permission error is re-raised LOUDLY — a healthy-but-locked or
       -full DB is NEVER truncated. Recover data with `ironjarvis repair`.
    (Data-page corruption that still boots is caught later by /diagnostics + repair.)
    """
    from sqlalchemy.exc import DatabaseError, OperationalError

    path = Path(db_path)
    is_mem = str(db_path) == ":memory:"
    if not is_mem and path.exists() and path.stat().st_size > 0:
        try:
            with open(path, "rb") as fh:
                header = fh.read(16)
        except OSError:
            header = _SQLITE_MAGIC  # can't read it here → let init_db surface why
        if header != _SQLITE_MAGIC:
            quarantine_db(path, "not a SQLite database (bad header)")

    seeded = False if is_mem else _seed_blank_db(path)
    engine = make_engine(db_path)
    if seeded:
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO _ironjarvis_meta(key,value) VALUES(:k,:v) "
                        "ON CONFLICT(key) DO UPDATE SET value=:v"
                    ),
                    {"k": OLDER_KEPT_SINCE_KEY, "v": datetime.now(timezone.utc).isoformat()},
                )
        except Exception:  # noqa: BLE001
            pass
    err: BaseException | None = None
    try:
        init_db(engine)
        return engine
    except (DatabaseError, OperationalError) as exc:
        err = exc
        err.__traceback__ = None  # drop the frames pinning the failed sqlite handle
    engine.dispose()
    if is_mem:
        raise err
    import gc

    gc.collect()
    if not (path.exists() and _db_is_corrupt(path)):
        # Environmental (lock / disk full / read-only), NOT corruption — never
        # destroy the DB; re-attempt once so the true cause propagates loudly.
        engine = make_engine(db_path)
        init_db(engine)
        return engine
    if quarantine_db(path, "confirmed corrupt database at init") is None and path.exists():
        raise RuntimeError(
            f"corrupt database {db_path} could not be quarantined (in use?). Stop all "
            "Iron Jarvis processes and run `ironjarvis repair` to restore a backup."
        )
    engine = make_engine(db_path)
    init_db(engine)  # fresh DB on the now-free path
    return engine


def _ensure_meta(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE IF NOT EXISTS _ironjarvis_meta (key TEXT PRIMARY KEY, value TEXT)")
        )


def get_schema_version(engine: Engine) -> int:
    _ensure_meta(engine)
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT value FROM _ironjarvis_meta WHERE key='schema_version'")
        ).first()
    return int(row[0]) if row else 0


def set_schema_version(engine: Engine, version: int) -> None:
    _ensure_meta(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO _ironjarvis_meta(key,value) VALUES('schema_version',:v) "
                "ON CONFLICT(key) DO UPDATE SET value=:v"
            ),
            {"v": str(version)},
        )


def run_migrations(engine: Engine) -> int:
    """Apply ordered non-additive migrations beyond the recorded version.

    Returns the resulting schema version. A brand-new DB (or one created before
    versioning) is stamped at the current ``SCHEMA_VERSION`` without running any
    migration, since ``create_all`` already built the latest schema.
    """
    current = get_schema_version(engine)
    if current == 0:
        set_schema_version(engine, SCHEMA_VERSION)
        return SCHEMA_VERSION
    for version in sorted(v for v in _MIGRATIONS if current < v <= SCHEMA_VERSION):
        try:
            _MIGRATIONS[version](engine)
            set_schema_version(engine, version)
            logger.warning("applied schema migration -> v%s", version)
        except Exception:
            logger.exception("schema migration to v%s failed", version)
            break
    return get_schema_version(engine)


#: The vault prefix an Undo's kept key is written under (settings/credentials,
#: settings/records_apps). Only rows with this prefix are ever reclaimed.
_UNDO_BACKUP_PREFIX = "__undo__"


def _expiring_undo_backups(db: Any, cutoff: Any) -> list[str]:
    """The ``__undo__`` vault rows named by UndoJournal rows older than
    ``cutoff`` (v1.435.0 review): a ``secret_restore`` row's ``backup``, and a
    ``record_restore`` row's kept keys (``settings.records_apps.
    backups_named``). Never raises — a prune must always finish."""
    from sqlmodel import select

    from .models import UndoJournal

    names: list[str] = []
    try:
        rows = db.exec(
            select(UndoJournal.kind, UndoJournal.pre_inline).where(
                UndoJournal.created_at < cutoff,
                UndoJournal.kind.in_(("secret_restore", "record_restore")),  # type: ignore[attr-defined]
            )
        ).all()
    except Exception:  # noqa: BLE001
        logger.warning("undo backup prune skipped", exc_info=True)
        return []
    try:
        from ..settings.records_apps import backups_named
    except Exception:  # noqa: BLE001
        backups_named = None  # type: ignore[assignment]
    for kind, inline in rows:
        try:
            meta = json.loads(inline or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        found: list[Any] = []
        if kind == "secret_restore":
            found = [meta.get("backup")]
        elif backups_named is not None:
            found = list(backups_named(str(meta.get("record") or ""), meta.get("prior")))
        for name in found:
            if isinstance(name, str) and name.startswith(_UNDO_BACKUP_PREFIX) and name not in names:
                names.append(name)
    return names


#: Next leaps 40-a review: the NEWEST cut-off a cleanup of the activity
#: history (:func:`prune_events`: the daily "Keep activity history" sweep, or
#: one run by hand: ``POST /diagnostics/repair``, ``ironjarvis prune-events``)
#: has applied. Everything older is gone, so Activity › Your day and chat's
#: ``changes_list`` say a day before it was cleared instead of "nothing
#: changed" (``settings/records_day.cleared_cutoff``). One small file in the
#: home holding a time, nothing else.
HISTORY_CLEARED_FILE = "history_cleared.json"


def history_cleared_before(home: Any) -> datetime | None:
    """The newest cut-off a history cleanup applied, as naive UTC (the
    ledger's own form); None when none ran. Blocking (one small read);
    never raises."""
    if home is None:
        return None
    try:
        raw = json.loads((Path(home) / HISTORY_CLEARED_FILE).read_text(encoding="utf-8"))
        at = datetime.fromisoformat(str(raw.get("before")))
    except (OSError, TypeError, ValueError, AttributeError):
        return None
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo is not None else at


def _note_history_cleared(home: Path, cutoff: datetime) -> None:
    """Record *cutoff* as how far back the history is cleared, keeping the
    NEWEST (a later sweep that keeps longer never moves it back: what an
    earlier cleanup removed stays removed). Never raises."""
    try:
        cut = cutoff.astimezone(timezone.utc).replace(tzinfo=None) if cutoff.tzinfo is not None else cutoff
        prior = history_cleared_before(home)
        if prior is not None and prior >= cut:
            return
        path = Path(home) / HISTORY_CLEARED_FILE
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"before": cut.replace(tzinfo=timezone.utc).isoformat()}), encoding="utf-8")
        tmp.replace(path)
    except Exception:  # noqa: BLE001 — the note must never fail a prune
        logger.debug("history-cleared note skipped", exc_info=True)


def prune_events(engine: Engine, older_than_days: int, vacuum: bool = False) -> int:
    """Delete EventRecord + the parallel audit tables (ToolInvocation,
    UndoJournal) older than N days (retention parity). Returns the total count.
    v1.504.0: AgentRun rows are KEPT (a run's final answer); see below.

    Previously only EventRecord was pruned, so the tool-invocation ledger + run
    rows grew UNBOUNDED and the audit trail went internally inconsistent (a tool
    entry whose backing event had aged out). TX-01 prunes all four on the same
    cutoff so the timeline stays consistent and bounded.

    HISTORY SEARCH (v1.142.0): the bulk ``sa_delete`` below bypasses ORM events,
    so nothing downstream can notice a run disappearing. The expiring AgentRun
    ids are therefore read FIRST — in BOUNDED keyset pages of
    :data:`_PRUNE_ID_PAGE`, never one big list, or this function would hand back
    the very O(rows) memory the bulk DELETE below exists to avoid — and handed
    to ``SearchIndex.drop_refs`` inside this same transaction, so the rows and
    their index docs expire together or not at all. Note what is NOT pruned:
    ``Session`` rows survive a prune, so their ``session`` docs are left alone
    deliberately — dropping them would blind recall to runs the app still
    lists."""
    from datetime import timedelta
    from pathlib import Path

    from sqlalchemy import delete as sa_delete
    from sqlmodel import select

    from .ids import utcnow
    from .models import AgentRun, EventRecord, ToolInvocation, UndoJournal

    # Flush any micro-batched EventRecord rows BEFORE opening the prune
    # transaction so expired buffered rows are included and the prune session's
    # write lock never contends with a separate flush connection.
    flush_events(engine)
    # Clamp the age so a huge value can't underflow datetime (year 1) and raise
    # OverflowError; ~365,000 days (~1000 years) is already before any real event.
    cutoff = utcnow() - timedelta(days=min(max(0, older_than_days), 365_000))
    deleted = 0
    with Session(engine) as db:
        # First collect the on-disk pre-image blobs the expiring UndoJournal rows
        # reference. A pre-image is a verbatim snapshot of prior file content, so
        # deleting only the SQL row would strand that plaintext on disk (and in
        # every backup) past its retention window. Reclaim the blobs in lockstep.
        stale_refs = [
            r for r in db.exec(
                select(UndoJournal.pre_ref).where(
                    UndoJournal.created_at < cutoff, UndoJournal.pre_ref != None  # noqa: E711
                )
            ).all()
            if r
        ]
        # v1.364.0 (IJ harness): an ``apply_patch`` row keeps one before-image
        # PER FILE inside its envelope (``pre_ref`` is None), and those blobs
        # hold prior file content exactly like the column's — reclaimed with
        # the row, never stranded.
        from ..tools.undo import PATCH_UNDO_KIND, patch_entries

        for inline in db.exec(
            select(UndoJournal.pre_inline).where(
                UndoJournal.created_at < cutoff, UndoJournal.kind == PATCH_UNDO_KIND
            )
        ).all():
            try:
                meta = json.loads(inline or "{}")
            except (TypeError, ValueError):
                continue
            stale_refs += [str(e["ref"]) for e in patch_entries(meta) if e.get("ref")]
        # v1.435.0 review (Wave 3 group H): an Undo of a disconnected app, a
        # removed destination or a replaced chat credential keeps the KEYS it
        # would put back as encrypted ``__undo__`` vault rows. Once the row
        # that could use them expires, nothing can — and a disconnected app's
        # key must not outlive its change's history in the vault (and in every
        # backup). Their names are read here and the rows deleted in this
        # same transaction. Names only; never a value.
        stale_backups = _expiring_undo_backups(db, cutoff)
        if stale_backups:
            from sqlalchemy import inspect as sa_inspect

            from ..secrets.models import SecretRecord

            # A home whose vault table was never made has nothing to reclaim
            # (and a failed statement must never stop the prune).
            if sa_inspect(db.connection()).has_table(SecretRecord.__tablename__):
                for i in range(0, len(stale_backups), 500):
                    chunk = stale_backups[i : i + 500]
                    db.execute(sa_delete(SecretRecord).where(SecretRecord.name.in_(chunk)))  # type: ignore[attr-defined]
        # Drop the history-search docs for the expiring runs BEFORE the bulk
        # delete removes the rows we read them from — the index keys its docs by
        # ``ref``, and a deleted run whose docs survive is an orphan no later
        # read could ever detect. Read in bounded keyset pages so a 33k-row
        # backlog costs one page of ids, not the backlog. db= → the doc deletes
        # join THIS transaction and commit (or roll back) with the deletes below.
        index = search_index(engine)
        if index is not None:
            try:
                last_id = ""
                while True:
                    page = [
                        r for r in db.exec(
                            select(AgentRun.id)
                            .where(AgentRun.created_at < cutoff)
                            .where(AgentRun.id > last_id)
                            .order_by(AgentRun.id)  # type: ignore[arg-type]
                            .limit(_PRUNE_ID_PAGE)
                        ).all()
                        if r
                    ]
                    if not page:
                        break
                    index.drop_refs(page, db=db)
                    last_id = page[-1]
                    if len(page) < _PRUNE_ID_PAGE:
                        break
            except Exception:  # noqa: BLE001 — a prune must always finish
                logger.warning("history-search prune skipped", exc_info=True)
        # Bulk DELETE in the engine (returns rowcount) rather than materializing every
        # expired row as an ORM object and deleting one-by-one — the boot prune over a
        # large backlog was O(rows) memory + ~1.3s/33k rows.
        #
        # v1.504.0 (north-star plan 4.9, D8): ``AgentRun`` is NOT deleted any
        # more. Its row is small (state, counts, cost, ``result``) and ``result``
        # is the run's FINAL ANSWER, which went with the details. The row is
        # kept as it is (nothing cleared); its steps, tool calls, events and
        # Undo rows go, as the setting now says. Its search docs (the details)
        # are still dropped above.
        for model in (EventRecord, ToolInvocation, UndoJournal):
            result = db.execute(sa_delete(model).where(model.created_at < cutoff))
            deleted += int(result.rowcount or 0)
        db.commit()
    # Next leaps 40-a review: how far back the history is now cleared, so a
    # day before it never reads as a day when nothing changed.
    try:
        if engine.url.database and engine.url.database != ":memory:":
            _note_history_cleared(Path(engine.url.database).parent, cutoff)
    except Exception:  # noqa: BLE001 — the note must never fail a prune
        pass
    if stale_refs:
        # The undo blob store lives at <home>/undo/ and the DB at <home>/ironjarvis.db,
        # so the home is the DB file's parent. Best-effort unlink; never raise here.
        from ..tools.undo import delete_preimage

        try:
            home = Path(engine.url.database).parent  # type: ignore[arg-type]
            for ref in stale_refs:
                delete_preimage(home, ref)
        except Exception:  # noqa: BLE001 — blob reclamation must not fail a prune
            pass
    if vacuum:
        with engine.connect() as conn:
            conn.exec_driver_sql("VACUUM")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA optimize")
    except Exception:  # noqa: BLE001 — query-planner stats refresh is best-effort
        pass
    return deleted


def _reconcile_additive_columns(engine: Engine) -> None:
    """Self-heal existing SQLite DBs on ADDITIVE schema changes.

    ``create_all`` only issues ``CREATE TABLE IF NOT EXISTS`` — it never adds a
    column to an already-existing table. So shipping a new model field would
    leave every existing ``.ironjarvis`` DB with the old shape and make every
    read of that table fail with "no such column". This walks each mapped table,
    diffs the on-disk columns against the model, and ``ALTER TABLE ADD COLUMN``s
    any missing (additive) ones as nullable. Non-additive changes (renames/type
    changes/drops) are out of scope and logged loudly rather than guessed at.
    """
    try:
        with engine.connect() as conn:
            for table_name, table in SQLModel.metadata.tables.items():
                try:
                    rows = conn.execute(text(f'PRAGMA table_info("{table_name}")')).all()
                except Exception:  # table may not exist yet on a fresh DB race
                    continue
                if not rows:
                    continue
                existing = {r[1] for r in rows}  # PRAGMA table_info col 1 = name
                for col in table.columns:
                    if col.name in existing:
                        continue
                    try:
                        col_type = col.type.compile(engine.dialect)
                    except Exception:
                        col_type = "TEXT"
                    ddl = f'ALTER TABLE "{table_name}" ADD COLUMN "{col.name}" {col_type}'
                    try:
                        conn.execute(text(ddl))
                        conn.commit()
                        logger.warning(
                            "schema reconcile: added missing column %s.%s (%s)",
                            table_name, col.name, col_type,
                        )
                    except Exception:
                        logger.exception(
                            "schema reconcile: could not add column %s.%s — "
                            "a manual migration may be required",
                            table_name, col.name,
                        )
    except Exception:  # never block boot on the reconciler
        logger.exception("schema reconcile failed; continuing with create_all schema")


def session_scope(engine: Engine) -> Session:
    return Session(engine)


def storable_text(text: Any) -> Any:
    """*text* as SQLite can store it (v1.471.0). A lone UTF-16 surrogate (a
    Windows file name can hold one; so can text a tool decoded with
    ``surrogateescape``) cannot be encoded as UTF-8, and the insert RAISED:
    the tool call that produced it was never recorded and the caller got an
    exception instead of a result. Such characters become "?"; any other
    text, and anything that is not text, is returned as it is."""
    if not isinstance(text, str):
        return text
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


#: Per model: the table's columns with how each one's value is made when the
#: caller gives none — ``(name, default, factory)``.
_ROW_SHAPES: dict[type, list[tuple[str, Any, Any]]] = {}


def row_values(model: type, **given: Any) -> dict[str, Any]:
    """The values ONE row of *model*'s table gets, as the ORM would write them
    (v1.471.0): every column, the caller's value where given, else the
    model's own default or default factory. A column with neither, not given,
    raises ``KeyError`` (it would be a missing required field).

    For the few writes made on EVERY tool call and every event, where building
    a model object and flushing a session cost about two thirds of the write
    (0.20 ms against 0.07 ms for a plain insert, measured). Not for a table
    with ORM listeners (``WebhookRecord``): a plain insert does not fire them.
    Every text value goes through :func:`storable_text`."""
    shape = _ROW_SHAPES.get(model)
    if shape is None:
        from pydantic_core import PydanticUndefined

        fields = model.model_fields  # type: ignore[attr-defined]
        shape = []
        for col in model.__table__.columns:  # type: ignore[attr-defined]
            info = fields.get(col.name)
            factory = getattr(info, "default_factory", None) if info is not None else None
            default = getattr(info, "default", PydanticUndefined) if info is not None else None
            if default is PydanticUndefined:
                default = KeyError
            shape.append((col.name, default, factory))
        _ROW_SHAPES[model] = shape
    out: dict[str, Any] = {}
    for name, default, factory in shape:
        if name in given:
            out[name] = storable_text(given[name])
        elif factory is not None:
            out[name] = factory()
        elif default is KeyError:
            raise KeyError(f"{model.__name__}.{name} has no default and was not given")
        else:
            out[name] = default
    return out


#: Micro-batching parameters for :func:`persist_event` (P0-6).
#: Rapid events accumulate in memory and commit together in ONE SQLite
#: transaction once either ``EVENT_BATCH_SIZE`` rows are queued or
#: ``EVENT_FLUSH_INTERVAL_S`` elapses — and ALWAYS flush before any SQLAlchemy
#: query touching ``eventrecord`` (or WAL checkpoint / VACUUM / engine dispose),
#: so readers never see stale or missing events.
EVENT_BATCH_SIZE = 50
EVENT_FLUSH_INTERVAL_S = 0.05
EVENT_MAX_BUFFERED = 10_000
#: Short bounded ``PRAGMA busy_timeout`` (ms) used by single-attempt background
#: timer flushes (``max_attempts == 1``) when acquiring ``BEGIN IMMEDIATE``
#: before popping ``_pending`` (C6-C3): 200x shorter than ``BUSY_TIMEOUT_MS``
#: (30 s) so a long external write transaction never stalls ``_flush_lock``,
#: while brief write transactions still settle without backoff churn.
_TIMER_BUSY_TIMEOUT_MS = 150

_EVENT_BATCHER_ATTR = "_ironjarvis_event_batcher"
_EVENT_BATCHER_LOCK = threading.Lock()
_EVENT_FLUSH_TLS = threading.local()
_ACTIVE_EVENT_BATCHERS: "weakref.WeakSet[_EventWriteBatcher]" = weakref.WeakSet()
#: Per-Connection uncommitted inline-event & savepoint state, held in a
#: ``WeakKeyDictionary`` keyed by SQLAlchemy ``Connection`` (never ``conn.info``,
#: which triggers ``_revalidate_connection()`` on invalidated connections and
#: proxies to pooled DBAPI connections across checkouts).
_INLINE_TX_LOCK = threading.Lock()
_INLINE_TX_STATE: "weakref.WeakKeyDictionary[Any, dict[str, Any]]" = weakref.WeakKeyDictionary()


def _write_event_rows(
    engine: Engine,
    batch: list[dict[str, Any]],
    *,
    conn: Any = None,
    max_attempts: int = 5,
) -> None:
    """Insert *batch* into ``EventRecord`` in one transaction, retrying briefly
    on transient SQLite locks (same backoff as single-row inserts).

    Uses ``INSERT OR IGNORE`` on SQLite so an event re-queued across a raw
    rollback/commit boundary can never fail an entire batch on a duplicate id.
    When invoked by :meth:`_EventWriteBatcher.flush` with a thread-local
    ``claim_batch`` callback (C6-C3), acquires SQLite's write lock via
    ``BEGIN IMMEDIATE`` *before* claiming ``_pending`` (and bounds
    ``PRAGMA busy_timeout`` on single-attempt timer flushes, restoring it in
    ``finally``).
    """
    from sqlalchemy.exc import OperationalError

    claim_batch = getattr(_EVENT_FLUSH_TLS, "claim_batch", None)
    release_batch = getattr(_EVENT_FLUSH_TLS, "release_batch", None)
    if claim_batch is not None:
        _EVENT_FLUSH_TLS.claim_batch = None
    if release_batch is not None:
        _EVENT_FLUSH_TLS.release_batch = None
    if not batch and claim_batch is None:
        return
    table = EventRecord.__table__  # type: ignore[attr-defined]
    is_sqlite = getattr(getattr(engine, "dialect", None), "name", "") == "sqlite"
    stmt = table.insert().prefix_with("OR IGNORE") if is_sqlite else table.insert()
    attempts = max(1, int(max_attempts))
    prev = getattr(_EVENT_FLUSH_TLS, "flushing", False)
    _EVENT_FLUSH_TLS.flushing = True
    claimed_rows: list[dict[str, Any]] | None = None
    try:
        if conn is not None:
            rows = claim_batch() if claim_batch is not None else batch
            if rows:
                conn.execute(stmt, rows)
            return
        for attempt in range(attempts):
            try:
                if claim_batch is not None and is_sqlite:
                    with engine.connect() as wconn:
                        old_bt: int | None = None
                        changed_bt = False
                        prev_short_probe = getattr(_EVENT_FLUSH_TLS, "short_probe", False)
                        if attempts == 1:
                            try:
                                raw_bt = wconn.exec_driver_sql("PRAGMA busy_timeout").scalar()
                                old_bt = int(raw_bt) if raw_bt is not None else BUSY_TIMEOUT_MS
                                probe_bt = min(old_bt, _TIMER_BUSY_TIMEOUT_MS)
                                if probe_bt < old_bt:
                                    wconn.exec_driver_sql(f"PRAGMA busy_timeout={probe_bt}")
                                    changed_bt = True
                                    _EVENT_FLUSH_TLS.short_probe = True
                            except Exception:  # noqa: BLE001
                                pass
                        try:
                            if not getattr(getattr(wconn, "connection", None), "in_transaction", False):
                                wconn.exec_driver_sql("BEGIN IMMEDIATE")
                            rows = claimed_rows if claimed_rows is not None else claim_batch()
                            if claimed_rows is None and rows:
                                claimed_rows = rows
                            if not rows:
                                wconn.rollback()
                                return
                            wconn.execute(stmt, rows)
                            wconn.commit()
                            return
                        except Exception:
                            try:
                                wconn.rollback()
                            except Exception:  # noqa: BLE001
                                pass
                            raise
                        finally:
                            _EVENT_FLUSH_TLS.short_probe = prev_short_probe
                            if changed_bt and old_bt is not None:
                                try:
                                    wconn.exec_driver_sql(f"PRAGMA busy_timeout={old_bt}")
                                except Exception:  # noqa: BLE001
                                    try:
                                        wconn.invalidate()
                                    except Exception:  # noqa: BLE001
                                        pass
                else:
                    rows = (
                        claimed_rows
                        if claimed_rows is not None
                        else (claim_batch() if claim_batch is not None else batch)
                    )
                    if claimed_rows is None and claim_batch is not None and rows:
                        claimed_rows = rows
                    if not rows:
                        return
                    with engine.begin() as wconn:
                        wconn.execute(stmt, rows)
                    return
            except OperationalError:
                if attempt == attempts - 1:
                    raise
                # C6-C3: the failed transaction rolled back and released SQLite's
                # write lock; restore any claimed rows to `_pending` and drop
                # `_external_in_flight` to 0 BEFORE sleeping so a concurrent
                # `_flush_inline()` writer cannot AB-BA deadlock during retry.
                if claimed_rows is not None and release_batch is not None:
                    release_batch()
                    claimed_rows = None
                time.sleep(0.2 * (attempt + 1))  # 0.2,0.4,0.6,0.8s — ~2s total
    finally:
        _EVENT_FLUSH_TLS.flushing = prev


def _inline_tx_get(conn: Any, *, create: bool = False) -> dict[str, Any] | None:
    with _INLINE_TX_LOCK:
        try:
            state = _INLINE_TX_STATE.get(conn)
            if state is None and create:
                state = {"savepoints": [], "events": []}
                _INLINE_TX_STATE[conn] = state
            return state
        except TypeError:
            return None


def _inline_tx_pop(conn: Any) -> dict[str, Any] | None:
    with _INLINE_TX_LOCK:
        try:
            return _INLINE_TX_STATE.pop(conn, None)
        except TypeError:
            return None


def _clean_savepoint_name(raw: str) -> str:
    """Extract the bare identifier from the tail of a ``SAVEPOINT <name>`` SQL statement."""
    tok = raw.strip().rstrip(";").strip()
    if not tok:
        return ""
    # Take first token if trailing clauses/comments exist
    tok = tok.split()[0]
    if len(tok) >= 2 and (
        (tok[0] == '"' and tok[-1] == '"')
        or (tok[0] == "`" and tok[-1] == "`")
        or (tok[0] == "'" and tok[-1] == "'")
        or (tok[0] == "[" and tok[-1] == "]")
    ):
        tok = tok[1:-1]
    return tok


def _note_savepoint_sql(conn: Any, raw_tail: str) -> None:
    """Record the synthesized savepoint identifier from ``SAVEPOINT <name>``.

    SQLAlchemy 2.0 fires ``savepoint(conn, None)`` BEFORE synthesizing
    ``sa_savepoint_N`` and executing ``SAVEPOINT sa_savepoint_N``. Filling the
    trailing ``None`` slot here keeps ``sp_stack`` exact across nested
    ``begin_nested()`` calls so rolling back an outer savepoint (skipping inner
    ones) re-enqueues events from both the outer and every nested savepoint.
    """
    sp_name = _clean_savepoint_name(raw_tail)
    if not sp_name:
        return
    with _INLINE_TX_LOCK:
        try:
            state = _INLINE_TX_STATE.get(conn)
            if state is None:
                state = {"savepoints": [sp_name], "events": []}
                _INLINE_TX_STATE[conn] = state
                return
            sp_stack: list[str | None] = state["savepoints"]
            if sp_stack and sp_stack[-1] is None:
                sp_stack[-1] = sp_name
            elif not sp_stack or sp_stack[-1] != sp_name:
                sp_stack.append(sp_name)
        except TypeError:
            return


def _record_inline_event_batch(conn: Any, batch: list[dict[str, Any]]) -> None:
    """Attach *batch* to *conn*'s uncommitted transaction state so an unrelated
    rollback (or savepoint rollback / connection invalidation) re-enqueues the
    events instead of silently destroying them (C5-C1)."""
    if not batch:
        return
    # Grab the underlying DBAPI connection id without triggering revalidation.
    proxy = getattr(conn, "_dbapi_connection", None)
    raw_dbapi = getattr(proxy, "dbapi_connection", proxy) if proxy is not None else None
    dbapi_id = id(raw_dbapi) if raw_dbapi is not None else None
    with _INLINE_TX_LOCK:
        try:
            state = _INLINE_TX_STATE.get(conn)
            if state is None:
                state = {"savepoints": [], "events": [], "dbapi_id": dbapi_id}
                _INLINE_TX_STATE[conn] = state
            elif dbapi_id is not None:
                state["dbapi_id"] = dbapi_id
            depth = len(state["savepoints"])
            state["events"].append((depth, list(batch)))
        except TypeError:
            return


def _on_event_conn_savepoint(conn: Any, name: str | None) -> None:
    with _INLINE_TX_LOCK:
        try:
            state = _INLINE_TX_STATE.get(conn)
            if state is None:
                state = {"savepoints": [name], "events": []}
                _INLINE_TX_STATE[conn] = state
            else:
                state["savepoints"].append(name)
        except TypeError:
            return


def _pop_savepoint_depth(sp_stack: list[str | None], name: str | None) -> int:
    """Pop *name* (or the innermost frame if unmatched) and return the new
    nesting depth."""
    if name is not None and name in sp_stack:
        idx = len(sp_stack) - 1 - sp_stack[::-1].index(name)
    else:
        idx = len(sp_stack) - 1
    del sp_stack[idx:]
    return idx


def _on_event_conn_release_savepoint(conn: Any, name: str | None, _ctx: Any) -> None:
    with _INLINE_TX_LOCK:
        try:
            state = _INLINE_TX_STATE.get(conn)
        except TypeError:
            return
        if state is None:
            return
        sp_stack: list[str | None] = state["savepoints"]
        if not sp_stack:
            return
        new_depth = _pop_savepoint_depth(sp_stack, name)
        entries: list[tuple[int, list[dict[str, Any]]]] = state["events"]
        if entries:
            state["events"] = [
                (new_depth if depth > new_depth else depth, rows) for depth, rows in entries
            ]
        elif not sp_stack:
            _INLINE_TX_STATE.pop(conn, None)


def _on_event_conn_rollback_savepoint(conn: Any, name: str | None, _ctx: Any) -> None:
    rolled_back: list[dict[str, Any]] = []
    with _INLINE_TX_LOCK:
        try:
            state = _INLINE_TX_STATE.get(conn)
        except TypeError:
            return
        if state is None:
            return
        sp_stack: list[str | None] = state["savepoints"]
        if not sp_stack:
            return
        new_depth = _pop_savepoint_depth(sp_stack, name)
        entries: list[tuple[int, list[dict[str, Any]]]] = state["events"]
        if entries:
            kept: list[tuple[int, list[dict[str, Any]]]] = []
            for depth, rows in entries:
                if depth > new_depth:
                    rolled_back.extend(rows)
                else:
                    kept.append((depth, rows))
            state["events"] = kept
        if not sp_stack and not state["events"]:
            _INLINE_TX_STATE.pop(conn, None)
    if rolled_back:
        engine = getattr(conn, "engine", None)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR, None) if engine is not None else None
        if batcher is not None:
            batcher.requeue(rolled_back)


def _on_event_conn_commit(conn: Any) -> None:
    if getattr(conn, "invalidated", False):
        _on_event_conn_rollback(conn)
        return
    _inline_tx_pop(conn)


def _on_event_conn_invalidate(dbapi_conn: Any, _conn_record: Any, _exc: Any) -> None:
    """Re-enqueue any uncommitted inline events held by a connection whose
    DBAPI connection was hard-invalidated (the underlying SQLite transaction is
    rolled back on close, and ``engine.begin()`` exit may raise
    ``PendingRollbackError`` before firing ``rollback``)."""
    if dbapi_conn is None:
        return
    target_id = id(dbapi_conn)
    to_requeue: list[tuple[Any, list[dict[str, Any]]]] = []
    with _INLINE_TX_LOCK:
        matched_conns = [
            conn for conn, st in list(_INLINE_TX_STATE.items()) if st.get("dbapi_id") == target_id
        ]
        for conn in matched_conns:
            st = _INLINE_TX_STATE.pop(conn, None)
            if not st:
                continue
            rows = [row for _depth, chunk in st.get("events", ()) for row in chunk]
            if rows:
                to_requeue.append((conn, rows))
    for conn, rows in to_requeue:
        engine = getattr(conn, "engine", None)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR, None) if engine is not None else None
        if batcher is not None:
            batcher.requeue(rows)


def _on_event_conn_rollback(conn: Any) -> None:
    state = _inline_tx_pop(conn)
    if not state:
        return
    entries = state.get("events")
    if not entries:
        return
    rolled_back: list[dict[str, Any]] = []
    for _depth, rows in entries:
        rolled_back.extend(rows)
    if not rolled_back:
        return
    engine = getattr(conn, "engine", None)
    batcher = getattr(engine, _EVENT_BATCHER_ATTR, None) if engine is not None else None
    if batcher is not None:
        batcher.requeue(rolled_back)


class _EventWriteBatcher:
    """Per-engine micro-batcher for :func:`persist_event`.

    Attached directly to the :class:`Engine` (holding only a ``weakref`` back
    to the engine, never a strong reference) so engine lifetimes and GC behave
    identically to :data:`_SEARCH_INDEX_ATTR`. Uses a single lazy
    ``threading.Timer`` armed only while the buffer is non-empty, so an idle
    engine owns zero background threads.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        batch_size: int = EVENT_BATCH_SIZE,
        flush_interval_s: float = EVENT_FLUSH_INTERVAL_S,
        max_buffered: int = EVENT_MAX_BUFFERED,
    ) -> None:
        self._engine_ref = weakref.ref(engine)
        self.batch_size = max(1, int(batch_size))
        self.flush_interval_s = max(0.001, float(flush_interval_s))
        self.max_buffered = max(self.batch_size, int(max_buffered))
        self._lock = threading.Lock()
        self._in_flight_cond = threading.Condition(self._lock)
        self._flush_lock = threading.Lock()
        self._pending: deque[dict[str, Any]] = deque()
        self._timer: threading.Timer | None = None
        self._in_flight = 0
        self._external_in_flight = 0
        self._consecutive_failures = 0
        self._closed = False
        self._dropped = 0

    def has_pending(self) -> bool:
        return bool(self._pending) or self._in_flight > 0

    def _arm_timer_locked(self, *, delay_s: float | None = None) -> None:
        """Arm the background flush timer while ``self._lock`` is held."""
        if self._closed or not self._pending or self._timer is not None:
            return
        wait_s = self.flush_interval_s if delay_s is None else max(self.flush_interval_s, float(delay_s))
        timer = threading.Timer(wait_s, self._on_timer)
        timer.daemon = True
        timer.name = "ij-event-batch-flush"
        self._timer = timer
        timer.start()

    def _requeue_locked(
        self,
        batch: list[dict[str, Any]],
        *,
        arm_timer: bool = True,
        delay_s: float | None = None,
    ) -> None:
        """Restore *batch* to the front of ``self._pending`` while ``self._lock`` is held.

        Always restores *batch* even when ``self._closed`` is ``True`` so a
        waiting ``shutdown()`` flush drains an in-flight batch that hit a
        transient error; ``_arm_timer_locked()`` still refuses to start a new
        timer once closed.
        """
        if not batch:
            return
        room = max(0, self.max_buffered - len(self._pending))
        if room:
            for row in reversed(batch[-room:]):
                self._pending.appendleft(row)
        if arm_timer:
            self._arm_timer_locked(delay_s=delay_s)

    def requeue(self, batch: list[dict[str, Any]]) -> None:
        """Re-enqueue events whose hosting transaction rolled back and re-arm the timer.

        Never executes SQLite writes synchronously inside the listener because
        SQLAlchemy fires ``rollback`` BEFORE ``dbapi_conn.rollback()`` releases
        SQLite's write lock on the calling thread. When already closed, rows
        still return to ``self._pending`` (so any subsequent query/flush/dispose
        drains them) and file-backed engines schedule an asynchronous drain.
        """
        if not batch:
            return
        post_shutdown_flush = False
        with self._lock:
            self._requeue_locked(batch, arm_timer=True)
            post_shutdown_flush = self._closed
        if post_shutdown_flush:
            engine = self._engine_ref()
            if engine is not None and engine.url.database and engine.url.database != ":memory:":
                threading.Thread(
                    target=self.flush,
                    kwargs={"raise_on_error": False, "max_attempts": 2},
                    name="ij-event-post-shutdown-flush",
                    daemon=True,
                ).start()

    def enqueue(self, values: dict[str, Any]) -> None:
        engine = self._engine_ref()
        if engine is None:
            return
        flush_now = False
        with self._lock:
            if self._closed:
                # Late publish during shutdown: write directly instead of
                # re-arming a timer on a closing engine.
                direct = True
            else:
                direct = False
                if len(self._pending) >= self.max_buffered:
                    self._pending.popleft()
                    self._dropped += 1
                    if self._dropped == 1 or self._dropped % 100 == 0:
                        logger.warning(
                            "event write buffer reached %d rows; dropped oldest (%d total)",
                            self.max_buffered,
                            self._dropped,
                        )
                self._pending.append(values)
                if len(self._pending) >= self.batch_size:
                    flush_now = True
                    if self._timer is not None:
                        self._timer.cancel()
                        self._timer = None
                else:
                    self._arm_timer_locked()
        if direct:
            _write_event_rows(engine, [values])
        elif flush_now:
            self.flush()

    def _on_timer(self) -> None:
        # C5-C1: never retry 5x30s inside the background timer thread — try once
        # and on OperationalError (busy/locked) re-queue and re-arm the timer.
        try:
            self.flush(raise_on_error=False, max_attempts=1, non_blocking_lock=True)
        except Exception:  # noqa: BLE001 — timer thread never prints unhandled traces
            logger.debug("background event batch flush failed", exc_info=True)

    def _flush_inline(
        self,
        engine: Engine,
        conn: Any,
        *,
        raise_on_error: bool = True,
    ) -> int:
        """Flush buffered events onto an already-open transaction *conn* without
        ever blocking on ``self._flush_lock`` (eliminating the AB-BA deadlock
        when a background timer flush holds ``_flush_lock`` waiting on SQLite's
        write lock held by *conn*). Records the flushed batch on ``_INLINE_TX_STATE``
        so an unrelated rollback re-enqueues the rows instead of losing them.

        C6-C3: because external flushes only increment ``_external_in_flight``
        *after* acquiring SQLite's write lock (``BEGIN IMMEDIATE``), waiting for
        ``_external_in_flight == 0`` cannot AB-BA deadlock — if *conn* already
        holds SQLite's write lock, ``_external_in_flight`` is guaranteed 0 and
        ``_pending`` was never popped by the timer.
        """
        with self._in_flight_cond:
            while self._external_in_flight > 0:
                self._in_flight_cond.wait()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if not self._pending:
                return 0
            batch = list(self._pending)
            self._pending.clear()
            self._in_flight += 1
        try:
            _write_event_rows(engine, batch, conn=conn, max_attempts=1)
            _record_inline_event_batch(conn, batch)
            with self._lock:
                self._consecutive_failures = 0
            return len(batch)
        except Exception:
            with self._lock:
                self._consecutive_failures += 1
                backoff = min(2.0, self.flush_interval_s * (2 ** min(self._consecutive_failures - 1, 6)))
                self._requeue_locked(batch, arm_timer=True, delay_s=backoff)
            if raise_on_error:
                raise
            logger.warning("inline event batch flush failed (%d rows)", len(batch), exc_info=True)
            return 0
        finally:
            with self._lock:
                self._in_flight -= 1

    def flush(
        self,
        *,
        conn: Any = None,
        raise_on_error: bool = True,
        max_attempts: int = 5,
        non_blocking_lock: bool = False,
    ) -> int:
        engine = self._engine_ref()
        if engine is None:
            with self._lock:
                self._pending.clear()
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
            return 0
        if conn is not None:
            return self._flush_inline(engine, conn, raise_on_error=raise_on_error)
        if non_blocking_lock:
            if not self._flush_lock.acquire(blocking=False):
                with self._lock:
                    if self._timer is threading.current_thread():
                        self._timer = None
                    self._arm_timer_locked()
                return 0
        else:
            self._flush_lock.acquire()
        try:
            with self._lock:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                if not self._pending:
                    return 0

            # C6-C3: defer popping `self._pending` until `_write_event_rows`
            # acquires SQLite's write lock via `BEGIN IMMEDIATE`, so a caller
            # already holding the write lock still finds its events in
            # `_pending` for `_flush_inline(conn=conn)` and never observes a
            # read-after-write gap.
            claimed: list[list[dict[str, Any]]] = []
            in_flight_held = False

            def _claim_batch() -> list[dict[str, Any]]:
                nonlocal in_flight_held
                with self._lock:
                    if self._timer is not None:
                        self._timer.cancel()
                        self._timer = None
                    if not self._pending:
                        return []
                    batch = list(self._pending)
                    self._pending.clear()
                    self._in_flight += 1
                    self._external_in_flight += 1
                    in_flight_held = True
                    claimed.append(batch)
                    return batch

            def _release_batch() -> None:
                nonlocal in_flight_held
                with self._in_flight_cond:
                    if claimed:
                        self._requeue_locked(claimed.pop(0), arm_timer=False)
                    if in_flight_held:
                        self._in_flight -= 1
                        self._external_in_flight -= 1
                        in_flight_held = False
                        self._in_flight_cond.notify_all()

            prev_claim = getattr(_EVENT_FLUSH_TLS, "claim_batch", None)
            prev_release = getattr(_EVENT_FLUSH_TLS, "release_batch", None)
            _EVENT_FLUSH_TLS.claim_batch = _claim_batch
            _EVENT_FLUSH_TLS.release_batch = _release_batch
            try:
                _write_event_rows(engine, [], conn=None, max_attempts=max_attempts)
                with self._in_flight_cond:
                    self._consecutive_failures = 0
                    if in_flight_held:
                        self._in_flight -= 1
                        self._external_in_flight -= 1
                        in_flight_held = False
                        self._in_flight_cond.notify_all()
                return len(claimed[0]) if claimed else 0
            except Exception as exc:
                # Put any popped rows back at the front (bounded) and re-arm the
                # flush timer so transient contention (e.g. OperationalError:
                # database is locked) never drops events or strands them until
                # the next write.
                from sqlalchemy.exc import OperationalError

                with self._in_flight_cond:
                    self._consecutive_failures += 1
                    failures = self._consecutive_failures
                    backoff = min(2.0, self.flush_interval_s * (2 ** min(failures - 1, 6)))
                    if claimed:
                        self._requeue_locked(claimed.pop(0), arm_timer=True, delay_s=backoff)
                    else:
                        self._arm_timer_locked(delay_s=backoff)
                    if in_flight_held:
                        self._in_flight -= 1
                        self._external_in_flight -= 1
                        in_flight_held = False
                        self._in_flight_cond.notify_all()
                    pending_count = len(self._pending)
                if raise_on_error:
                    raise
                if isinstance(exc, OperationalError) and max_attempts == 1 and failures < 5:
                    logger.debug(
                        "event batch timer flush deferred on SQLite lock (%d rows, attempt %d)",
                        pending_count,
                        failures,
                    )
                else:
                    logger.warning("event batch flush failed (%d rows)", pending_count, exc_info=True)
                return 0
            finally:
                _EVENT_FLUSH_TLS.claim_batch = prev_claim
                _EVENT_FLUSH_TLS.release_batch = prev_release
                if in_flight_held:
                    with self._in_flight_cond:
                        if claimed:
                            self._requeue_locked(claimed.pop(0), arm_timer=True)
                        self._in_flight -= 1
                        self._external_in_flight -= 1
                        in_flight_held = False
                        self._in_flight_cond.notify_all()
        finally:
            self._flush_lock.release()

    def shutdown(self) -> int:
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        return self.flush(raise_on_error=False)


def _flush_before_event_query(
    conn: Any,
    _cursor: Any,
    statement: str,
    _parameters: Any,
    _context: Any,
    _executemany: Any,
) -> None:
    """SQLAlchemy ``before_cursor_execute`` hook: flush any buffered
    ``EventRecord`` rows before a query reads/modifies ``eventrecord`` (or runs
    a WAL checkpoint / VACUUM), guaranteeing read-after-write consistency.
    Also captures synthesized ``SAVEPOINT <name>`` identifiers so nested
    savepoint rollbacks match by exact name."""
    if getattr(_EVENT_FLUSH_TLS, "flushing", False):
        return
    stripped = statement.lstrip()
    if len(stripped) >= 10 and stripped[:10].lower() == "savepoint ":
        _note_savepoint_sql(conn, stripped[10:])
        return
    engine = getattr(conn, "engine", None)
    if engine is None:
        return
    batcher = getattr(engine, _EVENT_BATCHER_ATTR, None)
    if batcher is None or not batcher.has_pending():
        return
    low = statement.lower()
    if "eventrecord" not in low and "wal_checkpoint" not in low and "vacuum" not in low:
        return
    in_tx = bool(getattr(getattr(conn, "connection", None), "in_transaction", False))
    batcher.flush(conn=conn if in_tx else None)


def _event_batcher(engine: Engine) -> _EventWriteBatcher | None:
    """Return (and lazily attach) the per-engine :class:`_EventWriteBatcher`."""
    batcher = getattr(engine, _EVENT_BATCHER_ATTR, None)
    if batcher is not None:
        return batcher
    with _EVENT_BATCHER_LOCK:
        batcher = getattr(engine, _EVENT_BATCHER_ATTR, None)
        if batcher is not None:
            return batcher
        batcher = _EventWriteBatcher(engine)
        try:
            setattr(engine, _EVENT_BATCHER_ATTR, batcher)
        except Exception:  # noqa: BLE001 — slotted/mock engine double
            return None
        for ev_name, handler in (
            ("before_cursor_execute", _flush_before_event_query),
            ("commit", _on_event_conn_commit),
            ("rollback", _on_event_conn_rollback),
            ("invalidate", _on_event_conn_invalidate),
            ("savepoint", _on_event_conn_savepoint),
            ("release_savepoint", _on_event_conn_release_savepoint),
            ("rollback_savepoint", _on_event_conn_rollback_savepoint),
        ):
            try:
                event.listen(engine, ev_name, handler)
            except Exception:  # noqa: BLE001
                pass
        # Flush buffered events automatically when the engine is disposed
        # (daemon shutdown, tests, repair), using a weakref so no cycle pins
        # the Engine in memory.
        eng_ref = weakref.ref(engine)
        cls_dispose = getattr(type(engine), "dispose", None)
        if callable(cls_dispose):
            def _dispose_with_flush(*args: Any, **kwargs: Any) -> Any:
                eng = eng_ref()
                if eng is not None:
                    try:
                        shutdown_event_batcher(eng)
                    except Exception:  # noqa: BLE001 — dispose never fails
                        logger.debug("event batcher flush on dispose failed", exc_info=True)
                    return cls_dispose(eng, *args, **kwargs)
                return None

            try:
                engine.dispose = _dispose_with_flush  # type: ignore[method-assign]
            except Exception:  # noqa: BLE001
                pass
        _ACTIVE_EVENT_BATCHERS.add(batcher)
        return batcher


def _atexit_flush_events() -> None:
    for batcher in list(_ACTIVE_EVENT_BATCHERS):
        try:
            batcher.shutdown()
        except Exception:  # noqa: BLE001
            pass


atexit.register(_atexit_flush_events)


def flush_events(engine: Engine) -> int:
    """Flush all micro-batched ``EventRecord`` writes pending for *engine*.

    Returns the number of rows written. Safe to call when nothing is buffered
    or no batcher has been attached yet (returns ``0``).
    """
    batcher = getattr(engine, _EVENT_BATCHER_ATTR, None)
    if batcher is None:
        return 0
    return batcher.flush()


def shutdown_event_batcher(engine: Engine) -> int:
    """Stop the event-write timer for *engine* and flush all buffered rows."""
    batcher = getattr(engine, _EVENT_BATCHER_ATTR, None)
    if batcher is None:
        return 0
    return batcher.shutdown()


def persist_event(engine: Engine, event: Event) -> None:
    """Sync EventBus handler: append the event to the EventRecord log.

    Micro-batched per engine (P0-6): rapid events accumulate in memory and
    commit together in one SQLite transaction (at ``EVENT_BATCH_SIZE`` rows or
    after ``EVENT_FLUSH_INTERVAL_S``), while any read of ``eventrecord``,
    explicit :func:`flush_events`, WAL checkpoint, or engine dispose flushes
    pending rows first so reads never see stale data.
    """
    values = row_values(
        EventRecord,
        id=event.id,
        type=event.type,
        session_id=event.session_id,
        payload_json=json.dumps(event.payload, default=str),
    )
    batcher = _event_batcher(engine)
    if batcher is None:
        _write_event_rows(engine, [values])
        return
    batcher.enqueue(values)


def dumps(value: Any) -> str:
    return json.dumps(value, default=str)


# Snapshot original function references for _template_seed_allowed() so any
# test monkeypatching DDL/migration helpers bypasses the blank-DB seed.
_ORIG_INIT_DB = init_db
_ORIG_RECONCILE_ADDITIVE = _reconcile_additive_columns
_ORIG_ENSURE_INDEXES = _ensure_indexes
_ORIG_ENSURE_FTS = _ensure_fts
_ORIG_RUN_MIGRATIONS = run_migrations
_ORIG_CREATE_ALL = SQLModel.metadata.create_all
