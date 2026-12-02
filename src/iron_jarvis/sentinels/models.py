"""Sentinel persistence model — always-on watchers that NOTICE, never act.

A :class:`SentinelRecord` is one durable watcher: it describes WHAT to watch
(``kind`` + ``config_json``) and WHAT to suggest when it notices a change
(``task`` + ``agent_type`` + ``risk``). A fired Sentinel mints a SUGGEST-ONLY
:class:`~iron_jarvis.motivation.models.ProposalRecord` (``source="sentinel"``)
into the Motivation Layer's backlog — it NEVER spawns a session. Any execution
still flows through the autonomy dial + budget + approval.

It is a plain SQLModel table; importing this module before ``init_db`` registers
the table on ``SQLModel.metadata`` so it auto-creates (mirrors
``scheduling.models``). ``last_state_json`` is the watcher's durable memory (e.g.
the file paths + mtimes it has already seen) so a restart rehydrates the registry
WITHOUT re-firing for changes already observed.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow

# The watcher kinds a Sentinel may use. Only ``file`` is wired in this slice
# (polling-based, dependency-light). email/calendar are intentionally left out
# until the integration/network layer exists (they are NOT faked here).
KINDS: tuple[str, ...] = ("file",)

#: Leap 05-a: what a watcher does with what it notices.
MODES: tuple[str, ...] = ("suggest", "rule")


class SentinelRecord(SQLModel, table=True):
    """A durable always-on watcher (registry row for the SentinelService)."""

    id: str = Field(default_factory=lambda: new_id("sentinel"), primary_key=True)
    name: str = Field(index=True, unique=True)
    kind: str = "file"  # file (only kind wired in this slice)
    # What to watch — kind-specific. For ``file``: {"path": ..., "glob": ...}.
    config_json: str = "{}"
    # The suggested agent task minted into the backlog when this Sentinel fires.
    task: str = ""
    agent_type: str = "builder"
    risk: str = "low"  # low | med (a noticed signal is never auto-high)
    enabled: bool = True
    last_checked_at: datetime | None = None
    # The watcher's durable memory, e.g. {"seen": {path: mtime}}. Compared on
    # each check so already-observed changes never re-fire across restarts.
    last_state_json: str = "{}"
    # v1.231.0 (audit AE7): why the last check could not scan — "root
    # unreachable since <t>" for a vanished folder (USB / OneDrive), else the
    # scan error. Cleared by the next successful scan. Additive column;
    # existing DBs self-heal via ``core.db._reconcile_additive_columns``.
    last_error: str | None = None
    #: Idea 39 (39-a): the saved chat this was set up from; each result is
    #: written there as a REPORT (``agents/chat_delivery.report_to_chat``).
    #: "" = it reports nowhere (made on a page, or Stop reporting).
    #: Additive; NULL on an older table reads as "". Indexed (the plan;
    #: ``core.db._HOT_INDEXES`` gives an older table the same index).
    chat_thread_id: str = Field(default="", index=True)
    #: D-39.3: a watcher writes in its chat at most once an hour. When it
    #: last did (``report_at``), and the changes that wait to join its next
    #: report (``report_pending_json``: a JSON list of paths, bounded).
    report_at: datetime | None = None
    report_pending_json: str = ""
    #: Leap 05-a: ``suggest`` (the default: a change mints a suggestion) or
    #: ``rule`` (a new file that has SETTLED starts the rule ``rule_id``
    #: through the start hub, ``triggers/starts``; no suggestion, no report
    #: of its own: the rule's run reports). Additive columns.
    mode: str = "suggest"
    rule_id: str = Field(default="", index=True)
    #: H-1 review: made INSIDE Local only work, so its task is that work's
    #: words: its suggestion is Local only (the Yes's run is refused by name
    #: off this network, ``motivation/notices.mint_watcher``) and its report
    #: into a chat that is not Local only says no names and no task. Only
    #: ever turned on; removing the watcher is the way out. Additive; NULL on
    #: an older table reads as off.
    local_only: bool | None = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)

    def decoded_config(self) -> dict:
        """Parse ``config_json`` into a dict (the watch spec)."""
        try:
            data = json.loads(self.config_json or "{}")
            return data if isinstance(data, dict) else {}
        except (TypeError, ValueError):
            return {}

    def decoded_state(self) -> dict:
        """Parse ``last_state_json`` into a dict (the watcher's seen state)."""
        try:
            data = json.loads(self.last_state_json or "{}")
            return data if isinstance(data, dict) else {}
        except (TypeError, ValueError):
            return {}
