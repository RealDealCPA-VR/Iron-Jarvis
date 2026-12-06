"""Skill-learning persistence models — the durable substrate of the skill loop.

``skill_create`` (v1.90.0) lets an agent SAVE a proven approach, but only when
it thinks to. These tables let finished sessions feed a *suggest-only* loop:
qualifying sessions become candidates, candidates are distilled into reviewable
proposals, and every skill use accumulates outcome stats so an underperforming
skill can earn a refinement draft.

Four SQLModel tables (auto-created via ``init_db`` once this package is
imported, §22 — plain new tables, nothing for the additive-column reconciler):

* :class:`SkillCandidateRecord` — one row per qualifying finished session: a
  deterministic "this might be worth a skill" marker minted by
  ``observe_session`` (pure DB, no model call). ``attempts`` bounds the retry
  loop when distillation replies are unusable.
* :class:`SkillProposalRecord` — a reviewable draft SKILL.md (agentskills.io
  format: YAML frontmatter + markdown body) minted by the model-backed distill
  step. Nothing lands in the skills directory until it is approved.
* :class:`SkillUseRecord` — one row per (session, skill) use, derived
  post-session from successful ``skill_load`` tool invocations.
* :class:`SkillStatRecord` — rolling per-skill outcome stats (how sessions
  that loaded this skill actually scored), keyed by skill name.
"""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow

#: Next leaps 19-a: where a skill draft came from.
SOURCE_RUN = "run"
SOURCE_CHAT = "chat"
#: Next leaps 19-c: a draft from the same kind of piece of work on the work
#: record (a Build › Code session in a real coding tool, or the owner's chat
#: in one) done on three days (``learning/repeats.work_units``).
SOURCE_WORK = "work"
#: 19-a: a chat draft that names a client is HELD (never shown) until
#: client-only skills exist (19-c). A candidate status beside pending /
#: distilled / dismissed.
HELD = "held"


class SkillCandidateRecord(SQLModel, table=True):
    """A finished session flagged as skill-worthy (create) or skill-hurting
    (refine) by the deterministic gate. Cheap DB state; the model only ever
    sees candidates during an explicit distill sweep."""

    id: str = Field(default_factory=lambda: new_id("skc"), primary_key=True)
    session_id: str = Field(index=True)
    #: The session's task text (the seed of a create-lane prompt).
    task: str = ""
    kind: str = "create"  # create | refine
    #: Refine lane only: the underperforming skill this candidate targets.
    skill_name: str = ""
    #: Normalized dedup key — ``create::<normalized task>`` /
    #: ``refine::<skill name>`` — so the same procedure is proposed once.
    signature: str = Field(default="", index=True)
    status: str = "pending"  # pending | distilled | dismissed | held (19-a)
    #: Distillation attempts that produced an unusable reply. At
    #: ``_MAX_ATTEMPTS`` (3) the candidate is dismissed instead of retried.
    attempts: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    #: Next leaps 19-a: WHERE the candidate came from — ``run`` (one finished
    #: agent run, the lane above) or ``chat`` (the same kind of task asked for
    #: in chat on three different days, ``learning/repeats``). A chat
    #: candidate is drafted ONLY by the night review, pinned to the model of
    #: its newest chat; the other sweeps leave it alone. Additive: an older
    #: row reads NULL, which is ``run``.
    source: str = SOURCE_RUN
    #: 19-a, a chat candidate only: the repeat it was found from, as JSON
    #: (``learning/repeats.evidence_of``): each task's chat id, start, end,
    #: the owner's words, the model that answered and whether it was Local
    #: only; the tools every task used; the file kinds read and written
    #: (extensions only, never names); the days. "" for a run's. Additive.
    evidence_json: str = ""


class SkillProposalRecord(SQLModel, table=True):
    """A reviewable draft skill (suggest-only — approval writes it to disk)."""

    id: str = Field(default_factory=lambda: new_id("skp"), primary_key=True)
    kind: str = "create"  # create | refine
    skill_name: str = ""
    description: str = ""
    #: The FULL draft SKILL.md content (YAML frontmatter + markdown body).
    body_md: str = ""
    #: Refine lane: the current on-disk body at distill time, kept so the
    #: dashboard can show a before/after diff.
    prev_body_md: str = ""
    #: JSON list[str] of the session ids this proposal was distilled from.
    source_session_ids: str = "[]"
    #: Carried from the candidate; a REJECTED proposal's signature joins the
    #: create-lane suppression set so the same procedure isn't re-proposed.
    signature: str = Field(default="", index=True)
    status: str = "pending"  # pending | approved | rejected
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    #: 19-a: carried from the candidate (``run`` | ``chat``; NULL = ``run``)
    #: so Improvements can say what the draft was written from. Additive.
    source: str = SOURCE_RUN
    #: 19-a: the candidate's evidence, carried whole (Improvements reads the
    #: days and the tools from it). "" for a run's draft. Additive.
    evidence_json: str = ""
    #: The skill tryouts plan, release A (``skills/tryout``): the night
    #: review's tries of this draft on a copy of the work, ``{"state":
    #: trying|tried|not_tried, "why", "attempts": [...], "model", "at"}``.
    #: "" = not looked at yet. Additive.
    tryout_json: str = ""


class SkillUseRecord(SQLModel, table=True):
    """One (session, skill) use — derived from successful ``skill_load`` rows."""

    id: str = Field(default_factory=lambda: new_id("sku"), primary_key=True)
    session_id: str = Field(index=True)
    skill_name: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class SkillStatRecord(SQLModel, table=True):
    """Rolling outcome stats for one skill — how its sessions actually scored."""

    skill_name: str = Field(primary_key=True)
    use_count: int = 0
    score_sum: float = 0.0  # sum of session scores while this skill was loaded
    success_count: int = 0
    last_used_at: datetime | None = None
    #: Times ``SkillRegistry.inject`` put this skill into a prompt (v1.297.0,
    #: additive — the reconciler adds the columns on an existing DB). NOT a
    #: use: ``use_count`` stays "the agent chose to load it".
    inject_count: int = 0
    last_injected_at: datetime | None = None
