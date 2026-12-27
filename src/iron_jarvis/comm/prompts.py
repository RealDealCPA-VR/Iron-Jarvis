"""Pending prompts — answer a parked workflow from your pocket (v1.137.0).

When a workflow run parks at an ask gate (v1.121's durable ``waiting`` state),
the engine publishes ``workflow.waiting``. :func:`handle_workflow_waiting`
(registered as an event-bus handler in ``daemon/app.py``) turns that into a
:class:`~.models.PendingPromptRecord` per REMOTE identity that can answer:
every ``(channel, sender)`` with an EXISTING comm thread on a chat-enabled,
credentialed channel gets the question appended to its thread and sent to the
phone. If no such identity exists, no prompt is registered — answering from
the phone requires an established conversation (the identity row IS the trust
anchor; it only exists for allowlisted senders who have already talked to
Iron Jarvis).

THE RESOLUTION RULE (implemented in ``comm/inbound.py``, pinned by tests):
while a prompt is open for an identity, a bare inbound message resolves it
ONLY when it is a pure integer (``str.isdecimal``): with options it must be
an in-range numbered pick (out-of-range stays chat); without options (every
workflow ask today) the integer ITSELF is the answer — "How many clients?"
→ "3" just works, which keeps the park alert's "reply with a number or
/answer" promise true. Anything non-integer stays a NORMAL chat turn — the
reply just gains a gentle "(A workflow is still waiting...)" reminder on the
outbound phone copy (never on the thread). Explicit ``/answer <text>`` always
resolves the newest open prompt, mid-conversation or not. Every resolution is
echoed back ("→ Answered ..."), so nothing is ever swallowed silently; free
text deliberately never resolves a gate.

Resolution goes through :func:`answer_parked_run` — the comm-side twin of
``POST /workflows/runs/{id}/answer``: the SAME atomic waiting→resuming
compare-and-set, so the first answer wins whichever surface it came from. A
lost claim (already answered from the desktop) gets an honest reply and the
prompt is marked superseded; a run that un-parked before any reply expires
its prompt on the next look.

MID-RUN TOOL APPROVALS (v1.200.0) are the second prompt kind: a session
paused on an ask-tier tool (``approval.requested``, agents/runtime.py
v1.189.0) registers an approve/deny prompt per identity via
:func:`handle_approval_requested`, and a phone reply of "approve"/"deny"
(or 1/2, or ``/answer``) resolves it through ``platform.approvals`` — the
SAME registry ``POST /chat/approvals/{id}`` (the dashboard bell) writes to.
Unlike workflow gates these prompts carry a hard deadline, so
``approval.resolved`` (published on every pause ending, timeout included)
expires them via :meth:`PendingPromptStore.expire_ref`.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections import OrderedDict
from typing import Any, Callable

from sqlalchemy import Engine, text
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.logging import get_logger
from .models import CommIdentityRecord, PendingPromptRecord

log = get_logger("comm.prompts")

#: The engine publishes this as a raw string (workflows/engine.py, v1.121.0).
WAITING_EVENT = "workflow.waiting"

#: MID-RUN TOOL APPROVALS (v1.200.0) — the agent runtime publishes these when
#: a session pauses on an ask-tier tool (agents/runtime.py, v1.189.0) and
#: again when the pause ends (answered from any surface, or its ~300s timeout
#: denied honestly). The pause becomes a pending prompt too, so the phone can
#: answer it through the SAME registry the dashboard bell writes to
#: (``platform.approvals`` — one write path, first answer wins).
APPROVAL_EVENT = "approval.requested"
APPROVAL_RESOLVED_EVENT = "approval.resolved"

#: Prompt ``kind`` for a mid-run tool approval; ``ref_id`` is the approval id.
APPROVAL_KIND = "approval"

#: The two answers an approval takes — stored as the prompt's OPTIONS so the
#: existing numbered-pick path ("1"/"2") maps onto them for free.
APPROVAL_OPTIONS = ["approve", "deny"]

#: The BARE words that resolve an open approval prompt mid-chat. Deliberately
#: only these two — the alert's exact vocabulary. A looser set ("yes", "ok")
#: would let an ordinary chat reply grant a tool by accident; the synonyms
#: below are accepted only behind the EXPLICIT ``/answer`` command.
APPROVAL_WORDS = ("approve", "deny")

#: Answer word → registry decision. "once" is the deliberate ceiling for a
#: phone reply: granting "conversation" (the rest of the run) belongs on a
#: surface that can see what else the run is doing.
APPROVAL_DECISIONS: dict[str, str] = {
    "approve": "once",
    "allow": "once",
    "yes": "once",
    "y": "once",
    "deny": "deny",
    "no": "deny",
    "reject": "deny",
    "n": "deny",
}

#: Question text cap on the stored prompt (a runaway templated question must
#: not bloat the table or the phone copy).
_QUESTION_CAP = 500

#: Wire copy — pinned here so the poller, the command grammar, and the tests
#: all speak the same words.
NOTHING_WAITING_REPLY = "Nothing is waiting for an answer right now."
ALREADY_ANSWERED_REPLY = "Already answered from the desktop — the run is moving on."
ANSWER_USAGE_REPLY = "Usage: /answer <your answer>"
APPROVAL_GONE_REPLY = (
    "That request already timed out or was answered from the desktop — "
    "the agent has moved on."
)
APPROVAL_USAGE_REPLY = "Reply approve or deny (or 1 / 2)."

#: Prompt statuses the store accepts for :meth:`PendingPromptStore.expire`.
_EXPIRE_STATUSES = ("expired", "superseded")

# --------------------------------------------------------------------------- #
# 10-b: buttons under a question, and the approval's preview
# --------------------------------------------------------------------------- #

#: Prompt ``kind`` for "send the files this answer made to the phone?" (10-b):
#: the first time on a destination (D-10.3's card in a Local only chat every
#: time). ``ref_id`` is JSON: the files' paths, and whether the chat is Local
#: only. Options: :data:`FILE_SEND_OPTIONS`.
FILE_SEND_KIND = "file_send"
FILE_SEND_OPTIONS = ["Send", "Keep it on the PC"]

#: Next leaps 12-a (``harness/phone_code``): "Start coding work in website
#: now? …" with Start and Not now (``ref_id`` JSON: the folder, its name, the
#: exact words, when), and "Which website folder?" when two folders share a
#: name (numbered; ``ref_id`` JSON: their paths, the words, when).
CODE_START_KIND = "code_start"
CODE_FOLDER_KIND = "code_folder"
CODE_START_OPTIONS = ["Start", "Not now"]
#: Next leaps 12-b: "Carry on in the same session? …" with Carry on and Not
#: now (``ref_id`` JSON: the work's first task, its session, its name, the
#: exact words). Its answer queues work that carries on in that session, on
#: its branch.
CODE_CARRY_ON_KIND = "code_carry_on"
CODE_CARRY_ON_OPTIONS = ["Carry on", "Not now"]
#: Every coding-work question (12-a, 12-b): ONE set, read by every place the
#: phone door decides by a question's kind (how long it waits, the reminder,
#: the answer, a press). ``CODE_ANSWER_KINDS``: the two whose answer starts
#: work (its reply rides on the pressed button).
CODE_KINDS = (CODE_START_KIND, CODE_FOLDER_KIND, CODE_CARRY_ON_KIND)
CODE_ANSWER_KINDS = (CODE_START_KIND, CODE_CARRY_ON_KIND)

#: Next leaps 03-b (``motivation/notice_phone``): a suggestion about the
#: owner's work, answered with a number: 1 Yes, 2 No, 3 Stop suggesting this
#: kind (``ref_id`` is the suggestion's id). The same value as
#: ``notice_phone.PROMPT_KIND`` (pinned equal by
#: ``tests/test_work_notice_phone.py``).
SUGGESTION_KIND = "suggestion"

#: What a button carries: ``ij:p:<prompt id>:<n>`` answers ONE prompt (its
#: own sender only); ``ij:a:<approval id>:<n>`` answers an approval through
#: the presser's own open prompt for it (the notifier's alert is one message
#: per destination, so it cannot name a prompt). ``n`` is the option's number,
#: 1-based. Telegram allows at most 64 bytes.
BUTTON_PREFIX = "ij"
#: A button that is already answered (the label that replaced the buttons).
DONE_DATA = "ij:x"
#: What a press on an answered (or unknown) question hears.
PRESS_ANSWERED = "That was already answered"
#: What a press on an approval this chat cannot answer hears.
PRESS_ELSEWHERE = "Answer this one in Iron Jarvis"

#: The labels the buttons of an approval carry, in APPROVAL_OPTIONS order.
APPROVAL_BUTTONS = ("Approve", "Deny")
#: The longest preview line (10-b).
PREVIEW_MAX = 300


def button_data(prompt_id: str, n: int) -> str:
    return f"{BUTTON_PREFIX}:p:{prompt_id}:{int(n)}"


def approval_button_data(approval_id: str, n: int) -> str:
    return f"{BUTTON_PREFIX}:a:{approval_id}:{int(n)}"


def prompt_buttons(prompt_id: str, labels: list[str]) -> list[tuple[str, str]]:
    """``[(label, data)]`` for a prompt's options, numbered from 1."""
    return [(str(label), button_data(prompt_id, i)) for i, label in enumerate(labels, 1)]


def approval_buttons(approval_id: str) -> list[tuple[str, str]]:
    """Approve and Deny for one approval (10-b)."""
    return [(label, approval_button_data(approval_id, i)) for i, label in enumerate(APPROVAL_BUTTONS, 1)]


def parse_button(data: Any) -> "tuple[str, str, int] | None":
    """``(kind, id, n)`` from a button's data (``kind`` "p" or "a"), or
    ``None`` for anything that is not one of Iron Jarvis's own (an answered
    button's :data:`DONE_DATA` included). Never raises."""
    try:
        parts = str(data or "").split(":")
        if len(parts) != 4 or parts[0] != BUTTON_PREFIX or parts[1] not in ("p", "a"):
            return None
        if not parts[2] or not parts[3].isdecimal():
            return None
        return parts[1], parts[2], int(parts[3])
    except Exception:  # noqa: BLE001
        return None


def pressed_label(kind: str, answer: str) -> str:
    """What the buttons turn into once a press answered the question."""
    a = str(answer or "").strip().lower()
    if kind == APPROVAL_KIND:
        return "Denied by you" if APPROVAL_DECISIONS.get(a) == "deny" else "Approved by you"
    if kind == FILE_SEND_KIND:
        return "Kept on the PC" if a.startswith("keep") else "Sent"
    if kind == CODE_START_KIND:
        return "Not started" if a.startswith("not") else "Starting"
    if kind == CODE_CARRY_ON_KIND:
        return "Not started" if a.startswith("not") else "Carrying on"
    return f"Answered by you: {_snippet(answer, 40)}"


def _defang(text: str) -> str:
    """One line a messaging service shows as plain text (10-b): whitespace
    collapsed, a web address that cannot be pressed ("hxxps://example[.]com"),
    and none of the marks Slack reads as a link or a mention (``<``, ``>``)."""
    import re

    flat = " ".join(str(text or "").split())
    flat = flat.replace("<", "‹").replace(">", "›")

    def _url(m: "re.Match[str]") -> str:
        scheme, rest = m.group(1), m.group(2)
        host, sep, tail = rest.partition("/")
        return f"{scheme.replace('t', 'x', 2)}://{host.replace('.', '[.]')}{sep}{tail}"

    return re.sub(r"\b(https?|ftp)://([^\s]+)", _url, flat, flags=re.IGNORECASE)


#: Arguments that say WHERE or WHAT a call acts on, shown first in a preview.
_PREVIEW_FIRST = frozenset({
    "path", "paths", "file", "file_path", "filename", "folder", "directory", "dir", "target",
    "destination", "dest", "dst", "src", "source", "url", "command", "cmd", "cwd", "pattern",
    "glob", "name", "count", "sheet", "range", "to", "subject", "query",
})
#: Arguments that carry a file's or a message's own text: never in a preview
#: (it would cross to the messaging service, and a write's text may be a
#: client's).
_PREVIEW_NEVER = frozenset({
    "content", "contents", "text", "body", "data", "new_string", "old_string", "new_text",
    "old_text", "patch", "diff", "html", "markdown", "code", "script", "base64", "bytes", "rows",
    "values", "cells", "message", "edits",
})


def _arg_words(args: Any, limit: int = 2) -> str:
    """Two of a call's (already redacted) arguments, masked again: "path
    Documents/Intake, pattern *.pdf". Where it acts comes first
    (:data:`_PREVIEW_FIRST`, the call's own order kept among them); a
    file's or a message's own text never shows (:data:`_PREVIEW_NEVER`)."""
    from ..detections.redact import mask

    if not isinstance(args, dict):
        return ""
    keys = [k for k in args if str(k).lower() not in _PREVIEW_NEVER]
    keys.sort(key=lambda k: str(k).lower() not in _PREVIEW_FIRST)  # a stable sort
    parts: list[str] = []
    for key in keys:
        value = args[key]
        if len(parts) >= limit:
            break
        if value is None or value == "" or value == [] or value == {}:
            continue
        if isinstance(value, (dict, list)):
            try:
                value = json.dumps(value, ensure_ascii=False)
            except Exception:  # noqa: BLE001
                value = str(value)
        shown = _snippet(mask(str(value)), 80)
        parts.append(f"{_snippet(str(key), 30)} {shown}")
    return ", ".join(parts)


def approval_preview(payload: Any) -> str:
    """The one line an approval shows on the phone (10-b), built by code:
    a coding session's card in its own words (``build_ask_words``); else
    what the call sets out to do (``agents/mission.card_words``) with the
    card's own cost note, or two of its redacted arguments. One line,
    defanged, at most :data:`PREVIEW_MAX` characters. ``""`` for Local only
    work (its alert is the title only, ``notifier._title_only``) and for an
    ask with nothing more to say than its tool (the old line stays). Never
    raises."""
    try:
        if not isinstance(payload, dict) or payload.get("local_only") is True:
            return ""
        if payload.get("surface") == "build":
            from .notifier import build_ask_words

            line = build_ask_words(payload)
        else:
            tool = str(payload.get("tool") or "").strip()
            cost = " ".join(str(payload.get("cost_note") or "").split())
            args = payload.get("args")
            count = payload.get("count")
            if not cost and not _arg_words(args):
                return ""
            try:
                from ..agents.mission import card_words

                what = card_words(tool) if tool else "use a tool"
            except Exception:  # noqa: BLE001 — wording only
                what = f"use {tool}" if tool else "use a tool"
            many = (
                f" ({count} calls)"
                if isinstance(count, int) and not isinstance(count, bool) and count > 1 else ""
            )
            detail = cost or _arg_words(args)
            line = f"An agent wants to {what}{many}: {detail}"
        line = _defang(line)
        return line if len(line) <= PREVIEW_MAX else line[: PREVIEW_MAX - 1] + "…"
    except Exception:  # noqa: BLE001 — a preview never stops the alert
        return ""


def _snippet(text: Any, limit: int = 60) -> str:
    """One-line, whitespace-collapsed snippet for echoes and reminders."""
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def prompt_options(rec: PendingPromptRecord | None) -> list[str]:
    """The prompt's options as a list of strings; ``[]`` on anything odd."""
    try:
        data = json.loads(getattr(rec, "options_json", "") or "[]")
        return [str(o) for o in data] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 — a corrupt blob must not break resolution
        return []


def prompt_line(workflow: str, question: str, options: list[str] | None) -> str:
    """The line appended to the thread AND sent to the phone at registration.

    With options it enumerates them so a one-tap numbered reply works; without
    (every workflow ask today) it points at ``/answer`` (a bare pure-integer
    reply also resolves — see the module docstring — but the copy leads with
    the path that works for ANY answer). A bare free-text reply deliberately
    does NOT resolve, so the copy must not promise "reply here".
    """
    base = f"Workflow '{workflow}' is waiting: {question}"
    opts = [str(o) for o in options or []]
    if opts:
        listing = "\n".join(f"{i}. {o}" for i, o in enumerate(opts, 1))
        return f"{base}\n{listing}\nReply with a number, or /answer <text>."
    return f"{base} — reply with /answer <your answer>."


def approval_question(tool: str) -> str:
    """The stored prompt question for a mid-run tool approval."""
    return f"An agent is asking to use '{tool}'"


def approval_prompt_line(tool: str) -> str:
    """The line appended to the identity's THREAD at registration, so the
    desktop conversation shows the same pause the phone was alerted about.
    NOT sent to the phone by the handler — see
    :func:`handle_approval_requested` for why the notifier alert is the one
    phone copy."""
    return (
        f"⏸ An agent is asking to use '{tool}' — reply approve or deny "
        "(or 1 / 2), or answer from the dashboard bell."
    )


def approval_echo(decision: str) -> str:
    """The confirmation echoed back after a resolved approval — nothing is
    ever swallowed silently, same rule as :func:`answer_echo`."""
    if decision == "deny":
        return "→ Denied — the agent will carry on without that tool."
    return "→ Approved — the agent is going ahead."


def approval_reminder(question: str) -> str:
    """Outbound-copy suffix while an approval prompt is still open — the
    approval twin of :func:`pending_reminder` (a workflow's wording would
    misname the gate)."""
    return (
        f"\n\n(An agent is still waiting for permission: '{_snippet(question)}' "
        "— reply approve or deny.)"
    )


def answer_echo(question: str, run_label: str) -> str:
    """The confirmation echoed back (and onto the thread) after a resolved answer."""
    return (
        f"→ Answered '{_snippet(question)}' on run {run_label}. "
        "The workflow is resuming."
    )


def pending_reminder(question: str) -> str:
    """Suffix folded into the OUTBOUND phone copy of a normal chat reply while
    a prompt is still open — never appended to the thread itself."""
    return (
        f"\n\n(A workflow is still waiting: '{_snippet(question)}' — "
        "reply with a number or /answer <text>.)"
    )


#: 10-c review: :meth:`PendingPromptStore.replace_kind`'s lock, shared by
#: every store in this process (a schedule's thread may hold its own store).
_REPLACE_LOCK = threading.Lock()


class PendingPromptStore:
    """Durable pending prompts, one lock, never-raise reads (sibling of
    :class:`~.threads.CommThreadStore` — same engine, same discipline)."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        # Serializes register's supersede+insert (no DB unique constraint —
        # see CommIdentityRecord's rationale) against concurrent resolves.
        self._lock = threading.Lock()

    # -- writes (guarded; None/False on failure, never raise) ---------------
    def register(
        self,
        kind: str,
        ref_id: str,
        question: str,
        options: list[str] | None,
        channel: str,
        sender_id: str,
        thread_id: str,
    ) -> PendingPromptRecord | None:
        """Insert an open prompt, superseding any older OPEN prompt with the
        same ``(kind, ref_id, channel, sender_id)`` — re-notification for the
        same gate must not stack duplicate answerable rows."""
        try:
            with self._lock, session_scope(self.engine) as db:
                stale = db.exec(
                    select(PendingPromptRecord).where(
                        PendingPromptRecord.kind == kind,
                        PendingPromptRecord.ref_id == ref_id,
                        PendingPromptRecord.channel == channel,
                        PendingPromptRecord.sender_id == str(sender_id),
                        PendingPromptRecord.status == "open",
                    )
                ).all()
                for old in stale:
                    old.status = "superseded"
                    old.decided_at = utcnow()
                    db.add(old)
                rec = PendingPromptRecord(
                    kind=kind,
                    ref_id=str(ref_id),
                    question=str(question or "")[:_QUESTION_CAP],
                    options_json=json.dumps([str(o) for o in options or []]),
                    channel=channel,
                    sender_id=str(sender_id),
                    thread_id=str(thread_id or ""),
                    status="open",
                )
                db.add(rec)
                db.commit()
                db.refresh(rec)
                return rec
        except Exception:  # noqa: BLE001 — registration must never break the bus
            log.warning("pending prompt register failed for %r", ref_id, exc_info=True)
            return None

    def resolve(self, prompt_id: str, answer_text: str) -> bool:
        """Mark a prompt answered (status + ``decided_at``). ``answer_text``
        is accepted for the call-site's clarity; the answer itself lives on
        the workflow run (``User answered: ...``), not on this marker row."""
        return self._decide(prompt_id, "answered")

    def expire(self, prompt_id: str, status: str = "expired") -> bool:
        """Close a prompt without an answer: ``expired`` (the run un-parked by
        other means) or ``superseded`` (lost the claim race / replaced)."""
        if status not in _EXPIRE_STATUSES:
            status = "expired"
        return self._decide(prompt_id, status)

    def expire_ref(self, kind: str, ref_id: str, status: str = "expired") -> int:
        """Close EVERY open prompt for one gate, across all identities.

        The ``approval.resolved`` hygiene path (v1.200.0): the pause ended —
        answered from any surface, or the runtime's timeout denied it — so no
        identity may keep an answerable row for the dead gate (it would nag
        chat replies and invite answers into nothing). Returns how many
        prompts closed; 0 on failure (never raises)."""
        if status not in _EXPIRE_STATUSES:
            status = "expired"
        try:
            with self._lock, session_scope(self.engine) as db:
                rows = db.exec(
                    select(PendingPromptRecord).where(
                        PendingPromptRecord.kind == kind,
                        PendingPromptRecord.ref_id == str(ref_id),
                        PendingPromptRecord.status == "open",
                    )
                ).all()
                for rec in rows:
                    rec.status = status
                    rec.decided_at = utcnow()
                    db.add(rec)
                db.commit()
                return len(rows)
        except Exception:  # noqa: BLE001 — a marker write must never break comm
            log.warning("expire_ref failed for %s/%s", kind, ref_id, exc_info=True)
            return 0

    def expire_kind(self, kind: str, channel: str, sender_id: str) -> list[str]:
        """Close every OPEN prompt of ``kind`` for one identity (10-a: a newer
        voice note's question replaces an unanswered older one, so there is
        one question to answer). Returns the closed prompts' ``ref_id``s,
        oldest first (the caller carries what they waited on into the new
        question); ``[]`` on failure (never raises)."""
        try:
            with self._lock, session_scope(self.engine) as db:
                rows = db.exec(
                    select(PendingPromptRecord).where(
                        PendingPromptRecord.kind == kind,
                        PendingPromptRecord.channel == channel,
                        PendingPromptRecord.sender_id == str(sender_id),
                        PendingPromptRecord.status == "open",
                    ).order_by(PendingPromptRecord.created_at)
                ).all()
                refs = [str(rec.ref_id or "") for rec in rows]
                for rec in rows:
                    rec.status = "superseded"
                    rec.decided_at = utcnow()
                    db.add(rec)
                db.commit()
                return refs
        except Exception:  # noqa: BLE001 — a marker write must never break comm
            log.warning("expire_kind failed for %s", kind, exc_info=True)
            return []

    def replace_kind(
        self,
        kind: str,
        channel: str,
        sender_id: str,
        thread_id: str,
        make: Callable[[list[str]], "tuple[str, str] | None"],
        options: list[str] | None,
    ) -> PendingPromptRecord | None:
        """10-c review: close every OPEN prompt of ``kind`` for one identity
        and register the one that replaces it, made by ``make(older refs,
        oldest first) -> (ref_id, question)`` from what they waited on, under
        ONE lock (:data:`_REPLACE_LOCK`, every store in this process, then
        this store's own) and ONE transaction: two askers (the phone poller,
        a schedule's thread, the phone's own turn) never leave two open
        questions for one person. ``make`` may read files (BLOCKING: call
        this off the loop). Returns the new prompt, or None with nothing
        changed (``make`` said None, or a fault). Never raises."""
        try:
            with _REPLACE_LOCK, self._lock, session_scope(self.engine) as db:
                rows = db.exec(
                    select(PendingPromptRecord).where(
                        PendingPromptRecord.kind == kind,
                        PendingPromptRecord.channel == channel,
                        PendingPromptRecord.sender_id == str(sender_id),
                        PendingPromptRecord.status == "open",
                    ).order_by(PendingPromptRecord.created_at)
                ).all()
                made = make([str(rec.ref_id or "") for rec in rows])
                if made is None:
                    return None
                ref_id, question = made
                now = utcnow()
                for old in rows:
                    old.status = "superseded"
                    old.decided_at = now
                    db.add(old)
                rec = PendingPromptRecord(
                    kind=kind,
                    ref_id=str(ref_id),
                    question=str(question or "")[:_QUESTION_CAP],
                    options_json=json.dumps([str(o) for o in options or []]),
                    channel=channel,
                    sender_id=str(sender_id),
                    thread_id=str(thread_id or ""),
                    status="open",
                )
                db.add(rec)
                db.commit()
                db.refresh(rec)
                return rec
        except Exception:  # noqa: BLE001 — a marker write must never break comm
            log.warning("replace_kind failed for %s", kind, exc_info=True)
            return None

    def _decide(self, prompt_id: str, status: str) -> bool:
        try:
            with self._lock, session_scope(self.engine) as db:
                rec = db.get(PendingPromptRecord, prompt_id)
                if rec is None or rec.status != "open":
                    return False
                rec.status = status
                rec.decided_at = utcnow()
                db.add(rec)
                db.commit()
                return True
        except Exception:  # noqa: BLE001 — a marker write must never break comm
            log.warning("pending prompt %s -> %s failed", prompt_id, status, exc_info=True)
            return False

    # -- reads (never raise) ------------------------------------------------
    def newest_open(self, channel: str, sender_id: str) -> PendingPromptRecord | None:
        """The newest OPEN prompt for this identity, or ``None``."""
        try:
            with session_scope(self.engine) as db:
                return db.exec(
                    select(PendingPromptRecord)
                    .where(
                        PendingPromptRecord.channel == channel,
                        PendingPromptRecord.sender_id == str(sender_id),
                        PendingPromptRecord.status == "open",
                    )
                    # Same-tick tie-break on insertion order (the v1.286.0 rule:
                    # Windows' utcnow() ticks every 15.6 ms, so two prompts
                    # registered back to back share created_at and "newest"
                    # was a coin toss -- 2 of 3 local runs failed the pin).
                    .order_by(
                        PendingPromptRecord.created_at.desc(),  # type: ignore[attr-defined]
                        text("rowid DESC"),
                    )
                ).first()
        except Exception:  # noqa: BLE001
            log.warning("newest_open failed for %s/%s", channel, sender_id, exc_info=True)
            return None

    def get(self, prompt_id: str) -> PendingPromptRecord | None:
        """One prompt by its id (10-b: a button names it), or ``None``."""
        try:
            with session_scope(self.engine) as db:
                return db.get(PendingPromptRecord, str(prompt_id or ""))
        except Exception:  # noqa: BLE001
            log.warning("pending prompt get failed for %s", prompt_id, exc_info=True)
            return None

    def open_for_ref(
        self, kind: str, ref_id: str, channel: str, sender_id: str
    ) -> PendingPromptRecord | None:
        """This identity's newest OPEN prompt for one gate (10-b: an
        approval's button names the approval, and each allowed sender has
        their own prompt for it), or ``None``."""
        try:
            with session_scope(self.engine) as db:
                return db.exec(
                    select(PendingPromptRecord)
                    .where(
                        PendingPromptRecord.kind == kind,
                        PendingPromptRecord.ref_id == str(ref_id),
                        PendingPromptRecord.channel == channel,
                        PendingPromptRecord.sender_id == str(sender_id),
                        PendingPromptRecord.status == "open",
                    )
                    .order_by(
                        PendingPromptRecord.created_at.desc(),  # type: ignore[attr-defined]
                        text("rowid DESC"),
                    )
                ).first()
        except Exception:  # noqa: BLE001
            log.warning("open_for_ref failed for %s/%s", kind, ref_id, exc_info=True)
            return None

    def open_count(self, channel: str, sender_id: str) -> int:
        try:
            with session_scope(self.engine) as db:
                rows = db.exec(
                    select(PendingPromptRecord).where(
                        PendingPromptRecord.channel == channel,
                        PendingPromptRecord.sender_id == str(sender_id),
                        PendingPromptRecord.status == "open",
                    )
                ).all()
            return len(rows)
        except Exception:  # noqa: BLE001
            return 0


# --------------------------------------------------------------------------- #
# the answer path — the comm-side twin of POST /workflows/runs/{id}/answer
# --------------------------------------------------------------------------- #
async def answer_parked_run(
    platform: Any, orchestrator: Any, spawn: Any, run_id: str, answer: str
) -> dict[str, Any]:
    """Atomically claim a ``waiting`` run and resume it with ``answer``.

    EXACTLY the HTTP route's semantics (daemon/routes/workflows.py): a
    compare-and-set ``waiting -> resuming`` decides the winner — first answer
    wins, whichever surface (chat card, Workflows page, phone) it came from —
    then ``WorkflowEngine.resume_after_answer`` drives the tail in the
    background (``spawn`` is the daemon's ``_spawn_bg``; without one the coro
    is returned for the caller/tests to drive). Returns ``{"ok": True,
    "run_name": ...}`` on a won claim, ``{"ok": False, "status": <current>}``
    when the run is gone or no longer waiting.
    """
    from sqlalchemy import update as _sql_update

    from ..workflows.engine import WorkflowEngine
    from ..workflows.models import WorkflowRunRecord

    answer = (answer or "").strip()
    if not answer:
        return {"ok": False, "status": "empty_answer"}
    def _claim():  # v1.226.0: the CAS write runs off the loop (parity with the route)
        with session_scope(platform.engine) as db:
            rec = db.get(WorkflowRunRecord, run_id)
            if rec is None:
                return None, {"ok": False, "status": "missing"}
            claimed = db.exec(
                _sql_update(WorkflowRunRecord)
                .where(
                    WorkflowRunRecord.id == run_id,
                    WorkflowRunRecord.status == "waiting",
                )
                .values(status="resuming")
            )
            db.commit()
            if getattr(claimed, "rowcount", 0) != 1:
                return None, {"ok": False, "status": rec.status}
            db.refresh(rec)
            return rec, None

    rec, refused = await asyncio.to_thread(_claim)
    if refused is not None:
        return refused
    engine = WorkflowEngine(platform, orchestrator)
    coro = engine.resume_after_answer(rec, answer)
    out: dict[str, Any] = {"ok": True, "run_name": rec.workflow_name or run_id}
    if spawn is not None:
        spawn(rec.id, coro)
    else:  # no background launcher wired — hand the resume to the caller
        out["resume"] = coro
    return out


# --------------------------------------------------------------------------- #
# registration — the workflow.waiting event-bus handler body
# --------------------------------------------------------------------------- #
def _event_field(event: Any, attr: str, default: Any = None) -> Any:
    if isinstance(event, dict):
        return event.get(attr, default)
    return getattr(event, attr, default)


def _identities(engine: Engine, channel: str) -> list[CommIdentityRecord]:
    try:
        with session_scope(engine) as db:
            return list(
                db.exec(
                    select(CommIdentityRecord).where(
                        CommIdentityRecord.channel == channel
                    )
                )
            )
    except Exception:  # noqa: BLE001
        return []


def _address(value: Any) -> str:
    """An address as a comparable string (Telegram ids are ints in config and
    strings on an identity; e-mail addresses are case-insensitive)."""
    return " ".join(str(value if value is not None else "").split()).lower()


def _default_address(ch: Any) -> str:
    """Where ``ch.send(message)`` lands with NO ``chat_id`` — the address a
    schedule's line and a parked workflow's park line go to — or "" when it
    cannot be told (a Slack webhook posts wherever the webhook points).
    Mirrors each channel's own ``send``: Telegram's ``chat_id``, e-mail's
    ``to_addr``, Slack's ``channel`` only on the token path (a configured
    webhook takes a send that names no reply target)."""
    cfg = getattr(ch, "config", None)
    if not isinstance(cfg, dict):
        return ""
    for key in ("chat_id", "to_addr"):
        if cfg.get(key) not in (None, ""):
            return _address(cfg.get(key))
    if (
        cfg.get("channel")
        and cfg.get("token_secret")
        and not cfg.get("webhook_url")
        and not cfg.get("webhook_url_secret")
    ):
        return _address(cfg.get("channel"))
    return ""


#: Readiness 12B review: run id -> {destination: {address}} where the
#: ANSWERABLE copy of that run's question was really DELIVERED (written by
#: :func:`handle_workflow_waiting` after a send that succeeded). Process
#: memory: the handler runs inside the engine's ``await publish`` (handlers
#: have run by the time it returns), in the same process as the park line and
#: the schedule's line that read it. Bounded (oldest runs forgotten first).
_SENT: "OrderedDict[str, dict[str, set[str]]]" = OrderedDict()
_SENT_LOCK = threading.Lock()
_SENT_MAX = 256


def note_question_sent(run_id: Any, channel: str, sender: Any) -> None:
    """The answerable question of ``run_id`` reached ``sender`` on ``channel``."""
    rid = str(run_id or "").strip()
    if not rid or not channel:
        return
    with _SENT_LOCK:
        per = _SENT.pop(rid, {})
        per.setdefault(str(channel), set()).add(_address(sender))
        _SENT[rid] = per
        while len(_SENT) > _SENT_MAX:
            _SENT.popitem(last=False)


def sent_question_addresses(run_id: Any) -> dict[str, set[str]]:
    """``{destination: {address}}`` the question of ``run_id`` was delivered to."""
    with _SENT_LOCK:
        return {k: set(v) for k, v in (_SENT.get(str(run_id or "").strip()) or {}).items()}


def question_destinations(notifier: Any, run_id: Any) -> set[str]:
    """The destinations the ANSWERABLE copy of ``run_id``'s question REACHED
    at the very address their own lines go to (readiness 12B, 0e.4).

    THE DUPLICATE: a scheduled workflow parked on a question sent the same
    phone chat three lines — the answerable question (``Iron Jarvis:
    Workflow 'x' is waiting: … reply with /answer …``, from
    :func:`handle_workflow_waiting`), the engine's park line ("needs you …
    answer it in chat or on the Workflows page") and the schedule's own
    "needs you" line. The engine's park line and the schedule's line leave out
    every destination named here, so the phone gets ONE line and it is the
    one it can answer.

    WHAT WAS SENT, NEVER WHAT COULD BE (review): a destination counts only
    when the question of THIS run was delivered there
    (:func:`note_question_sent` — after the handler's gates, a prompt row
    that registered and a send that succeeded) and to the address the
    destination's own lines go to (:func:`_default_address`). A prompt that
    could not be registered, a send that failed, or a run nobody registered
    the question for (a workflow parked in a process without the daemon's
    handler) names nothing — the phone keeps the park line, which says how to
    answer. A destination whose lines go elsewhere (a group chat, a webhook)
    keeps them too. Never raises (a fault names none, and every line is sent
    as before)."""
    out: set[str] = set()
    sent = sent_question_addresses(run_id)
    if not sent:
        return out
    try:
        names = list(notifier.channels())
    except Exception:  # noqa: BLE001
        return out
    for name in names:
        try:
            if name not in sent:
                continue
            ch = notifier.get(name)
            own = _default_address(ch) if ch is not None else ""
            if own and own in sent[name]:
                out.add(name)
        except Exception:  # noqa: BLE001 — one destination's fault drops nothing
            continue
    return out


def _question_from_record(engine: Engine, run_id: str) -> str:
    """Fallback when the event payload lacks the question (it should not —
    the engine's park publish carries it — but a prompt without its question
    is useless, so fetch the parked run's own ``waiting_json``)."""
    try:
        from ..workflows.models import WorkflowRunRecord

        with session_scope(engine) as db:
            rec = db.get(WorkflowRunRecord, run_id)
        if rec is None:
            return ""
        waiting = json.loads(rec.waiting_json or "{}")
        return str(waiting.get("question") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _send_chunked_sync(ch: Any, body: str, *, chat_id: Any) -> bool:
    """Synchronous chunked send (bus handlers already run off the loop via
    ``to_thread``, so blocking here is fine). True iff every chunk reported ok.
    H-24: the body is data; a copy of the phone link's words in it is made
    harmless first (``phone/links.defang``). H-31: each message is checked
    as it is SENT, on this destination's own limit (``links.as_sent``)."""
    try:
        from ..phone.links import as_sent

        limit = int(getattr(ch, "chunk_limit", 3500) or 3500)
        ok = True
        for chunk in as_sent(body, limit):
            res = ch.send(chunk, chat_id=chat_id)
            ok = ok and bool((res or {}).get("ok"))
        return ok
    except Exception:  # noqa: BLE001
        return False


def _safety_card(payload: Any) -> bool:
    """An ``approval.requested`` that is a once-only SAFETY card
    (``core/approvals.SAFETY_REASONS``) — never registered for a phone
    answer, never sent as an alert (v1.449.0)."""
    from ..core.approvals import SAFETY_REASONS

    try:
        return bool(payload.get("once_only")) and str(
            payload.get("once_reason") or ""
        ).strip() in SAFETY_REASONS
    except Exception:  # noqa: BLE001 — an odd payload is an ordinary ask
        return False


def _held_card(payload: Any, engine: Any = None) -> bool:
    """An ``approval.requested`` for a tool held for the PC (next leaps 11-a,
    sixth review: ``phone/allowed.held_words``: it lets another computer,
    app or service in, or changes where data goes), once a phone has ever
    been paired with ``engine``'s PC (seventh review:
    ``allowed.held_for_destinations``): answered on the PC only, so never
    registered for a destination's answer and never sent as an alert, like
    a safety card. Before any phone was paired, every card reaches its
    destinations as before."""
    try:
        from ..phone.allowed import held_for_destinations

        return bool(held_for_destinations(str(payload.get("tool") or ""), payload.get("args"), engine))
    except Exception:  # noqa: BLE001 — an odd payload is an ordinary ask
        return False


def _prompt_event_local_only(event: Any, engine: Any = None) -> bool:
    """True when *event* belongs to Local only work (C7-B2 / C7-B9).

    Checks the payload's own ``local_only`` stamp, ``core.events.event_is_local_only``,
    and (defense-in-depth for workflow runs and chat-linked runs) the
    ``WorkflowRunRecord.local_only`` column and ``chat_thread_id`` chat switch.
    Never raises.
    """
    try:
        payload = _event_field(event, "payload", {}) or {}
        if not isinstance(payload, dict):
            payload = {}
        if payload.get("local_only") is True:
            return True
        from ..core.events import event_is_local_only

        if event_is_local_only(event, engine):
            return True
        if engine is None:
            return False
        run_id = str(payload.get("run_id") or "").strip()
        if run_id:
            try:
                from ..workflows.models import WorkflowRunRecord

                with session_scope(engine) as db:
                    rec = db.get(WorkflowRunRecord, run_id)
                if rec is not None and getattr(rec, "local_only", False) is True:
                    return True
            except Exception:  # noqa: BLE001 — non-workflow / minimal DB double
                pass
        chat_tid = str(payload.get("chat_thread_id") or "").strip()
        if chat_tid:
            try:
                from ..providers.egress import thread_local_only_or_unread

                if thread_local_only_or_unread(engine, chat_tid):
                    return True
            except Exception:  # noqa: BLE001
                return True
        return False
    except Exception:  # noqa: BLE001
        return False


def handle_approval_requested(
    event: Any,
    *,
    store: PendingPromptStore,
    notifier: Any,
    thread_store: Any,
) -> list[dict[str, Any]]:
    """Register answerable prompts for a session paused on an ask-tier tool.

    The comm half of v1.189.0's mid-run approvals (v1.200.0): the SAME
    identity walk as :func:`handle_workflow_waiting` — every allowlisted
    identity on a chat-enabled, credentialed channel gets a durable prompt
    row (kind ``approval``, ``ref_id`` = the approval id, options
    approve/deny) plus the pause line on its desktop thread, so a phone reply
    of approve/deny (or 1/2, or ``/answer``) resolves the pause through the
    SAME registry the dashboard bell uses (``platform.approvals`` — one write
    path, first answer wins).

    DELIBERATELY NO PHONE SEND HERE — the inverse of the workflow
    arrangement (see the ``DEFAULT_ALERT_EVENTS`` note in ``notifier.py``):
    the workflow engine delivers its own park alert, so ``workflow.waiting``
    stays OUT of the default alert set and this module sends the answerable
    copy; nothing delivers an approval pause EXCEPT the notifier, so
    ``approval.requested`` IS a default alert, its line already says "reply
    here", and a second per-identity send from this handler would
    double-message the same phone. Fully guarded — never raises.
    """
    try:
        payload = _event_field(event, "payload", {}) or {}
        approval_id = str(payload.get("approval_id") or "").strip()
        if not approval_id:
            return []
        if _safety_card(payload):
            # v1.449.0 (G54): a SAFETY card — a page click that pays or
            # sends, a commit / push, a guarded edit — is answered where it
            # is read, never from a phone (the coding session's own rule,
            # ``harness/stall.phone_may_ask``, for every agent run too).
            return []
        if _held_card(payload, getattr(store, "engine", None)):
            # Next leaps 11-a (sixth review): a card for a tool held for the
            # PC waits for the PC; no destination is given an answer for it.
            return []
        from .notifier import _title_only, phone_home, remote_asks_on

        #: Remote OFF (``config.remote_asks``, the default): the ask went to
        #: no destination, so none may answer it, except the one the work
        #: was started from (``notifier.phone_home``), which it went back to.
        only: "str | None" = None
        if not remote_asks_on(notifier):
            only = phone_home(_event_field(event, "session_id"), getattr(store, "engine", None))
            if not only:
                return []
        # C7-B9: strip LOCAL_ONLY_DROPPED_KEYS (including coding session title)
        # via notifier._title_only before composing PendingPromptRecord.question
        # or appending to comm threads, matching Notifier's Local-only protection.
        safe_payload = payload
        if _prompt_event_local_only(event, getattr(store, "engine", None)):
            scrubbed = _title_only(
                {
                    "type": _event_field(event, "type"),
                    "payload": {**payload, "local_only": True},
                    "session_id": _event_field(event, "session_id"),
                }
            )
            safe_payload = _event_field(scrubbed, "payload", {}) or {}
        tool = str(safe_payload.get("tool") or "").strip() or "a tool"
        question = approval_question(tool)
        thread_line = approval_prompt_line(tool)
        if safe_payload.get("surface") == "build":
            # v1.392.0 (decision 3): a coding session's card, sent on after
            # five minutes unanswered in the app — named as the session's,
            # in the card's own words (the notifier's phone line says the
            # same, ``notifier.build_ask_words``).
            from .notifier import build_ask_words

            question = build_ask_words(safe_payload)[:_QUESTION_CAP]
            thread_line = (
                f"⏸ {question} — reply approve or deny (or 1 / 2), or answer in Iron Jarvis."
            )

        out: list[dict[str, Any]] = []
        for name in notifier.channels():
            if only is not None and name != only:
                continue
            ch = notifier.get(name)
            if ch is None:
                continue
            try:
                if not (ch.chat_enabled() and ch.has_credentials()):
                    continue
            except Exception:  # noqa: BLE001 — a config quirk skips the channel
                continue
            for identity in _identities(store.engine, name):
                try:
                    # Fail-closed, exactly like the poller: a shrunk allowlist
                    # revokes the identity's right to answer.
                    if not ch.is_authorized(identity.sender_id):
                        continue
                    thread_id = str(identity.thread_id or "")
                    if thread_store is not None:
                        try:
                            thread_id = thread_store.resolve(
                                name, identity.sender_id, identity.display_name
                            ).id
                        except Exception:  # noqa: BLE001 — prompt still registers
                            log.warning(
                                "comm thread resolve failed during approval "
                                "prompt registration on %r",
                                name,
                                exc_info=True,
                            )
                    prompt = store.register(
                        APPROVAL_KIND,
                        approval_id,
                        question,
                        APPROVAL_OPTIONS,
                        name,
                        identity.sender_id,
                        thread_id,
                    )
                    if prompt is None:
                        continue
                    if thread_store is not None and thread_id:
                        try:
                            thread_store.append(thread_id, "assistant", thread_line)
                        except Exception:  # noqa: BLE001 — row registered anyway
                            log.warning(
                                "approval prompt line could not land on thread %s",
                                thread_id,
                                exc_info=True,
                            )
                    out.append(
                        {
                            "channel": name,
                            "sender": identity.sender_id,
                            "prompt_id": prompt.id,
                            "thread_id": thread_id,
                        }
                    )
                except Exception:  # noqa: BLE001 — one identity never skips the rest
                    log.warning(
                        "approval prompt registration failed for %s/%s",
                        name,
                        getattr(identity, "sender_id", "?"),
                        exc_info=True,
                    )
        return out
    except Exception:  # noqa: BLE001 — the event bus must survive any handler
        log.exception("approval.requested prompt registration failed")
        return []


def handle_workflow_waiting(
    event: Any,
    *,
    store: PendingPromptStore,
    notifier: Any,
    thread_store: Any,
    reply_prefix: str = "Iron Jarvis: ",
) -> list[dict[str, Any]]:
    """Register pending prompts for a just-parked workflow run.

    For every chat-enabled + credentialed channel, every EXISTING comm
    identity (still on the allowlist) gets: a superseding prompt row, the
    question appended to its thread, and a chunked send to the phone. No
    identities → no prompts (answering from a pocket requires an established
    conversation). Fully guarded — this runs on the event bus and must never
    break it; a failure for one identity never skips the rest.

    ALSO the dispatch point for the approval events (v1.200.0): this exact
    function is what ``daemon/app.py`` registers on the bus, so routing
    ``approval.requested`` / ``approval.resolved`` here means the shared
    daemon factory needs no new wiring per prompt kind. ``approval.requested``
    registers prompts (:func:`handle_approval_requested`); ``approval.resolved``
    — published on EVERY pause ending, dashboard answer and runtime timeout
    alike — expires every identity's open prompt for that gate, which is the
    timeout hygiene that keeps an approval prompt from lingering past its
    ~300s window.
    """
    try:
        etype = _event_field(event, "type")
        if etype == APPROVAL_EVENT:
            return handle_approval_requested(
                event, store=store, notifier=notifier, thread_store=thread_store
            )
        if etype == APPROVAL_RESOLVED_EVENT:
            payload = _event_field(event, "payload", {}) or {}
            approval_id = str(payload.get("approval_id") or "").strip()
            if approval_id:
                store.expire_ref(APPROVAL_KIND, approval_id)
            return []
        if etype != WAITING_EVENT:
            return []
        payload = _event_field(event, "payload", {}) or {}
        run_id = str(payload.get("run_id") or "").strip()
        if not run_id:
            return []
        # C7-B2: a Local-only workflow's ask question never leaves this PC over
        # Telegram/Slack/Email/Discord or lands on remote comm threads.
        if _prompt_event_local_only(event, getattr(store, "engine", None)):
            return []
        workflow = str(payload.get("workflow") or "").strip() or run_id
        question = str(payload.get("question") or "").strip()
        if not question:
            question = _question_from_record(store.engine, run_id) or (
                f"Workflow '{workflow}' is waiting for your answer."
            )
        raw_options = payload.get("options")
        options = [str(o) for o in raw_options] if isinstance(raw_options, list) else []

        out: list[dict[str, Any]] = []
        for name in notifier.channels():
            ch = notifier.get(name)
            if ch is None:
                continue
            try:
                if not (ch.chat_enabled() and ch.has_credentials()):
                    continue
            except Exception:  # noqa: BLE001 — a config quirk skips the channel
                continue
            for identity in _identities(store.engine, name):
                try:
                    # The allowlist can shrink after an identity was minted —
                    # fail-closed, exactly like the poller.
                    if not ch.is_authorized(identity.sender_id):
                        continue
                    # resolve() heals a dashboard-deleted thread (re-binds a
                    # fresh one) so the prompt's thread_id is always live.
                    thread_id = str(identity.thread_id or "")
                    if thread_store is not None:
                        try:
                            thread_id = thread_store.resolve(
                                name, identity.sender_id, identity.display_name
                            ).id
                        except Exception:  # noqa: BLE001 — prompt still registers
                            log.warning(
                                "comm thread resolve failed during prompt "
                                "registration on %r",
                                name,
                                exc_info=True,
                            )
                    prompt = store.register(
                        "workflow_ask",
                        run_id,
                        question,
                        options,
                        name,
                        identity.sender_id,
                        thread_id,
                    )
                    if prompt is None:
                        continue
                    line = prompt_line(workflow, prompt.question, options)
                    if thread_store is not None and thread_id:
                        try:
                            thread_store.append(thread_id, "assistant", line)
                        except Exception:  # noqa: BLE001 — send anyway
                            log.warning(
                                "prompt line could not land on thread %s",
                                thread_id,
                                exc_info=True,
                            )
                    sent = _send_chunked_sync(
                        ch, f"{reply_prefix}{line}", chat_id=identity.sender_id
                    )
                    if sent:
                        # Readiness 12B review: the park line and the
                        # schedule's line leave this address out only now that
                        # the answerable copy really went (question_destinations).
                        note_question_sent(run_id, name, identity.sender_id)
                    out.append(
                        {
                            "channel": name,
                            "sender": identity.sender_id,
                            "prompt_id": prompt.id,
                            "thread_id": thread_id,
                            "sent": sent,
                        }
                    )
                except Exception:  # noqa: BLE001 — one identity never skips the rest
                    log.warning(
                        "pending prompt registration failed for %s/%s",
                        name,
                        getattr(identity, "sender_id", "?"),
                        exc_info=True,
                    )
        return out
    except Exception:  # noqa: BLE001 — the event bus must survive any handler
        log.exception("workflow.waiting prompt registration failed")
        return []
