"""Reports into a phone conversation (idea 39, phase 39-c; master plan R4.40).

A chat that started on a destination (Telegram, Slack, email: a daemon-owned
chat, ``ChatThreadRecord.owner == "daemon"`` with its ``comm_channel``) takes
reports like a chat on the Chat page (``agents/chat_delivery._takes_reports``).
Its one writer is the comm store (``CommThreadStore.append_report``), so a
report lands there exactly once (its key; one line a day per record) and can
be read on the PC. Whether it also LEAVES the PC for that destination:

* NEVER for Local only work (:func:`_local_only`): the report keeps the
  run's words home (``report_from.words_home`` / ``name_home``), the run was
  Local only, the record is Local only, or the phone chat itself is set to
  Local only. A read that fails counts as Local only.
* Only a NEW line goes out (never a repeat, never a fold into the day's line:
  at most one message a day per record; a watcher at most one an hour).
* The FIRST time a record reports there, the destination is asked once:
  "Send this schedule's reports to Telegram?" (:data:`ASK_WORDS`, answered
  with 1 or 2 like every other question there, :data:`PROMPT_KIND`); until
  a Yes nothing of the report is sent. Yes sends its newest report and every
  later one; No keeps them on the PC. Pointing the record at that chat again
  asks again (:func:`forget_answer`).
* After that the destination's own settings decide: it must still be
  two-way (chat on, its credentials there) and the person still allowed
  (``ch.is_authorized``).

Every destination in a test is a stand-in: no test reaches a real phone
channel. BLOCKING (reads rows and sends); nothing raises into a caller.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..core.logging import get_logger

log = get_logger("comm.report_phone")

#: The prompt ``kind`` of "Send this <kind>'s reports to <service>?".
PROMPT_KIND = "report_send"
OPTIONS = ["Yes", "No"]
YES, NO = OPTIONS
#: How long the question stays answerable by a bare number.
PROMPT_TTL = timedelta(hours=24)
#: The answers kept per record on the phone chat (``CommThreadStore.report_out``).
ASKED, SAID_YES, SAID_NO = "asked", "yes", "no"

#: The question, the first time a record reports into the phone chat.
ASK_WORDS = "Your {word} “{name}” has a report. Send this {word}'s reports to {service}?"
ASK_HINT = "Reply 1 for Yes or 2 for No. Either way its reports are kept in this chat in Iron Jarvis on your PC."
YES_WORDS = "→ Yes. This {word}'s reports come here from now on."
NO_WORDS = "→ No. This {word}'s reports stay in this chat in Iron Jarvis on your PC."
GONE_WORDS = "That {word} no longer reports to this chat, so nothing changed."
#: The answer when the question is no longer the open one (the record was
#: pointed here again since it was asked, so its answer was forgotten):
#: nothing was written, so nothing is claimed (39-c review).
STALE_WORDS = "That question is no longer open, so nothing changed. This {word}'s next report here asks again."
HINT_WORDS = "Reply 1 for Yes or 2 for No."
_NAME_CAP = 120


def _word(kind: str) -> str:
    from ..agents.chat_delivery import REPORT_KIND_WORDS

    return REPORT_KIND_WORDS.get(kind, "task")


def _key(source: dict[str, Any]) -> str:
    kind = str(source.get("kind") or "")
    rid = str(source.get("id") or "").strip()
    return f"{kind}:{rid}" if kind and rid else ""


def _store(engine: Any, event_bus: Any = None) -> Any:
    from .threads import CommThreadStore

    return CommThreadStore(engine, event_bus=event_bus)


def is_phone_chat(engine: Any, thread_id: Any) -> bool:
    """Is ``thread_id`` a phone conversation (daemon-owned, with its
    destination)? BLOCKING (one read); never raises (False)."""
    try:
        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord

        tid = str(thread_id or "").strip()
        if not tid or engine is None:
            return False
        with session_scope(engine) as db:
            row = db.get(ChatThreadRecord, tid)
            return bool(
                row is not None
                and (getattr(row, "owner", "user") or "user") == "daemon"
                and str(getattr(row, "comm_channel", "") or "").strip()
            )
    except Exception:  # noqa: BLE001
        return False


def _record_local_only(engine: Any, kind: str, record_id: str) -> bool:
    """Is the record itself Local only work (its own mark)? A record with no
    such mark reads False; a read that fails reads True."""
    from ..agents.chat_delivery import _record_class
    from ..core.db import session_scope

    cls = _record_class(kind)
    if cls is None or not record_id:
        return False
    try:
        with session_scope(engine) as db:
            row = db.get(cls, str(record_id))
            if row is None:
                return False
            if getattr(row, "local_only", None) is True:
                return True
            decode = getattr(row, "decoded_payload", None)
            payload = decode() if callable(decode) else {}
            return isinstance(payload, dict) and payload.get("local_only") is True
    except Exception:  # noqa: BLE001 — unsure: Local only
        return True


def _run_local_only(engine: Any, run_id: str) -> bool:
    """Was the run Local only (``options.local_only``)? A read that fails reads True."""
    if not run_id:
        return False
    try:
        from ..core.db import session_scope
        from ..core.models import Session
        from ..scheduling.knobs import session_options

        with session_scope(engine) as db:
            row = db.get(Session, str(run_id))
            return row is not None and session_options(row).get("local_only") is True
    except Exception:  # noqa: BLE001
        return True


def _local_only(engine: Any, thread_id: str, line: dict[str, Any], source: dict[str, Any]) -> bool:
    """May none of this report leave the PC (module doc)? Never raises
    (unsure: True)."""
    try:
        from ..agents.chat_delivery import REPORT_NAME_HOME, REPORT_WORDS_HOME

        if source.get(REPORT_WORDS_HOME) or source.get(REPORT_NAME_HOME) or source.get("local_only"):
            return True
        from ..providers.egress import thread_local_only_read

        if thread_local_only_read(engine, thread_id) is not False:
            return True  # Local only, or a read that failed (fail closed)
        if _record_local_only(engine, str(source.get("kind") or ""), str(source.get("id") or "")):
            return True
        return _run_local_only(engine, str(line.get("sessionId") or source.get("run_id") or ""))
    except Exception:  # noqa: BLE001
        return True


def _destination(platform: Any, engine: Any, thread_id: str) -> "tuple[str, str, Any] | None":
    """``(channel, sender, ch)`` this phone chat reaches, when its own
    settings let it: bound, two-way (chat on, credentials there) and the
    person still allowed. None otherwise. Never raises."""
    try:
        notifier = getattr(platform, "notifier", None)
        if notifier is None:
            return None
        binding = _store(engine).thread_channel(thread_id)
        if binding is None:
            return None
        channel, sender = binding
        ch = notifier.get(channel)
        if ch is None or not ch.chat_enabled() or not ch.has_credentials():
            return None
        if not ch.is_authorized(sender):
            return None
        return channel, str(sender), ch
    except Exception:  # noqa: BLE001
        log.debug("a phone chat's destination could not be read", exc_info=True)
        return None


def _service(ch: Any, channel: str) -> str:
    return str(getattr(ch, "display_name", "") or "") or str(channel)


def _send(ch: Any, words: str, sender: str) -> bool:
    from .prompts import _send_chunked_sync

    return bool(_send_chunked_sync(ch, words, chat_id=sender))


def write(engine: Any, event_bus: Any, thread_id: str, line: dict[str, Any], source: dict[str, Any],
          *, platform: Any = None) -> dict[str, Any]:
    """Write one report into the phone conversation ``thread_id`` and,
    when the module's rules allow, send it to its destination (or ask the
    first time). The answer is ``CommThreadStore.append_report``'s, plus
    ``phone``: "sent", "asked", or why it stayed on the PC ("local_only",
    "no_destination", "said_no", "waiting", "not_new", "not_sent").
    BLOCKING; never raises."""
    store = _store(engine, event_bus)
    out = store.append_report(thread_id, line)
    try:
        if not out.get("ok"):
            return out
        if not out.get("appended"):
            out["phone"] = "not_new"
            return out
        if _local_only(engine, thread_id, line, source):
            out["phone"] = "local_only"
            return out
        key = _key(source)
        dest = _destination(platform, engine, thread_id)
        if not key or dest is None:
            out["phone"] = "no_destination"
            return out
        channel, sender, ch = dest
        answer = store.report_out(thread_id, key)
        if answer == SAID_YES:
            out["phone"] = "sent" if _send(ch, str(line.get("content") or ""), sender) else "not_sent"
            return out
        if answer == SAID_NO:
            out["phone"] = "said_no"
            return out
        if answer == ASKED and _question_lapsed(engine, key, channel, sender):
            # Review 1 (note 5): the question expired unanswered; forget it
            # (compare-and-set from "asked") so this report asks again.
            store.set_report_out(thread_id, key, "", only_from=(ASKED,))
            answer = store.report_out(thread_id, key)
        if answer:
            out["phone"] = "waiting"
            return out
        # The first report: ask once (claimed first, so two reports at once
        # ask once).
        claimed, prev = store.set_report_out(thread_id, key, ASKED, only_from=("",))
        if not claimed:
            out["phone"] = "sent" if prev == SAID_YES and _send(ch, str(line.get("content") or ""), sender) else "waiting"
            return out
        if _ask(engine, store, thread_id, channel, sender, ch, source, key):
            out["phone"] = "asked"
        else:
            # The question did not reach the phone: the next report asks again.
            store.set_report_out(thread_id, key, "", only_from=(ASKED,))
            out["phone"] = "not_sent"
        return out
    except Exception:  # noqa: BLE001 — the line is in the chat; nothing else is lost
        log.warning("a report could not reach the phone", exc_info=True)
        out["phone"] = "not_sent"
        return out


def _question_lapsed(engine: Any, key: str, channel: str, sender: str) -> bool:
    """Was this record's question asked and left unanswered past
    :data:`PROMPT_TTL` (or is it no longer open)? The lapsed one is expired,
    so a late 1 or 2 is not taken for the new question. Never raises (unsure:
    not lapsed, nothing is asked twice)."""
    try:
        from .prompts import PendingPromptStore

        prompts = PendingPromptStore(engine)
        open_one = prompts.open_for_ref(PROMPT_KIND, key, channel, sender)
        if open_one is not None and prompt_fresh(open_one):
            return False
        if open_one is not None:
            prompts.expire(open_one.id, status="expired")
        return True
    except Exception:  # noqa: BLE001
        return False


def ask_words(source: dict[str, Any], service: str) -> str:
    """The question, its name cut to one line. Pure."""
    kind = str(source.get("kind") or "")
    name = " ".join(str(source.get("name") or "").split())[:_NAME_CAP]
    return ASK_WORDS.format(word=_word(kind), name=name, service=service)


def _ask(engine: Any, store: Any, thread_id: str, channel: str, sender: str, ch: Any,
         source: dict[str, Any], key: str) -> bool:
    """Register the question (answerable with 1 or 2), put it on the phone
    chat on the PC, and send it."""
    from .prompts import PendingPromptStore

    question = ask_words(source, _service(ch, channel))
    prompt = PendingPromptStore(engine).register(PROMPT_KIND, key, question, list(OPTIONS), channel, sender, thread_id)
    if prompt is None:
        return False
    words = f"{question}\n1. {YES}\n2. {NO}\n{ASK_HINT}"
    try:
        store.append(thread_id, "assistant", words)
    except Exception:  # noqa: BLE001 — sent anyway
        log.debug("the question could not land on the phone chat", exc_info=True)
    return _send(ch, words, sender)


def prompt_fresh(prompt: Any, now: Any = None) -> bool:
    """Is the question still answerable (asked under :data:`PROMPT_TTL` ago)?
    Never raises (unsure: not fresh)."""
    try:
        from datetime import datetime, timezone

        made = getattr(prompt, "created_at", None)
        if made is None:
            return False
        if made.tzinfo is not None:
            made = made.astimezone(timezone.utc).replace(tzinfo=None)
        when = now or datetime.now(timezone.utc).replace(tzinfo=None)
        return when - made <= PROMPT_TTL
    except Exception:  # noqa: BLE001
        return False


def answer(engine: Any, prompt: Any, said: str, *, platform: Any = None) -> "tuple[str, str]":
    """The person's 1 or 2 to the question: ``(status, words)``. ``status``
    "usage" (neither), "gone" (the record no longer reports to this chat),
    "stale" (the answer was not written: the question is no longer the open
    one, :data:`STALE_WORDS`), "yes" or "no"; after a Yes every later report
    goes there, and the caller sends its newest one (:func:`send_newest`).
    Written compare-and-set from "asked" (or an earlier Yes or No); the words
    claim a change only when it was written. BLOCKING; never raises."""
    try:
        text = " ".join(str(said or "").split()).casefold()
        decision = SAID_YES if text in ("yes", "1") else SAID_NO if text in ("no", "2") else ""
        key = str(getattr(prompt, "ref_id", "") or "")
        kind, _, rid = key.partition(":")
        word = _word(kind)
        if not decision:
            return "usage", HINT_WORDS
        thread_id = str(getattr(prompt, "thread_id", "") or "")
        from ..agents.chat_delivery import report_target_of

        if report_target_of(engine, kind, rid) != thread_id:
            return "gone", GONE_WORDS.format(word=word)
        store = _store(engine)
        written, _prev = store.set_report_out(thread_id, key, decision, only_from=(ASKED, SAID_YES, SAID_NO))
        if not written:
            return "stale", STALE_WORDS.format(word=word)
        if decision == SAID_NO:
            return "no", NO_WORDS.format(word=word)
        return "yes", YES_WORDS.format(word=word)
    except Exception:  # noqa: BLE001
        log.warning("a report question could not be answered", exc_info=True)
        return "usage", HINT_WORDS


def send_newest(engine: Any, prompt: Any, *, platform: Any = None) -> bool:
    """After a Yes: send the record's newest report in the phone chat to its
    destination, by itself (it is already in the chat as a report, so it is
    never written again as Iron Jarvis's own reply). The same rules as
    :func:`write`: the answer still Yes, never Local only, only while the
    destination's own settings let it. BLOCKING; never raises; True if sent."""
    try:
        key = str(getattr(prompt, "ref_id", "") or "")
        kind, _, rid = key.partition(":")
        thread_id = str(getattr(prompt, "thread_id", "") or "")
        store = _store(engine)
        if store.report_out(thread_id, key) != SAID_YES:
            return False
        newest = store.newest_report(thread_id, kind, rid)
        if newest is None:
            return False
        if _local_only(engine, thread_id, newest, dict(newest.get("reportFrom") or {})):
            return False
        dest = _destination(platform, engine, thread_id)
        if dest is None:
            return False
        _channel, sender, ch = dest
        return _send(ch, str(newest.get("content") or ""), sender)
    except Exception:  # noqa: BLE001
        log.warning("the newest report could not reach the phone", exc_info=True)
        return False


def forget_answer(engine: Any, thread_id: str, kind: str, record_id: str) -> None:
    """The record was pointed at the phone chat ``thread_id`` anew: its next
    report asks again. Never raises."""
    try:
        if is_phone_chat(engine, thread_id):
            _store(engine).set_report_out(thread_id, f"{kind}:{record_id}", "")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# Walk-away notification builders & dispatcher (v1.806.0)
# --------------------------------------------------------------------------- #

_NOTICE_TITLE_MAX = 120
_NOTICE_SUMMARY_MAX = 300
_NOTICE_FILES_SHOWN = 5
_NOTICE_FILE_MAX = 80

#: Map internal run/review outcome tokens to plain VOCABULARY.md words.
_OUTCOME_WORDS: dict[str, str] = {
    "completed": "Done",
    "done": "Done",
    "passed": "Done",
    "ok": "Done",
    "approved": "Done",
    "needs_you": "Needs you",
    "needs you": "Needs you",
    "changes_needed": "Needs you",
    "completed_with_failures": "Part failed",
    "part_failed": "Part failed",
    "part failed": "Part failed",
    "failed": "Could not finish",
    "error": "Could not finish",
    "cancelled": "Stopped",
    "stopped": "Stopped",
}


def _mask_line(text: Any, limit: int) -> str:
    """Mask secrets BEFORE clipping, normalize whitespace, and bound length."""
    from ..detections.redact import mask

    raw = str(mask(str(text or "")) or "")
    clean = " ".join(raw.split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


_NOTICE_FILES_SCAN_CAP = 5_000


def _raw_basename(raw: Any) -> str:
    text = str(raw or "").replace("\\", "/").strip().rstrip("/")
    base = text.rpartition("/")[2] if "/" in text else text
    base = " ".join(base.split())
    return base if base and base not in (".", "..") else ""


def _safe_filename(raw: Any) -> str:
    """Safe display basename for a phone notice (never a host directory path)."""
    base = _raw_basename(raw)
    return _mask_line(base, _NOTICE_FILE_MAX) if base else ""


def _safe_file_summary(files: Any) -> tuple[list[str], int]:
    """Return ``(masked_shown, total_unique)`` in O(N), masking only the first
    :data:`_NOTICE_FILES_SHOWN` entries that are rendered in the notice."""
    seen: set[str] = set()
    shown: list[str] = []
    total = 0
    for idx, item in enumerate(files or ()):
        if idx >= _NOTICE_FILES_SCAN_CAP:
            break
        raw_base = _raw_basename(item)
        if not raw_base or raw_base in seen:
            continue
        seen.add(raw_base)
        total += 1
        if len(shown) < _NOTICE_FILES_SHOWN:
            masked = _mask_line(raw_base, _NOTICE_FILE_MAX)
            if masked:
                shown.append(masked)
    return shown, total


def _safe_file_list(files: Any) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for idx, item in enumerate(files or ()):
        if idx >= _NOTICE_FILES_SCAN_CAP:
            break
        name = _safe_filename(item)
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _join_files(names: list[str], total: int | None = None) -> str:
    shown = names[:_NOTICE_FILES_SHOWN]
    count = len(names) if total is None else max(len(shown), int(total))
    rest = count - len(shown)
    joined = ", ".join(shown)
    return f"{joined}, and {rest} more" if rest > 0 else joined


def _ensure_period(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    return text if text[-1] in ".!?" else f"{text}."


def format_swarm_finish_notice(
    title: str,
    *,
    workers_done: int,
    workers_total: int,
    merged_files: list[str],
    verdict: str = "",
    thread_id: str = "",
) -> dict[str, str]:
    """Build a crisp, secret-masked, ``VOCABULARY.md``-clean walk-away notice
    for a finished multi-helper team run.

    Returns ``{"kind", "title", "body", "thread_id"}`` (all ``str``). Pure.
    """
    clean_title = _mask_line(title, _NOTICE_TITLE_MAX) or "Your team task"
    done = max(0, int(workers_done or 0))
    total = max(0, int(workers_total or 0))
    if total and done > total:
        done = total
    shown_files, file_count = _safe_file_summary(merged_files)
    raw_outcome = _mask_line(verdict, 120)
    mapped_outcome = _OUTCOME_WORDS.get(raw_outcome.lower(), raw_outcome)

    if mapped_outcome == "Could not finish":
        headline = f"Could not finish: {clean_title}"
    elif mapped_outcome == "Needs you":
        headline = f"Needs you: {clean_title}"
    elif mapped_outcome == "Part failed":
        headline = f"Part failed: {clean_title}"
    elif mapped_outcome == "Stopped":
        headline = f"Stopped: {clean_title}"
    else:
        headline = f"Finished: {clean_title}"

    parts: list[str] = []
    if total > 0:
        parts.append(f"{done} of {total} helper{'s' if total != 1 else ''} finished.")
    else:
        parts.append("Your team task ended.")
    if file_count > 0:
        parts.append(
            f"Merged {file_count} file{'s' if file_count != 1 else ''}: "
            f"{_join_files(shown_files, file_count)}."
        )
    if mapped_outcome:
        parts.append(f"Result: {_ensure_period(mapped_outcome)}")

    return {
        "kind": "swarm_finish",
        "title": headline,
        "body": " ".join(parts),
        "thread_id": _mask_line(thread_id, 120),
    }


def format_office_deliverable_notice(
    title: str,
    *,
    files: list[str],
    audit_summary: str,
    formula_errors: int = 0,
    thread_id: str = "",
) -> dict[str, str]:
    """Build a crisp, secret-masked, ``VOCABULARY.md``-clean walk-away notice
    for an office document / spreadsheet deliverable check.

    Returns ``{"kind", "title", "body", "thread_id"}`` (all ``str``). Pure.
    """
    clean_title = _mask_line(title, _NOTICE_TITLE_MAX) or "Your office files"
    shown_files, file_count = _safe_file_summary(files)
    clean_summary = _mask_line(audit_summary, _NOTICE_SUMMARY_MAX)
    err_count = max(0, int(formula_errors or 0))

    headline = (
        f"Worth a look: {clean_title}" if err_count > 0 else f"Ready: {clean_title}"
    )

    parts: list[str] = []
    if file_count > 0:
        parts.append(
            f"Files ({file_count}): {_join_files(shown_files, file_count)}."
        )
    if clean_summary:
        parts.append(_ensure_period(clean_summary))
    if err_count > 0:
        parts.append(
            f"Found {err_count} formula error{'s' if err_count != 1 else ''} — open Iron Jarvis to review."
        )
    elif not clean_summary:
        parts.append("Checked by Iron Jarvis: no formula errors found.")

    return {
        "kind": "office_deliverable",
        "title": headline,
        "body": " ".join(parts),
        "thread_id": _mask_line(thread_id, 120),
    }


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
    """Safely deliver a walk-away notice through ``platform.notifier``.

    Delegates to :func:`iron_jarvis.comm.notifier.notify_walkaway_event`.
    """
    from .notifier import notify_walkaway_event as _dispatch

    return await _dispatch(
        platform,
        kind=kind,
        title=title,
        body=body,
        thread_id=thread_id,
        local_only=local_only,
        now=now,
    )
