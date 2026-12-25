"""Google Antigravity in the Code view (v1.439.0): ``agy acp`` — the Agent
Client Protocol (the JSON-RPC core OpenCode and Grok speak, :mod:`hosted.acp`)
— with ALL of Antigravity's own tools, skills, MCP servers and settings on.
The same Antigravity the user runs in a terminal; Iron Jarvis only starts it,
draws what it does, relays messages and turns every question Antigravity asks
into a card.

NOT AN IRON JARVIS PROVIDER: Antigravity is no row of
``providers/subscription_clis.py`` — it is no model provider Iron Jarvis calls
and no Iron-Proxy vendor (Iron-Proxy holds no Antigravity accounts). It signs
in by ITSELF (its own Google sign-in, ``agy`` in a terminal), like Pi and
OpenCode; an account named at create is refused in words.

MEASURED on this PC (agy 1.5.2, Google's own signed release, run only from a
scratch folder with a scratch ``USERPROFILE``/``HOME``, ``--disable-telemetry``,
every model call answered by a LOCAL stand-in Gemini API —
``GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:<port>`` — so nothing reached
Google and no sign-in was used; masked recordings in
``tests/fixtures/build_app_v1439``):

* ``agy acp [--dangerously-skip-permissions] [--log-file F]
  [--disable-telemetry]``: newline JSON-RPC on stdio, the folder is the
  process's working folder. With ``--log-file`` its own log goes THERE (none
  is written under ``~/.gemini/antigravity-cli/log``) — Iron Jarvis gives each
  session ``<home>/hosted/<sid>/agy-acp.log`` and reads a failure's reason from
  it (:func:`log_reason`).
* ``initialize`` answers ``agentCapabilities`` {loadSession,
  promptCapabilities {image: true}, sessionCapabilities {resume, close, load,
  list}} (no ``mcpCapabilities``: Iron Jarvis's own tools are not taken, said
  once) and ``authMethods`` (oauth-personal, oauth-business, gemini-api-key,
  agent-platform).
* SIGN-IN: at start the server tries a SILENT sign-in with the method it
  last used (its log: "Silent sign-in failed; session requests fail with
  auth_required until the client signs in"). With none ``session/new``
  answers ``{code: -32000, message: "Authentication required"}`` — said as
  "Antigravity isn't signed in": run ``agy`` in a terminal and sign in there.
  Even an API key in the environment (``GEMINI_API_KEY``) is not used until a
  client calls ``authenticate {methodId: "gemini-api-key"}`` — and Antigravity
  then KEEPS that choice (``cache/acp-auth-state.json``
  ``{"methodId": "gemini-api-key"}``, measured) for every later start. So Iron
  Jarvis NEVER calls ``authenticate``: choosing a sign-in method is the user's,
  in Antigravity's own screen.
* ``session/new`` {cwd, mcpServers} answers ``sessionId`` (a UUID),
  ``models`` {availableModels [{modelId "<base>-<level>"}], currentModelId},
  ``modes`` (default / accept-edits / plan) and ``configOptions`` [model
  (select of BASE ids), thought_level (select — PER MODEL: 3.1 Pro low/high,
  3.8 Flash low/medium/high), mode]. ``session/set_config_option {configId,
  value}`` answers ``{configOptions}`` (+ a ``config_option_update``) — a new
  model brings ITS levels. ``session/set_mode`` answers ``{}``; the mode
  applies from the next prompt (``current_mode_update`` comes with it).
  Reopened, a session is back on Antigravity's default model (measured on
  load and resume): Iron Jarvis sets the session's own model again.
* PERMISSIONS: a command asks ``session/request_permission`` with ONLY
  ``allow`` (allow_once) / ``deny`` (reject_once) — no "for this session"
  answer, so every card is Allow once / Deny. In Antigravity's default mode
  with no settings of the user's, ``write_file`` / ``edit_file`` ran WITHOUT a
  card, inside and outside the folder; only the user's own
  ``toolPermission: "strict"`` (Antigravity's settings) makes a write ask.
  Iron Jarvis never writes that file. Plan mode is NOT read-only (under strict
  it asked before a write and wrote after Allow).
* QUESTIONS: the model's ``ask_question`` arrives as ``elicitation/create``
  {mode: form, requestedSchema {properties {q1: {title, oneOf [{const,
  title}]}, q1_other: {title: "Other"}}}}; answered ``{action: "accept",
  content: {q1: "<const>"}}`` (the model read "A1: Red"), a typed answer as
  ``q1_other``, Skip as ``{action: "decline"}``. v1.441.0 (review A2): a
  MULTI-select question (``is_multi_select``) is ``{q1: {type: "array",
  items: {anyOf [{const, title}]}}}`` — answered with a LIST of consts
  (MEASURED on agy 1.5.2 with the stand-in model: ``{q1: ["1", "3"],
  q1_other: "Purple"}`` reached the model as "A1: Blue, Green, Purple"). A
  form with no ``qN`` field is declined and SAID (review A3). LEFT UNANSWERED (an error)
  Antigravity prints the question as text and ENDS the turn — so it is always
  answered (Stop answers decline).
* NOTES WHILE IT WORKS (differs from OpenCode): a second ``session/prompt``
  during a run makes the FIRST prompt answer ``{stopReason: end_turn}`` AT
  ONCE (no usage) while the turn goes on; only the LATEST prompt's answer
  ends the turn (with its usage). The note is read when Antigravity echoes it
  (``user_message_chunk``). v1.441.0 (review A1): while its running prompt
  waits on a card or a question, a second ``session/prompt`` is REFUSED
  (measured: "the running prompt is waiting for a permission or question
  answer") — so a note is refused in words before it is sent, and a note's
  prompt Antigravity refuses anyway never fails the reply: the turn goes on
  under the prompt before it and the note goes back to the box. ``session/cancel`` (a notification) makes the
  running prompt answer ``cancelled`` at once.
* FAILURES ARE TEXT: a failed model call is an ``agent_message_chunk``
  "\\n⚠ Agent execution terminated due to error.\\n" and then ``end_turn`` —
  drawn as a FAILED reply naming Antigravity, the reason read from the last
  error line of the session's own log (masked). A retry is
  "\\n⚠ API error (attempt N): …" — a notice, never reply text.
* The prompt's answer carries ``usage`` {inputTokens, outputTokens,
  cachedReadTokens, …} — no cost, no window. ``session_info_update {title}``
  names the conversation (used for a session that has no title).
* SAVED SESSIONS: ``~/.gemini/antigravity-cli/conversation_summaries.db``
  (SQLite, read here read-only): ``conversation_summaries`` (conversation_id,
  title, preview, last_modified_time, workspace_uris — a JSON list of
  ``file:///C:/...`` URIs —, nesting_depth: 0 = a top-level conversation).
  ``session/resume`` reopens one WITHOUT replay (``session/load`` replays it
  as updates first, hidden here). A terminal reopens one with
  ``agy --conversation <id>``.

v1.447.0, RE-MEASURED on agy 1.5.3 (2026-11-07, the same scratch way —
scratch ``USERPROFILE``/``HOME``, a saved ``gemini-api-key`` method and a fake
key, every model call to the local stand-in; recordings in
``tests/fixtures/build_app_v14470``). Everything above still holds (the
v1.439.0 pins and the opt-in live test pass against 1.5.3). New:

* SIGN-IN THROUGH ``agy`` IS ENOUGH FOR ACP: with NO saved ACP method
  (``cache/acp-auth-state.json`` absent — the user's own install has none)
  the ACP server's silent sign-in logged "ChainedAuth: authenticated via
  keyring" — the token Windows' Credential Store holds for the account that
  signed in with ``agy`` (the CLI's own log says the same line) — and
  ``session/new`` answered. A saved method wins (with ``gemini-api-key``
  saved it logged "authenticated via gemini_api_key"). ``agy acp --login``
  is Google's paste-a-code sign-in for editors with no browser (its 1.5.0
  changelog: "for editors connected over SSH or without a browser"), so the
  Sign in press keeps opening ``agy`` (the browser sign-in) in a terminal.
* IRON JARVIS'S TOOLS: ``initialize`` names ``mcpCapabilities: {http: true}``
  ONLY when started with ``--process-per-session`` (each session served by
  its own worker). Started so, with Iron Jarvis's HTTP server in
  ``session/new``'s ``mcpServers``, it called the server with the bearer
  header (``server/discover`` — refused "Method not found" and it went on —,
  ``initialize``, ``notifications/initialized``, ``tools/list``, ``DELETE`` at
  the end), declared ``mcp_iron-jarvis-code_<tool>`` to the model, ran a
  ``tools/call`` (the model must send its ``toolSummary`` argument) and the
  result reached the model. So a session with a served box ticked starts with
  the flag (:data:`PER_SESSION_FLAG`), and only such a start may say "takes
  none" (``jarvis_tools.note_takes``). A plain 1.5.3 start ALSO took the
  server although it did not say so — never relied on.
* The user's own agents: ``agy agents`` and ``--agent`` (see
  :mod:`hosted.antigravity_agents`): ``agent:<name>`` modes, the agent fixed
  when the conversation is opened.
* ``--sandbox`` ("terminal restrictions") is not offered: Build › Code has no
  sandbox choice for any tool. ``--add-dir`` likewise.

RE-MEASURED on agy 1.6.1 (2026-12-20, same isolated scratch setup + local
stand-in Gemini API):

* ``initialize`` now advertises ``mcpCapabilities: {http: true}`` even without
  ``--process-per-session``, plus ``sessionCapabilities.fork: {}`` and
  ``sessionCapabilities.close: {}``. ``session/fork`` creates a persisted
  conversation carrying prior history, and ``session/close`` closes the fork
  handle cleanly.
* ``session/update`` now emits standard ACP ``usage_update`` (``used`` /
  ``size``, e.g. 127 / 1,048,576) — fed into ``hosted.seen.acp_context`` so
  the Context meter and Session tab show live context window fill.
* Live prompts NO LONGER echo ``user_message_chunk`` (matching the ACP spec):
  a steer note is now marked read when its prompt (or a superseded note prompt)
  completes cleanly without cancellation/refusal (while keeping echo detection
  for older 1.5.x servers).
* ``session/cancel`` with a pending ``session/request_permission`` accepts the
  ACP-standard ``{outcome: {outcome: "cancelled"}}`` response and completes
  with ``stopReason: "cancelled"``.
* ``/compact`` works cleanly over ``session/prompt`` (returns ``end_turn`` +
  ``usage_update``).
* ``update_steps`` tool calls carry ``args.steps`` without emitting a separate
  ACP ``plan`` notification — normalized into Iron Jarvis's live ``plan`` card.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import words as W
from .acp import AcpDriver, _config, _values, tool_kind as _acp_tool_kind
from .driver import Ask, AskRefused, ControlRefused, new_ask_id
from .events import (
    clip,
    make,
    one_line,
)

log = logging.getLogger(__name__)

HARNESS = "antigravity"
LABEL = "Antigravity"
#: The program (``agy.exe``; Google's installer puts it in
#: ``%LOCALAPPDATA%\agy\bin``).
PROGRAM = "agy"

#: Antigravity's own mode, shown as "Antigravity's own rules".
OWN = "own"
#: preset -> Antigravity's ACP mode id (``session/set_mode``). Full access is
#: its default mode on a process started with ``--dangerously-skip-permissions``.
MODES: dict[str, str] = {OWN: "default", "edits": "accept-edits", "plan": "plan", "full": "default"}
#: Full preset map including ``auto`` (enabled dynamically when the running
#: ``agy acp`` advertises ``auto`` in ``modes.availableModes`` or
#: ``configOptions[id="mode"]``).
_ALL_MODES: dict[str, str] = {**MODES, "auto": "auto"}
#: Flipped True when a running ``agy acp`` advertises ``auto``.
AUTO_AVAILABLE: bool = False
#: Reverse map for ACP ``current_mode_update`` notifications.
MODES_BY_ACP: dict[str, str] = {"default": OWN, "accept-edits": "edits", "plan": "plan", "auto": "auto"}
MODE_LABELS: dict[str, str] = {OWN: "Antigravity's own rules"}
MODE_ABOUT: dict[str, str] = {
    OWN: ("Asks before it runs a command. File changes follow your own Antigravity permission settings — "
          "by default it changes files without asking, inside and outside the folder."),
    "edits": "Changes files in the folder without asking; asks before it runs a command.",
    "plan": "Researches and plans first before making changes; follow-up edits still follow your Antigravity settings.",
    "auto": "Antigravity's own Auto review: lets routine commands and edits run and asks when a step needs review.",
    "full": "Runs everything without asking.",
}
HIDDEN_MODES: dict[str, str] = {
    "ask": ("Antigravity asks before every file change only when your own Antigravity settings say "
            "toolPermission \"strict\" — Iron Jarvis never changes Antigravity's settings."),
    "auto": ("Antigravity's auto mode is only offered when your installed Antigravity version and platform "
             "advertise it over its agent protocol."),
}
#: Session/task-scoped permission option ids Antigravity may offer in memory
#: for this session only — NEVER persistent ``allow_always`` rules that write
#: to ``~/.gemini/antigravity-cli/settings.json``.
SESSION_SCOPED_OPTIONS: tuple[str, ...] = ("allow_conversation", "allow_task")


def available_modes() -> dict[str, str]:
    """Modes offered by Antigravity right now: includes ``auto`` whenever a
    running ``agy acp`` advertised it."""
    return dict(_ALL_MODES) if AUTO_AVAILABLE else dict(MODES)


def hidden_modes() -> dict[str, str]:
    """Modes currently hidden for Antigravity, with plain-English reasons."""
    if AUTO_AVAILABLE:
        return {k: v for k, v in HIDDEN_MODES.items() if k != "auto"}
    return dict(HIDDEN_MODES)


def _advertised_modes_from(modes_obj: Any, config: Any) -> set[str]:
    """Extract ACP mode ids advertised by ``session/new`` ``modes`` or
    ``configOptions[id="mode"]``."""
    found: set[str] = set()
    if isinstance(modes_obj, dict):
        for entry in modes_obj.get("availableModes") or []:
            if isinstance(entry, dict):
                mid = str(entry.get("id") or entry.get("modeId") or "").strip()
                if mid:
                    found.add(mid)
    mode_cfg = _config(config, "mode")
    for val in _values(mode_cfg):
        if val.strip():
            found.add(val.strip())
    return found


def _auto_review_reason(p: dict[str, Any]) -> str:
    """Extract an optional ``autoReview`` escalation reason from an Antigravity
    permission request, masked before clipping."""
    from ..detections.redact import mask

    tc = p.get("toolCall") if isinstance(p.get("toolCall"), dict) else {}
    sources = (
        p.get("autoReview"),
        p.get("auto_review"),
        (p.get("_meta") or {}).get("autoReview") if isinstance(p.get("_meta"), dict) else None,
        (p.get("_meta") or {}).get("auto_review") if isinstance(p.get("_meta"), dict) else None,
        tc.get("autoReview"),
        (tc.get("_meta") or {}).get("autoReview") if isinstance(tc.get("_meta"), dict) else None,
    )
    for src in sources:
        if isinstance(src, str) and src.strip():
            return clip(one_line(mask(src), 300), 300)
        if isinstance(src, dict):
            for key in ("reason", "explanation", "message", "summary"):
                val = src.get(key)
                if isinstance(val, str) and val.strip():
                    return clip(one_line(mask(val), 300), 300)
    return ""
#: Full access: started with this flag (a new process before the next message).
FULL_FLAG = "--dangerously-skip-permissions"
#: v1.447.0: the flag under which agy 1.5.3 SAYS it takes an HTTP MCP server
#: (``mcpCapabilities.http``, measured) — given only when Iron Jarvis hands it
#: its own tools.
PER_SESSION_FLAG = "--process-per-session"

#: Thinking levels, low to high (Antigravity names them per model).
EFFORTS: tuple[str, ...] = ("minimal", "low", "medium", "high", "xhigh", "max")
MAX_MODELS = 200

#: The per-session log Antigravity writes (``--log-file``).
LOG_NAME = "agy-acp.log"
#: A log is read from its end, at most this many bytes.
LOG_TAIL_BYTES = 256 * 1024
#: Before each start, a log past this size keeps only its last
#: :data:`LOG_TAIL_BYTES` (v1.439.0: it lives in the state home, so it went
#: into every backup and grew for the session's whole life).
LOG_MAX_BYTES = 2 * 1024 * 1024

#: When set (non-blank), the ONLY Antigravity folder Iron Jarvis READS for its
#: own listings (saved sessions) — the test suite points it at an empty
#: folder: a test must never read the developer's real ``~/.gemini``. The
#: Antigravity PROCESS is not told.
HOME_ENV = "IRONJARVIS_ANTIGRAVITY_HOME"

#: A tool row Antigravity said no more about (by Stop / by the reply's end).
STOPPED_TOOL = "Stopped when you pressed Stop."
UNREPORTED_TOOL = "Antigravity did not report this step's result."

#: Antigravity's own words for a failed reply and a retry (measured).
TERMINATED_RX = re.compile(r"^\s*⚠\s*Agent execution terminated due to error\.?\s*$")
API_ERROR_RX = re.compile(r"^\s*⚠\s*API error \(attempt (\d+)\):?\s*(.*)$")
AUTH_REQUIRED_RX = re.compile(r"authentication required", re.I)

_SIGN_IN_RX = re.compile(r"not logged in|authentication required|unauthenticated|sign ?in required|"
                         r"log ?in required|\b401\b|unauthori[sz]ed", re.I)
_REFUSED_RX = re.compile(r"api key not valid|api_key_invalid|permission_denied|\b403\b|invalid (?:api )?key", re.I)
_LIMIT_RX = re.compile(r"\b429\b|resource_exhausted|quota|rate limit|too many requests|usage limit", re.I)
SIGN_IN_FIX = "Open a Build terminal, run agy and sign in there, then send the message again."
LIMIT_FIX = "Wait until it resets, or choose another model."
OTHER_FIX = "Send the message again. If it happens again, choose another model for this session."


def failure_event(said: str) -> dict[str, Any]:
    """The ``error`` event for a failure Antigravity SAID (or its log did). No
    press: Antigravity signs in in its own screen and has no other account."""
    text = str(said or "")
    if _REFUSED_RX.search(text):
        return W.error("Antigravity's sign-in was refused", SIGN_IN_FIX, text)
    if _SIGN_IN_RX.search(text):
        return W.error("Antigravity isn't signed in", SIGN_IN_FIX, text)
    if _LIMIT_RX.search(text):
        return W.error("Antigravity hit its usage limit", LIMIT_FIX, text)
    return W.error("Antigravity's model answered with an error", OTHER_FIX, text)


# --------------------------------------------------------------------------- #
# Its own log (read-only)
# --------------------------------------------------------------------------- #
_GLOG_RX = re.compile(r"^E\d{4} [\d:.]+\s+\d+\s+[^\]]+\]\s*(.*)$")
#: An error line about the MODEL CALL (the rest of a log's E lines are about
#: a missing project file, plugins, experiments — never the reply).
_REASON_RX = re.compile(r"executor error|generating and executing|Error \d{3}|RESOURCE_EXHAUSTED|"
                        r"PERMISSION_DENIED|UNAUTHENTICATED|API key|quota", re.I)


def trim_log(path: str | os.PathLike[str] | None) -> None:
    """BLOCKING (run off the loop, before a start): keep only the last
    :data:`LOG_TAIL_BYTES` of a session log larger than :data:`LOG_MAX_BYTES`.
    Never raises (a log it cannot trim is left as it is)."""
    if not path:
        return
    try:
        if os.path.getsize(path) <= LOG_MAX_BYTES:
            return
        with open(path, "rb") as fh:
            fh.seek(-LOG_TAIL_BYTES, os.SEEK_END)
            tail = fh.read()
        cut = tail.find(b"\n")
        tmp = f"{path}.trim"
        with open(tmp, "wb") as fh:
            fh.write(tail[cut + 1:] if cut >= 0 else tail)
        os.replace(tmp, path)
    except OSError:
        return


def log_reason(path: str | os.PathLike[str] | None) -> str:
    """BLOCKING (one bounded read of the END of a small file): the reason a
    reply failed, from the session's own Antigravity log — its last error line
    about the model call, the log's own prefix dropped. "" when none."""
    if not path:
        return ""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - LOG_TAIL_BYTES))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    found = ""
    for line in text.splitlines():
        m = _GLOG_RX.match(line)
        if m and _REASON_RX.search(m.group(1)):
            found = m.group(1).strip()
    return clip(found, 1200) if found else ""


# --------------------------------------------------------------------------- #
# Where Antigravity keeps things (read-only)
# --------------------------------------------------------------------------- #
def default_home(environ: Any = None) -> Path:
    """The Antigravity folder Iron Jarvis reads: :data:`HOME_ENV`, else
    ``~/.gemini/antigravity-cli``."""
    env = os.environ if environ is None else environ
    override = str(env.get(HOME_ENV) or "").strip()
    if override:
        return Path(override)
    return Path.home() / ".gemini" / "antigravity-cli"


def _same(a: Any, b: Any) -> bool:
    try:
        return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))
    except (TypeError, ValueError):
        return False


def uri_folder(uri: Any) -> str:
    """A ``file:///C:/...`` workspace URI as a folder path ("" otherwise)."""
    text = str(uri or "")
    if not text.lower().startswith("file:"):
        return ""
    path = unquote(text[5:])
    while path.startswith("/"):
        path = path[1:]
    if not re.match(r"^[A-Za-z]:", path) and os.name != "nt":
        path = "/" + path
    return path


def _epoch(stamp: Any) -> float:
    try:
        dt = datetime.fromisoformat(str(stamp).strip().replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


_UUID_RX = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _connect_ro(db: Path) -> sqlite3.Connection | None:
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1.0)
        con.execute("PRAGMA query_only = 1")
        return con
    except sqlite3.Error:
        return None


def disk_sessions(home: str | os.PathLike[str], folder: str, *, since: float | None = None,
                  limit: int = 500) -> list[dict[str, Any]]:
    """BLOCKING: Antigravity's OWN saved top-level conversations for
    ``folder`` (its summaries database, read-only), newest first. The folder
    is matched by the workspace URIs Antigravity wrote."""
    from ..history.common import title_of

    con = _connect_ro(Path(home) / "conversation_summaries.db")
    if con is None:
        return []
    try:
        rows = con.execute(
            "SELECT conversation_id, title, preview, last_modified_time, last_user_input_time, workspace_uris "
            "FROM conversation_summaries WHERE nesting_depth = 0 ORDER BY last_modified_time DESC LIMIT ?",
            (max(1, int(limit)) * 4,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out: list[dict[str, Any]] = []
    for cid, title, preview, modified, last_input, uris in rows:
        sid = str(cid or "")
        if not _UUID_RX.match(sid):
            continue
        mtime = _epoch(modified)
        if since is not None and mtime < since:
            continue
        try:
            listed = json.loads(uris or "[]")
        except ValueError:
            listed = []
        places = [uri_folder(u) for u in (listed if isinstance(listed, list) else [])]
        places = [p for p in places if p]
        if folder and not any(_same(p, folder) for p in places):
            continue
        out.append({
            "harness": HARNESS, "id": sid, "project": places[0] if places else "",
            "title": title_of(str(title or preview or "")),
            "started": str(last_input or ""), "ended": str(modified or ""), "mtime": mtime,
        })
        if len(out) >= limit:
            break
    return out


def conversation_agent(home: str | os.PathLike[str], conversation_id: str) -> str | None:
    """BLOCKING: the agent Antigravity recorded for a saved conversation
    (``conversation_summaries.agent_name``; "" = its default agent), None when
    not known (no database, no such row, an older table)."""
    if not _UUID_RX.match(str(conversation_id or "")):
        return None
    con = _connect_ro(Path(home) / "conversation_summaries.db")
    if con is None:
        return None
    try:
        row = con.execute("SELECT agent_name FROM conversation_summaries WHERE conversation_id = ?",
                          (str(conversation_id),)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    return None if row is None else str(row[0] or "")


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #
#: The models an Antigravity process last listed and the model it started on.
LAST_MODELS: list[dict[str, Any]] = []
LAST_DEFAULT: list[str] = []


def _ordered(levels: list[str]) -> list[str]:
    known = [x for x in EFFORTS if x in levels]
    return known + [x for x in levels if x not in known]


def model_rows(config: Any, models: Any = None) -> tuple[list[dict[str, Any]], str, str]:
    """``configOptions`` (+ ``models``) -> (the composer's rows — each BASE
    model with the thinking levels THAT model takes —, the current model, the
    current level). A model's levels are read from ``availableModels`` (its
    ``<base>-<level>`` ids, measured to match ``thought_level``'s options);
    the current model's from ``thought_level`` itself."""
    model_opt = _config(config, "model")
    level_opt = _config(config, "thought_level")
    current = str(model_opt.get("currentValue") or "")
    level = str(level_opt.get("currentValue") or "")
    listed = [str(v.get("modelId") or "") for v in ((models or {}).get("availableModels") or [])
              if isinstance(v, dict)] if isinstance(models, dict) else []
    bases = [str(v.get("value")) for v in model_opt.get("options") or [] if isinstance(v, dict) and v.get("value")]
    # (review) Each ``<base>-<level>`` id belongs to the LONGEST base it
    # starts with: "gemini-3.8-flash-lite-high" is flash-lite's, never a
    # "lite-high" level of "gemini-3.8-flash".
    owner: dict[str, str] = {}
    for mid in listed:
        fits = [b for b in bases if mid.startswith(b + "-")]
        if fits:
            owner[mid] = max(fits, key=len)
    rows: list[dict[str, Any]] = []
    for v in model_opt.get("options") or []:
        if not isinstance(v, dict) or not v.get("value"):
            continue
        base = str(v.get("value"))
        levels = [mid[len(base) + 1:] for mid in listed if owner.get(mid) == base]
        if base == current and level_opt:
            levels = _values(level_opt) or levels
        rows.append({"id": clip(base, 120), "label": clip(v.get("name") or base, 120),
                     "efforts": _ordered([x for x in levels if x])[:12]})
        if len(rows) >= MAX_MODELS:
            break
    return rows, clip(current, 120), level


def save_models(path: Path, rows: list[dict[str, Any]], default: str = "") -> None:
    """BLOCKING: the model list an Antigravity process said, for the next listing."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(json.dumps({"models": rows[:MAX_MODELS], "default": default},
                                   ensure_ascii=False).encode("utf-8"))
        os.replace(tmp, path)
    except OSError:
        log.debug("could not keep Antigravity's model list", exc_info=True)


def cached_models(path: Path | None) -> tuple[list[dict[str, Any]], str]:
    """BLOCKING-light: ``(the models Antigravity last listed, its default)`` —
    memory, else Iron Jarvis's own copy. Never a start."""
    if LAST_MODELS:
        return list(LAST_MODELS), (LAST_DEFAULT[0] if LAST_DEFAULT else "")
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path is not None and path.is_file() else None
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return [], ""
    out = []
    for r in data["models"]:
        if isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"]:
            row: dict[str, Any] = {"id": clip(r["id"], 120), "label": clip(r.get("label") or r["id"], 120)}
            if isinstance(r.get("efforts"), list):
                row["efforts"] = [str(e) for e in r["efforts"] if isinstance(e, str)][:12]
            out.append(row)
    return out[:MAX_MODELS], clip(str(data.get("default") or ""), 120)


# --------------------------------------------------------------------------- #
# Questions (``elicitation/create``)
# --------------------------------------------------------------------------- #
_Q_KEY = re.compile(r"^q(\d+)$")


def _choices(listed: Any, *, enum: Any = None, names: Any = None) -> list[dict[str, str]]:
    if listed:
        return [{"label": clip(o.get("title") or o.get("const") or "", 120), "const": str(o.get("const"))}
                for o in listed or [] if isinstance(o, dict) and o.get("const") is not None][:20]
    if isinstance(enum, list):
        labels = names if isinstance(names, list) else []
        out = []
        for i, val in enumerate(enum[:20]):
            if val is None:
                continue
            lbl = labels[i] if i < len(labels) and labels[i] is not None else val
            out.append({"label": clip(str(lbl), 120), "const": str(val)})
        return out
    return []


def form_questions(schema: Any) -> list[dict[str, Any]]:
    """Antigravity's question form -> ``[{key, question, options [{label,
    const}], other, multi}]`` in its own order (``q1``, ``q2``…). A one-answer
    question lists its choices as ``oneOf`` (or ``enum``); a MULTI-select one
    (v1.441.0, review A2) is ``type: "array"`` with ``items.anyOf`` (measured)."""
    props = (schema or {}).get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return []
    keys = sorted((k for k in props if _Q_KEY.match(str(k))), key=lambda k: int(_Q_KEY.match(k).group(1)))
    out = []
    for key in keys[:12]:
        prop = props.get(key) if isinstance(props.get(key), dict) else {}
        multi = prop.get("type") == "array"
        if multi:
            items = prop.get("items") if isinstance(prop.get("items"), dict) else {}
            options = _choices(items.get("anyOf") or items.get("oneOf"),
                               enum=items.get("enum"), names=items.get("enumNames"))
        else:
            options = _choices(prop.get("oneOf"), enum=prop.get("enum"), names=prop.get("enumNames"))
        other = f"{key}_other" if isinstance(props.get(f"{key}_other"), dict) else ""
        out.append({"key": key, "question": clip(prop.get("title") or "", 500), "options": options,
                    "other": other, "multi": multi})
    return out


def _picked_labels(got: Any, options: list[dict[str, str]]) -> tuple[list[str], str]:
    """A multi-select answer -> (the chosen consts, what was typed besides).
    The page joins its picks with ", " (``questionAnswers``): the pieces are
    read back GREEDILY against the choices' own labels, so a label that holds
    ", " itself stays one choice; a piece no choice names is typed text."""
    names = {o["const"]: o["const"] for o in options}
    names.update({o["label"]: o["const"] for o in options})
    if isinstance(got, list):
        parts = [str(x).strip() for x in got if str(x or "").strip()]
        picked = [names[x] for x in parts if x in names]
        return list(dict.fromkeys(picked)), ", ".join(x for x in parts if x not in names)
    pieces = [x.strip() for x in str(got or "").split(", ")]
    picked: list[str] = []
    typed: list[str] = []
    i = 0
    while i < len(pieces):
        hit = 0
        for j in range(len(pieces), i, -1):
            if ", ".join(pieces[i:j]) in names:
                hit = j
                break
        if hit:
            picked.append(names[", ".join(pieces[i:hit])])
            i = hit
        else:
            if pieces[i]:
                typed.append(pieces[i])
            i += 1
    return list(dict.fromkeys(picked)), ", ".join(typed)


def form_answer(questions: list[dict[str, Any]], answers: Any) -> dict[str, Any]:
    """The card's answers -> the form's ``content`` (a choice's ``const``; a
    multi-select question's LIST of consts; a typed answer in ``qN_other``).
    AskRefused when nothing usable came."""
    content: dict[str, Any] = {}
    for i, q in enumerate(questions):
        text = str(q.get("question") or "")
        if isinstance(answers, list):
            got = answers[i] if i < len(answers) else None
        elif isinstance(answers, dict):
            got = answers.get(text, answers.get(str(i), answers.get(q.get("key"))))
            if got is None and len(questions) == 1 and len(answers) == 1:
                got = next(iter(answers.values()))
        elif isinstance(answers, str) and len(questions) == 1:
            got = answers
        else:
            got = None
        if q.get("multi"):
            picked, typed = _picked_labels(got, q.get("options") or [])
            if picked:
                content[q["key"]] = picked
            if typed:
                if not q.get("other"):
                    raise AskRefused("Choose among the answers Antigravity offered.")
                content[q["other"]] = typed[:2000]
            continue
        if isinstance(got, list):
            got = got[0] if got else None
        value = str(got or "").strip()
        if not value:
            continue
        pick = next((o for o in q.get("options") or [] if o.get("label") == value or o.get("const") == value), None)
        if pick is not None:
            content[q["key"]] = pick["const"]
        elif q.get("other"):
            content[q["other"]] = value[:2000]
        else:
            raise AskRefused("Choose one of the answers Antigravity offered.")
    if not content:
        raise AskRefused("Choose an answer for the question first.")
    return content


# --------------------------------------------------------------------------- #
# The tools' words
# --------------------------------------------------------------------------- #
#: Antigravity's own tool names (measured from its requests) -> the view's kinds.
_BY_NAME = {
    "run_command": "command", "read_file": "read", "view_file": "read", "list_dir": "read",
    "write_file": "write", "edit_file": "edit", "search_web": "web", "read_url_content": "web",
    "grep_search": "search", "find_by_name": "search", "invoke_subagent": "task", "define_subagent": "task",
    "manage_subagents": "task", "run_workflow": "task", "swarm": "task",
    "manage_task": "todo", "update_steps": "todo", "ask_question": "other", "send_message": "other",
    "schedule": "other",
}


def _fix_path(path: Any) -> str:
    """Antigravity writes a Windows path both as ``C:/x`` and ``/C:/x``."""
    text = str(path or "")
    if re.match(r"^/[A-Za-z]:[/\\]", text):
        text = text[1:]
    return text


def normalized(update: dict[str, Any]) -> dict[str, Any]:
    """A tool record with Antigravity's own argument names said the shared
    way (``command``, ``path``, ``offset``, ``query``, ``pattern``, ``url``)
    and an edit's diff made from its OWN input (supports both single
    ``Target``/``Replacement`` and multi-edit ``Edits`` lists; its ``diff``
    content block gives a new file an extra blank line)."""
    u = dict(update)
    raw = u.get("rawInput") if isinstance(u.get("rawInput"), dict) else (
        u.get("args") if isinstance(u.get("args"), dict) else None)
    if not raw:
        return u
    args = dict(raw)
    if isinstance(args.get("CommandLine"), str):
        args["command"] = args["CommandLine"]
    if isinstance(args.get("Path"), str):
        args["path"] = _fix_path(args["Path"])
    elif not args.get("path"):
        for k in ("SearchPath", "SearchDirectory", "DirectoryPath", "TargetFile", "AbsolutePath"):
            if isinstance(args.get(k), str) and args[k]:
                args["path"] = _fix_path(args[k])
                break
    if isinstance(args.get("StartLine"), int) and not isinstance(args.get("StartLine"), bool) and "offset" not in args:
        args["offset"] = args["StartLine"]
    if isinstance(args.get("Query"), str) and "query" not in args:
        args["query"] = args["Query"]
    if isinstance(args.get("Pattern"), str) and "pattern" not in args:
        args["pattern"] = args["Pattern"]
    if isinstance(args.get("Url"), str) and "url" not in args:
        args["url"] = args["Url"]
    name = str(u.get("name") or "").lower()
    path = args.get("path") or ""
    blocks = [b for b in u.get("content") or [] if isinstance(b, dict) and b.get("type") != "diff"]
    if path and name == "write_file" and isinstance(args.get("Content"), str):
        blocks.insert(0, {"type": "diff", "path": path, "newText": args["Content"]})
        u["content"] = blocks
    elif path and name == "edit_file" and isinstance(args.get("Target"), str):
        blocks.insert(0, {"type": "diff", "path": path, "oldText": args["Target"],
                          "newText": str(args.get("Replacement") or "")})
        u["content"] = blocks
    elif path and name == "edit_file" and isinstance(args.get("Edits"), list):
        diffs = [
            {"type": "diff", "path": path, "oldText": e["Target"],
             "newText": str(e.get("Replacement") or "")}
            for e in args["Edits"] if isinstance(e, dict) and isinstance(e.get("Target"), str)
        ]
        if diffs:
            u["content"] = diffs + blocks
    if isinstance(u.get("locations"), list):
        u["locations"] = [{**loc, "path": _fix_path(loc.get("path"))} for loc in u["locations"]
                          if isinstance(loc, dict)]
    u["rawInput"] = args
    return u


def _steps_plan(args: dict[str, Any]) -> list[dict[str, str]]:
    """Antigravity's ``update_steps`` tool args -> normalized ``plan`` steps."""
    raw = args.get("steps")
    if not isinstance(raw, list):
        return []
    steps: list[dict[str, str]] = []
    for item in raw[:50]:
        if not isinstance(item, dict):
            continue
        title = clip(item.get("title") or item.get("content") or "", 300)
        if not title:
            continue
        raw_st = str(item.get("status") or "pending").lower()
        st = {"in_progress": "in_progress", "done": "completed", "completed": "completed"}.get(raw_st, "pending")
        steps.append({"text": title, "status": st})
    return steps


# --------------------------------------------------------------------------- #
# The driver
# --------------------------------------------------------------------------- #
class AntigravityDriver(AcpDriver):
    harness = HARNESS
    LABEL = LABEL
    restart_needed = False

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        #: Where the service keeps the model list (set before ``open``).
        self.catalog_path: Path | None = None
        #: The session's own log (``--log-file``), set by the service.
        self.log_path: str = ""
        #: The service's way to name an untitled session (Antigravity's title).
        self.on_title: Any = None
        #: The service's way to sync mode when Antigravity emits ``current_mode_update``.
        self.on_mode: Any = None
        #: The last checklist emitted from ``update_steps`` (avoid duplicates).
        self._last_plan: list[dict[str, str]] = []
        #: The prompt whose answer ends the turn: the message's, then each note's.
        self._latest: int | None = None
        #: Notes sent while it works, in order: (ref, text), until echoed.
        self._notes: list[tuple[str, str]] = []
        #: (review) The message's own words, and whether Antigravity has echoed
        #: them yet: it echoes EVERY prompt in order (measured), the message's
        #: first — an echo of the message is never read as a note's.
        self._message_words = ""
        self._message_echoed = False
        #: Antigravity said the reply failed (its text); its log is read next.
        self._failed_said = ""
        self._fail_read: asyncio.Future | None = None
        #: Set when a change can only apply to a NEW process (Full access).
        self.restart_needed = False
        #: Mode this live process was started with, and its current live ACP mode.
        self._started_mode = self.mode
        self._live_mode = self.mode
        #: ACP mode ids advertised by this running ``agy acp`` process.
        self._advertised_modes: set[str] = set()
        #: The user declined a card this turn (Antigravity then ends its reply).
        self._declined = False
        #: v1.441.0 (review A1): the native ids of the cards and questions
        #: Antigravity asked that the user has not answered yet (it takes no
        #: note meanwhile), and every prompt of the turn in order.
        self._asking: set[Any] = set()
        self._prompts: list[int] = []
        #: The answer of the newest prompt a later one superseded.
        self._superseded: dict[str, Any] | None = None
        #: v1.441.0 (review A6): the service's way to clear an effort the
        #: session's model does not take (the row and the chip follow).
        self.on_effort_dropped: Any = None
        #: v1.447.0: the service's BLOCKING reader of ``agy mcp list`` (run
        #: off the loop once the session is open), and what it said
        #: (``tool_setup`` rows; None = not said).
        self.read_mcp: Any = None
        self.reported_mcp: list[dict[str, str]] | None = None
        self._mcp_read: asyncio.Future | None = None

    STATE_SKIP = AcpDriver.STATE_SKIP | frozenset({"on_title", "on_mode", "_fail_read", "on_effort_dropped",
                                                    "read_mcp", "_mcp_read"})

    def per_session(self) -> bool:
        """v1.447.0: started with :data:`PER_SESSION_FLAG` — only when Iron
        Jarvis hands this process its own tools (agy says it takes an HTTP
        MCP server only then)."""
        return bool(self.mcp_servers)

    def argv(self, *, session_id: str, resume: bool) -> list[str]:
        # The folder is the process's own working folder; the session is
        # opened (or reopened) over the protocol, never by an argument.
        from .antigravity_agents import AGENT_FLAG, agent_of

        out = ["acp", "--disable-telemetry"]
        if self.log_path:
            out += ["--log-file", self.log_path]
        if self.mode == "full":
            out.append(FULL_FLAG)
        agent = agent_of(self.mode)
        if agent:
            # v1.447.0: one of the user's own agents. It counts only for a
            # conversation opened by this process (measured: one already
            # opened keeps its own) — the service refuses a change after that.
            out += [AGENT_FLAG, agent]
        if self.per_session():
            out.append(PER_SESSION_FLAG)
        return out

    def failure_event(self, said: str) -> dict[str, Any]:
        return failure_event(said)

    def client_capabilities(self) -> dict[str, Any]:
        """Iron Jarvis answers Antigravity's question FORM (measured: without
        ``elicitation`` declared, Antigravity prints the question as text and
        ends the turn)."""
        return {**super().client_capabilities(), "elicitation": {"form": {}}}

    def acp_servers(self, caps: dict[str, Any]) -> list[dict[str, Any]]:
        """v1.441.0 (review A5): what THIS Antigravity said about taking an
        HTTP MCP server is kept (``jarvis_tools.note_takes``). v1.447.0: agy
        1.5.3 says ``mcpCapabilities.http`` only when started with
        :data:`PER_SESSION_FLAG` (measured), so a plain start's silence says
        nothing — "takes none" is noted only from a start WITH the flag; a
        "yes" counts from any start."""
        from . import jarvis_tools as JT

        mcp_caps = caps.get("mcpCapabilities") if isinstance(caps.get("mcpCapabilities"), dict) else {}
        if mcp_caps.get("http"):
            JT.note_takes(HARNESS, True)
        elif self.per_session():
            JT.note_takes(HARNESS, False)
        return super().acp_servers(caps)

    def _read_own_mcp(self) -> None:
        """v1.447.0: Antigravity's own MCP servers for the Session tab — one
        ``agy mcp list`` off the loop (names and on/off only)."""
        if not callable(self.read_mcp) or self._mcp_read is not None:
            return
        from .tool_setup import note_servers

        def done(fut: asyncio.Future) -> None:
            if fut.cancelled() or fut.exception() is not None:
                return
            note_servers(self, fut.result(), attr="reported_mcp")

        try:
            self._mcp_read = asyncio.ensure_future(asyncio.to_thread(self.read_mcp))
        except RuntimeError:
            return
        self._mcp_read.add_done_callback(done)

    # -- the session --------------------------------------------------------------
    async def _new_or_resume(self, method: str, params: dict[str, Any]) -> Any:
        try:
            return await self.request(method, params)
        except ControlRefused as exc:
            if AUTH_REQUIRED_RX.search(str(exc)):
                # Never ``authenticate`` from here: Antigravity KEEPS the
                # method chosen (measured), which would change its sign-in.
                raise ControlRefused(W.ANTIGRAVITY_SIGN_IN) from None
            raise

    async def open(self, *, session_id: str, resume: bool) -> None:
        caps = await self.initialize()
        servers = self.acp_servers(caps)
        sess_caps = caps.get("sessionCapabilities") if isinstance(caps.get("sessionCapabilities"), dict) else {}
        params: dict[str, Any] = {"cwd": self.acp_cwd(), "mcpServers": servers}
        if resume and session_id:
            params["sessionId"] = session_id
            if "resume" in sess_caps:
                # Reopens WITHOUT replaying the conversation (measured).
                res = await self._new_or_resume("session/resume", params)
            elif self.can_load:
                self._loading = True
                try:
                    res = await self._new_or_resume("session/load", params)
                finally:
                    self._loading = False
            else:
                raise ControlRefused("this Antigravity cannot reopen a saved session")
            sid = session_id
        else:
            res = await self._new_or_resume("session/new", params)
            sid = str((res or {}).get("sessionId") or "") if isinstance(res, dict) else ""
        if not sid:
            raise ControlRefused("Antigravity did not open a session")
        self.session_id = sid
        self.on_session_id(sid)
        res = res if isinstance(res, dict) else {}
        self._note_advertised_modes(res.get("modes"), res.get("configOptions"))
        self._take_options(res.get("configOptions"), res.get("models"), first=not resume)
        if self.model and self.model != self._current("model"):
            await self._set_model(self.model)
        if self.effort and self.effort != self._current("effort"):
            if self.effort in _values(_config(self.options, "effort")):
                await self._set_effort(self.effort)
            else:
                self.emit(make("notice", text=W.ANTIGRAVITY_NO_SUCH_EFFORT.format(effort=self.effort)))
                self._drop_effort()
        wanted = _ALL_MODES.get(self.mode, "default")
        if wanted != "default":
            await self.request("session/set_mode", {"sessionId": sid, "modeId": wanted})
        self._started_mode = self.mode
        self._live_mode = self.mode
        self.restart_needed = False
        self.emit(make("session", harness=HARNESS, harness_session_id=sid,
                       model=clip(self._current("model") or self.model, 120), cwd=clip(self.cwd, 500),
                       mode=self.mode))
        self._read_own_mcp()

    def _current(self, cid: str) -> str:
        return str(_config(self.options, cid).get("currentValue") or "")

    def _take_options(self, config: Any, models: Any = None, *, first: bool = False) -> None:
        rows, current, level = model_rows(config, models)
        if not rows:
            return
        if models is None and LAST_MODELS:
            # A config update says only the CURRENT model's levels: the other
            # rows keep what the full list said.
            known = {r["id"]: r for r in LAST_MODELS}
            for r in rows:
                if r["id"] != current and r["id"] in known and not r["efforts"]:
                    r["efforts"] = list(known[r["id"]].get("efforts") or [])
        cur = next((r for r in rows if r["id"] == current), None)
        self.options = [
            {"id": "model", "currentValue": current,
             "options": [{"value": r["id"], "name": r["label"]} for r in rows]},
            {"id": "effort", "currentValue": level,
             "options": [{"value": e} for e in ((cur or {}).get("efforts") or [])]},
        ]
        LAST_MODELS[:] = rows
        if first and not LAST_DEFAULT:
            LAST_DEFAULT[:] = [current]
        if self.catalog_path is not None:
            path, default = self.catalog_path, (LAST_DEFAULT[0] if LAST_DEFAULT else "")
            try:
                asyncio.get_running_loop().run_in_executor(None, save_models, path, list(rows), default)
            except RuntimeError:
                pass

    def _note_advertised_modes(self, modes_obj: Any, config: Any) -> None:
        global AUTO_AVAILABLE
        found = _advertised_modes_from(modes_obj, config)
        if found:
            self._advertised_modes.update(found)
            if "auto" in found:
                AUTO_AVAILABLE = True

    def on_config_update(self, options: Any) -> None:
        """``config_option_update``: the model, ITS thinking levels, and
        advertised modes."""
        self._note_advertised_modes(None, options)
        self._take_options(options)

    def on_usage_update(self, u: dict[str, Any]) -> None:
        """ACP's ``usage_update`` (agy 1.6+: live context fill ``used`` /
        ``size``, plus optional ``cost``)."""
        from . import seen as _seen

        _seen.note_context(self, _seen.acp_context(u))
        cost = u.get("cost") if isinstance(u.get("cost"), dict) else {}
        amount = cost.get("amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            self._cost = float(amount)

    def on_mode_update(self, mode_id: str) -> None:
        """ACP's ``current_mode_update``: keep the session's mode in sync if
        Antigravity switches modes itself (e.g. entering/leaving plan mode).
        ``default`` never overwrites Full access or a custom agent mode."""
        from .antigravity_agents import agent_of

        mapped = MODES_BY_ACP.get(mode_id)
        if not mapped:
            return
        if getattr(self, "restart_needed", False):
            # A process restart is queued for a pending mode (e.g. Full access
            # or a custom agent): track the running process's live mode without
            # clobbering the pending mode or invoking on_mode.
            self._live_mode = mapped
            return
        if mapped == OWN and (self.mode == "full" or agent_of(self.mode)):
            return
        if mapped != self.mode:
            self.mode = mapped
            self._live_mode = mapped
            if callable(self.on_mode):
                try:
                    self.on_mode(mapped)
                except Exception:  # noqa: BLE001
                    log.debug("could not sync Antigravity mode change", exc_info=True)

    async def _set_model(self, model: str) -> None:
        try:
            got = await self.request("session/set_config_option",
                                     {"sessionId": self.session_id, "configId": "model", "value": model})
        except ControlRefused as exc:
            raise ControlRefused(f"Antigravity refused that model: {exc}") from None
        config = (got or {}).get("configOptions") if isinstance(got, dict) else None
        self._take_options(config)
        # v1.514.0 (A13): the model Antigravity ANSWERED is the one shown; the
        # model asked for only when its answer names none.
        answered = clip(str(_config(config, "model").get("currentValue") or ""), 120)
        opt = _config(self.options, "model")
        if opt:
            opt["currentValue"] = answered or model

    async def _set_effort(self, effort: str) -> None:
        try:
            got = await self.request("session/set_config_option",
                                     {"sessionId": self.session_id, "configId": "thought_level", "value": effort})
        except ControlRefused as exc:
            raise ControlRefused(f"Antigravity refused that thinking level: {exc}") from None
        self._take_options((got or {}).get("configOptions") if isinstance(got, dict) else None)
        eff = _config(self.options, "effort")
        if eff:
            eff["currentValue"] = effort

    # -- the tools' words -------------------------------------------------------------
    def tool_name(self, update: dict[str, Any]) -> str:
        return str(update.get("name") or update.get("title") or "")

    def tool_kind(self, name: str, acp_kind: str = "") -> str:
        n = str(name or "").lower()
        if n in _BY_NAME:
            return _BY_NAME[n]
        if "__" in n or n.startswith("mcp_"):
            return "mcp"  # a tool of one of the user's own MCP servers
        # Antigravity's own other tools are snake_case and "other" — never MCP.
        return _acp_tool_kind(name, acp_kind if acp_kind != "other" else "", by_name={})

    def tool_title(self, name: str, kind: str, args: dict[str, Any]) -> str:
        low = str(name or "").lower()
        if low == "ask_question":
            return "Ask you a question"
        if low == "invoke_subagent":
            return "Hand a task to a helper"
        if low == "run_workflow":
            desc = one_line(args.get("Description"), 80)
            return f"Run workflow: {desc}" if desc else "Run a workflow"
        if low == "swarm":
            action = one_line(args.get("action"), 40)
            return f"Coordinate team ({action})" if action else "Coordinate team"
        from .acp import tool_title as _title

        return _title(name, kind, args)

    def session_option(self, offered: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Accept only conversation- or task-scoped options that live in memory
        for this session (``allow_conversation``, ``allow_task``) — NEVER
        persistent ``allow_always`` rules that write to Antigravity's settings
        file."""
        for wanted in SESSION_SCOPED_OPTIONS:
            hit = next(
                (
                    o for o in offered
                    if str(o.get("optionId") or "") == wanted
                    and not str(o.get("kind") or "").startswith("reject")
                    and not bool(o.get("persist"))
                ),
                None,
            )
            if hit is not None:
                return hit
        return None

    def extra_ask_fields(self, p: dict[str, Any]) -> tuple[str, str]:
        reason = _auto_review_reason(p)
        if not reason:
            return "", ""
        return (
            f"Auto review asked you to confirm: {reason}",
            f"Antigravity's auto review asked to confirm: {reason}",
        )

    def deny_option(self, offered: list[dict[str, Any]]) -> dict[str, Any] | None:
        return next((o for o in offered if o.get("kind") == "reject_once"), None)

    def _ask(self, rid: Any, p: dict[str, Any]) -> None:
        if isinstance(p.get("toolCall"), dict):
            p = {**p, "toolCall": normalized(p["toolCall"])}
        self._asking.add(rid)
        super()._ask(rid, p)

    def _tool_update(self, u: dict[str, Any], *, first: bool) -> None:
        norm = normalized(u)
        super()._tool_update(norm, first=first)
        if str(norm.get("name") or "").lower() == "update_steps":
            raw_in = norm.get("rawInput") if isinstance(norm.get("rawInput"), dict) else {}
            steps = _steps_plan(raw_in)
            if steps and steps != self._last_plan:
                self._last_plan = steps
                self.emit(make("plan", steps=steps))

    # -- questions --------------------------------------------------------------------
    def _on_request(self, method: str, rid: Any, p: dict[str, Any]) -> None:
        if method == "elicitation/create":
            self._question(rid, p)
            return
        super()._on_request(method, rid, p)

    def _question(self, rid: Any, p: dict[str, Any]) -> None:
        qs = form_questions(p.get("requestedSchema"))
        if not qs:
            # v1.441.0 (review A3): never declined in silence.
            self.emit(make("notice", text=W.ANTIGRAVITY_QUESTION_UNSHOWN))
            asyncio.ensure_future(self._respond(rid, {"action": "decline"}))
            return
        rows = []
        for q in qs:
            row: dict[str, Any] = {"question": q["question"] or clip(p.get("message") or "", 500),
                                   "options": [{"label": o["label"]} for o in q["options"]],
                                   "multi": bool(q.get("multi"))}
            if not q["other"]:
                row["free_text"] = False
            rows.append(row)
        ask_id = new_ask_id()
        ev = make("question", request_id=ask_id, questions=rows)
        self._asking.add(rid)
        self.raise_ask(Ask(ask_id, "question", "ask_question", rid, {"questions": qs}, ev, ev["at"], False))

    def prepare_answer(self, ask: Ask, decision: str, message: str, answers: Any) -> dict[str, Any]:
        if ask.kind == "question":
            if decision == "deny":
                action = "cancel" if self._interrupting else "decline"
                return {"jsonrpc": "2.0", "id": ask.native, "result": {"action": action}}
            content = form_answer(ask.data.get("questions") or [], answers)
            return {"jsonrpc": "2.0", "id": ask.native, "result": {"action": "accept", "content": content}}
        return super().prepare_answer(ask, decision, message, answers)

    # -- the user's side ----------------------------------------------------------
    def answering(self, ask: Ask, decision: str) -> None:
        # X-4: noted before the write — Antigravity ends its reply on a Deny at
        # once, and on a busy runner that end was read before the write had
        # returned (the reply then ended without saying the Deny ended it).
        if ask.kind == "approval" and decision == "deny" and not self._interrupting:
            self._declined = True

    def answered(self, ask: Ask, decision: str) -> None:
        self._asking.discard(ask.native)

    def turn_started(self) -> None:
        self._declined = False
        self._asking.clear()
        self._prompts.clear()
        self._superseded = None
        self._notes.clear()
        self._last_plan = []
        self._failed_said = ""
        self._fail_read = None

    async def send_user(self, text: str, files: list[str]) -> None:
        blocks = await self._prompt_blocks(text, files)
        self.turn_open = True
        self._errored = False
        self._interrupting = False
        self._stop = ""
        self._cut = ""
        self._usage = {"input": 0, "output": 0, "cache_read": 0}
        self._pending.clear()
        self.turn_started()
        self._message_words = _words(blocks[0].get("text"))
        self._message_echoed = False
        rid = self._start_prompt(blocks)
        self._prompts.append(rid)
        # Named the turn's LAST prompt before it is written: an answer that
        # comes back during the write must end the turn.
        self._message_prompt = self._latest = rid
        await self.write({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                          "params": {"sessionId": self.session_id, "prompt": blocks}})

    async def steer(self, ref: str, text: str, files: list[str]) -> str:
        """A note while it works: a second ``session/prompt`` (measured: it
        joins the running turn; the first prompt answers at once and the turn
        ends with the note's answer). Read when Antigravity echoes it."""
        if not (self.turn_open and self._latest is not None):
            raise ControlRefused(W.STEER_TOO_LATE.format(label=self.LABEL))
        if self._asking:
            # v1.441.0 (review A1): Antigravity refuses a prompt while a card
            # or a question waits — said before anything is sent.
            raise ControlRefused(W.ANTIGRAVITY_NOTE_WHILE_ASKING)
        blocks = await self._prompt_blocks(text, files)
        if not (self.turn_open and self._latest is not None):
            raise ControlRefused(W.STEER_TOO_LATE.format(label=self.LABEL))
        if self._asking:
            raise ControlRefused(W.ANTIGRAVITY_NOTE_WHILE_ASKING)
        self.steers[ref] = "sent"
        self._notes.append((ref, _words(blocks[0].get("text"))))
        rid = self._start_prompt(blocks, ref)
        self._prompts.append(rid)
        self._latest = rid
        await self.write({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                          "params": {"sessionId": self.session_id, "prompt": blocks}})
        return "step"

    def stopping(self) -> None:
        """The user pressed Stop: a card answered "deny" for it is the Stop's,
        never a decline of the user's."""
        self._interrupting = True

    async def set_mode(self, mode: str) -> str:
        """Own rules / Auto edits / Plan change live (``session/set_mode``,
        from the next prompt — measured); Full access is a flag, so going to
        or from it is a NEW process before the next message. Toggling back to
        the mode this process started with clears ``restart_needed``."""
        from .antigravity_agents import agent_of

        started = getattr(self, "_started_mode", self.mode)
        if agent_of(mode) != agent_of(started) or (mode == "full") != (started == "full"):
            # v1.447.0: an agent is a flag too (``--agent``) — a new process
            # (the service refuses this once the conversation exists).
            self.restart_needed = True
            self.mode = mode
            return "next"
        live_mode = getattr(self, "_live_mode", self.mode)
        if (self.session_id and mode != "full" and not agent_of(mode)
                and _ALL_MODES.get(mode) != _ALL_MODES.get(live_mode)):
            await self.request("session/set_mode", {"sessionId": self.session_id,
                                                    "modeId": _ALL_MODES.get(mode, "default")})
            self._live_mode = mode
        self.restart_needed = False
        self.mode = mode
        return "next" if self.turn_open else "now"

    async def set_model(self, model: str) -> str:
        values = _values(_config(self.options, "model"))
        if values and model not in values:
            raise ControlRefused("Antigravity does not list that model — choose one from its list.")
        await self._set_model(model)
        self.model = model
        if self.effort and self.effort not in _values(_config(self.options, "effort")):
            self.emit(make("notice", text=W.ANTIGRAVITY_NO_SUCH_EFFORT.format(effort=self.effort)))
            self._drop_effort()
        return "next" if self.turn_open else "now"

    def _drop_effort(self) -> None:
        """v1.441.0 (review A6): an effort the model does not take leaves the
        chip and the row too (it would be shown, and sent again, for nothing)."""
        dropped, self.effort = self.effort, ""
        if dropped and callable(self.on_effort_dropped):
            try:
                self.on_effort_dropped(dropped)
            except Exception:  # noqa: BLE001 — a chip's tidy-up never fails a start
                log.debug("could not clear an Antigravity effort", exc_info=True)

    async def set_effort(self, effort: str) -> str:
        if effort:
            offered = _values(_config(self.options, "effort"))
            if offered and effort not in offered:
                raise ControlRefused(f'This Antigravity model takes {", ".join(offered)} — not "{effort}".')
            await self._set_effort(effort)
        self.effort = effort
        return ("next" if self.turn_open else "now") if effort else "next"

    # -- Antigravity's side (ON THE LOOP) -------------------------------------------------
    def _on_update(self, u: dict[str, Any]) -> None:
        kind = u.get("sessionUpdate")
        if kind == "session_info_update":
            title = one_line(u.get("title"), 120)
            if title and callable(self.on_title):
                self.on_title(title)
            return
        if kind == "user_message_chunk":
            if self._loading or not self.turn_open:
                return
            said = _words((u.get("content") or {}).get("text") if isinstance(u.get("content"), dict) else "")
            if said and not self._message_echoed and _echoes(said, self._message_words):
                # The message's own echo (it comes first): a note that
                # shares its opening words is not read by it.
                self._message_echoed = True
                return
            for i, (ref, sent) in enumerate(self._notes):
                if said and sent and _echoes(said, sent):
                    del self._notes[i]
                    self.note_read(ref)
                    break
            return
        if kind == "agent_message_chunk" and not self._loading and self.turn_open:
            content = u.get("content") if isinstance(u.get("content"), dict) else {}
            text = content.get("text")
            if isinstance(text, str) and "⚠" in text:
                kept = self._said_failures(text)
                if not kept.strip():
                    return
                u = {**u, "content": {**content, "text": kept}}
        super()._on_update(u)

    def _said_failures(self, text: str) -> str:
        """Antigravity's own failure lines out of a reply's text: a retry is a
        notice, the end of a failed reply is remembered (the reply FAILS);
        anything else stays the reply's text."""
        kept = []
        for line in text.split("\n"):
            m = API_ERROR_RX.match(line)
            if m:
                detail = one_line(m.group(2), 300)
                said = f"Antigravity is trying the model again (attempt {m.group(1)})"
                self.emit(make("notice", text=f"{said}: {detail}" if detail else f"{said}."))
                continue
            if TERMINATED_RX.match(line):
                self._failed_said = line.strip()
                if self._fail_read is None and self.log_path:
                    self._fail_read = asyncio.ensure_future(asyncio.to_thread(log_reason, self.log_path))
                continue
            kept.append(line)
        return "\n".join(kept)

    def _prompt_answered(self, rid: int, fut: asyncio.Future) -> None:
        ref = self._pending.pop(rid, None)
        if fut.cancelled():
            return
        exc = fut.exception()
        result = fut.result() if exc is None else None
        if rid != self._latest:
            # A prompt a later note superseded: answered end_turn at once, no
            # usage (measured) — the turn goes on. If this superseded prompt
            # itself was an earlier steer note and answered cleanly (agy 1.6+
            # does not echo user_message_chunk), mark it read.
            if rid == self._message_prompt:
                self._message_prompt = None
            if exc is None and isinstance(result, dict):
                self._superseded = result
                if ref:
                    self._notes = [(r, t) for r, t in self._notes if r != ref]
                    self.note_read(ref)
            return
        note_was_refused = False
        if ref and isinstance(exc, ControlRefused):
            # v1.441.0 (review A1): Antigravity refused a NOTE's prompt (a
            # card came in while it went out). Never the reply's failure: the
            # turn goes on under the prompt before it; the note goes back.
            if self._note_refused(rid, ref):
                return
            note_was_refused = True
            exc, result = None, dict(self._superseded or {"stopReason": "end_turn"})
        self._message_prompt = None
        if exc is not None:
            if isinstance(exc, ControlRefused):
                self._fail(str(exc))
                self._stop = "failed"
            else:
                return  # the process went: the service ends the turn
        else:
            data = result if isinstance(result, dict) else {}
            stop = self.take_answer(data)
            # Owner decision 5: ``max_tokens`` is the failed ending with its
            # cut, said once (``AcpDriver.stop_of``).
            self._stop = self.stop_of(stop, data)
            if self._interrupting and self._stop == "completed":
                self._stop = "interrupted"
        if self._failed_said and self._stop != "interrupted":
            self._stop = "failed"
        if not note_was_refused and exc is None and self._stop != "interrupted" and not self._failed_said:
            # agy 1.6+ does not echo live prompts via ``user_message_chunk``:
            # any accepted note still waiting when its prompt completes cleanly
            # was read and processed by Antigravity.
            if ref:
                self.note_read(ref)
            for r, _ in list(self._notes):
                self.note_read(r)
            self._notes.clear()
        if self._declined and self._stop == "completed":
            # A Deny ENDS Antigravity's reply (measured: no model call after
            # it) — said, so a short reply never reads as finished work.
            self.emit(make("notice", text=W.ANTIGRAVITY_DECLINED_ENDS))
        self._latest = None
        self._pending.clear()
        if not self.turn_open:
            return
        stop = self._stop or "completed"
        if self._failed_said and stop == "failed" and not self._errored:
            read = self._fail_read
            if read is not None and not read.done():
                read.add_done_callback(lambda f, stop=stop: self._fail_then_end(f, stop))
                return
            self._fail_then_end(read, stop)
            return
        self._end(stop)

    def _note_refused(self, rid: int, ref: str) -> bool:
        """A refused note's prompt: the turn is the prompt's before it again.
        True when that prompt still waits for its answer (it ends the turn);
        False when every earlier prompt was answered already — then the
        newest of those answers ends the turn (``_prompt_answered``)."""
        if rid in self._prompts:
            self._prompts.remove(rid)
        self._notes = [(r, t) for r, t in self._notes if r != ref]
        if self.steers.get(ref) == "sent":
            self.steers[ref] = "cancelled"  # handed back with the reply's end
        self.emit(make("notice", text=W.ANTIGRAVITY_NOTE_REFUSED))
        earlier = next((x for x in reversed(self._prompts) if x in self._pending), None)
        if earlier is not None:
            self._latest = earlier
            return True
        return False

    def _fail_then_end(self, read: asyncio.Future | None, stop: str) -> None:
        reason = ""
        if read is not None and read.done() and not read.cancelled() and read.exception() is None:
            reason = str(read.result() or "")
        self._fail(reason or self._failed_said)
        self._end(stop)

    def end_turn_tools(self) -> None:
        """A step Antigravity said no more about by the turn's end: a Stop's is
        drawn stopped; otherwise (measured in Full access: a command's row got
        no update after it started) it is closed saying its result was not
        reported — a row never spins after its reply ended. v1.514.0 (A13):
        closed ``stopped`` (the state of a step whose end never came,
        :mod:`.open_steps`), never ``done``: an edit drawn that way is not
        counted as a changed file."""
        from .acp import _input_line
        from .open_steps import STOPPED

        tp = getattr(self, "_tool_parent", None)
        for tid, (name, acp_kind, args) in list(self._tools.items()):
            kind = self.tool_kind(name, acp_kind)
            ev = make("tool", item=tid, kind=kind, name=clip(name, 120),
                      title=self.tool_title(name, kind, args), input=_input_line(args),
                      status="failed" if self._interrupting else STOPPED,
                      output=STOPPED_TOOL if self._interrupting else UNREPORTED_TOOL)
            parent = tp.get(tid, "") if isinstance(tp, dict) else ""
            if parent:
                ev["parent"] = parent
            self.emit(ev)
        self._tools.clear()
        for attr in ("_updated", "_tool_parent"):
            d = getattr(self, attr, None)
            if isinstance(d, dict):
                d.clear()

    def after_restore(self) -> None:
        super().after_restore()
        self._fail_read = None


def _words(text: Any) -> str:
    return " ".join(str(text or "").split())


def _echoes(said: str, sent: str) -> bool:
    """Is ``said`` (an echo, maybe one chunk of it) the prompt ``sent``?"""
    return bool(said and sent) and (said == sent or said.startswith(sent) or sent.startswith(said))
