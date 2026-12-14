"""The night review's record: ONE row per night (17-a); the result of each
change the owner accepted: ONE row per change (18-a).

A LATE model (``core.db._LATE_MODEL_MODULES``), so a fresh install and an
upgraded one both get the tables on boot.
"""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import utcnow

#: The states of a night's review.
WAITING, RUNNING, DONE, SKIPPED = "waiting", "running", "done", "skipped"


class NightReviewRecord(SQLModel, table=True):
    """What one night's review did, from its own steps (never a model's
    words about itself).

    * ``night``: the LOCAL date the night window opened (``harness.
      night_morning.night_key``): 01:30 on the 21st is the night of the 20th.
    * ``state``: ``waiting`` (it began, and stopped before it finished: the
      PC became busy, the window closed, Emergency stop, the setting;
      ``skipped_why`` keeps why it stopped), ``running``, ``done``, or
      ``skipped`` (it made nothing because every request it would have sent
      was refused, so no model was asked; ``skipped_why`` says why in one
      sentence, ``needs_you`` whether only the owner can change that). A
      night where one agent was refused and another was reviewed is
      ``done``: the refusal is in ``ran_json``. A night whose window closed
      while it was ``waiting`` ends ``done`` with what it ran (never
      ``skipped``: the jobs it never reached might have asked a model).
    * ``ran_json``: ``[{proposer, target, result, reason, key}]``, one per
      suggestion maker it ran (``result``: made | nothing | refused | named),
      and a last ``cut off`` entry when the window closed on it.
    * ``made_json``: ``[{kind, ref, why}]``: the suggestions it made, by the
      Improvements kind and the suggestion's own id, and why each was made.
    * ``requests``: model requests spent (the budget's tally for the night).
    * ``notified_at``: the night's ONE bell row was claimed (claim first,
      given back when the publish fails).
    * ``rang_at`` (17-b): the bell row really rang (its event was
      published). The morning line under a chat reply shows only for a night
      that rang: a night told with the bell switch off, or one whose publish
      failed, has no line.
    * ``line_shown_at`` (17-b): the morning line was told: claimed for one
      chat reply (claim first, ``night_review.claim_line``), or the bell row
      was read on the dashboard (``POST /improvements/night/seen``), or the
      review was asked for in chat and answered there. It never shows again.
    * ``phoned_at`` (17-b): the night's ONE phone moment was taken, at the
      first look after its window CLOSED (never during the night): the count
      went to the phone, or it was not due then (the switch off, nothing
      waiting, no destination). It never goes again.
    * ``asked_at`` (17-b): the owner asked for this night's review in chat
      and it stopped before it finished (other work started, Emergency
      stop); what it made so far was in the answer. Outside the window the
      loop leaves it alone (no cut off, so no notice) until it is asked again
      or the next night opens; a loop pass inside the window that carries it
      on clears it.
    * ``catch_up_at`` (17-c, D-17.2): the night was MISSED (no pass ran in
      its window: the PC was off or asleep) and its review was caught up
      the next day, outside the window, after 30 idle minutes. Set when that
      pass began; one stopped midway carries on at a later idle look that
      day, and is ended (cut off, rung) once it is 2 hours before the next
      window opens.
    """

    __tablename__ = "nightreview"

    night: str = Field(primary_key=True)
    state: str = Field(default=WAITING, index=True)
    skipped_why: str = ""
    needs_you: bool = False
    ran_json: str = "[]"
    made_json: str = "[]"
    requests: int = 0
    notified_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    # 17-b: additive (``core.db._reconcile_additive_columns`` adds them to an
    # existing table as nullable).
    rang_at: datetime | None = None
    line_shown_at: datetime | None = None
    phoned_at: datetime | None = None
    asked_at: datetime | None = None
    # 17-c: additive, like the 17-b columns.
    catch_up_at: datetime | None = None


class ChangeResultRecord(SQLModel, table=True):
    """The result of ONE change the owner accepted (18-a, ``improve/
    results``): its before and after, counted from the records by
    ``improve/metrics`` (never a model's words about itself).

    * ``id``: ``<kind>:<ref>``, so measuring again updates the same row.
    * ``kind``: ``coach`` (an agent's instructions), ``skill`` (a new skill),
      ``skill_refine`` (an improved skill), ``habit`` (a working habit for a
      team member); 18-c adds ``lesson``, ``preference``, ``tool``,
      ``extension``, ``self_fix``.
    * ``ref``: the accepted suggestion's own id; ``target``: what it changed
      (the roster name, the skill's name, the member's name); ``about``: one
      line of what it was (a habit's own words), "" when the title says it.
    * ``accepted_at``: the split point (naive UTC). A task belongs to the
      side its own START is on.
    * ``metric``: ``hands_off`` | ``ended_well`` | ``team_record``.
    * ``before_json`` / ``after_json``: the two sides (``{n, good, ...}``;
      a habit's: the Model team's own side view). ``{}`` = never measured:
      NO numbers, never zeros.
    * ``state``: ``waiting`` (not measured yet: a new row, or every read of
      its record so far failed) | ``not_enough`` (under 5 tasks on a side) |
      ``ready`` | ``not_measured`` (18-c: a kind with nothing honest to
      count).
    * ``verdict``: ``better`` | ``same`` | ``worse`` | "" (no comparison: a
      new skill has no before; a habit says only ``worse``). SHOWN, never
      acted on (18-b offers the undo; nothing here undoes anything).
    * ``undo_json``: the way back for that kind, read from the record when
      the row is made (18-b, ``improve/undo_change.way_of``): ``{way:
      coach}`` (the coach's own ``before`` text, through the agents
      registry), ``{way: archive}`` (a new skill, moved into the skills'
      own archive by the curator: a move), ``{way: journal, action_id}`` (an improved
      skill's own ``skill_restore`` change record), ``{way: habit, note}``
      (``team_notes.remove``), ``{way: none, why}`` (no safe way back here).
      ``{}`` = not read yet.
    * ``seen_at``: when the owner was told of a worse result (18-b: the night
      review's notice rang with it, or was claimed with the bell off).
    * ``checked_at``: when it was last measured.
    * 18-b, additive (``core.db._reconcile_additive_columns`` adds them to an
      existing table as nullable): ``kept_at`` (the owner pressed Keep it:
      the warning is gone, the counting goes on), ``undone_at`` and
      ``undone_words`` (the owner pressed Undo this change, and what it did,
      in words; an undone result is not measured again), ``told_night`` (the
      night whose review notice tells this worse result: assigned once, at
      the end of that night's pass).
    """

    __tablename__ = "changeresult"

    id: str = Field(primary_key=True)
    kind: str = Field(default="", index=True)
    ref: str = ""
    target: str = ""
    about: str = ""
    accepted_at: datetime = Field(default_factory=utcnow, index=True)
    metric: str = ""
    before_json: str = "{}"
    after_json: str = "{}"
    state: str = Field(default=WAITING, index=True)
    verdict: str = ""
    undo_json: str = "{}"
    seen_at: datetime | None = None
    checked_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    # 18-b: additive (nullable on an existing table).
    kept_at: datetime | None = None
    undone_at: datetime | None = None
    undone_words: str | None = None
    told_night: str | None = Field(default=None, index=True)


class ChangeResultCheck(SQLModel, table=True):
    """The LAST count of the results (18-a, ``improve/results.refresh``):
    ONE row (id ``last``), written by every count, the night review's and
    the daily one's alike. ``outcome_json``: ``{unreadable: [kinds whose
    store or record could not be read], not_read: [result ids whose record
    could not be read], stores: [kinds whose STORE could not be read]}``.
    So a record that keeps failing is NAMED on Improvements and in chat
    after the count that met it, and the daily pass counts again instead of
    calling the day covered."""

    __tablename__ = "changeresultcheck"

    id: str = Field(default="last", primary_key=True)
    at: datetime = Field(default_factory=utcnow)
    outcome_json: str = "{}"
    #: 21-a, additive (nullable on an existing table): the FIRST count on
    #: this PC, kept by every later one, so "the results have run for two
    #: weeks" (D-21.1) is read from this PC's own record. A row an older
    #: version wrote has none: its ``at`` is taken then (never earlier than
    #: the truth).
    first_at: datetime | None = None


#: 21-a: the states of a fix to Iron Jarvis itself. 21-a uses ``waiting``
#: and ``declined`` only; 21-b (the night task, ``improve/self_fix.queue`` and
#: ``settle``) the rest.
FIX_WAITING, FIX_DECLINED = "waiting", "declined"
FIX_QUEUED, FIX_RUNNING, FIX_READY, FIX_FAILED = "queued", "running", "ready", "failed"
#: ``kept`` is the word 18-c's results read (``results.SELF_FIX_KEPT``).
FIX_KEPT, FIX_THROWN_AWAY = "kept", "thrown_away"
FIX_STATUSES = (FIX_WAITING, FIX_QUEUED, FIX_RUNNING, FIX_READY, FIX_FAILED, FIX_DECLINED, FIX_KEPT,
                FIX_THROWN_AWAY)


class SelfFixRecord(SQLModel, table=True):
    """ONE suggested fix to Iron Jarvis's OWN code (next leaps 21-a,
    ``improve/self_fix``), with its evidence. A suggestion only: nothing here
    runs, queues or changes anything.

    * ``source``: ``fix_request`` (a problem Iron Jarvis's coding sessions
      ran into, ``agents/fix_request``), ``tool_failures`` (a tool that kept
      failing in chats and agent runs, from the daily scan) or ``missing``
      (20-c: "Build it tonight" on a kept note for the next version,
      ``self_fix.build_from_note``; made already queued, its key
      ``missing:<group id>``).
    * ``key``: what makes it ONE problem (``tool:<tool>``, or the fix
      request's kind and shape); one per key per week.
    * ``count``: the failures the report holds (Local only and low-trust
      work left out).
    * ``evidence_json``: at most six masked lines; ``report_md``: the masked,
      scanned report, fenced as data, at most 16,000 characters.
    * ``status``: ``waiting`` | ``declined`` (Not now) in 21-a; 21-b's
      ``queued`` (Fix it tonight: ONE night task in the source folder,
      ``night_task_id``), ``running`` (its coding session ``thread_id`` on
      its own ``branch``), ``ready`` / ``failed`` (the task ended; its facts
      read off the night task's record into ``facts_json``, its commit in
      ``commit_sha``), ``kept`` (Keep the branch) and ``thrown_away``.
    """

    __tablename__ = "selffix"

    id: str = Field(primary_key=True)
    title: str = ""
    source: str = Field(default="", index=True)
    key: str = Field(default="", index=True)
    tool: str = ""
    count: int = 0
    evidence_json: str = "[]"
    report_md: str = ""
    status: str = Field(default=FIX_WAITING, index=True)
    night_task_id: str = ""
    thread_id: str = ""
    branch: str = ""
    commit_sha: str = ""
    facts_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow, index=True)
    decided_at: datetime | None = None


class AppVersionRecord(SQLModel, table=True):
    """21-c: WHICH version of Iron Jarvis ran on this PC from when
    (``improve/fix_proof.note_version``, one row each time the start-up finds
    a version other than the last one noted). A kept fix to Iron Jarvis is
    counted from the first start of a version whose source holds its commit
    (``fix_proof.after_window``), and a version without it is never counted
    as after (nor one not known either way, which is never said to lack it:
    review 4)."""

    __tablename__ = "appversion"

    id: str = Field(primary_key=True)
    version: str = ""
    first_at: datetime = Field(default_factory=utcnow, index=True)


__all__ = [
    "ChangeResultCheck", "ChangeResultRecord", "DONE", "FIX_DECLINED", "FIX_FAILED", "FIX_KEPT", "FIX_QUEUED",
    "FIX_READY", "FIX_RUNNING", "FIX_STATUSES", "FIX_THROWN_AWAY", "FIX_WAITING", "NightReviewRecord", "RUNNING",
    "SKIPPED", "SelfFixRecord", "WAITING",
]
