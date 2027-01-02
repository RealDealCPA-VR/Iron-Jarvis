"""Branch from here and Rewind to here for Build › Code sessions (v1.441.0).

Every action goes through the coding tool's OWN way of doing it, and a tool
that has none offers none (the screen hides it).

v1.543.0: a rewind can put the folder's FILES back too. The tools' own ways do
not (measured below), so Iron Jarvis does it from the checkpoint it recorded
when the message started (:mod:`.checkpoints`): only when the user asks for it
(``files=True``, after a preview), files first and the conversation second, and
put back again when the conversation step then fails. A tool with no
conversation rewind still gets the files-only one (:func:`rewind_files`).
Without ``files`` nothing in the folder is touched, as before.

MEASURED on this PC (each without a model call unless said):

* **Claude Code 2.1.316** (a stand-in Anthropic server on 127.0.0.1 and a
  scratch ``CLAUDE_CONFIG_DIR``; no model): the ``uuid`` a stream-json user
  message is sent with IS that message's record ``uuid`` in the transcript, and
  its ``parentUuid`` is the chain entry before it. ``--resume <H>
  --fork-session --session-id <N> --resume-session-at <entry>`` starts a NEW
  conversation ``N`` holding H's messages up to and including ``entry`` (the
  stand-in received exactly those); H's file is untouched; ``N.jsonl`` is
  written only with N's first message (an ``initialize`` alone writes no file)
  and keeps the copied records' uuids; ``claude --resume N`` then loads all of
  it. ``--resume <H> --resume-session-at <entry>`` (no fork) answers from the
  truncated history and its message's record hangs off ``entry``; a plain
  ``--resume H`` afterwards loads that NEW branch (Claude Code follows the
  newest leaf), but before a message is sent it still loads the old one — so
  a rewind is kept here until the next message lands (:data:`PENDING_NAME`).
  ``rewind_files`` (dry run) answers ``canRewind: false``, "File rewinding is
  not enabled." — Iron Jarvis does not start Claude Code with file
  checkpoints, so a rewind never restores files.
* **Codex 0.157.0** (``app-server`` against a stand-in Responses server in a
  scratch ``CODEX_HOME``; no model): ``thread/fork {threadId, beforeTurnId?,
  excludeTurns}`` answers a new thread whose turns keep their ids; it is saved
  at once (``thread/unsubscribe``, a restart and ``thread/resume`` of it show
  every kept turn). The app-server that made the fork stays its WRITER even
  after ``thread/unsubscribe``: a second app-server's ``thread/resume`` of it
  was refused "already has an active writer" (found driving the real service
  end to end), so that process is stopped after a fork. ``thread/revert {threadId, beforeTurnId}`` drops that turn
  and every later one, and the drop survives a restart (the next turn's model
  input held only the kept turns). Files untouched (the schema: "Turn excluded
  from the replacement history").
* **Pi 1.3.0** (``pi --mode rpc --offline --no-mcp`` on a hand-made session
  file in a scratch ``PI_CODING_AGENT_DIR``; no model): ``get_fork_messages``
  lists the active branch's user messages ``{entryId, text}``; ``fork
  {entryId}`` writes a NEW session file (header ``parentSession``) holding the
  messages BEFORE that entry and SWITCHES the process to it; ``clone`` copies
  the whole branch into a new file and switches too; the original file is
  untouched. ``--session-id <new id>`` opens the new file.
* **OpenCode 1.18.18** (``opencode acp`` in scratch XDG folders; no model):
  ``initialize`` says ``sessionCapabilities.fork``; ``session/fork
  {sessionId, cwd, mcpServers}`` answers a new ``sessionId``. Its ACP code
  forks the WHOLE session (no message id is passed), and ACP has no rewind.
* **Antigravity 1.6.1** (``agy acp``, scratch home, local stand-in Gemini API):
  ``initialize`` advertises ``sessionCapabilities.fork`` and ``close``;
  ``session/fork {sessionId, cwd, mcpServers}`` returns a new persisted
  ``sessionId`` carrying prior history, and ``session/close`` closes the fork
  handle cleanly. Whole-session fork only (no message id, no rewind). Older
  versions without ``sessionCapabilities.fork`` are refused cleanly in words.
* **Grok**: its ACP ``sessionCapabilities`` have no fork and no rewind
  (``grok.py``): neither is offered.

Which message is which: a message is named by its ``user`` event's ``at`` (the
view sends it back; no new key, so the event contract is unchanged), and the
tool's own reference for it is written
beside the log (:data:`REFS_NAME`) right after it was sent — Claude Code's
message uuid, Codex's turn id. Pi has none: its message is found by matching
the view's sent messages against ``get_fork_messages`` (newest last), and a
list that does not match is refused in words. A message sent before this
version (or one that came from the tool's own transcript) offers no
per-message action; "Branch" from the end still works.

The log and the view agree after a rewind: the session's log is cut before the
message (the whole old log is moved to Iron Jarvis's trash first), and for a
session whose history came from the tool's transcript the merged history up
to the message is written into the log and the transcript is no longer
merged (``outside.json`` removed), so nothing that was rewound away comes back.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import history as HIST
from . import store
from .events import clip, session_dir

log = logging.getLogger("ironjarvis.hosted.branching")

CLAUDE = "claude-code"
CODEX = "codex"
PI = "pi"
OPENCODE = "opencode"
ANTIGRAVITY = "antigravity"

#: What each tool can do (``fork`` = Branch from the end; ``fork_at`` = from a
#: message; ``rewind`` = drop the conversation from a message on).
CAPS: dict[str, dict[str, bool]] = {
    CLAUDE: {"fork": True, "fork_at": True, "rewind": True},
    CODEX: {"fork": True, "fork_at": True, "rewind": True},
    PI: {"fork": True, "fork_at": True, "rewind": True},
    OPENCODE: {"fork": True, "fork_at": False, "rewind": False},
    ANTIGRAVITY: {"fork": True, "fork_at": False, "rewind": False},
}
NONE = {"fork": False, "fork_at": False, "rewind": False}

REFS_NAME = "refs.json"
PENDING_NAME = "branch.json"
#: Review (v1.441.0): when a rewind was made. The tool's own file can still
#: hold what it dropped (Claude Code keeps the old branch; Iron Jarvis's Codex
#: reader does not read a revert), so a transcript merged in later (the
#: conversation went outside the view again, or the log is empty) leaves out
#: every entry from before it — what was kept is in the log already.
REWOUND_NAME = "rewound.json"
#: How many sent messages' references a session keeps (the newest).
MAX_REFS = 500
#: How many per-message ids a view lists.
MAX_VIEW_IDS = 500

_LOCK = threading.Lock()

# -- words ------------------------------------------------------------------
LABELS = {CLAUDE: "Claude Code", CODEX: "Codex", PI: "Pi", OPENCODE: "OpenCode",
          "grok": "Grok", "antigravity": "Antigravity"}
NOT_OFFERED_FORK = "{label} cannot branch a conversation, so Iron Jarvis does not offer it."
NOT_OFFERED_REWIND = "{label} cannot rewind a conversation, so Iron Jarvis does not offer it."
NOTHING_YET = "There is no conversation to branch yet: send a message first."
NOTHING_TO_REWIND = "There is no conversation to rewind yet."
REPLY_RUNS = "A reply is running: wait until it ends (or stop it) first."
HELPERS_RUN = "{label} is still working in the background: wait until it ends first."
IN_TERMINAL = ("This conversation is open in a terminal: close {label} there first, so only one "
               "place writes to it.")
ARCHIVED = "This session is archived: bring it back first."
PENDING_FIRST = ("Send a message in this branch first: {label} makes the branch with your next message, "
                 "and only then can it be branched or rewound.")
GONE_MESSAGE = "That message is not in this session any more."
#: What holds the session while a rewind (of its conversation or its files)
#: runs (``service._claim``). Next leaps 23-c (review 7): a council's Discard
#: all of a Build › Code session waits while it is held for this.
CLAIM_REWIND = "being rewound"
NO_REF = ("Iron Jarvis did not record {label}'s own reference for that message (it was sent before this "
          "version, or came from the tool's own saved history), so it cannot branch or rewind from it.")
NOT_IN_TRANSCRIPT = "{label}'s saved conversation does not hold that message, so nothing was changed."
PI_LIST_DIFFERS = ("Pi's own list of your messages does not match this view, so nothing was changed. "
                   "In Pi's terminal, /fork does it by hand.")
PI_EXTENSION_STOPPED = "One of your Pi extensions stopped the branch, so nothing was changed."
TOOL_REFUSED = "{label} refused: {said}"
NO_NEW_ID = "{label} did not say the new conversation's id, so nothing was made."
PENDING_TERMINAL = ("Send a message here first: {label} makes this branch with your next message, so the "
                    "terminal has nothing to open yet.")
#: Review: a Claude Code rewind not yet sent — a plain ``claude --resume``
#: in a terminal would open the conversation as it was BEFORE the rewind
#: (re-measured on 2.1.316: the model got the rewound-away message back).
PENDING_REWIND_TERMINAL = ("This conversation was rewound here: send a message first, so {label} goes back "
                           "with it. A terminal now would open it as it was before the rewind.")
NOT_KEPT = "Iron Jarvis could not keep a copy of this conversation's log first, so nothing was changed."
NO_ANSWER = "{label} did not answer, so Iron Jarvis stopped it. Try again."

FILES_SAME = "Your files were not changed: put a file back with Revert in the Changes pane."
#: v1.543.0: the folder's files (``checkpoints``).
TOOL_BUSY_FILES = ("{label} is still working in this folder (a reply of its own, or its helpers): wait "
                   "until it ends first.")
HELPER_BUSY_FILES = "A helper this session started is still working in this folder: wait until it ends first."
OTHER_SESSION = "Another session is working on a reply in this folder: wait until it ends first."
READ_FIRST = "Read what would change first: the files are put back only from the list you saw."
FILES_ONLY_NOTE = ("The conversation was not changed, so {label} may still think its changes are there: "
                   "tell it the files were put back.")
FILES_BACK_AGAIN = ("The conversation could not be rewound, so the folder's files were returned to how they "
                    "were just before.")
FILES_NOT_BACK_AGAIN = ("The conversation could not be rewound, and the folder's files could not be returned "
                        "to how they were just before. Undo rewind is there to try again.")
FILES_NOTICE = "Rewind: {words}"
UNDO_NOTICE = "Undo rewind: {words}"
FORK_MADE = "A branch of this conversation, on the same tool, model and account."
FORK_AT_NOTE = "It holds the conversation before your message; the message is in the box to edit and send."
FORK_FIRST_NOTE = "That was the first message, so the branch starts a new conversation."
FORK_WHOLE_ONLY = "{label} branches the whole conversation, so this branch holds all of it."
FORK_CLAUDE_LATER = "Claude Code makes the branch with your first message here."
#: v1.511.0 (H9): what a branch does not carry without asking, said.
FORK_NOT_FULL = "It starts on {mode}, not Full access: turn that on again here if you want it."
FORK_PI_FOLDER_ASKED = ("Pi does not load this folder's own extensions in the branch until you press "
                        "Load them for this session here.")
FORK_KEEPS_TOOLS = "It can use the same Iron Jarvis tools as the original; change them in its Iron Jarvis tools."
REWIND_DONE = "The conversation now ends before that message, which is back in the box."
REWIND_CLAUDE_LATER = "Claude Code goes back with your next message."
REWIND_FIRST = "That was the first message, so the next one starts a new conversation."
REWIND_PI_KEPT = "Pi kept the conversation as it was as a saved session of its own."
REWIND_CODEX_KEPT = "Codex dropped those turns from its saved conversation."


def label(harness: str) -> str:
    return LABELS.get(harness, harness or "The tool")


def caps(harness: str) -> dict[str, bool]:
    return dict(CAPS.get(str(harness or ""), NONE))


# -- the sidecar files (BLOCKING) --------------------------------------------
def _path(home: Any, sid: str, name: str) -> Path:
    return session_dir(home, sid) / name


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def read_refs(home: Any, sid: str) -> dict[str, dict[str, Any]]:
    data = _read_json(_path(home, sid, REFS_NAME))
    refs = data.get("refs") if isinstance(data.get("refs"), dict) else {}
    return {str(k): v for k, v in refs.items() if isinstance(v, dict)}


def _write_refs(home: Any, sid: str, refs: dict[str, dict[str, Any]]) -> None:
    items = list(refs.items())[-MAX_REFS:]
    _write_json(_path(home, sid, REFS_NAME), {"refs": dict(items)})


def note_sent(home: Any, sid: str, uid: str, ref: str, hid: str, text: str) -> None:
    """BLOCKING, never raises: the message ``uid`` reached the tool (its own
    reference ``ref``, "" when it has none) in conversation ``hid``."""
    if not uid:
        return
    try:
        with _LOCK:
            refs = read_refs(home, sid)
            refs.pop(uid, None)
            refs[uid] = {"ref": str(ref or ""), "hid": str(hid or ""), "text": clip(text, 400)}
            _write_refs(home, sid, refs)
    except Exception:  # noqa: BLE001 — a reference never fails a message
        log.warning("could not record a Code-view message's reference", exc_info=True)


def read_pending(home: Any, sid: str) -> dict[str, Any]:
    return _read_json(_path(home, sid, PENDING_NAME))


def write_pending(home: Any, sid: str, pending: dict[str, Any] | None) -> None:
    path = _path(home, sid, PENDING_NAME)
    if not pending:
        try:
            path.unlink()
        except OSError:
            pass
        return
    _write_json(path, pending)


def pending_fork(home: Any, sid: str) -> bool:
    return bool(read_pending(home, sid).get("from"))


def pending_rewind(home: Any, sid: str) -> bool:
    """Review: a Claude Code rewind waiting for its next message."""
    p = read_pending(home, sid)
    return bool(p.get("at")) and not p.get("from")


def note_rewound(home: Any, sid: str, at: str | None = None) -> None:
    _write_json(_path(home, sid, REWOUND_NAME),
                {"at": at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")})


def rewound_at(home: Any, sid: str) -> str:
    """BLOCKING (one small read): when this session was last rewound ("")."""
    return str(_read_json(_path(home, sid, REWOUND_NAME)).get("at") or "")


def without_rewound(home: Any, sid: str, imported: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """BLOCKING: the tool's transcript entries, minus every one from before
    the session's last rewind (those the rewind kept are in the log)."""
    cut = HIST._parse_at(rewound_at(home, sid))
    if cut is None or not imported:
        return imported
    out = []
    for ev in imported:
        at = HIST._parse_at(ev.get("at"))
        if at is not None and at <= cut:
            continue
        out.append(ev)
    return out


# -- around a message ----------------------------------------------------------
def ref_before(driver: Any) -> str:
    """What the driver's own reference reads BEFORE a message is sent (Codex:
    the turn id the previous turn left)."""
    return str(getattr(driver, "turn_id", "") or "") if _harness_of(driver) == CODEX else ""


def ref_after(driver: Any, before: str) -> str:
    """The tool's own reference for the message just sent: Claude Code's
    message uuid; Codex's new turn id (only when it CHANGED — a compaction's
    turn id comes later, and the old one would name the wrong turn)."""
    h = _harness_of(driver)
    if h == CLAUDE:
        return str(getattr(driver, "_turn_mid", "") or "")
    if h == CODEX:
        now = str(getattr(driver, "turn_id", "") or "")
        return now if now and now != before else ""
    return ""


def _harness_of(driver: Any) -> str:
    from .claude import ClaudeDriver
    from .codex import CodexDriver

    if isinstance(driver, ClaudeDriver):
        return CLAUDE
    if isinstance(driver, CodexDriver):
        return CODEX
    return ""


def prepare_driver(home: Any, row: Any, driver: Any) -> None:
    """BLOCKING, before a Claude Code process starts: a branch made here, or a
    rewind not yet sent, rides its command line (``ClaudeDriver.argv``)."""
    if str(getattr(row, "harness", "")) != CLAUDE:
        return
    pending = read_pending(home, row.id)
    driver.fork_from = str(pending.get("from") or "")
    driver.resume_at = str(pending.get("at") or "")


def settle_pending(home: Any, row: Any, mid: str) -> bool:
    """BLOCKING, after a Claude Code reply ended: once its message is in the
    conversation's file the branch (or rewind) is made, and the command line
    goes back to a plain ``--resume``. True = settled."""
    pending = read_pending(home, row.id)
    if not pending or not mid:
        return False
    hid = str(row.harness_session_id or "")
    from .service import home_of

    path = HIST.transcript_source(CLAUDE, home_of(CLAUDE, store.account_record(row)), row.folder or "", hid)
    if path is None:
        return False
    try:
        data = path.read_bytes()
    except OSError:
        return False
    if json.dumps(mid).encode() not in data:
        return False
    write_pending(home, row.id, None)
    return True


# -- the view ---------------------------------------------------------------
def view_block(home: Any, row: Any) -> dict[str, Any]:
    """BLOCKING: what the view offers (``branch`` of ``GET …/sessions/{id}``):
    ``fork`` / ``fork_at`` / ``rewind`` and ``at``, the messages that can be
    branched or rewound from."""
    c = caps(row.harness)
    hid = str(row.harness_session_id or "")
    pending = read_pending(home, row.id) if row.harness == CLAUDE else {}
    held = bool(pending.get("from"))
    out: dict[str, Any] = {
        "fork": c["fork"] and bool(hid) and not held,
        "fork_at": c["fork_at"] and not held,
        "rewind": c["rewind"] and bool(hid) and not held,
        "at": [],
    }
    if held:
        out["note"] = PENDING_FIRST.format(label=label(row.harness))
    if hid and not held and (c["fork_at"] or c["rewind"]):
        refs = read_refs(home, row.id)
        ids = [uid for uid, r in refs.items() if r.get("hid") == hid and (r.get("ref") or row.harness == PI)]
        out["at"] = ids[-MAX_VIEW_IDS:]
    # v1.543.0: the messages whose checkpoint of the folder is KEPT (any tool:
    # the files can go back even where the conversation cannot), and whether
    # the newest rewind's file changes can still be undone.
    from . import checkpoints as CK
    from . import panes as PN

    starts = [r for r in PN.read_trees(home, row.id)
              if r.get("how") == CK.HOW_START and r.get("ref") and r.get("uid")]
    out["files_at"] = [str(r["uid"]) for r in starts][-MAX_VIEW_IDS:]
    out["undo_rewind"] = CK.can_undo(home, row.id)
    return out


# -- the log --------------------------------------------------------------------
def _log_events(home: Any, sid: str) -> list[dict[str, Any]]:
    return HIST._read_events(session_dir(home, sid) / "events.jsonl")


def _index_of(events: list[dict[str, Any]], uid: str) -> int:
    for i, ev in enumerate(events):
        if ev.get("type") == "user" and ev.get("at") == uid and not ev.get("carry") and not ev.get("imported"):
            return i
    return -1


def _write_events(home: Any, sid: str, events: list[dict[str, Any]], dropped: int) -> None:
    d = session_dir(home, sid)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"events.jsonl.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "wb") as fh:
        fh.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events).encode("utf-8"))
    os.replace(tmp, d / "events.jsonl")
    meta = _read_json(d / "meta.json")
    meta["dropped"] = int(dropped)
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    # v1.512.0 (H14): a log that now ends on a reply a restart cut off keeps
    # that cut DECIDED (offered, never carried on by itself at the next start).
    from . import carry_on as CO
    from .service import STOPPED_TITLE

    CO.note_rewritten(home, sid, events, stopped_title=STOPPED_TITLE)


def _trash_log(home: Any, sid: str) -> str:
    """BLOCKING: a copy of the whole log (and its references) in Iron Jarvis's
    own trash before a rewind cuts it — never deleted."""
    src = session_dir(home, sid)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    dest = Path(home) / "trash" / stamp / "hosted-rewind" / sid
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("events.jsonl", "meta.json", REFS_NAME):
            if (src / name).is_file():
                shutil.copy2(src / name, dest / name)
        return str(dest)
    except OSError:
        log.warning("could not keep a Code-view session's log before a rewind", exc_info=True)
        return ""


async def _history(svc: Any, row: Any, live: Any) -> tuple[list[dict[str, Any]], int, bool]:
    """The session's whole history as its view shows it (the log, and for a
    conversation that lived outside the view the tool's own transcript merged
    in): ``(events, dropped, merged)``."""
    if live is not None:
        await asyncio.to_thread(live.log.flush)
    events = await asyncio.to_thread(_log_events, svc.home, row.id)
    dropped = HIST._meta_dropped(session_dir(svc.home, row.id) / "meta.json")
    merged = await svc._with_transcript(row, live, events, cut=False)
    return merged, dropped, len(merged) != len(events)


# -- the checks -------------------------------------------------------------------
async def _checks(svc: Any, sid: str, *, rewind: bool) -> tuple[Any, Any]:
    from .service import Refused

    row = await svc._row(sid)
    lab = label(row.harness)
    c = caps(row.harness)
    if rewind and not c["rewind"]:
        raise Refused(NOT_OFFERED_REWIND.format(label=lab), 409, code="not_offered")
    if not rewind and not c["fork"]:
        raise Refused(NOT_OFFERED_FORK.format(label=lab), 409, code="not_offered")
    if getattr(row, "archived_at", None):
        raise Refused(ARCHIVED)
    if not row.harness_session_id:
        raise Refused(NOTHING_TO_REWIND if rewind else NOTHING_YET)
    live = svc.live.get(sid)
    if live is not None:
        if live.turn is not None and live.turn.running:
            raise Refused(REPLY_RUNS)
        if live.running and live.keeps_working(svc.clock()):
            raise Refused(HELPERS_RUN.format(label=lab))
    if row.harness == CLAUDE and await asyncio.to_thread(pending_fork, svc.home, row.id):
        raise Refused(PENDING_FIRST.format(label=lab))
    if await asyncio.to_thread(svc._in_a_terminal, row):
        raise Refused(IN_TERMINAL.format(label=lab))
    return row, live


def _ref_for(svc: Any, row: Any, uid: str) -> str:
    """BLOCKING: the tool's reference for message ``uid`` in this conversation."""
    from .service import Refused

    r = read_refs(svc.home, row.id).get(uid)
    if not r or r.get("hid") != row.harness_session_id or not r.get("ref"):
        raise Refused(NO_REF.format(label=label(row.harness)))
    return str(r["ref"])


def _claude_parent(svc: Any, row: Any, mid: str) -> tuple[bool, str]:
    """BLOCKING: ``(found, parent)`` — the chain entry before Claude Code's
    record ``mid`` ("" = it was the first)."""
    from .service import home_of

    path = HIST.transcript_source(CLAUDE, home_of(CLAUDE, store.account_record(row)), row.folder or "",
                                  row.harness_session_id)
    if path is None:
        return False, ""
    try:
        with open(path, "rb") as fh:
            for line in fh:
                if b'"uuid"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("uuid") == mid:
                    return True, str(rec.get("parentUuid") or "")
    except OSError:
        return False, ""
    return False, ""


def _pi_sent(svc: Any, row: Any) -> list[tuple[str, str]]:
    """BLOCKING: the view's messages sent to this Pi conversation, oldest first
    ``(id, text)``."""
    refs = read_refs(svc.home, row.id)
    return [(uid, str(r.get("text") or "")) for uid, r in refs.items() if r.get("hid") == row.harness_session_id]


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


async def _pi_entry(svc: Any, row: Any, driver: Any, uid: str) -> str:
    """Pi's entry id for message ``uid``: the view's sent messages matched
    against Pi's own list, newest last (refused in words when they differ)."""
    from .service import Refused

    sent = await asyncio.to_thread(_pi_sent, svc, row)
    ids = [s[0] for s in sent]
    if uid not in ids:
        raise Refused(NO_REF.format(label=label(PI)))
    got = await driver.request("get_fork_messages")
    msgs = [m for m in (got or {}).get("messages") or [] if isinstance(m, dict) and m.get("entryId")]
    if len(msgs) < len(sent):
        raise Refused(PI_LIST_DIFFERS)
    tail = msgs[len(msgs) - len(sent):]
    for (_, text), m in zip(sent, tail):
        a, b = _norm(text), _norm(str(m.get("text") or ""))
        # The stored text is CUT at 400 characters (``note_sent``; the cut
        # ends with an ellipsis). v1.544.0 (review): the old test, "at least
        # 400 characters AFTER the white space is folded", was false for any
        # cut text with a line break in it — every message with a comment —
        # and then every message of that conversation was refused.
        cut = str(text).endswith("…")
        head = a[:-1].rstrip()[:390] if cut else a
        if not (a == b or (cut and len(head) >= 40 and b.startswith(head))):
            raise Refused(PI_LIST_DIFFERS)
    return str(tail[ids.index(uid)]["entryId"])


async def _running_driver(svc: Any, row: Any, live: Any) -> Any:
    """The session's tool, started if it is not running (no model call: a
    start only opens the saved conversation)."""
    from .process import HarnessGone
    from .service import STOPPED_FIX, STOPPED_TITLE, Refused, _StoppedWhileWaiting

    live = svc._live(row)
    async with live.lock:
        try:
            await svc._ensure_running(live, row)
        except _StoppedWhileWaiting:
            # v1.512.0 (lead review): since the start re-checks, it can refuse
            # because Iron Jarvis is closing or the session was just removed.
            # That is a plain refusal here, never a server error.
            raise Refused(f"{STOPPED_TITLE}. {STOPPED_FIX}", 409) from None
    if live.driver is None:
        raise HarnessGone("the coding tool stopped")
    return live, live.driver


async def _programs_of(live: Any) -> list[Any]:
    """Review (v1.422.0 B4): what a stop of ``live`` ends that serves (a dev
    server), read before the stop so it can be said after."""
    from . import programs as PG

    if live is None or not getattr(live, "running", False) or not hasattr(live, "sid"):
        return []
    try:
        return PG.known_programs((await PG.read_many([live])).get(live.sid), live)
    except Exception:  # noqa: BLE001 — a read never stops a branch
        log.debug("could not read a Code-view session's programs", exc_info=True)
        return []


async def _keep_log_first(svc: Any, row: Any) -> None:
    """Review: the whole old log is in Iron Jarvis's trash BEFORE anything is
    changed — when it cannot be, nothing is."""
    from .service import Refused

    if not await asyncio.to_thread(_trash_log, svc.home, row.id):
        raise Refused(NOT_KEPT)


def _said(exc: BaseException) -> str:
    return clip(exc.args[0] if exc.args else type(exc).__name__, 300)


# -- Branch from here ---------------------------------------------------------------
async def fork(svc: Any, sid: str, at: str = "") -> dict[str, Any]:
    """POST …/fork: a NEW session in the same folder, on the same tool, model,
    mode (never Full access: v1.511.0, H9) and account, holding the conversation before message ``at`` (its
    words come back for the box) or all of it. The original stays as it was."""
    from .driver import ControlRefused
    from .process import HarnessGone
    from .service import Refused

    at = str(at or "").strip()
    row, live = await _checks(svc, sid, rewind=False)
    lab = label(row.harness)
    c = caps(row.harness)
    whole_only = bool(at) and not c["fork_at"]
    if whole_only:
        at = ""
    # Next leaps 23-c (review 7): the session is held BEFORE its history is
    # read, so what the branch copies is what the session holds while it is
    # held (a council's Start writes its ``council`` line under the same
    # claim: one that ended before this claim is in the read).
    live = live or svc._live(row)
    svc._claim(live, "being branched")
    notes: list[str] = [FORK_MADE]
    pending: dict[str, Any] | None = None
    first = False
    try:
        history, dropped, merged = await _history(svc, row, live)
        text, files = "", []
        if at:
            idx = _index_of(history, at)
            if idx < 0:
                raise Refused(GONE_MESSAGE, 404)
            kept = history[:idx]
            text = str(history[idx].get("text") or "")
            files = [str(f) for f in history[idx].get("files") or [] if isinstance(f, str)]
        else:
            kept = list(history)
        new_hid = ""
        if row.harness == CLAUDE:
            if at:
                mid = await asyncio.to_thread(_ref_for, svc, row, at)
                found, parent = await asyncio.to_thread(_claude_parent, svc, row, mid)
                if not found:
                    raise Refused(NOT_IN_TRANSCRIPT.format(label=lab))
                if parent:
                    new_hid = str(uuid.uuid4())
                    pending = {"from": row.harness_session_id, "at": parent, "fork": True}
                else:
                    first = True
                    notes.append(FORK_FIRST_NOTE)
            else:
                # A rewind not yet sent: the conversation on screen ends at its
                # entry, so the branch does too (Claude Code's newest leaf is
                # still the old one until the next message).
                held = await asyncio.to_thread(read_pending, svc.home, row.id)
                new_hid = str(uuid.uuid4())
                pending = {"from": row.harness_session_id, "at": str(held.get("at") or ""), "fork": True}
            if pending:
                notes.append(FORK_CLAUDE_LATER)
        else:
            live2, drv = await _running_driver(svc, row, live)
            asked = False  # a forking request went out: the process is stopped after
            ended: list[Any] = []
            try:
                if row.harness in (CODEX, PI):
                    ended = await _programs_of(live2)
                if row.harness == CODEX:
                    params: dict[str, Any] = {"threadId": row.harness_session_id, "excludeTurns": True}
                    if row.folder:
                        params["cwd"] = row.folder
                    if at:
                        params["beforeTurnId"] = await asyncio.to_thread(_ref_for, svc, row, at)
                    asked = True
                    res = await drv.request("thread/fork", params)
                    thread = (res or {}).get("thread") if isinstance(res, dict) else None
                    new_hid = str((thread or {}).get("id") or "")
                    if new_hid:
                        try:
                            await drv.request("thread/unsubscribe", {"threadId": new_hid})
                        except Exception:  # noqa: BLE001 — the fork is saved either way
                            log.debug("Codex did not unsubscribe a fork", exc_info=True)
                        # MEASURED (codex 0.157.0, two app-servers on one
                        # CODEX_HOME): even unsubscribed, the process that made
                        # the fork stays its WRITER, and the branch's own start
                        # was refused ("thread … already has an active
                        # writer"). It goes (below); the original reopens with
                        # its next message.
                elif row.harness == PI:
                    if at:
                        entry = await _pi_entry(svc, row, drv, at)
                        asked = True
                        res = await drv.request("fork", entryId=entry)
                    else:
                        asked = True
                        res = await drv.request("clone")
                    if isinstance(res, dict) and res.get("cancelled"):
                        raise Refused(PI_EXTENSION_STOPPED)
                    state = await drv.request("get_state")
                    new_hid = str((state or {}).get("sessionId") or "") if isinstance(state, dict) else ""
                    if new_hid == row.harness_session_id:
                        new_hid = ""
                    # The process now runs the NEW session: it goes (below), and
                    # the next message here starts on the original again.
                elif row.harness in (OPENCODE, ANTIGRAVITY):
                    sess_caps = getattr(drv, "session_capabilities", None)
                    if row.harness == ANTIGRAVITY and isinstance(sess_caps, dict) and "fork" not in sess_caps:
                        raise Refused(NOT_OFFERED_FORK.format(label=lab), 409, code="not_offered")
                    cwd_val = (drv.acp_cwd() if callable(getattr(drv, "acp_cwd", None)) else "") or row.folder or ""
                    drv._loading = True  # the new session's own updates are not this one's
                    try:
                        # C4-A10 (P2): Send capability-gated ACP servers on
                        # session/fork matching open(), without duplicate notices.
                        if callable(getattr(drv, "fork_mcp_servers", None)):
                            fork_servers = drv.fork_mcp_servers()
                        elif callable(getattr(drv, "acp_servers", None)):
                            agent_caps = getattr(drv, "agent_capabilities", None) or {}
                            try:
                                fork_servers = drv.acp_servers(agent_caps, emit_notices=False)
                            except TypeError:
                                fork_servers = drv.acp_servers(agent_caps)
                        else:
                            fork_servers = list(getattr(drv, "mcp_servers", []) or [])
                        # Track 3 M3.3: Re-apply current per-project plug-in
                        # switches before forking so off-toggled extensions
                        # never survive into the branched Build › Code session.
                        if fork_servers:
                            from .project_scope import filter_hosted_servers_for_session

                            fork_servers = await asyncio.to_thread(
                                filter_hosted_servers_for_session,
                                getattr(svc, "platform", None),
                                list(fork_servers),
                                folder=row.folder,
                                git_json=getattr(row, "git_json", "") or "",
                                explicit_project_id=getattr(row, "project_id", None),
                            )
                        res = await drv.request("session/fork", {
                            "sessionId": row.harness_session_id, "cwd": cwd_val,
                            "mcpServers": fork_servers,
                        })
                        new_hid = str((res or {}).get("sessionId") or "") if isinstance(res, dict) else ""
                        if new_hid:
                            try:
                                await drv.request("session/close", {"sessionId": new_hid})
                            except Exception:  # noqa: BLE001 — the fork is saved either way
                                log.debug("%s did not close a fork", lab, exc_info=True)
                    finally:
                        drv._loading = False
            except ControlRefused as exc:
                raise Refused(TOOL_REFUSED.format(label=lab, said=_said(exc))) from None
            except (TimeoutError, HarnessGone):
                raise Refused(NO_ANSWER.format(label=lab)) from None
            finally:
                if asked:
                    # Review: ALWAYS once a fork went out — Pi switched its
                    # process to the fork (a failure after it used to leave
                    # the next message going into the wrong conversation), and
                    # Codex stays the fork's writer.
                    await svc._stop_process(live2, why="branched")
                    if ended:
                        svc._said_stopped(live2, ended, why="branch")
            if not new_hid:
                raise Refused(NO_NEW_ID.format(label=lab))
        if whole_only:
            notes.append(FORK_WHOLE_ONLY.format(label=lab))
        elif at and not first:
            notes.append(FORK_AT_NOTE)
        made = await asyncio.to_thread(_make_row, svc, row, new_hid, kept, dropped, pending, at, notes)
    finally:
        live.claim = ""
    view = svc._with_live(store.view(made))
    return {"session": svc._with_root(view), "text": text, "files": files, "note": " ".join(notes),
            "from_end": not at}


def branch_consent(row: Any) -> tuple[str, list[str]]:
    """v1.511.0 (H9): what a branch of ``row`` takes without asking, and the
    plain words for what it does NOT carry — ``(mode, notes)``. Full access
    (two presses of the user's own) starts again on the tool's default; Pi's
    "load the folder's own extensions" press is asked again in the branch;
    the Iron Jarvis tools boxes ARE the conversation's and stay — said."""
    from . import jarvis_tools as JT
    from .service import default_mode, mode_label

    notes: list[str] = []
    mode = row.mode or "ask"
    if mode == "full":
        mode = default_mode(row.harness)
        notes.append(FORK_NOT_FULL.format(mode=mode_label(row.harness, mode)))
    if bool(getattr(row, "load_folder_resources", False)):
        notes.append(FORK_PI_FOLDER_ASKED)
    if any(JT.load(getattr(row, "capabilities_json", "") or "").values()):
        notes.append(FORK_KEEPS_TOOLS)
    return mode, notes


def _make_row(svc: Any, row: Any, new_hid: str, kept: list[dict[str, Any]], dropped: int,
              pending: dict[str, Any] | None, at: str, notes: list[str] | None = None) -> Any:
    """BLOCKING: the branch's row, its log (the history it holds), its
    references and (Claude Code) what its first start does. v1.511.0 (H9):
    never Full access or Pi's folder press without asking (:func:`branch_consent`);
    what changed is added to ``notes``."""
    title = clip(f"{row.title or 'Session'} (branch)", 120)
    mode, said = branch_consent(row)
    from . import session_git as SG

    made = store.create(
        svc.engine, harness=row.harness, folder=row.folder or "", title=title,
        account=row.account or "", account_json=row.account_json or "", model=row.model or "",
        effort=row.effort or "", mode=mode, harness_session_id=new_hid,
        no_folder=bool(getattr(row, "no_folder", False)),
        capabilities_json=getattr(row, "capabilities_json", "") or "",
        load_folder_resources=False,
        # 22-b review: a branch of a session on its own branch works in the
        # same copy, ON THAT BRANCH: it carries the same facts (listed under
        # the folder picked, the main folder's environment, and that copy is
        # never discarded or deleted under it, ``session_git.others_in_copy``).
        git_json=SG.shared_json(row),
    )
    if notes is not None:
        notes.extend(said)
    _write_events(svc.home, made.id, [_stripped(e) for e in kept], dropped)
    if new_hid:
        ids = {e.get("at") for e in kept if e.get("type") == "user" and e.get("at")}
        with _LOCK:
            refs = {uid: {**r, "hid": new_hid} for uid, r in read_refs(svc.home, row.id).items()
                    if uid in ids and r.get("hid") == row.harness_session_id}
            _write_refs(svc.home, made.id, refs)
    write_pending(svc.home, made.id, pending)
    when = rewound_at(svc.home, row.id)
    if when:
        # Review: the branch's tool file may hold what the original's rewind
        # dropped (a Codex fork copies its rollout): never merged in either.
        note_rewound(svc.home, made.id, when)
    # v1.545.0 (review): a session that switched tools — the branch stays in
    # its account group, and a hand-off its (forked) conversation never heard
    # waits for the branch's first message too.
    from . import tool_switch as TS

    TS.carry_to_branch(svc.home, row.id, made.id, str(row.harness), str(at or ""))
    return made


def _stripped(ev: dict[str, Any]) -> dict[str, Any]:
    """An event as a new log holds it: a turn's id and the log's own ``seq``
    belong to the session they were written in. Next leaps 23-c (review 6):
    a council's line becomes a notice saying its card stays with the
    original session (``council_hosts.branched_line``): its host serves
    that session, so the card is never read here."""
    if ev.get("type") == "council":
        from ..harness.council_hosts import branched_line

        return branched_line(ev)
    if ev.get("type") == "pictures":
        # 27-c (R5.18): a reply's pictures stay with the session they were
        # taken in; the copy keeps the mark and says where they are.
        from ..harness.evidence_tools import branched_event

        return branched_event(ev)
    return {k: v for k, v in ev.items() if k != "seq"}


# -- the folder's files (v1.543.0) ------------------------------------------------
async def _run(lock: Any, fn: Any, folder: str = "") -> Any:
    """``fn()`` in a worker thread, under the locks the route gave
    (``lock(fn, folder)``: the session's git lock, and one for the FOLDER so
    two sessions in one folder never write it at once)."""
    if lock is None:
        return await asyncio.to_thread(fn)
    return await asyncio.to_thread(lock, fn, folder)


def _still_free(svc: Any, row: Any) -> None:
    """BLOCKING, called INSIDE the locks, right before the folder is written:
    the wait for a lock can be long, and a reply may have started meanwhile
    (review: the who-may-write check ran only before the wait)."""
    from . import checkpoints as CK

    live = svc.live.get(row.id)
    if live is not None and live.turn is not None and live.turn.running:
        raise CK.RestoreRefused(REPLY_RUNS)
    if _same_folder_running(svc, row):
        raise CK.RestoreRefused(OTHER_SESSION)


def _need_expect(expect: str) -> str:
    """The preview's id is REQUIRED for a press that writes the folder: it is
    what proves the user saw this very list (review: it was optional, so the
    "folder changed since you read it" check could be skipped)."""
    from .service import Refused

    text = str(expect or "").strip()
    if not text:
        raise Refused(READ_FIRST, 400)
    return text


def _same_folder_running(svc: Any, row: Any) -> bool:
    """BLOCKING: another Code-view session has a reply running in this folder
    (or in a folder inside it, or one that holds it)."""
    mine = os.path.normcase(os.path.abspath(str(row.folder or "")))
    if not mine:
        return False
    for sid, other in list(svc.live.items()):
        if sid == row.id or other.turn is None or not other.turn.running:
            continue
        try:
            r2 = store.get(svc.engine, sid)
        except Exception:  # noqa: BLE001
            continue
        theirs = os.path.normcase(os.path.abspath(str(getattr(r2, "folder", "") or ""))) if r2 else ""
        if theirs and (theirs == mine or theirs.startswith(mine + os.sep) or mine.startswith(theirs + os.sep)):
            return True
    return False


def files_busy_words(svc: Any, row: Any, live: Any) -> str:
    """THE FOLDER'S ONE BUSY RULE, in words ("" = nothing Iron Jarvis knows
    of is writing in this folder now): the states the Changes pane's Revert
    waits for, and a reply of another session here. BLOCKING (a few reads):
    :func:`_files_free` runs it off the loop; next leaps 23-c's Keep of a
    council runs it inside its locks, in its own worker thread
    (``council_hosts.keep_refusal``), so the check and the write it guards
    are one step."""
    from . import handoff as H

    lab = label(row.harness)
    if getattr(row, "archived_at", None):
        return ARCHIVED
    now = svc.clock()
    if live is not None:
        if live.turn is not None and live.turn.running:
            return REPLY_RUNS
        if live.running and live.keeps_working(now):
            return HELPERS_RUN.format(label=lab)
        replying = getattr(live, "replying_alone", None)
        helping = getattr(live, "helpers_working", None)
        if (getattr(live, "working_alone", False) or (callable(replying) and replying(now))
                or (callable(helping) and helping(now))):
            return TOOL_BUSY_FILES.format(label=lab)
    helpers = H._helper_rows(svc, row.id)
    if any(H._running(svc, h.id) for h in helpers):
        return HELPER_BUSY_FILES
    if svc._in_a_terminal(row):
        return IN_TERMINAL.format(label=lab)
    if _same_folder_running(svc, row):
        return OTHER_SESSION
    return ""


async def _files_free(svc: Any, row: Any, live: Any) -> None:
    """Refuse, in words, while anything Iron Jarvis knows of is still writing
    in this folder (:func:`files_busy_words`, off the loop)."""
    from .service import Refused

    words = await asyncio.to_thread(files_busy_words, svc, row, live)
    if words:
        raise Refused(words)


def _as_refused(r: Any) -> Any:
    from .service import Refused

    out = Refused(r.sentence, r.status)
    out.problems = list(getattr(r, "problems", []) or [])  # type: ignore[attr-defined]
    return out


def _turn_of(history: list[dict[str, Any]], to: str) -> tuple[int, str]:
    from .service import Refused

    idx = _index_of(history, to)
    if idx < 0:
        raise Refused(GONE_MESSAGE, 404)
    return idx, str(history[idx].get("turn") or "")


def _say(svc: Any, row: Any, text: str) -> None:
    """The session's own conversation says what happened to the folder (the
    log only queues the line). Never fails the action."""
    from .events import make

    try:
        svc._emit(svc._live(row), make("notice", text=text))
    except Exception:  # noqa: BLE001 — the files are already where they are
        log.warning("could not say a rewind's file changes in a Code-view session", exc_info=True)


def _restored(got: dict[str, Any]) -> dict[str, Any]:
    return {"back": int(got.get("back") or 0), "moved": int(got.get("moved") or 0),
            "replaced": int(got.get("replaced") or 0),
            "trash": str(got.get("trash") or ""), "words": str(got.get("words") or "")}


async def preview(svc: Any, sid: str, to: str, *, lock: Any = None) -> dict[str, Any]:
    """GET …/rewind/preview: what "put the files back to before this message"
    would do — reads only. ``id`` is sent back with the press (a folder that
    changed meanwhile is then refused); ``blocked`` is why it cannot be done
    right now ("" when it can); ``conversation`` says whether this tool can
    rewind the conversation from this message too."""
    from . import checkpoints as CK
    from .service import Refused

    to = str(to or "").strip()
    if not to:
        raise Refused("Name the message to rewind to.", 400)
    row = await svc._row(sid)
    live = svc.live.get(sid)
    history, _dropped, _merged = await _history(svc, row, live)
    _idx, turn = _turn_of(history, to)
    try:
        made = await _run(lock, lambda: CK.plan(svc.home, row.id, row, turn), str(row.folder or ""))
    except CK.RestoreRefused as r:
        raise _as_refused(r) from None
    out = CK.public(made)
    blocked = ""
    try:
        await _files_free(svc, row, live)
    except Refused as r:
        blocked = r.sentence
    block = await asyncio.to_thread(view_block, svc.home, row)
    out.update(to=to, blocked=blocked, conversation=bool(block.get("rewind") and to in block.get("at", [])),
               label=label(row.harness))
    return out


async def rewind_files(svc: Any, sid: str, to: str, expect: str = "", *, lock: Any = None) -> dict[str, Any]:
    """POST …/rewind/files: the folder's files go back as they were when
    message ``to`` started; the conversation is NOT changed (the way for a
    tool with no conversation rewind, and a choice for the others)."""
    from . import checkpoints as CK
    from .service import Refused

    to = str(to or "").strip()
    if not to:
        raise Refused("Name the message to rewind to.", 400)
    expect = _need_expect(expect)
    row = await svc._row(sid)
    live = svc.live.get(sid)
    await _files_free(svc, row, live)
    history, _dropped, _merged = await _history(svc, row, live)
    idx, turn = _turn_of(history, to)
    live = live or svc._live(row)
    svc._claim(live, CLAIM_REWIND)
    try:
        def act() -> dict[str, Any]:
            _still_free(svc, row)
            return CK.restore(svc.home, row.id, row, turn, expect=expect)

        got = await _run(lock, act, str(row.folder or ""))
    except CK.RestoreRefused as r:
        raise _as_refused(r) from None
    finally:
        live.claim = ""
    # Next leaps 28-a: the files of this message and every later one went
    # back, so their work was thrown away (Undo rewind takes it back). Off
    # the loop; never fails the rewind.
    from ..harness import scoreboard as _SB

    gone = [str(e.get("turn") or "") for e in history[idx:] if e.get("type") == "user"]
    with contextlib.suppress(Exception):
        await asyncio.to_thread(_SB.rewound, svc.engine, row.id, gone, undo_key=str(got.get("before") or ""))
    note = f"{got['words']} {FILES_ONLY_NOTE.format(label=label(row.harness))}"
    _say(svc, row, FILES_NOTICE.format(words=note))
    return {"ok": True, "note": note, "restored": _restored(got),
            "branch": await asyncio.to_thread(view_block, svc.home, row)}


async def undo_files(svc: Any, sid: str, *, lock: Any = None) -> dict[str, Any]:
    """POST …/rewind/undo: the newest rewind's FILE changes are undone (the
    folder goes back to how it was just before it). Only until the next
    message; the conversation is not changed."""
    from . import checkpoints as CK

    row = await svc._row(sid)
    live = svc.live.get(sid)
    await _files_free(svc, row, live)
    live = live or svc._live(row)
    svc._claim(live, CLAIM_REWIND)
    undone = ""
    try:
        def act() -> dict[str, Any]:
            nonlocal undone
            _still_free(svc, row)
            # The rewind this undo takes back (``checkpoints.undo`` reads the
            # same row, inside the same locks).
            entry, _late = CK.undo_row(svc.home, row.id)
            got = CK.undo(svc.home, row.id, row)
            undone = str((entry or {}).get("at") or "")
            return got

        got = await _run(lock, act, str(row.folder or ""))
    except CK.RestoreRefused as r:
        raise _as_refused(r) from None
    finally:
        live.claim = ""
    # Next leaps 28-a: that rewind's files are back, so the work it threw away
    # is not decided again (off the loop; never fails the undo).
    from ..harness import scoreboard as _SB

    with contextlib.suppress(Exception):
        await asyncio.to_thread(_SB.unrewound, svc.engine, row.id, undone)
    _say(svc, row, UNDO_NOTICE.format(words=got["words"]))
    return {"ok": True, "note": got["words"], "restored": _restored(got),
            "branch": await asyncio.to_thread(view_block, svc.home, row)}


# -- Rewind to here ------------------------------------------------------------
async def rewind(svc: Any, sid: str, to: str, *, files: bool = False, expect: str = "",
                 lock: Any = None) -> dict[str, Any]:
    """POST …/rewind: the conversation drops message ``to`` and everything
    after it, through the tool's own way. Its words come back for the box.

    v1.543.0, ``files=True``: the folder's files go back too, as they were
    when that message started (``checkpoints.restore``; *expect* is the
    preview's ``id``). The files go FIRST, right before the tool is asked —
    a refusal there leaves the conversation alone — and when the tool's step
    then fails they are returned to how they were. Without ``files`` nothing
    in the folder is touched."""
    from . import checkpoints as CK
    from .driver import ControlRefused
    from .process import HarnessGone
    from .service import Refused

    to = str(to or "").strip()
    if not to:
        raise Refused("Name the message to rewind to.", 400)
    with_files = bool(files)  # (``files`` below is the message's own attachments)
    if with_files:
        expect = _need_expect(expect)
    row, live = await _checks(svc, sid, rewind=True)
    lab = label(row.harness)
    if with_files:
        await _files_free(svc, row, live)
    restored: dict[str, Any] | None = None

    async def files_step() -> None:
        """The folder's files, right before the tool's own (lasting) step."""
        nonlocal restored
        if not with_files:
            return
        try:
            def act() -> dict[str, Any]:
                if _same_folder_running(svc, row):
                    raise CK.RestoreRefused(OTHER_SESSION)
                return CK.restore(svc.home, row.id, row, turn_id, expect=str(expect))

            restored = await _run(lock, act, str(row.folder or ""))
        except CK.RestoreRefused as r:
            raise _as_refused(r) from None

    # Next leaps 23-c (review 7): the session is held BEFORE its history is
    # read, and the cut below writes what that one read holds — so the read
    # and the cut are one step under this claim. A council's Start writes its
    # ``council`` line under the same claim (and Keep lands under it): one
    # that ended before this claim is in the read, and none starts or lands
    # until the claim is let go.
    live = live or svc._live(row)
    svc._claim(live, CLAIM_REWIND)
    notes = [REWIND_DONE]
    ended: list[Any] = []
    try:
        history, dropped, merged = await _history(svc, row, live)
        idx = _index_of(history, to)
        if idx < 0:
            raise Refused(GONE_MESSAGE, 404)
        turn_id = str(history[idx].get("turn") or "")
        from ..harness.code_comments import from_event as _comments_from

        noted = _comments_from(history[idx].get("comments"))
        if with_files and not turn_id:
            raise Refused(CK.NO_CHECKPOINT)
        kept = history[:idx]
        text = str(history[idx].get("text") or "")
        files = [str(f) for f in history[idx].get("files") or [] if isinstance(f, str)]
        # Next leaps 23-c (review 6): a council's line in the part that goes
        # is the only place its card is drawn from — refused, before anything
        # changes, while that council works, keeps or discards, or its
        # attempts are still in their folders (read from the history read
        # above, with the session held).
        from ..harness import council_hosts as _CH

        held = await _CH.rewind_refusal(svc.platform, row.id, history[idx:])
        if held:
            raise Refused(held)
        new_hid = row.harness_session_id
        pending: dict[str, Any] | None = None
        if row.harness == CLAUDE:
            mid = await asyncio.to_thread(_ref_for, svc, row, to)
            found, parent = await asyncio.to_thread(_claude_parent, svc, row, mid)
            if not found:
                raise Refused(NOT_IN_TRANSCRIPT.format(label=lab))
            # Review: the old log is kept BEFORE anything changes.
            await _keep_log_first(svc, row)
            await files_step()
            if live.running:
                ended = await _programs_of(live)
                await svc._stop_process(live, why="rewound")
            if parent:
                pending = {"from": "", "at": parent, "fork": False}
                notes.append(REWIND_CLAUDE_LATER)
            else:
                new_hid = ""
                notes.append(REWIND_FIRST)
        else:
            live2, drv = await _running_driver(svc, row, live)
            ended = await _programs_of(live2)
            asked = False  # a request that changes the conversation went out
            try:
                if row.harness == CODEX:
                    turn = await asyncio.to_thread(_ref_for, svc, row, to)
                    # Review: the old log is kept BEFORE the tool drops anything.
                    await _keep_log_first(svc, row)
                    await files_step()
                    asked = True
                    await drv.request("thread/revert", {"threadId": row.harness_session_id, "beforeTurnId": turn})
                    notes.append(REWIND_CODEX_KEPT)
                elif row.harness == PI:
                    entry = await _pi_entry(svc, row, drv, to)
                    await _keep_log_first(svc, row)
                    await files_step()
                    asked = True
                    res = await drv.request("fork", entryId=entry)
                    if isinstance(res, dict) and res.get("cancelled"):
                        raise Refused(PI_EXTENSION_STOPPED)
                    state = await drv.request("get_state")
                    got = str((state or {}).get("sessionId") or "") if isinstance(state, dict) else ""
                    if not got or got == row.harness_session_id:
                        raise Refused(NO_NEW_ID.format(label=lab))
                    new_hid = got
                    notes.append(REWIND_PI_KEPT)
            except ControlRefused as exc:
                raise Refused(TOOL_REFUSED.format(label=lab, said=_said(exc))) from None
            except (TimeoutError, HarnessGone):
                raise Refused(NO_ANSWER.format(label=lab)) from None
            finally:
                # Review: ALWAYS once it acted — Pi switched to its fork even
                # when reading the new id failed afterwards.
                if asked:
                    await svc._stop_process(live2, why="rewound")
                else:
                    ended = []
        notes.append(str(restored["words"]) if restored is not None else FILES_SAME)
        await asyncio.to_thread(_cut_log, svc, row, live, kept, dropped, merged, new_hid, pending)
        if new_hid != row.harness_session_id:
            await asyncio.to_thread(store.update, svc.engine, row.id, harness_session_id=new_hid)
        # v1.543.0: the dropped messages' checkpoints go with them.
        turns = {str(e.get("turn") or "") for e in kept if e.get("type") == "user"}
        await asyncio.to_thread(CK.forget_turns, svc.home, row.id, str(row.folder or ""), turns)
        # v1.545.0: a tool that was parked AFTER this message still remembers
        # what the rewind took away: its parked conversation is let go. And
        # when this message carried the tool's own hand-off, that waits again.
        from . import tool_switch as TS

        await asyncio.to_thread(TS.after_rewind, svc.home, row.id, str(row.harness), str(to or ""))
        if restored is not None:
            # Next leaps 28-a: the files went back too, so the rewound
            # messages' work was thrown away (a rewind of the conversation
            # alone leaves the work in the folder: still not decided).
            from ..harness import scoreboard as _SB

            gone = [str(e.get("turn") or "") for e in history[idx:] if e.get("type") == "user"]
            with contextlib.suppress(Exception):
                await asyncio.to_thread(_SB.rewound, svc.engine, row.id, gone,
                                        undo_key=str(restored.get("before") or ""))
    except Exception as exc:
        if restored is None:
            raise
        # v1.543.0: the files went back and the conversation did not follow:
        # the folder is returned to how it was just before, and that is said.
        try:
            await _run(lock, lambda: CK.undo(svc.home, row.id, row), str(row.folder or ""))
            said = FILES_BACK_AGAIN
        except Exception:  # noqa: BLE001 — said, and Undo rewind stays offered
            log.warning("could not return a folder's files after a failed rewind", exc_info=True)
            said = FILES_NOT_BACK_AGAIN
        if isinstance(exc, Refused):
            raise Refused(f"{exc.sentence} {said}", exc.status, code=getattr(exc, "code", "")) from None
        raise Refused(said, 500) from exc
    finally:
        live.claim = ""
    # A fresh LiveSession (its log read again) for the cut log.
    svc.live.pop(row.id, None)
    made = await asyncio.to_thread(store.get, svc.engine, row.id)
    if ended:
        # Review (the v1.422.0 B4 rule): a stop that ended programs the tool
        # served is said, in the conversation as it now is.
        svc._said_stopped(svc._live(made), ended, why="rewind")
    if restored is not None:
        _say(svc, made, FILES_NOTICE.format(words=restored["words"]))
    view = svc._with_live(store.view(made))
    out = {"session": svc._with_root(view), "text": text, "files": files, "note": " ".join(notes)}
    if noted:
        out["comments"] = noted  # v1.544.0: back to the box with the words
    if restored is not None:
        out["restored"] = _restored(restored)
    return out


def _cut_log(svc: Any, row: Any, live: Any, kept: list[dict[str, Any]], dropped: int, merged: bool,
             new_hid: str, pending: dict[str, Any] | None) -> None:
    """BLOCKING: the session's log is ``kept`` (the old one in the trash
    first); its references keep only kept messages; a transcript that was
    merged is no longer (``kept`` holds it already)."""
    try:
        live.log.close()
    except Exception:  # noqa: BLE001
        log.debug("could not close a Code-view session's log", exc_info=True)
    # (The whole old log went to the trash first: _keep_log_first.)
    _write_events(svc.home, row.id, list(kept), dropped)
    note_rewound(svc.home, row.id)
    ids = {e.get("at") for e in kept if e.get("type") == "user" and e.get("at")}
    with _LOCK:
        refs = {uid: ({**r, "hid": new_hid} if r.get("hid") == row.harness_session_id else r)
                for uid, r in read_refs(svc.home, row.id).items() if uid in ids}
        _write_refs(svc.home, row.id, refs)
    write_pending(svc.home, row.id, pending)
    # ``kept`` holds the merged transcript already, and the tool's own file
    # may still hold what was rewound away (Claude Code keeps the old branch
    # until the next message): it is not merged in again.
    try:
        (session_dir(svc.home, row.id) / "outside.json").unlink()
    except OSError:
        pass
