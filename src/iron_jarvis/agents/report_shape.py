"""Reports you can shape and answer (idea 39, phase 39-c; master plan R4.40).

39-a made anything set up from a chat write each result back into that chat
as a REPORT (``agents/chat_delivery.report_to_chat``, the one writer). This
module is what 39-c adds on top, kept beside it so the writer stays one:

* **When a schedule reports** (:data:`REPORT_WHEN_VALUES`, the
  ``ScheduledTaskRecord.report_when`` column): ``always`` (every fire, as
  39-a), ``changed`` (only when something changed: a fire with nothing new
  writes NOTHING) or ``changed_brief`` (a fire with nothing new writes ONE
  short line, :data:`NO_CHANGE_WORDS`). A fire of a ``changed`` schedule is
  given its last FULL report's words as the earlier result (the run's own
  summary, read through ``scheduling.knobs.earlier_result``: scanned, capped,
  and a Local only result only for a Local only fire) and told to open its
  answer with :data:`NO_CHANGE_MARK` when nothing changed. The run STATES
  ``changed``; it is believed only when the LEDGER agrees
  (:func:`nothing_changed`: the run was done, it made or changed no file, has
  no error and nothing waits on the person) and it was given a report to
  compare with (``report_from.baseline``). Everything else is a full report,
  and only a full report that landed moves the baseline
  (:func:`note_reported`, compare-and-set under :data:`_BASELINE_LOCK`).

* **Answering a report** (:func:`answered_report`): when the newest message
  before the person's own is a report, the stream lane arms that record's
  ONE change tool (:data:`ANSWER_TOOLS`) and both lanes tell the model which
  record "it" is (:func:`answer_lines`); the POST lane (the phone, other
  computers) says changing it needs the chat page.

Pure helpers and BLOCKING reads only; nothing here raises into a caller.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any

from ..core.logging import get_logger

log = get_logger("agents.report_shape")

# --------------------------------------------------------------------------- #
# When a schedule reports
# --------------------------------------------------------------------------- #

REPORT_WHEN_ALWAYS = "always"
REPORT_WHEN_CHANGED = "changed"
REPORT_WHEN_BRIEF = "changed_brief"
#: Every value ``report_when`` takes, the default first.
REPORT_WHEN_VALUES: tuple[str, ...] = (REPORT_WHEN_ALWAYS, REPORT_WHEN_CHANGED, REPORT_WHEN_BRIEF)
#: How each value is said on the row, the card and in chat (VOCABULARY.md).
REPORT_WHEN_WORDS: dict[str, str] = {
    REPORT_WHEN_ALWAYS: "Every time",
    REPORT_WHEN_CHANGED: "Only when something changed",
    REPORT_WHEN_BRIEF: "A short line when nothing changed",
}
#: The kinds whose record holds ``report_when`` (a schedule: its runs are
#: what may have nothing new; a watcher only ever reports a change, a goal has
#: its own "Tell me less").
REPORT_WHEN_KINDS: tuple[str, ...] = ("schedule",)

#: What a run of a ``changed`` schedule opens its answer with when nothing
#: changed since its last report (the model's statement; the ledger decides
#: whether it is believed, :func:`nothing_changed`).
NO_CHANGE_MARK = "NO CHANGE"
#: The one short line a ``changed_brief`` schedule writes for such a run
#: (composed by code, never the model's words).
NO_CHANGE_WORDS = "Nothing changed since the last report."
#: Why ``changed`` is refused for a schedule that runs no task (a workflow or
#: an event has no run that could say whether anything changed).
NOT_A_TASK_WORDS = "Only a schedule that runs a task can report only when something changed."
#: The words for an unknown value.
UNKNOWN_WHEN_WORDS = "Say when it reports: every time, only when something changed, or a short line when nothing did."

#: The instruction a ``changed`` fire's run is given, after its last report.
CHANGE_INSTRUCTION = (
    "This schedule reports to the person only when something changed since its last report (above). "
    f"When nothing has changed, write {NO_CHANGE_MARK} alone on the first line of your final answer, "
    "then one sentence on what you checked. When anything changed, do not write those words: "
    "report what changed."
)
#: Said in place of the last report when there is none to compare with.
NO_BASELINE_WORDS = "(No earlier report to compare with yet: report what you find.)"


def clean_report_when(raw: Any) -> str:
    """``raw`` as one of :data:`REPORT_WHEN_VALUES`; anything else (None on
    an older row, junk) reads ``always``, the default. Pure."""
    value = str(raw or "").strip().lower() if isinstance(raw, str) else ""
    return value if value in REPORT_WHEN_VALUES else REPORT_WHEN_ALWAYS


def report_when_words(raw: Any) -> str:
    """The row's words for ``raw``. Pure."""
    return REPORT_WHEN_WORDS[clean_report_when(raw)]


_MARK_LINE = re.compile(r"^[\s*_`#>~\-]*no[\s_-]+change[\s.!:*_`~]*$", re.IGNORECASE)


def said_no_change(summary: Any) -> bool:
    """Did the run say :data:`NO_CHANGE_MARK` on the first line of its
    answer? Case and markdown around it are forgiven; the words must stand
    alone on that line ("No change." yes, "No change in prices but…" no).
    Pure."""
    text = str(summary or "").strip()
    if not text:
        return False
    first = text.splitlines()[0]
    return bool(_MARK_LINE.match(first.strip()))


def words_after_mark(summary: Any) -> str:
    """The run's answer with its :data:`NO_CHANGE_MARK` line left out (what
    a full report shows when the ledger did not believe it). Pure."""
    text = str(summary or "").strip()
    if not said_no_change(text):
        return text
    return "\n".join(text.splitlines()[1:]).strip()


def nothing_changed(session: Any, result: Any, source: dict[str, Any], *, engine: Any = None) -> bool:
    """Is this run's report one with nothing new? Only when ALL hold: the run
    was given a report to compare with (``source["baseline"]``), it SAID so
    (:func:`said_no_change`), the ledger says the run completed done or with
    nothing to show (``outcome.run_ending``), and the ledger shows nothing changed and nothing
    waits on the person (``goals.wake.ledger_changed`` / ``ledger_needs_you``:
    files made or changed, an Undo, an error, a failed tool, an unanswered
    ask; a receipt that could not be read counts as changed). Never raises
    (unsure: something changed, so it is reported).

    Leap 08-d (review 2): with ``engine`` (``chat_delivery``, the one
    caller, passes it) the runs this run handed work to are read too
    (``goals.wake.members_ledger``): a schedule whose agent hands parts to
    helpers (a supervisor, a planner) changed something when a helper did,
    though its own receipt shows nothing. BLOCKING then; pure without it."""
    try:
        if not isinstance(source, dict) or not str(source.get("baseline") or "").strip():
            return False
        if not said_no_change(getattr(session, "summary", "")):
            return False
        from ..goals.wake import ledger_changed, ledger_needs_you, members_ledger
        from .outcome import OUTCOME_DID_NOTHING, run_ending

        ending = run_ending(session)
        # Done, or completed having changed nothing (``did_nothing``: the
        # ledger's own word for a run with nothing to show, which is what
        # "nothing changed" is). Never a run that needs you or had failures.
        if not (ending.ok or (ending.status == "completed" and ending.outcome == OUTCOME_DID_NOTHING)):
            return False
        if not isinstance(result, dict):
            return False
        if ledger_changed(result) or ledger_needs_you(result):
            return False
        if engine is not None and any(members_ledger(engine, getattr(session, "id", ""))):
            return False
        return True
    except Exception:  # noqa: BLE001 — unsure is "changed": it is reported
        log.warning("could not read whether a run changed anything", exc_info=True)
        return False


def _schedule_row(db: Any, record_id: str) -> Any:
    from ..scheduling.models import ScheduledTaskRecord

    return db.get(ScheduledTaskRecord, str(record_id or ""))


def report_when_of(engine: Any, kind: str, record_id: str) -> str:
    """The record's ``report_when`` NOW (``always`` for a kind that has none,
    a record that is gone, or a read that fails). BLOCKING; never raises."""
    if kind not in REPORT_WHEN_KINDS or not record_id or engine is None:
        return REPORT_WHEN_ALWAYS
    try:
        from ..core.db import session_scope

        with session_scope(engine) as db:
            row = _schedule_row(db, record_id)
            return clean_report_when(getattr(row, "report_when", None)) if row is not None else REPORT_WHEN_ALWAYS
    except Exception:  # noqa: BLE001
        return REPORT_WHEN_ALWAYS


#: Serializes every read-then-write of a schedule's report fields in this
#: process: :func:`set_report_when` and :func:`note_reported` check and write
#: under it, in one transaction each.
_BASELINE_LOCK = threading.Lock()


def set_report_when(engine: Any, kind: str, record_id: str, when: Any) -> dict[str, Any]:
    """Set when ``kind``'s record ``record_id`` reports. Returns ``{ok, why,
    previous, when, changed}`` (``previous`` for the Undo). ``changed`` and
    ``changed_brief`` only for a schedule that runs a task
    (:data:`NOT_A_TASK_WORDS`). Checked and written under
    :data:`_BASELINE_LOCK`, in one transaction. BLOCKING; never raises."""
    out: dict[str, Any] = {"ok": False, "why": "", "previous": "", "when": "", "changed": False}
    if kind not in REPORT_WHEN_KINDS:
        out["why"] = "Only a schedule can be told when to report."
        return out
    value = str(when or "").strip().lower() if isinstance(when, str) else ""
    if value not in REPORT_WHEN_VALUES:
        out["why"] = UNKNOWN_WHEN_WORDS
        return out
    try:
        from ..core.db import session_scope

        with _BASELINE_LOCK, session_scope(engine) as db:
            row = _schedule_row(db, record_id)
            if row is None:
                out["why"] = "There is no such schedule."
                return out
            previous = clean_report_when(getattr(row, "report_when", None))
            out["previous"] = previous
            if value != REPORT_WHEN_ALWAYS and str(getattr(row, "kind", "") or "") != "task":
                out["why"] = NOT_A_TASK_WORDS
                return out
            out["ok"] = True
            out["when"] = value
            if previous == value:
                return out
            row.report_when = value
            db.add(row)
            db.commit()
            out["changed"] = True
            return out
    except Exception as exc:  # noqa: BLE001
        log.exception("could not change when a schedule reports")
        out["ok"] = False
        out["why"] = f"could not change it: {type(exc).__name__}"
        return out


def note_reported(engine: Any, kind: str, record_id: str, run_id: str, *, after: str = "") -> bool:
    """A full report of ``run_id`` landed: it is the words the next fire
    compares with (``report_last_run_id``). Compare-and-set under
    :data:`_BASELINE_LOCK`: written only while the record still holds the
    baseline ``after`` the run was given ("" = none), so a slower run that
    started before a newer report never puts an older baseline back.
    BLOCKING; never raises; True when written."""
    rid = str(run_id or "").strip()
    if kind not in REPORT_WHEN_KINDS or not rid or not record_id:
        return False
    try:
        from ..core.db import session_scope

        with _BASELINE_LOCK, session_scope(engine) as db:
            row = _schedule_row(db, record_id)
            if row is None:
                return False
            now = str(getattr(row, "report_last_run_id", "") or "")
            if now == rid:
                return False
            if now != str(after or ""):
                return False  # a newer report moved it since this run started
            row.report_last_run_id = rid
            db.add(row)
            db.commit()
            return True
    except Exception:  # noqa: BLE001
        log.warning("could not keep a schedule's last report", exc_info=True)
        return False


def baseline_block(platform: Any, task: Any, *, local_only: bool) -> "tuple[str, str]":
    """``(prompt_block, baseline_run_id)`` for a fire of a schedule that
    reports only when something changed: its last full report's words (the
    run's summary, through ``knobs.earlier_result``: scanned, capped, a Local
    only result only for a Local only fire) and :data:`CHANGE_INSTRUCTION`;
    ``baseline_run_id`` "" when there was nothing to compare with (the block
    then says so, and the fire reports what it finds). BLOCKING; never raises."""
    rid = str(getattr(task, "report_last_run_id", "") or "").strip()
    if not rid:
        return NO_BASELINE_WORDS, ""
    try:
        from ..scheduling.knobs import earlier_result

        block, note = earlier_result(
            getattr(platform, "scheduler", None), getattr(platform, "orchestrator", None),
            str(getattr(task, "name", "") or ""), event_bus=getattr(platform, "event_bus", None),
            local_only=local_only, run_id=rid, label="Your last report",
        )
    except Exception:  # noqa: BLE001 — nothing to compare with: report it all
        log.warning("could not read a schedule's last report", exc_info=True)
        return NO_BASELINE_WORDS, ""
    if note:
        return NO_BASELINE_WORDS, ""
    return f"{block}\n\n{CHANGE_INSTRUCTION}", rid


# --------------------------------------------------------------------------- #
# Answering a report
# --------------------------------------------------------------------------- #

#: The ONE change tool each kind of report is answered with ("change it to
#: Mondays" under a schedule's report).
ANSWER_TOOLS: dict[str, str] = {
    "schedule": "schedule_update",
    "watcher": "sentinel_update",
    "goal": "goal_update",
}
#: The argument each tool names its record by.
_ANSWER_ARG: dict[str, str] = {"schedule": "name", "watcher": "name", "goal": "goal"}


def report_request_label(source: Any) -> str:
    """The label a report wears when a conversation goes back to a model:
    ``[Report from your schedule "Friday prices", written when it ran. Not
    your words.]``: the SAME words the page's ``lib/reports.reportRequestLabel``
    builds (``tests/test_leap39c_answer_a_report.py`` pins both), so a phone
    chat's history (``comm/threads.history_body``) is fenced like the page's
    (``chat_refs.fence_agent_lines``). Pure."""
    from .chat_delivery import REPORT_KIND_WORDS

    src = source if isinstance(source, dict) else {}
    word = REPORT_KIND_WORDS.get(str(src.get("kind") or ""), "task")
    name = re.sub(r'[\s"\]]+', " ", str(src.get("name") or "")).strip()[:80]
    named = f' "{name}"' if name else ""
    return f"[Report from your {word}{named}, written when it ran. Not your words.]"


def _message_role(m: Any) -> str:
    return str(getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else "") or "")


def _message_text(m: Any) -> str:
    raw = getattr(m, "content", None) if not isinstance(m, dict) else m.get("content")
    return raw if isinstance(raw, str) else ""


def _record_name(db: Any, kind: str, record_id: str) -> str:
    """The record's name NOW ("" when it is gone)."""
    from .chat_delivery import _record_class

    cls = _record_class(kind)
    row = db.get(cls, str(record_id)) if cls is not None else None
    if row is None:
        return ""
    if kind == "goal":
        return str(getattr(row, "name", "") or getattr(row, "contract_text", "") or record_id)
    return str(getattr(row, "name", "") or "")


#: Where a record whose name stays on this PC is changed (``answer_lines``).
_CHANGE_PAGE: dict[str, str] = {"schedule": "Schedules", "watcher": "Watchers", "goal": "Autonomy"}


def _name_kept_home(db: Any, kind: str, record_id: str, source: dict[str, Any]) -> bool:
    """H-1 for answering (39-c review): is this record's name kept on this PC
    when the chat is not Local only? True when Local only work made it (a
    schedule's payload ``local_only``; a watcher's, goal's or rule's
    ``local_only``), when its saved report carries the H-1 marks
    (``name_home``/``words_home``), or when that report was written WITHOUT a
    name the record has (its writer kept the name home). A read that fails
    keeps it home. BLOCKING; never raises."""
    try:
        from .chat_delivery import REPORT_NAME_HOME, REPORT_WORDS_HOME, _record_class

        if source.get(REPORT_NAME_HOME) or source.get(REPORT_WORDS_HOME):
            return True
        cls = _record_class(kind)
        row = db.get(cls, str(record_id)) if cls is not None else None
        if row is None:
            return True
        if kind == "schedule":
            try:
                payload = row.decoded_payload()
            except Exception:  # noqa: BLE001 — a payload that cannot be read keeps it home
                return True
            if isinstance(payload, dict) and payload.get("local_only") is True:
                return True
        elif getattr(row, "local_only", False) is True:
            return True
        return not str(source.get("name") or "").strip() and bool(str(getattr(row, "name", "") or "").strip())
    except Exception:  # noqa: BLE001
        return True


def answered_report(engine: Any, thread_id: Any, messages: Any) -> "dict[str, str] | None":
    """The report the person is answering, or None: ``{kind, id, name,
    tool, arg}``. Only when ALL hold: the message the model was sent right
    before the person's newest one is a report (it wears the report label,
    :func:`report_request_label`), the saved chat's newest line before the
    person's is a report of a schedule, watcher or goal (:data:`ANSWER_TOOLS`)
    whose label is that one, and the record still exists. BLOCKING (one
    read); never raises."""
    try:
        from .chat_delivery import clean_chat_thread_id

        tid = clean_chat_thread_id(thread_id)
        msgs = list(messages or [])
        if not tid or engine is None or len(msgs) < 2:
            return None
        if _message_role(msgs[-1]) != "user":
            return None
        # The newest line before the person's message(s) must be the report:
        # a reply in between means the person is talking to Jarvis now.
        before = next((m for m in reversed(msgs[:-1]) if _message_role(m) != "user"), None)
        if before is None:
            return None
        sent = _message_text(before)
        if not sent.startswith("[Report from "):
            return None
        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord

        with session_scope(engine) as db:
            row = db.get(ChatThreadRecord, tid)
            if row is None:
                return None
            try:
                stored = json.loads(row.messages_json or "[]")
            except (TypeError, ValueError):
                return None
            if not isinstance(stored, list):
                return None
            line = None
            for m in reversed(stored):
                if not isinstance(m, dict):
                    continue
                if m.get("role") == "user":
                    continue
                line = m
                break
            source = line.get("reportFrom") if isinstance(line, dict) else None
            if not isinstance(source, dict):
                return None
            kind = str(source.get("kind") or "")
            rid = str(source.get("id") or "").strip()
            if kind not in ANSWER_TOOLS or not rid:
                return None
            if not sent.startswith(report_request_label(source)):
                return None
            name = _record_name(db, kind, rid)
            if not name:
                return None
            kept = _name_kept_home(db, kind, rid, source)
        if kept:
            # H-1 (39-c review): a record Local only work made is named to a
            # chat that is not Local only by its kind alone, and no tool is
            # armed by its name. The chat's switch is read FAIL CLOSED: a
            # read that fails is not Local only, so the name stays home.
            from ..providers.egress import thread_local_only_read

            if thread_local_only_read(engine, tid) is not True:
                return {"kind": kind, "id": rid, "name": "", "tool": "", "arg": "", "home": "yes"}
        return {"kind": kind, "id": rid, "name": " ".join(name.split())[:120],
                "tool": ANSWER_TOOLS[kind], "arg": _ANSWER_ARG[kind]}
    except Exception:  # noqa: BLE001 — no report read: nothing armed, nothing said
        log.debug("could not read the report being answered", exc_info=True)
        return None


#: What the POST lane says about changing it (it can show no card).
NEEDS_CHAT_PAGE_WORDS = (
    "Changing it from here is not possible: changes to a {word} are made in the chat page of "
    "Iron Jarvis on the PC, where they are shown on a card with Undo. If the person asks to change "
    "it, say exactly that."
)


#: What either lane says about changing a record whose name stays on this
#: PC (Local only work made it) from a chat that is not Local only.
KEPT_HOME_WORDS = (
    "Its name stays on this PC because Local only work made it, so it cannot be changed from this chat: "
    "changes to it are made on the {page} page of Iron Jarvis on the PC. If the person asks to change it, "
    "say exactly that."
)


def answer_lines(answered: "dict[str, str] | None", *, can_ask: "bool | None") -> str:
    """The lines that tell the model which record the person's "it" is
    (both lanes, before the history planner). ``can_ask`` True (the stream
    lane, its tool armed): the ONE tool that changes it (on a card with
    Undo); False (the POST lane: the phone, other computers): changing it
    needs the chat page; None (the stream lane with Auto tools off): which
    record it is, and nothing about changing it. "" for None. Pure."""
    if not isinstance(answered, dict) or answered.get("kind") not in ANSWER_TOOLS:
        return ""
    from .chat_delivery import REPORT_KIND_WORDS

    kind = answered["kind"]
    word = REPORT_KIND_WORDS.get(kind, "task")
    if answered.get("home"):
        # H-1 (39-c review): its name stays on this PC: named by its kind
        # alone, nothing armed, the page that changes it named instead.
        head = (
            "\n\n# The report being answered\n"
            f"The person's newest message answers the report just above it, from one of their {word}s. "
            f"When they say \"it\", \"this\" or \"that\", they mean that {word}."
        )
        if can_ask is None:
            return head
        return head + " " + KEPT_HOME_WORDS.format(word=word, page=_CHANGE_PAGE.get(kind, "Autonomy"))
    name = " ".join(str(answered.get("name") or "").replace("“", "").replace("”", "").split())
    head = (
        "\n\n# The report being answered\n"
        f"The person's newest message answers the report just above it, from their {word} "
        f"“{name}”. When they say \"it\", \"this\" or \"that\", they mean that {word}."
    )
    if can_ask is None:
        return head
    if can_ask:
        arg = _ANSWER_ARG[kind]
        value = name if arg == "name" else str(answered.get("id") or "")
        return head + (
            f" To change it, call {answered.get('tool')} with {arg} = “{value}”; the person "
            "approves on a card and the change has an Undo."
            + (" To make it report only when something changed, set report_when to \"changed\" "
               "(\"changed_brief\" leaves one short line when nothing did; \"always\" reports every time)."
               if kind == "schedule" else "")
        )
    return head + " " + NEEDS_CHAT_PAGE_WORDS.format(word=word)
