"""TEACH THIS TO IRON JARVIS (the skill tryouts plan, release D1;
``docs/TEACH-FROM-OTHER-TOOLS-PLAN-2026-12-01.md``).

The owner presses **Teach this to Iron Jarvis** on ONE chat: a Claude Code or
Codex session on this PC (``history/``, only ever READ) or one of Iron
Jarvis's own chats. That keeps a skill candidate (``SkillCandidateRecord``,
``source = "taught"``) whose evidence names that one chat; the owner chose
it, so the three-days rule of repeated work does not apply. The night review
then drafts the skill from it (``SkillLearningEngine._distill_taught_create``,
the ``repeat`` row, through the one door every draft passes) and tries it on
a copy of the files (``skills/tryout``, the ``tryout`` row), on the owner's
OWN model first when one is connected (T1), judged and written on the
matching subscription (T2: Claude for a Claude Code chat, OpenAI for a Codex
chat, the chat's own model for an Iron Jarvis chat).

Refused, in words, before anything is kept: a chat that cannot be read, one
with no request, one that read web pages or other outside text (what a page
says is never turned into a skill), and an Iron Jarvis chat with no finished
task. A chat that ran commands is taught but not tried (release D2 tries it
in the sealed room).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The kinds of chat that can be taught: ``tool -> (its name on screen, the
#: Iron Jarvis provider of the same subscription)``. The history readers'
#: harness ids.
TOOLS: dict[str, tuple[str, str]] = {
    "claude-code": ("Claude Code", "claude-cli"),
    "codex": ("Codex", "codex-cli"),
}
#: An Iron Jarvis chat.
CHAT = "chat"
#: The candidate's source and its evidence block.
SOURCE_TAUGHT = "taught"
#: The most of a session file read to find its model.
_MODEL_SCAN_BYTES = 2 * 1024 * 1024


class TeachRefused(Exception):
    """A teach request that cannot be kept, in words."""

    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


def signature(tool: str, chat_id: str) -> str:
    return f"taught::{tool}:{chat_id}"


def tool_words(tool: str) -> str:
    return "Iron Jarvis" if tool == CHAT else TOOLS.get(tool, (tool, ""))[0]


# --------------------------------------------------------------------------- #
# an outside chat, read (BLOCKING; only ever reads)
# --------------------------------------------------------------------------- #
def seen_model(path: Any, tool: str) -> str:
    """The model the outside chat used, read off its file (Claude Code:
    ``message.model``; Codex: ``turn_context.model``), for the card and the
    record only. "" when it does not say. Never raises."""
    try:
        found = ""
        with open(path, "rb") as fh:
            read = 0
            for raw in fh:
                read += len(raw)
                if read > _MODEL_SCAN_BYTES:
                    break
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if tool == "claude-code":
                    msg = rec.get("message")
                    model = msg.get("model") if isinstance(msg, dict) else None
                else:
                    payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
                    model = payload.get("model") if rec.get("type") == "turn_context" else None
                if isinstance(model, str) and model.strip() and not model.startswith("<"):
                    found = model.strip()
        return found[:80]
    except Exception:  # noqa: BLE001
        return ""


def outside(tool: str, chat_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``(summary, events)`` of an outside chat (``history.load_session``).
    RAISES ``TeachRefused`` when it cannot be read."""
    from ..history import SessionNotFound, load_session

    if tool not in TOOLS:
        raise TeachRefused("Only a Claude Code or Codex chat, or an Iron Jarvis chat, can be taught.", 400)
    try:
        return load_session(tool, chat_id)
    except SessionNotFound as exc:
        raise TeachRefused(f"That {tool_words(tool)} chat is not on this PC any more.", 404) from exc
    except Exception as exc:  # noqa: BLE001
        raise TeachRefused(f"That {tool_words(tool)} chat could not be read ({type(exc).__name__}).") from exc


def request_words(events: list[dict[str, Any]]) -> str:
    """The owner's first request in the chat (not a subagent's)."""
    for ev in events:
        if ev.get("action") == "prompt.submitted" and not ev.get("subagent"):
            text = str(ev.get("text") or "").strip()
            if text:
                return text
    return ""


def final_reply(events: list[dict[str, Any]]) -> str:
    for ev in reversed(events):
        if ev.get("action") == "response.completed" and not ev.get("subagent"):
            return str(ev.get("text") or "")
    return ""


def ran_commands(events: list[dict[str, Any]]) -> bool:
    return any(ev.get("action") == "command.executed" for ev in events)


#: Tools that work only on this PC's files or on the chat itself (Claude
#: Code and Codex): anything else that is not a file read, write or command
#: (an MCP tool, a connector, a browser) may bring in outside text.
LOCAL_TOOLS = frozenset({
    "todowrite", "task", "agent", "exitplanmode", "ls", "bashoutput", "killshell", "killbash",
    "update_plan", "view_image", "apply_patch", "shell", "local_shell", "exec_command", "write_stdin",
})
#: A command that reaches the network.
_NET_COMMAND = re.compile(r"\b(curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|ssh|scp|ftp|"
                          r"git\s+(clone|fetch|pull)|pip\s+install|npm\s+(install|i)\b|https?://)", re.I)


def read_outside(events: list[dict[str, Any]]) -> bool:
    """Did the chat read web pages or other outside text? A web fetch or
    search; any tool not known to work only on this PC (an MCP tool, a
    connector, a browser); a command that reaches the network. Fail safe:
    an unknown tool counts as outside."""
    for ev in events:
        action = ev.get("action")
        if action == "network.request":
            return True
        if action == "tool.called" and str(ev.get("tool") or "").lower() not in LOCAL_TOOLS:
            return True
        if action == "command.executed" and _NET_COMMAND.search(str(ev.get("command") or "")):
            return True
    return False


def _unsafe_teach_path(raw: str) -> bool:
    """C18-A13: Text-only UNC/device/control-char/unsafe-path guard checked
    BEFORE ``Path(...).is_absolute()`` or ``is_dir()`` (prevents SMB/NTLMv2)."""
    from ..tools.base import _network_spelling
    from .tryout import _is_unsafe_path_spelling

    text = str(raw or "")
    if not text.strip():
        return True
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return True
    if _network_spelling(text):
        return True
    if _is_unsafe_path_spelling(text):
        return True
    return False


def paths(events: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """``(files read, files written)``, absolute, first-seen order; a search
    of a folder is not a file read. Only calls that did not fail."""
    read: list[str] = []
    wrote: list[str] = []
    for ev in events:
        if ev.get("ok") is False:
            continue
        path = str(ev.get("path") or "")
        if _unsafe_teach_path(path) or not Path(path).is_absolute():
            continue
        if ev.get("action") == "file.read":
            if Path(path).is_dir() or path in read:
                continue
            read.append(path)
        elif ev.get("action") == "file.write" and path not in wrote:
            wrote.append(path)
    return read, wrote


def tools_of(events: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for ev in events:
        name = str(ev.get("tool") or "")
        if name and name not in out:
            out.append(name)
    return out


def trace(events: list[dict[str, Any]], *, steps: int = 30, chars: int = 200) -> list[str]:
    """One line per step the chat took, for the fixing call (release B),
    masked and cut. Pure."""
    from ..detections.redact import mask

    rows = [ev for ev in events if ev.get("tool")]
    out: list[str] = []
    for i, ev in enumerate(rows[:steps], 1):
        what = ev.get("path") or ev.get("command") or ev.get("url") or ""
        how = " (failed)" if ev.get("ok") is False else ""
        out.append(f"{i}. {ev.get('tool')}{how} {' '.join(mask(str(what)).split())[:chars]}".rstrip())
    if len(rows) > steps:
        out.append(f"... and {len(rows) - steps} more steps")
    return out


def raw_of(events: list[dict[str, Any]]) -> list[str]:
    """Every piece of the chat as read, for the draft's check (a figure or a
    name the drafting model was shown still counts)."""
    out: list[str] = []
    for ev in events:
        for key in ("text", "command", "path", "url"):
            value = ev.get(key)
            if value:
                out.append(str(value))
    return out


# --------------------------------------------------------------------------- #
# the request (BLOCKING)
# --------------------------------------------------------------------------- #
def _evidence_outside(tool: str, chat_id: str) -> tuple[dict[str, Any], str]:
    from ..learning.repeats import _kind as kind_of

    summary, events = outside(tool, chat_id)
    if summary.get("truncated"):
        raise TeachRefused(f"That {tool_words(tool)} chat is too long to read whole, so it is not taught.")
    words = request_words(events)
    if not words:
        raise TeachRefused(f"That {tool_words(tool)} chat has no request to learn from.")
    if read_outside(events):
        raise TeachRefused(f"That {tool_words(tool)} chat read web pages or other outside text, and what a page "
                           "says is never turned into a skill. Teach a chat that worked only on your files.")
    read, wrote = paths(events)
    started = str(summary.get("started") or "")
    title = str(summary.get("title") or words)[:120]
    unit = {"outside": f"{tool}:{chat_id}", "at": started, "provider": TOOLS[tool][1], "model": "",
            "account": "", "local_only": False}
    evidence = {
        "units": [unit],
        "tools": tools_of(events),
        "kinds_in": sorted({k for k in (kind_of(p) for p in read) if k}),
        "kinds_out": sorted({k for k in (kind_of(p) for p in wrote) if k}),
        "days": [started[:10]] if started else [],
        "taught": {"tool": tool, "id": chat_id, "title": title,
                   "model": seen_model(summary.get("file"), tool), "commands": ran_commands(events),
                   **({"image": room_image_for(str(summary.get("project") or ""))} if ran_commands(events) else {})},
    }
    return evidence, title


def _evidence_chat(engine: Any, thread_id: str) -> tuple[dict[str, Any], str]:
    """An Iron Jarvis chat: its NEWEST finished task, as the repeat detector
    reads tasks (``learning/repeats.units``), so the rest of the way is the
    chat lane's own."""
    from datetime import datetime, timedelta

    from ..core.db import session_scope
    from ..core.models import ChatThreadRecord
    from ..learning import repeats

    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, thread_id)
        title = str(getattr(row, "title", "") or "") if row is not None else ""
        made = getattr(row, "created_at", None) if row is not None else None
    if row is None:
        raise TeachRefused("That chat is gone.", 404)
    # Read only from the day the chat was made (not every chat ever).
    since = (made.replace(tzinfo=None) if isinstance(made, datetime) else datetime.utcnow()) - timedelta(days=1)
    try:
        found = [u for u in repeats.units(engine, since, thread_ids=[thread_id]) if u.ref == thread_id]
    except Exception as exc:  # noqa: BLE001
        raise TeachRefused(f"That chat could not be read just now ({type(exc).__name__}). Try again.") from exc
    found = [u for u in found if repeats.eligible(u)]
    if not found:
        raise TeachRefused("That chat has no finished task Iron Jarvis can learn from (a task that read web pages "
                           "or other outside text never is).")
    newest = max(found, key=lambda u: u.start)
    evidence = repeats.evidence_of(repeats.group_of([newest]), words=False)
    from .tryout import COMMAND_TOOLS

    from .tryout import _chat_folder

    commands = any(t in COMMAND_TOOLS for t in newest.tools)
    evidence["taught"] = {"tool": CHAT, "id": thread_id, "title": (title or newest.words)[:120],
                          "model": str(newest.model or ""), "commands": commands,
                          **({"image": room_image_for(_chat_folder(engine, thread_id))} if commands else {})}
    return evidence, (title or newest.words)[:120]


def state(platform: Any, tool: str, chat_id: str) -> str:
    """``"none"`` (not taught), ``"waiting"`` (taught; tonight's review will
    write it) or ``"taught"`` (its skill was written). BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from .learning_models import SkillCandidateRecord as C

    with session_scope(platform.engine) as db:
        cand = db.exec(select(C).where(C.signature == signature(tool, chat_id))
                       .order_by(C.created_at.desc())).first()  # type: ignore[attr-defined]
    if cand is None or cand.status == "dismissed":
        return "none"
    return "waiting" if cand.status == "pending" else "taught"


def _night_review_note(platform: Any) -> tuple[str, bool]:
    on = getattr(getattr(platform, "config", None), "night_review", None) is True
    if on:
        return "Iron Jarvis will write a skill from this chat tonight and try it on a copy of your files.", True
    return ("Kept. The skill is written by the night review, which is off: turn it on in Settings › Memory & you "
            "› Night review, and the skill is written the next night."), False


_REQUEST_LOCK = threading.Lock()


def request(platform: Any, tool: str, chat_id: str) -> dict[str, Any]:
    """Teach this chat: keep ONE candidate for it (pressing again, from
    either button, changes nothing). RAISES ``TeachRefused`` in words.
    BLOCKING."""
    with _REQUEST_LOCK:
        return _request(platform, tool, chat_id)


def _request(platform: Any, tool: str, chat_id: str) -> dict[str, Any]:
    from ..core.db import session_scope
    from .learning_models import SkillCandidateRecord as C

    chat_id = str(chat_id or "").strip()
    if not chat_id:
        raise TeachRefused("Which chat? None was named.", 400)
    now = state(platform, tool, chat_id)
    note, on = _night_review_note(platform)
    if now == "waiting":
        return {"ok": True, "state": now, "note": "Already kept. " + note, "night_review": on}
    if now == "taught":
        return {"ok": True, "state": now, "note": "A skill was already written from this chat; it is in "
                "Improvements or Skills.", "night_review": on}
    if tool == CHAT:
        evidence, title = _evidence_chat(platform.engine, chat_id)
    else:
        evidence, title = _evidence_outside(tool, chat_id)
    if evidence.get("taught", {}).get("commands"):
        note = f"{note} {room_note(str(evidence['taught'].get('image') or ''))}"
    with session_scope(platform.engine) as db:
        db.add(C(session_id=chat_id if tool == CHAT else f"{tool}:{chat_id}", task=title, kind="create",
                 signature=signature(tool, chat_id), status="pending", source=SOURCE_TAUGHT,
                 evidence_json=json.dumps(evidence)))
        db.commit()
    return {"ok": True, "state": "waiting", "note": note, "night_review": on}


def room_image_for(folder: str) -> str:
    """Release D2: the sealed room's Linux image for the work's folder (the
    room's own guess from the folder's files, read only)."""
    from ..harness import night_room as NRm

    try:
        if folder and not _unsafe_teach_path(folder) and Path(folder).is_dir():
            return str(NRm.guess(folder).get("image") or NRm.PLAIN_IMAGE)
    except Exception:  # noqa: BLE001
        pass
    return NRm.PLAIN_IMAGE


def room_note(image: str = "") -> str:
    """Release D2: what a chat that ran commands needs to be tried, naming
    the image that is downloaded once (the owner's yes is this press)."""
    try:
        from ..sandbox import room as R

        ready = bool(R.container_status().ready)  # 29-c: a try's room runs an image
    except Exception:  # noqa: BLE001
        ready = False
    if ready:
        named = f" ({image}, downloaded once if it is not on this PC yet)" if image else ""
        return ("It ran commands, so its tries run them in the sealed room: a throwaway Linux room on this PC "
                f"with no network, holding only a copy of the files. It uses a Linux image{named}.")
    return ("It ran commands, and its tries run them only in the sealed room, which needs Docker or Podman "
            "running on this PC: until then it is taught but not tried.")


def withdraw(platform: Any, tool: str, chat_id: str) -> dict[str, Any]:
    """Take a teach request back while it waits. BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from .learning_models import SkillCandidateRecord as C

    with session_scope(platform.engine) as db:
        cands = list(db.exec(select(C).where(C.signature == signature(tool, chat_id), C.status == "pending")))
        if not cands:
            raise TeachRefused("Nothing is waiting to be taught from this chat.")
        for cand in cands:
            cand.status = "dismissed"
            db.add(cand)
        db.commit()
    return {"ok": True, "state": "none", "note": "Taken back: no skill will be written from this chat."}


def taught_of(evidence: Any) -> dict[str, Any]:
    """A draft's or candidate's taught block ({} when not taught)."""
    t = evidence.get("taught") if isinstance(evidence, dict) else None
    return t if isinstance(t, dict) else {}


def card_line(evidence: Any) -> str:
    """The card's first line for a taught draft."""
    t = taught_of(evidence)
    if not t:
        return ""
    title = str(t.get("title") or "").strip()
    where = tool_words(str(t.get("tool") or ""))
    named = f" “{title[:80]}”" if title else ""
    return f"Taught from your {where} chat{named}."
