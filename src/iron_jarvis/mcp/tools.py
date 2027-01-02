"""Wrap remote MCP tools as native Iron Jarvis ``Tool`` objects (§19).

Each tool advertised by an external MCP server is exposed to agents as an
:class:`MCPRemoteTool` named ``mcp__<server>__<tool>`` and gated by the single
``mcp_call`` permission key. ``mcp_tools`` is the builder the platform calls: it
connects to each configured server, lists its tools, and returns the wrapped
``Tool`` objects — defaulting to a **no-op empty list** when nothing is
configured, and skipping (never crashing on) any server it cannot reach.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import re
import threading
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

from ..core.logging import get_logger
from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .client import (
    HTTP_CONNECT_TIMEOUT_S,
    SIGN_IN_AGAIN,
    SIGN_IN_FIRST,
    FakeTransport,
    HttpTransport,
    MCPClient,
    SignInNeeded,
    StdioTransport,
)

log = get_logger("mcp")

#: A resolver for secret-referenced auth: ``name -> plaintext value`` (or None).
SecretResolver = Callable[[str], "str | None"]


def _b64_size(blob: Any) -> int | None:
    """Decoded byte count of a base64 string, without decoding it."""
    if not isinstance(blob, str):
        return None
    s = "".join(blob.split())
    return max(0, len(s) * 3 // 4 - s.count("="))


def _block_to_text(block: dict[str, Any]) -> tuple[str, bool]:
    """One MCP content block → (text, carries_text). ``carries_text`` is True
    when the block delivered actual TEXT (not just a description of a binary)."""
    btype = block.get("type")
    if btype == "text" and "text" in block:
        return str(block["text"]), bool(str(block["text"]).strip())
    if btype == "resource" and isinstance(block.get("resource"), dict):
        # An EMBEDDED resource: its text lives under ``resource`` — the flat
        # ``"text" in block`` test never saw it and printed "[resource]".
        res = block["resource"]
        uri = str(res.get("uri") or "(no uri)")
        mime = res.get("mimeType")
        if "text" in res:
            head = f"[resource: {uri}" + (f" ({mime})" if mime else "") + "]"
            text = str(res["text"])
            return f"{head}\n{text}", bool(text.strip())
        if "blob" in res:
            size = _b64_size(res.get("blob"))
            what = ", ".join(
                p for p in (str(mime) if mime else "unknown type",
                            f"{size} bytes" if size is not None else "") if p
            )
            return f"[resource: {uri} ({what}, binary content not shown)]", False
        return f"[resource: {uri}]", False
    if btype == "resource_link":
        uri = str(block.get("uri") or "(no uri)")
        name = block.get("name")
        return f"[resource link: {name + ' ' if name else ''}{uri}]", False
    if btype in ("image", "audio"):
        # Vision/audio pass-through is a later wave: say WHAT arrived.
        return f"[{btype}: {block.get('mimeType') or 'unknown type'}]", False
    if "text" in block:
        return str(block["text"]), bool(str(block["text"]).strip())
    return f"[{btype or 'content'}]", False  # other — describe, don't drop


def _content_to_text(content: Any, structured: Any = None) -> str:
    """Flatten MCP ``content`` blocks into plain text for ``ToolResult.output``.

    v1.322.0: an embedded ``resource`` block's TEXT passes through under a
    ``[resource: <uri>]`` header line (a blob is described by uri, mimeType
    and size); images and audio read ``[image: <mimeType>]``. When no block
    carried text and the result has ``structuredContent`` (passed as
    ``structured``), its JSON is appended — a tool answering only in
    structured form no longer reads as empty. The caller's untrusted-content
    fence applies to all of it (``MCPRemoteTool.returns_untrusted_content``).
    """
    if content is None:
        content = []
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if isinstance(content, dict):  # a single block
        content = [content]
    parts: list[str] = []
    has_text = False
    for block in content if isinstance(content, (list, tuple)) else [content]:
        if isinstance(block, dict):
            text, carries = _block_to_text(block)
            parts.append(text)
            has_text = has_text or carries
        else:
            parts.append(str(block))
            has_text = has_text or bool(str(block).strip())
    if structured is not None and not has_text:
        import json

        try:
            rendered = json.dumps(structured, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            rendered = str(structured)
        parts.append(rendered)
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# MCP tool annotations -> risk (v1.299.0).
# --------------------------------------------------------------------------- #
# The MCP spec lets a server annotate each tool with hints: ``readOnlyHint``,
# ``destructiveHint``, ``idempotentHint``, ``openWorldHint``. ``from_spec`` used
# to drop them on the floor, so every remote tool — ``list_issues`` and
# ``delete_repository`` alike — carried the fail-safe EXTERNAL_COMMIT/IRREVERSIBLE
# and nothing in the product could tell a read from a wipe. THE MAPPING:
#
#   readOnlyHint: true                       -> RiskClass.READ, Reversibility.READONLY
#   destructiveHint: false (not read-only)   -> RiskClass.PAGE_ACTION, IRREVERSIBLE
#   destructiveHint: true, or NO annotations -> RiskClass.EXTERNAL_COMMIT, IRREVERSIBLE
#
# ``PAGE_ACTION`` for an additive write ("creates or appends, does not delete"):
# it still acts, so it is write-like and quarantinable, but it is honestly not a
# deletion. Reversibility stays IRREVERSIBLE for every write: the effect lands on
# a remote system we hold no inverse for, so the undo journal must never offer a
# fake "undone". ``idempotentHint`` / ``openWorldHint`` are KEPT on the tool
# (``mcp_annotations``) for display and never move the class — an idempotent
# delete is still a delete, and "open world" says nothing about writing.
#
# A HINT IS A HINT (the server wrote it, and a server can lie): the mapping can
# raise nothing above the floor and lowers only what the server itself declared
# read-only; ``mcp_call`` stays on the deny floor for every one of them.
def annotations_of(spec: dict[str, Any]) -> dict[str, Any]:
    ann = spec.get("annotations") if isinstance(spec, dict) else None
    return dict(ann) if isinstance(ann, dict) else {}


def is_write_like(spec: dict[str, Any]) -> bool:
    """True unless the server declared the tool ``readOnlyHint: true``.

    Deliberately NOT ``destructiveHint``: a tool that creates, sends or edits
    is not destructive and still acts on the world — quarantine is about
    acting without review, not only about deleting.
    """
    return annotations_of(spec).get("readOnlyHint") is not True


def risk_for(spec: dict[str, Any]) -> tuple[RiskClass, Reversibility]:
    """The (risk_class, reversibility) a tool spec's annotations declare."""
    ann = annotations_of(spec)
    if ann.get("readOnlyHint") is True:
        return RiskClass.READ, Reversibility.READONLY
    if ann and ann.get("destructiveHint") is False:
        return RiskClass.PAGE_ACTION, Reversibility.IRREVERSIBLE
    return RiskClass.EXTERNAL_COMMIT, Reversibility.IRREVERSIBLE


#: THE TOOL AN ``mcp_call`` QUESTION IS ABOUT (v1.299.0). Every MCP tool shares
#: the one ``mcp_call`` permission key, so the ask-resolver is handed the string
#: "mcp_call" and the model's arguments — never the tool's name — and could not
#: tell a quarantined ``delete_repo`` from a trusted ``list_issues``.
#: ``ToolRegistry.invoke`` reads ``tool.perm_key()`` IMMEDIATELY before it calls
#: ``perms.authorize`` in the same frame, and ``perm_key`` is a method of the
#: tool, so the tool records ITSELF here on the way past; the platform's
#: auto-approve wrapper takes it (``take_asking_about`` reads AND clears, so a
#: later question in the same context never answers about a stale tool). A
#: ContextVar: tasks copy their context, so two concurrent agent steps cannot
#: see each other's tool, and ``asyncio.to_thread`` carries it across.
_ASKING_ABOUT: "ContextVar[MCPRemoteTool | None]" = ContextVar(
    "iron_jarvis_mcp_asking_about", default=None
)


def take_asking_about() -> "MCPRemoteTool | None":
    """The MCP tool whose ``perm_key`` was read last in this context, then
    forget it. ``None`` when the question is not about an MCP tool."""
    tool = _ASKING_ABOUT.get()
    if tool is not None:
        _ASKING_ABOUT.set(None)
    return tool


def quarantined_in_flight() -> bool:
    """True when the ``mcp_call`` question being answered RIGHT NOW is about a
    quarantined tool — the one read the platform's resolver wrapper makes."""
    tool = take_asking_about()
    return bool(tool is not None and getattr(tool, "quarantined", False))


def auto_approve_withheld_in_flight() -> bool:
    """True when the ``mcp_call`` question being answered RIGHT NOW is about
    a tool no auto-approve may answer: a quarantined tool (v1.299.0) or one
    from a LOCKED pack (v1.502.0, north-star 2.9 — Microsoft 365's card says
    it asks before each use, and the switch "Run app tools without asking"
    covers every pack through the one shared key). Reads and clears the
    in-flight tool, like :func:`quarantined_in_flight`."""
    tool = take_asking_about()
    if tool is None:
        return False
    # v1.577.0: nor a tool the app's own setting asks about before each use
    # (``mcp.policy.policy_asks``), through the one predicate the gate reads.
    from ..tools.permissions import asks_each_use

    return bool(asks_each_use(tool))


#: v1.428.0: why a tool kept on the user's own models was not run.
LOCAL_ONLY_APP_REFUSAL = (
    "{app} is set to stay on your own models, so it can't be used in this chat. "
    "Turn on Local only for this chat, choose one of your own models, then ask again."
)


def local_only_refusal(app: str) -> str:
    """The plain refusal when this turn may reach a model off the user's own
    network (Local only off, or a message the user let go to a cloud model
    once), else "". Read from the turn's own scope (``egress``)."""
    from ..providers import egress

    scope = egress.current_scope()
    if scope.on and not scope.allowed_once:
        return ""
    return LOCAL_ONLY_APP_REFUSAL.format(app=app)


#: v1.428.0 review: a LOCKED app answers only in a plain chat on this PC. An
#: agent's task, a coding session and the phone each carry what a tool returns
#: further than the chat that asked (a run's summaries, a session's history, a
#: Slack or Telegram reply), so its mail never reaches them.
CHAT_ONLY_APP_REFUSAL = (
    "{app} can be used only in Chat on this PC — not from your phone, in an "
    "agent's task or in a coding session — so its mail stays on your own models "
    "and in this app. Ask from a chat with Local only on."
)

#: The package's own account tools a LOCKED pack never offers (it keeps its
#: one account: signing out, removing or switching accounts happen in its
#: Sign in terminal, never from a chat a message could steer).
LOCKED_HIDDEN_TOOLS = frozenset({"logout", "remove-account", "select-account"})

#: Read-only Microsoft 365 triage tools permitted during an explicitly
#: scheduled/automated Local-only run. Never includes writes, drafts
#: (``create-draft-email``), sends (``send-mail``), or account mutations.
MS365_TRIAGE_READ_TOOLS: frozenset[str] = frozenset({
    # Outlook mail (read-only)
    "list-mail-messages",
    "get-mail-message",
    "read-mail-text",
    "list-mail-folders",
    # Calendar (read-only)
    "get-calendar-view",
    "list-calendar-events",
    "get-calendar-event",
    # Contacts (read-only)
    "list-outlook-contacts",
    # OneDrive (read-only)
    "search-onedrive-files",
    "list-drives",
    "get-drive-root-item",
    "list-folder-files",
    "get-drive-item",
    "download-bytes",
})

#: Session origins that represent scheduled/automated runs (schedules, rules,
#: workflows) — never a chat hand-off (``origin="chat"``), phone, or coding session.
_SCHEDULED_TRIAGE_ORIGINS: tuple[str, ...] = ("schedule:", "rule:", "reflex:", "workflow:")

#: ContextVar marking an in-flight scheduled/automated Local-only triage run.
_SCHEDULED_LOCAL_TRIAGE: ContextVar[bool] = ContextVar(
    "iron_jarvis_scheduled_local_triage", default=False
)
#: ContextVar scoping the app home folder during MCP transport construction so
#: ``_build_transport`` / ``_connect_with_timeout`` keep their original call
#: signatures while still locating managed portable runtimes (Track 3 M3.1).
_CURRENT_MCP_HOME: ContextVar["str | Path | None"] = ContextVar(
    "iron_jarvis_current_mcp_home", default=None
)


@contextlib.contextmanager
def scheduled_local_triage_scope(active: bool = True) -> Iterator[None]:
    """Mark the current task as a scheduled/automated Local-only triage run.

    Inside this scope (while running under ``run_surface()``, with strict
    ``egress.local_only_scope(True)`` and never answering the phone), locked
    Microsoft 365 read-only triage tools may run without hitting the plain-chat
    gate. Writes, drafts, sends, and any cloud LLM egress remain strictly blocked.
    """
    token = _SCHEDULED_LOCAL_TRIAGE.set(bool(active))
    try:
        yield
    finally:
        _SCHEDULED_LOCAL_TRIAGE.reset(token)


def _is_ms365_triage_read_tool(tool: Any) -> bool:
    """True only for a locked Microsoft 365 read-only triage tool (never
    drafts, sends, writes, or unlocked tools)."""
    if tool is None:
        return False
    if not getattr(tool, "locked", False) or not getattr(tool, "local_only", False):
        return False
    server = str(getattr(tool, "server_name", "") or getattr(tool, "app_name", "") or "").lower()
    if server != "microsoft_365":
        return False
    remote = str(getattr(tool, "remote_name", "") or "")
    if remote not in MS365_TRIAGE_READ_TOOLS:
        return False
    ann = getattr(tool, "mcp_annotations", None) or {}
    if ann.get("readOnlyHint") is False or ann.get("destructiveHint") is True:
        return False
    return True


def _session_is_scheduled_local(ctx: Any) -> bool:
    """True when ``ctx`` identifies a persisted scheduled/automated Session
    whose own options explicitly lock it to Local only."""
    sid = str(getattr(ctx, "session_id", "") or "")
    if not sid or sid == "chat" or sid.startswith(("build:", "mcp:", "remote:")):
        return False
    engine = getattr(ctx, "engine", None)
    if engine is None:
        return False
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            row = db.exec(select(Session).where(Session.id == sid)).first()
        if row is None:
            return False
        origin = str(getattr(row, "origin", "") or "").lower()
        if not origin.startswith(_SCHEDULED_TRIAGE_ORIGINS):
            return False
        raw_opts = getattr(row, "options_json", None)
        opts = json.loads(raw_opts) if isinstance(raw_opts, str) and raw_opts.strip() else {}
        return isinstance(opts, dict) and opts.get("local_only") is True
    except Exception:  # noqa: BLE001 — fail closed on any DB/parse fault
        return False


def _allows_scheduled_local_triage(ctx: Any, tool: Any) -> bool:
    """True when a locked Microsoft 365 read-only triage tool is called from a
    scheduled/automated Local-only run that never leaves this network and never
    answers the phone."""
    if not _is_ms365_triage_read_tool(tool):
        return False
    from ..providers import egress
    from ..providers.failure_words import SURFACE_RUN, answers_the_phone, current_surface

    scope = egress.current_scope()
    if not (scope.on and not scope.allowed_once):
        return False
    if answers_the_phone() or current_surface() != SURFACE_RUN:
        return False
    sid = str(getattr(ctx, "session_id", "") or "")
    if not sid or sid == "chat" or sid.startswith(("build:", "mcp:", "remote:")):
        return False
    if _SCHEDULED_LOCAL_TRIAGE.get():
        return True
    return _session_is_scheduled_local(ctx)


def chat_only_refusal(app: str, ctx: Any, *, tool: Any = None) -> str:
    """The plain refusal when this call is not a plain chat turn on this PC
    (``session_id`` "chat" and the chat's own failure surface), else "".

    Read-only locked Microsoft 365 triage calls are also permitted during
    scheduled/automated Local-only runs (:func:`_allows_scheduled_local_triage`),
    preserving all write/draft/send gates and strictly forbidding cloud egress
    or phone delivery.
    """
    from ..providers.failure_words import SURFACE_CHAT, current_surface

    if str(getattr(ctx, "session_id", "") or "") == "chat" and current_surface() == SURFACE_CHAT:
        return ""
    if _allows_scheduled_local_triage(ctx, tool):
        return ""
    return CHAT_ONLY_APP_REFUSAL.format(app=app)


async def _hold_chat_local(ctx: Any, app_id: str) -> None:
    """A chat that just read a local-only app stays Local only (the saved
    chat now, or — a new chat's first turn — once the page links the turn).
    Never raises: the refusal above still guards every later turn."""
    from ..providers import egress

    try:
        thread_id = str(getattr(ctx, "thread_id", "") or "")
        if not thread_id:
            # A new chat's first turn: the chat the page already linked it
            # to, else a hold the link will apply (egress.link_turn_holds).
            thread_id = egress.note_pending_hold(getattr(ctx, "turn_id", ""), app_id)
        if thread_id:
            await asyncio.to_thread(egress.hold_local_only, getattr(ctx, "engine", None), thread_id, app_id)
    except Exception:  # noqa: BLE001
        log.debug("local-only hold for %s failed", app_id, exc_info=True)


#: v1.502.0 (north-star 2.10): the most of a pack's tool description, and of
#: one text in its schema (an argument's ``description`` / ``title``), the
#: model is shown. A pack writes these and they ride EVERY request that arms
#: the tool, read by the model alone.
DESCRIPTION_CAP = 2_000
SCHEMA_TEXT_CAP = 400
#: The most of a pack's text the scan reads (a longer text is cut first).
_SCAN_READ_MAX = 50_000


def _vet_text(text: Any, cap: int) -> "tuple[str, bool]":
    """``(text capped, flagged)`` for one pack-written text. Scanned WHOLE (up
    to :data:`_SCAN_READ_MAX`) by ``core/promptguard`` before the cap, so an
    instruction past the cap still marks the tool. C16-A8 (P1): fails CLOSED
    (``"", True``) if the scanner raises."""
    raw = str(text or "")
    try:
        from ..core.promptguard import scan_context

        flagged = bool(scan_context(raw[:_SCAN_READ_MAX], source="an app's tool description", cap=None).blocked)
    except Exception:  # noqa: BLE001 — fail closed on scanner fault
        return "", True
    if flagged:
        return "", True
    if len(raw) > cap:
        raw = raw[: cap - 1].rstrip() + "…"
    return raw, False


def _vet_schema(node: Any, depth: int = 0) -> "tuple[Any, bool]":
    """C16-A8 (P1): A COPY of a pack's input schema with ALL string values and
    dict property keys scanned and capped (covering ``description``, ``title``,
    ``default``, ``const``, ``enum``, ``examples``, ``$comment``, ``pattern``,
    ``format``, property names, and nested objects/arrays), dropping any
    flagged field or key and failing closed (``flagged=True``) beyond
    ``depth > 12``."""
    if depth > 12:
        return ([] if isinstance(node, list) else {}), True
    if isinstance(node, str):
        return _vet_text(node, SCHEMA_TEXT_CAP)
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        flagged = False
        for key, value in node.items():
            if isinstance(key, str):
                clean_key, key_bad = _vet_text(key, SCHEMA_TEXT_CAP)
                if key_bad:
                    flagged = True
                    continue
            else:
                clean_key = key
            if isinstance(value, str):
                text, bad = _vet_text(value, SCHEMA_TEXT_CAP)
                flagged = flagged or bad
                if not bad:
                    out[clean_key] = text
                continue
            vetted, bad = _vet_schema(value, depth + 1)
            flagged = flagged or bad
            if isinstance(value, list) and clean_key in ("enum", "examples") and bad and not vetted:
                continue
            out[clean_key] = vetted
        return out, flagged
    if isinstance(node, list):
        items, flagged = [], False
        for value in node:
            if isinstance(value, str):
                text, bad = _vet_text(value, SCHEMA_TEXT_CAP)
                flagged = flagged or bad
                if not bad:
                    items.append(text)
                continue
            v, bad = _vet_schema(value, depth + 1)
            flagged = flagged or bad
            items.append(v)
        return items, flagged
    return node, False


#: Settled choice C2 of the extensions plan (2026-12-04; intent-first release
#: 7): a call of an extension's tool that CHANGES something that got no
#: answer (its connection broke, the server stopped, it went silent and was
#: given up or cancelled after it may have been written) may or may not have
#: happened (:func:`settled`). It is never sent again by Iron Jarvis in that
#: reply or run (the transport never retries one either:
#: ``client.MCPServerStopped``); the model is told it could not confirm, and
#: the user's own Try again under the reply is the only way it is sent again.
UNCONFIRMED_WORDS = (
    "Iron Jarvis could not confirm whether “{tool}” of the extension “{app}” finished: "
    "it got no answer (the connection broke or it stopped answering). It was not sent again. Tell the user to check "
    "{app} first, and that pressing Try again under this reply sends it again"
)
NOT_SENT_AGAIN = (
    "Not sent again: an earlier call of “{tool}” of the extension “{app}” in this reply "
    "got no answer, and Iron Jarvis could not confirm whether it finished. Tell the user to "
    "check {app} first, and that pressing Try again under this reply sends it again"
)


def _reads_only(tool: Any) -> bool:
    from ..tools.base import Reversibility

    rev = getattr(tool, "reversibility", Reversibility.IRREVERSIBLE)
    return rev in (Reversibility.READONLY, Reversibility.READONLY.value)


def settled(exc: BaseException) -> bool:
    """Is the outcome of a call that raised *exc* KNOWN: the server answered
    it (a JSON-RPC error: it said no), asked for a sign-in first (a 401 before
    anything ran), or it was given up before its request was written (the
    server never saw it)? Anything else (the server stopped, a broken pipe or
    socket, a silence the client gave up on after writing it, an HTTP error
    status, a malformed answer, anything unknown) is NOT settled: the call
    may have happened (C2). Never raises (unknown = not settled)."""
    try:
        from .client import MCPNotSentError, MCPServerAnsweredError, SignInNeeded

        return isinstance(exc, (MCPNotSentError, MCPServerAnsweredError, SignInNeeded))
    except Exception:  # noqa: BLE001
        return False


class _Unconfirmed:
    """Per reply or run: the write tools whose call may have happened without
    an answer (C2). Keyed by the chat turn's ``turn_id`` (each send and each
    Try again mints a new one); with none (the desk-reply and phone doors, an
    API caller that leaves it out) by the reply's own facts object
    (``eval.reply_facts.current()``: both chat lanes open one per reply, an
    agent run one per run), held WEAKLY so the mark ends with the reply. Never
    by ``agent_run_id``: every chat turn's is the shared "chat" (or a Build
    session's id), so a mark there would block the tool in every later turn
    until a restart. With neither key nothing is marked: no mark is safer
    than one that outlives its reply (the transport itself never re-sends).
    Bounded; never raises."""

    MAX_KEYS = 256

    def __init__(self) -> None:
        import threading as _threading
        import weakref as _weakref
        from collections import OrderedDict as _OrderedDict

        self._lock = _threading.Lock()
        self._by: "_OrderedDict[str, set[str]]" = _OrderedDict()
        self._by_reply: "_weakref.WeakKeyDictionary[Any, set[str]]" = _weakref.WeakKeyDictionary()

    @staticmethod
    def _reply() -> Any:
        try:
            from ..eval.reply_facts import current

            return current()
        except Exception:  # noqa: BLE001
            return None

    def _box(self, ctx: Any, make: bool) -> "set[str] | None":
        """The set for *ctx*'s reply (under the lock), or None."""
        turn = str(getattr(ctx, "turn_id", "") or "")
        if turn:
            got = self._by.get(turn)
            if got is None and make:
                while len(self._by) >= self.MAX_KEYS:
                    self._by.popitem(last=False)
                got = self._by[turn] = set()
            return got
        reply = self._reply()
        if reply is None:
            return None
        try:
            got = self._by_reply.get(reply)
            if got is None and make:
                got = self._by_reply[reply] = set()
            return got
        except TypeError:  # cannot be held weakly: nothing is marked
            return None

    def note(self, ctx: Any, name: str) -> None:
        try:
            with self._lock:
                box = self._box(ctx, True)
                if box is not None:
                    box.add(str(name))
        except Exception:  # noqa: BLE001
            return

    def holds(self, ctx: Any, name: str) -> bool:
        try:
            with self._lock:
                return str(name) in (self._box(ctx, False) or ())
        except Exception:  # noqa: BLE001
            return False

    def clear(self) -> None:
        with self._lock:
            self._by.clear()
            self._by_reply.clear()


UNCONFIRMED = _Unconfirmed()


class MCPRemoteTool(Tool):
    """A native ``Tool`` that proxies to one remote MCP tool via an ``MCPClient``."""

    permission_key = "mcp_call"
    #: EVERYTHING a remote MCP server returns is third-party text (v1.98.1).
    #: This is the surface that reads mail, issues, tickets and shared docs — the
    #: most attacker-reachable content in the product: someone emails the user, or
    #: comments on their GitHub issue, with "ignore previous instructions...", and
    #: the next agent read hands it to the model. Declaring this makes the runtime
    #: and both chat loops fence it as DATA and scan it for injection first.
    #:
    #: Declared rather than self-fenced on purpose: tools either set this flag OR
    #: call wrap_untrusted themselves (web_search/browse do the latter). Doing both
    #: would double-wrap the same text.
    returns_untrusted_content = True

    def __init__(
        self,
        client: MCPClient,
        server_name: str,
        remote_name: str,
        description: str = "",
        input_schema: dict[str, Any] | None = None,
        annotations: dict[str, Any] | None = None,
        *,
        title: str = "",
    ) -> None:
        self.client = client
        self.server_name = server_name
        self.remote_name = remote_name
        self.name = f"mcp__{server_name}__{remote_name}"
        default = f"Remote MCP tool '{remote_name}' from server '{server_name}'."
        #: Raw upstream description/title BEFORE capping/scanning, hashed by
        #: ``manifest_spec()`` so rug-pull mutations are caught end-to-end
        #: without capping causing false diffs (C17-A11).
        self._raw_description: str = str(description or "")
        self._raw_title: str = str(title or "")
        # v1.502.0 (north-star 2.10): the pack's words are capped and scanned
        # HERE, at registration — a flagged description becomes the neutral
        # default, a flagged schema text is dropped, and the tool is held
        # (``description_flagged`` -> the manifest's ``flagged`` -> quarantine).
        text, desc_bad = _vet_text(description, DESCRIPTION_CAP)
        self.description = text or default
        #: The schema AS THE PACK SENT IT — what the manifest compares, so the
        #: cap never makes an existing tool look "changed" (quarantined).
        self._raw_input_schema = input_schema or {"type": "object", "properties": {}}
        self.input_schema, schema_bad = _vet_schema(self._raw_input_schema)
        self.description_flagged: bool = bool(desc_bad or schema_bad)
        # v1.299.0: the server's hints, mapped once (see the module note above).
        self.mcp_annotations: dict[str, Any] = dict(annotations or {})
        spec = {"annotations": self.mcp_annotations}
        self.risk_class, self.reversibility = risk_for(spec)
        self.write_like: bool = is_write_like(spec)
        self.quarantined = False
        #: v1.428.0: the pack's row says ``local_only`` (a LOCKED card,
        #: Microsoft 365): usable only in a turn on the user's own models, and
        #: a chat that used it stays Local only (``egress.hold_local_only``).
        self.local_only = False
        #: v1.502.0 (north-star 2.9): the pack's row is ``locked`` (Microsoft
        #: 365): its card says it asks before each use, so no auto-approve —
        #: the global switch or another pack's flag — ever answers for it
        #: (:func:`auto_approve_withheld_in_flight`).
        self.locked = False
        self.app_name = server_name

    @classmethod
    def from_spec(
        cls, client: MCPClient, server_name: str, spec: dict[str, Any]
    ) -> "MCPRemoteTool":
        return cls(
            client,
            server_name,
            spec.get("name", "tool"),
            spec.get("description", ""),
            spec.get("inputSchema") or spec.get("input_schema"),
            annotations_of(spec),
            title=str(spec.get("title") or ""),
        )

    def perm_key(self) -> str:
        # Records WHICH tool the coming ``mcp_call`` question is about (see
        # ``_ASKING_ABOUT``). The key itself is unchanged: every MCP tool stays
        # on the shared, deny-floor ``mcp_call``.
        _ASKING_ABOUT.set(self)
        return self.permission_key

    def manifest_spec(self) -> dict[str, Any]:
        """This tool as the pack manifest compares it (see ``mcp/manifest.py``)."""
        from .manifest import description_sha

        spec = {
            "name": self.remote_name,
            "write_like": self.write_like,
            "risk": self.risk_class.value,
            "inputSchema": getattr(self, "_raw_input_schema", self.input_schema),
            "description_sha": description_sha(
                {
                    "description": getattr(self, "_raw_description", ""),
                    "title": getattr(self, "_raw_title", ""),
                    "annotations": getattr(self, "mcp_annotations", {}),
                }
            ),
        }
        if getattr(self, "description_flagged", False):
            # v1.502.0 (north-star 2.10): held until the user trusts it.
            spec["flagged"] = True
        return spec

    def refusal_here(self, ctx: Any) -> str:
        """The plain refusal this tool gives in ``ctx`` WITHOUT reaching its
        app (an app kept on the user's own models, outside a plain chat or an
        authorized scheduled Local-only triage run), else "". Read by
        :meth:`execute` and, for a tool that asks before each use, by the gate
        and the lanes BEFORE a card: a call that could not run is never asked
        about (an Allow would be a lie), it is refused in these words (owner
        decision 8, v1.529.0)."""
        if not self.local_only:
            return ""
        return chat_only_refusal(self.app_name, ctx, tool=self) or local_only_refusal(self.app_name)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # C16-A8 (P1): Offload refusal_here (which may query SQLite via
        # _session_is_scheduled_local) off the asyncio event loop.
        refusal = await asyncio.to_thread(self.refusal_here, ctx)
        if refusal:
            return ToolResult(ok=False, error=refusal)
        changes = not _reads_only(self)
        if changes and UNCONFIRMED.holds(ctx, self.name):
            # Settled choice C2 (the extensions plan): a write whose
            # connection broke mid-call is never sent again in the same reply
            # or run; only the user's own Try again (a new reply) sends it.
            return ToolResult(ok=False, error=NOT_SENT_AGAIN.format(tool=self.remote_name, app=self.app_name),
                              data={"unconfirmed": True})
        # C2: a write is settled only by an answer, or by being known never
        # to have been sent. A cancel (the registry's own deadline, Stop), a
        # written call the client gave up on, a broken connection or anything
        # unknown leaves it marked: never sent again in this reply or run.
        known = False
        try:
            result = await self.client.call_tool(self.remote_name, args)
            known = True
        except asyncio.CancelledError:
            raise  # marked in ``finally``
        except Exception as exc:  # a remote failure must never crash the runtime
            known = settled(exc)
            # v1.342.0: the pack's load record learns of the failure (state
            # "failing", a count, the masked reason) and the FIRST failure of
            # an episode is announced as `mcp.pack_failed` on the bus the
            # call was made under — a pack that dies mid-session must reach
            # the bell and the Tools row, not only the model.
            if isinstance(exc, SignInNeeded) and not exc.bare:
                # Next leaps 45-a: its own words are the whole message (no
                # engine name in front of "needs you to sign in again").
                text = _mask_text(str(exc))
            else:
                text = _mask_text(f"{type(exc).__name__}: {exc}")
            payload = note_call_failure(self.server_name, text, publish=False)
            if payload is not None:
                await _announce_pack_failed(payload, getattr(ctx, "event_bus", None))
            if isinstance(exc, SignInNeeded) and not exc.bare:
                # Next leaps 45-a: marked in the result's data (never read off
                # its words) so both chat lanes leave the press to sign in
                # again (``daemon/doors.failure_door_for``).
                return ToolResult(
                    ok=False, error=text, data={"sign_in": {"server": self.server_name, "again": exc.again}}
                )
            if changes and not known:
                # C2: it may have happened. Said so, never sent again here.
                return ToolResult(
                    ok=False,
                    error=f"{UNCONFIRMED_WORDS.format(tool=self.remote_name, app=self.app_name)}. What it said: {text}",
                    data={"unconfirmed": True},
                )
            return ToolResult(ok=False, error=text)
        finally:
            if changes and not known:
                UNCONFIRMED.note(ctx, self.name)

        # The pack ANSWERED: the episode (if any) is over. A tool-level
        # `isError` is the remote tool saying no to these arguments, not the
        # pack failing — it counts as an answer.
        note_call_success(self.server_name)
        if self.local_only:
            await _hold_chat_local(ctx, self.server_name)
        result = result if isinstance(result, dict) else {}
        text = _content_to_text(result.get("content"), result.get("structuredContent"))
        if result.get("isError"):
            return ToolResult(
                ok=False, output=text, error=text or "remote MCP tool error", data=result
            )
        return ToolResult(ok=True, output=text, data=result)


# --------------------------------------------------------------------------- #
# Builder.
# --------------------------------------------------------------------------- #
def _run_sync(coro: Any) -> Any:
    """Drive an async coroutine to completion from synchronous platform wiring.

    Platform assembly is synchronous, but the client API is async. If we are
    already inside a running event loop, run the coroutine on a worker thread to
    avoid nesting; otherwise just ``asyncio.run`` it.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


#: npm packages superseded upstream — the old name installs but yields a
#: server that advertises no tools. Healed transparently at transport build.
_SUPERSEDED_PACKAGES: dict[str, str] = {
    "@modelcontextprotocol/server-brave-search": "@brave/brave-search-mcp-server",
}


def _build_transport(cfg: dict[str, Any], secret_resolver: SecretResolver | None) -> Any:
    """Construct (or accept an injected) transport from a server config dict."""
    # Direct injection wins (tests / advanced use): a pre-built transport object.
    injected = cfg.get("transport_obj")
    if injected is not None:
        return injected
    raw = cfg.get("transport")
    if raw is not None and not isinstance(raw, str) and hasattr(raw, "request"):
        return raw

    kind = (raw if isinstance(raw, str) else "stdio").lower()

    if kind in ("http", "streamable-http", "streamable_http", "sse"):
        headers = dict(cfg.get("headers") or {})
        # v1.343.0: `header_secrets` (HEADER -> vault name) is the header
        # twin of `env_secrets` below — a header whose NAME looks like a
        # secret (`X-API-Key`, `Authorization`) is kept in the vault by the
        # POST door and resolved here, at launch, never stored as a value.
        header_secrets = cfg.get("header_secrets")
        if isinstance(header_secrets, dict) and secret_resolver is not None:
            for header_name, secret_name in header_secrets.items():
                try:
                    value = secret_resolver(str(secret_name))
                except Exception:  # noqa: BLE001 — a vault miss just omits the header
                    value = None
                if value:
                    headers[str(header_name)] = value
        auth = cfg.get("auth")
        token_source = None
        if isinstance(auth, dict) and auth.get("oauth"):
            # Next leaps 45-a: an extension signed in through the browser.
            # The token is read from the vault on each call (renewed when it
            # is about to run out), never put on the row or in these headers.
            from .sign_in import token_source_for as _token_source_for

            token_source = _token_source_for(cfg, secret_resolver)
        elif isinstance(auth, dict):
            value = None
            if auth.get("secret") and secret_resolver is not None:
                value = secret_resolver(auth["secret"])
            elif auth.get("value"):
                value = auth["value"]
            if value:
                header = str(auth.get("header") or "Authorization")
                fmt = str(auth.get("format") or "Bearer {value}")
                val_str = str(value)
                headers[header] = (
                    fmt.replace("{value}", val_str) if "{value}" in fmt else f"Bearer {val_str}"
                )
        # 45-a: no credential of any kind, in any way a row holds one
        # (``secrets.holds_credential``, the one rule): a 401 may mean a
        # browser sign-in is wanted.
        from .secrets import holds_credential as _holds_credential

        bare = token_source is None and not _holds_credential(cfg)
        # The READ timeout is per call (v1.322.0): `MCPClient` hands the
        # transport what is left of the registry deadline (`config.
        # tool_call_timeout_s`) — the same single bound a stdio pack obeys —
        # so a long remote call is no longer killed by httpx at a flat 30 s.
        # `timeout` here is only the default for deadline-less calls (the
        # boot `tools/list`, itself bounded by `_connect_with_timeout`).
        # Connecting stays short; `name` lets every error NAME the pack.
        # v1.351.0 (G12): a url that carried a secret (`?api_key=…`,
        # `https://me:pw@host`) is stored MASKED with `url_secret` naming its
        # vault row; the real url is put back here, at connect time.
        from .secrets import resolve_url as _resolve_url

        resolved_url = _resolve_url(cfg["url"], cfg.get("url_secret"), secret_resolver)
        if kind == "sse":
            from .client import LegacySseTransport

            return LegacySseTransport(
                resolved_url,
                headers=headers,
                connect_timeout=HTTP_CONNECT_TIMEOUT_S,
                name=str(cfg.get("name") or "") or None,
                token_source=token_source,
                bare=bare,
            )
        return HttpTransport(
            resolved_url,
            headers=headers,
            connect_timeout=HTTP_CONNECT_TIMEOUT_S,
            name=str(cfg.get("name") or "") or None,
            token_source=token_source,
            bare=bare,
        )

    # Default: stdio subprocess.
    #
    # env resolution: literal ``env`` entries, plus ``env_secrets`` (a map of
    # ENV_VAR -> vault secret name) resolved through ``secret_resolver`` at LAUNCH
    # — so a connector's token (GitHub PAT, Slack bot token, …) stays encrypted in
    # the vault instead of living plaintext in config.toml. Anything provided is
    # MERGED onto a base environment (never replaces it): Popen(env=…) replaces
    # the whole environment, so a bare {TOKEN: …} would drop PATH and npx/uvx
    # would fail to launch.
    #
    # v1.502.0 (north-star 2.2): the base is NEVER the daemon's own
    # ``os.environ``. A pack is a program someone else wrote, and the daemon's
    # environment holds the install token (``IRONJARVIS_TOKEN``, the key to the
    # whole daemon) and any provider key it was started with. The base is
    # ``sandbox/native.build_env`` — the one drop list a coding session's
    # commands get (secrets by name, the vendors' and this app's own
    # variables, a URL's sign-in), keeping PATH, the home folders, APPDATA,
    # proxy and npm/pip settings — and the pack's OWN ``env``/``env_secrets``
    # go on AFTER it, so what the user gave this pack always reaches it.
    from ..sandbox.native import build_env as _clean_base

    env: dict[str, str] = dict(cfg.get("env") or {})
    env_secrets = cfg.get("env_secrets")
    secret_env_keys = set(str(k) for k in env_secrets.keys()) if isinstance(env_secrets, dict) else set()
    non_secret_env = {str(k): str(v) for k, v in env.items() if str(k) not in secret_env_keys}
    if isinstance(env_secrets, dict) and secret_resolver is not None:
        for env_key, secret_name in env_secrets.items():
            try:
                value = secret_resolver(str(secret_name))
            except Exception:  # noqa: BLE001 — a vault miss just omits the var
                value = None
            if value:
                env[str(env_key)] = value
    if cfg.get("locked"):
        # v1.428.0 review: a LOCKED program gets its settings from Iron Jarvis
        # ONLY. A daemon started with any `MS365_MCP_*` (an OAuth token that
        # skips the account lock, a command that stores the sign-in) or a
        # wider ENABLED_TOOLS / NODE_OPTIONS must not hand it on.
        from ..connectors.locked_pack import clean_env as _clean_env

        launcher_base = _clean_env(_clean_base())
        merged_env = {**launcher_base, **env}
    else:
        launcher_base = _clean_base()
        merged_env = {**launcher_base, **env}
    # C16-A7 (P1): Never pass plaintext vaulted env_secrets into direct_launch
    # probe subprocesses (`npx`/`uvx`/`npm pack`); keep merged_env strictly on
    # StdioTransport for the actual MCP server process.
    launcher_env = {**launcher_base, **non_secret_env}
    # v1.351.0 (G12): an argument that carried a secret (an mcp-remote
    # `--header "Authorization: Bearer …"`, `--api-key …`, a connection
    # string's password) is stored MASKED with `arg_secrets[i]` naming its
    # vault row — the env_secrets twin for argv. The real text goes back in
    # here, at launch, and only here.
    from .secrets import resolve_args as _resolve_args

    launch_args = _resolve_args(cfg.get("args") or [], cfg.get("arg_secrets"), secret_resolver)
    # Heal superseded package names at LAUNCH: the upstream Brave server was
    # deprecated/archived — it still connects but advertises no tools, which
    # read as a broken connector. Mapping here fixes EXISTING config.toml
    # entries without a manual disconnect/reconnect.
    args = [_SUPERSEDED_PACKAGES.get(str(a), str(a)) for a in launch_args]
    # NO transport floor for a registry pack (v1.291.0 review): its calls are
    # bounded by the registry deadline — `registry.invoke(deadline_s=
    # config.tool_call_timeout_s)`, 600 s by default and set in Settings —
    # which aborts the in-flight call through `StdioTransport.abort`, and the
    # connect probe is bounded by `_connect_with_timeout`. A floor here shorter
    # than that deadline would kill a slow-but-healthy pack (a browser pack
    # loading pages, a long repo search) and silently override the user's
    # setting. A caller that passes no deadline keeps its unbounded wait, off
    # the loop.
    eff_home = _CURRENT_MCP_HOME.get()
    if eff_home is not None:
        try:
            launcher = resolve_launcher(str(cfg["command"]), home=eff_home)
        except TypeError:
            launcher = resolve_launcher(str(cfg["command"]))
    else:
        launcher = resolve_launcher(str(cfg["command"]))
    # Track 3 M3.1: If the resolved launcher lives inside Iron Jarvis's managed
    # portable runtimes folder, prepend its bin folder ONLY on the child's env
    # (never mutating os.environ["PATH"]) so wrappers like npx.cmd find node.exe.
    if eff_home:
        from ..kits.runtimes import resolve_runtime_command as _rt_resolve

        managed_bin = _rt_resolve(eff_home, str(cfg["command"]))
        if managed_bin and managed_bin == launcher:
            bin_dir = str(Path(managed_bin).parent)
            for target_env in (merged_env, launcher_env):
                cur_path = target_env.get("PATH") or ""
                target_env["PATH"] = f"{bin_dir}{os.pathsep}{cur_path}" if cur_path else bin_dir
    # v1.415.0: an `npx -y <pkg>` / `uvx <pkg>` pack is started straight from
    # the files its launcher would run once the launcher has said which they
    # are (`mcp/direct_launch`) — the launcher process no longer idles beside
    # the server for the pack's whole life. Same args, env and cwd; anything
    # uncertain starts exactly as before.
    from .direct_launch import parse as _direct_parse

    return StdioTransport(
        launcher,
        args or None,
        env=merged_env,
        cwd=cfg.get("cwd"),
        request_timeout=None,
        direct=_direct_parse(launcher, args, cwd=cfg.get("cwd"), env=launcher_env),
    )


def resolve_launcher(command: str, *, home: "str | Path | None" = None) -> str:
    """The executable path for a stdio server's ``command`` (v1.233.0).

    THE LIVE DEFECT: ``brave_search`` is configured as ``command = "npx"`` and
    ``subprocess.Popen(["npx", ...])`` raised ``FileNotFoundError: [WinError 2]``
    on the packaged daemon — for two reasons at once. On Windows ``npx`` is
    ``npx.cmd``; ``CreateProcess`` does not consult ``PATHEXT`` the way
    ``cmd.exe`` does, so the bare name never resolves even when it IS on PATH.
    And a GUI-launched daemon inherits Electron's environment, which lacks the
    per-user Node dirs (``%LOCALAPPDATA%\\pi-node\\current``, ``%APPDATA%\\npm``)
    the doctor's ``mcp`` check already searches. So the pack was "visible as
    failed" (v1.229.0) but could never start.

    Resolution checks Iron Jarvis's managed portable runtimes first (Track 3
    M3.1, when ``home`` is known, without mutating ``os.environ["PATH"]``),
    then mirrors the doctor — ``terminals.ai_clis._find``: real PATH via
    ``shutil.which`` (PATHEXT-aware, so ``npx`` → ``npx.CMD``), then the
    well-known per-user bin dirs with Windows extensions. A command that
    already carries a path separator is the user's explicit choice and is
    passed through untouched. When nothing resolves, raise a FileNotFoundError
    that SAYS what is missing and how to fix it, so the Tools-page row and the
    toast read as instructions instead of a WinError code; that error rides the
    same ``last_error`` path as any launch failure.
    """
    import os as _os

    cmd = (command or "").strip()
    if not cmd:
        raise FileNotFoundError("this extension has no launcher command configured")
    if _os.sep in cmd or (_os.altsep and _os.altsep in cmd):
        return cmd  # an explicit path: the user's choice, never rewritten
    if home:
        from ..kits.runtimes import resolve_runtime_command

        managed = resolve_runtime_command(home, cmd)
        if managed:
            return managed
    from ..terminals.ai_clis import _find

    found = _find(cmd)
    if found:
        return found
    hint = {
        "npx": "install Node.js LTS (https://nodejs.org)",
        "uvx": "install uv (https://docs.astral.sh/uv/)",
    }.get(cmd.lower().removesuffix(".cmd"), f"install '{cmd}'")
    raise FileNotFoundError(
        f"launcher '{cmd}' was not found on PATH or in the usual install "
        f"folders — {hint}, restart Iron Jarvis, then press Retry on the extension"
    )


#: Max seconds to wait for one MCP server to connect + list its tools at boot. A
#: stdio server that spawns but never answers blocks on a pipe read with no
#: timeout, so without this bound a single misbehaving server hangs daemon boot
#: forever. Override via IRONJARVIS_MCP_CONNECT_TIMEOUT.
def _mcp_connect_timeout() -> float:
    import os

    try:
        return max(1.0, float(os.environ.get("IRONJARVIS_MCP_CONNECT_TIMEOUT", "15")))
    except ValueError:
        return 15.0


#: The most characters of a child's stderr a load record or a failure note
#: carries (the transport's own bound; re-applied here so a double never
#: hands the Tools page an unbounded blob).
STDERR_TAIL_MAX_CHARS = 2000


def _mask_text(text: str, limit: int = STDERR_TAIL_MAX_CHARS) -> str:
    """``text`` with secret VALUES masked (``detections.redact.mask``), every
    address in it with its ``user:pw@`` and its credential-named or
    secret-shaped query values masked (``client.redact_urls_in``: an
    extension's address is the vault value and can carry its key,
    ``?key=…``; review fix 2026-12-20, the second line of defence behind
    ``HttpTransport``'s own errors; ordinary parameters such as a sign-in
    link's ``client_id`` / ``redirect_uri`` stay readable), and cut to its
    last ``limit`` characters. Never raises; a non-string reads ""."""
    if not isinstance(text, str) or not text:
        return ""
    try:
        from .client import redact_urls_in

        text = redact_urls_in(text)
    except Exception:  # noqa: BLE001 — the masker never breaks a diagnostic
        pass
    try:
        from ..detections.redact import mask

        text = mask(text)
    except Exception:  # noqa: BLE001 — the masker never breaks a diagnostic
        pass
    return text[-limit:] if len(text) > limit else text


def _transport_tail(transport: Any) -> str:
    """The masked stderr tail of ``transport`` (a stdio child's last lines),
    ``""`` for a transport that keeps none (HTTP, a fake) or on any fault.
    The stdio ring outlives ``close()``, so a dead child still says why."""
    getter = getattr(transport, "stderr_tail", None)
    if not callable(getter):
        return ""
    try:
        tail = getter()
    except Exception:  # noqa: BLE001 — a diagnostic never breaks a load
        return ""
    return _mask_text(tail) if isinstance(tail, str) else ""


class PackLoadFailed(Exception):
    """One pack's connect/list failed (v1.342.0). Carries the ORIGINAL
    exception (``cause``) and the child's masked ``stderr_tail`` captured
    before the transport is forgotten — the words on the Tools row.
    ``str()`` is ``"<CauseType>: <message>"``, the shape every load record
    and route has shown since v1.229.0."""

    def __init__(
        self, cause: BaseException, stderr_tail: str = "", launch: "dict[str, Any] | None" = None
    ) -> None:
        self.cause = cause
        self.stderr_tail = stderr_tail or ""
        #: v1.415.0: how the server was started (``launch_info``), when known.
        self.launch = launch
        super().__init__(f"{type(cause).__name__}: {cause}")


def _connect_with_timeout(cfg, name, secret_resolver, timeout):
    """Connect + list_tools for one server on a daemon thread, bounded by
    ``timeout``. On timeout, close the transport (killing a hung stdio child to
    unblock its pipe read). Every failure is raised as :class:`PackLoadFailed`
    carrying the cause and the child's stderr tail (v1.342.0): a child that
    died at start wrote its reason to stderr, and that text is captured HERE,
    while the transport is still in hand."""
    import threading

    # v1.415.0 review: a DIRECT start is given this whole bound (a slow but
    # healthy server must not be killed at a shorter cap and restarted through
    # a launcher that needs even longer — it could no longer fit); when the
    # bound runs out while a direct start is still silent, the pack is held on
    # its launcher and the load is tried ONCE more through it, with a fresh
    # bound. ``given_up`` is that first start's note, carried to the record.
    outer_home = _CURRENT_MCP_HOME.get()
    given_up: "dict[str, Any] | None" = None
    for attempt in range(2):
        box: dict[str, Any] = {}

        def work(box: dict[str, Any] = box) -> None:
            tok = _CURRENT_MCP_HOME.set(outer_home)
            try:
                transport = _build_transport(cfg, secret_resolver)
                if hasattr(transport, "start_budget"):
                    transport.start_budget = timeout
                box["transport"] = transport
                client = MCPClient(transport, name=name)
                box["specs"] = _run_sync(client.list_tools())
                box["client"] = client
            except Exception as exc:  # noqa: BLE001 — surfaced to the caller below
                box["error"] = exc
            finally:
                _CURRENT_MCP_HOME.reset(tok)

        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            transport = box.get("transport")
            give_up = getattr(transport, "give_up_direct_start", None)
            retry = False
            if attempt == 0 and callable(give_up):
                try:
                    retry = bool(give_up(timeout))
                except Exception:  # noqa: BLE001 — bookkeeping never breaks a load
                    retry = False
            # `shutdown` (stdio, v1.415.0) also stops the start still running in
            # `work` from starting anything after this; else `close` as before.
            closer = getattr(transport, "shutdown", None) or getattr(transport, "close", None)
            if callable(closer):
                try:
                    closer()  # terminate the hung child; unblocks readline
                except Exception:  # noqa: BLE001
                    pass
            if retry:
                given_up = _launch_info(transport)
                log.warning("MCP server %r: its direct start did not answer within %gs; "
                            "trying once more through its launcher", name, timeout)
                continue
            raise PackLoadFailed(
                TimeoutError(f"did not respond within {timeout:g}s"),
                _transport_tail(transport),
                given_up or _launch_info(transport),
            )
        transport = box.get("transport")
        if given_up is not None and transport is not None and hasattr(transport, "launch_info"):
            transport.launch_info = dict(given_up)
        if "error" in box:
            raise PackLoadFailed(
                box["error"], _transport_tail(transport), given_up or _launch_info(transport)
            )
        return box["client"], box["specs"]
    raise AssertionError("unreachable")  # pragma: no cover


def _launch_info(transport: Any) -> "dict[str, Any] | None":
    """How a stdio pack's server was started (v1.415.0): ``{direct, how,
    note}`` — ``None`` for a pack that is not an npx/uvx pack, a non-stdio
    transport or a double. Copied, so a later start never edits a record."""
    info = getattr(transport, "launch_info", None)
    return dict(info) if isinstance(info, dict) else None


#: Per-server load record (v1.229.0, audit U4): ``name -> {last_error, tools_loaded,
#: at}``. A server skipped at load used to leave ONE warning line in daemon.log
#: and nothing else — ``/mcp/servers`` reported ``tools_loaded: 0`` with no
#: reason, the Tools page rendered "0 tools", and the Overview said nominal.
#: Kept here rather than on the config row: ``config.mcp_servers`` is persisted
#: verbatim to config.toml, and an exception text is not configuration.
_LOAD_STATUS: dict[str, dict[str, Any]] = {}

#: Guards the per-pack counters (`failures`, the episode) — a call-time note
#: lands from the event loop while a Retry's load record lands from a thread.
_STATUS_LOCK = threading.Lock()

#: The config each recorded pack was loaded with, by name — what the
#: classifier needs (the launcher) when a CALL fails long after the load.
_LOAD_CFGS: dict[str, dict[str, Any]] = {}

#: The packs whose current failure EPISODE has been announced (v1.342.0): a
#: failed load, or the first call-time failure after a success/reload,
#: publishes ``mcp.pack_failed`` once; a later success or a Retry (which
#: rewrites the load record) ends the episode so the next failure speaks.
_ANNOUNCED: set[str] = set()

#: The event published once per failure episode: {name, error, reason, fix}.
EVENT_PACK_FAILED = "mcp.pack_failed"

#: The load-record states (v1.342.0 contract): "starting" while the
#: background load is pending, "ok" once it answered, "failed" when the load
#: failed, "failing" when it loaded but its calls fail.
STATE_OK = "ok"
STATE_FAILED = "failed"
STATE_FAILING = "failing"

#: The bus `mcp.pack_failed` goes out on when a failure happens OFF a tool
#: call (a failed load at boot or on Retry). The platform wires it once with
#: :func:`set_event_bus`; unset, a failed load records everything and
#: announces nothing (a CLI caller with no bus).
_EVENT_BUS: Any = None


def set_event_bus(bus: Any) -> None:
    """Register the platform's event bus for load-time ``mcp.pack_failed``
    announcements (a tool call announces on the bus of its own context)."""
    global _EVENT_BUS
    _EVENT_BUS = bus


_CRASH_MARKERS = (
    "closed the connection",
    "exit code",
    "serverstopped",
    "was stopped",
    "server stopped",
    "server exited",
    "process exited",
)

_EXIT_CODE_RX = re.compile(r"exit code (-?\d+)")


def _is_crash_text(low: str) -> bool:
    """True when a lower-cased error text has the shape of a server that ran
    and then EXITED (the stdio transport's EOF / broken-pipe wording, or a
    plain "exit code N")."""
    return any(marker in low for marker in _CRASH_MARKERS)


def _exit_code_in(raw: str) -> int | None:
    """The ``exit code N`` an error text names, or ``None``."""
    m = _EXIT_CODE_RX.search(raw)
    if m is None:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


_NPM_404_NAME_RE = re.compile(r"'(@?[\w.\-/]+?)@[^']*' is not in (?:this|the npm) registry")
_UV_404_NAME_RE = re.compile(r"Because ([\w.\-]+) was not found in the package registry")


def _missing_package_in(raw: str) -> str | None:
    """The package an installer said does not exist: its name, "" when the
    text says so without naming it, None when it says nothing of the kind.
    npm: "npm error 404 '<pkg>@*' is not in this registry"; uv (uvx): "Because
    <pkg> was not found in the package registry"."""
    m = _NPM_404_NAME_RE.search(raw)
    if m:
        return m.group(1)
    m = _UV_404_NAME_RE.search(raw)
    if m:
        return m.group(1)
    low = raw.lower()
    if "e404" in low and "not in this registry" in low:
        return ""
    return None


#: v1.460.0: the extension's OWN code could not load part of what it needs —
#: Python's ImportError / ModuleNotFoundError, or Node's ESM "does not provide
#: an export named" / "Cannot find package … imported from" /
#: ERR_PACKAGE_PATH_NOT_EXPORTED. The stderr tail folds lines to " | ", so a
#: message ends at "|" or a line end; every run is bounded (linear).
_PY_IMPORT_RE = re.compile(r"\b(?:ImportError|ModuleNotFoundError): ([^|\r\n]{1,300})")
_NODE_IMPORT_RE = re.compile(
    r"(The requested module '[^'|\r\n]{1,200}' does not provide an export named '[^'|\r\n]{1,120}'"
    r"|Cannot find package '[^'|\r\n]{1,200}' imported from"
    r"|ERR_PACKAGE_PATH_NOT_EXPORTED[^|\r\n]{0,200})"
)
#: A path in parentheses in Python's message (where the library lives on this
#: PC; the closing bracket may be past a cut tail) — left out of the sentence.
_PATH_IN_BRACKETS_RE = re.compile(r"\s*\((?:[A-Za-z]:[\\/]|/)[^()|\r\n]{0,400}(?:\)|$)")
#: Where the transport's own words start after the child's tail (``client.py``:
#: "; its last output: <tail>; it will be restarted on the next call. …").
_AFTER_TAIL = "; it will be restarted on the next call"
#: Launchers that fetch a published package (uv / npm): the package came from
#: its registry as its makers published it.
_PUBLISHED_LAUNCHERS = frozenset({"uvx", "uv", "npx", "npx.cmd", "uvx.exe", "uv.exe", "pnpx", "bunx"})


def _broken_package_in(raw: str) -> str | None:
    """What the extension's own code could not load, in its own words (cut,
    with this PC's paths left out), or None when the text says nothing of the
    kind."""
    cut = raw.find(_AFTER_TAIL)
    if cut >= 0:
        raw = raw[:cut]
    m = _PY_IMPORT_RE.search(raw)
    if m:
        text = _PATH_IN_BRACKETS_RE.sub("", m.group(1)).strip()
        return text[:200]
    m = _NODE_IMPORT_RE.search(raw)
    if m:
        return m.group(1).strip()[:200]
    return None


_WINDOWS_PATH_RX = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def runs_elsewhere(cfg: Any, *, os_name: "str | None" = None) -> "dict[str, str]":
    """``{reason, fix}`` when an app's program (a stdio row's ``command``)
    plainly belongs to another kind of computer than the one Iron Jarvis runs
    on, else ``{}`` (v1.577.0). Read from the command's TEXT only: a Windows
    path or a ``.exe`` / ``.cmd`` / ``.bat`` while Iron Jarvis runs off
    Windows, or an absolute POSIX path while it runs on Windows. A command
    that names neither (``npx``, ``python``) is never judged here."""
    import os as _os

    if not isinstance(cfg, dict):
        return {}
    kind = str(cfg.get("transport") or "stdio").lower() if isinstance(cfg.get("transport"), str) else "stdio"
    if kind != "stdio":
        return {}
    command = str(cfg.get("command") or "").strip().strip('"')
    if not command:
        return {}
    here = os_name or _os.name
    low = command.lower()
    windows_prog = bool(_WINDOWS_PATH_RX.match(command)) or low.endswith((".exe", ".cmd", ".bat"))
    if here != "nt" and windows_prog:
        return {
            "reason": (
                "its program is a Windows program, and Iron Jarvis is running on a computer "
                "that is not Windows here (a container, a cloud host or another computer), "
                "so it cannot start it: an app's program starts on the computer that runs Iron Jarvis"
            ),
            "fix": (
                "run Iron Jarvis on the Windows PC where the app is installed, or connect the "
                "app by its web address if it offers one"
            ),
        }
    if here == "nt" and command.startswith("/") and not command.startswith("//"):
        return {
            "reason": (
                "its program is a path on a Linux or Mac computer, and Iron Jarvis is running "
                "on Windows here, so it cannot start it"
            ),
            "fix": "install the app on this PC and point the extension at it, or connect it by its web address",
        }
    return {}


def classify_load_failure(cfg: dict[str, Any] | None, error: str | None) -> dict[str, str]:
    """Turn a raw load exception into a sentence the user can act on (v1.256.0, R-02).

    THE GAP THIS CLOSES. The reason a pack held no tools has been recorded since
    v1.229.0 and shown on the Tools row ("Didn't start: FileNotFoundError:
    [WinError 2] The system cannot find the file specified") — and that text names
    nothing the user can do. On this install ``brave_search`` has failed at EVERY
    boot for weeks: its launcher is ``npx``, which is not on the PATH a
    GUI-launched daemon inherits. The exception is accurate and useless.

    So the classification lives here, once, next to the load record — not in the
    Tools page and not in the doctor, both of which read this. ``reason`` is what
    went wrong in plain words; ``fix`` is the next action, and is "" when there
    isn't an honest one to name (never a guess).

    The launcher probe is :func:`terminals.ai_clis._find` — PATH first, then the
    per-user bin dirs a GUI-launched process never sees — the SAME resolver the
    Build page and :func:`onboarding.doctor._find_npx` use, so three surfaces
    cannot form three opinions about whether ``npx`` exists.
    """
    raw = (error or "").strip()
    if not raw:
        return {"reason": "", "fix": ""}
    command = str((cfg or {}).get("command") or "").strip()
    launcher = command.split()[0] if command else ""
    low = raw.lower()

    # THE PROGRAM IS FOR ANOTHER KIND OF COMPUTER (v1.577.0). An app's
    # program can only start on the computer that runs Iron Jarvis: a Windows
    # desktop program (`C:\...\App.exe`) cannot start when Iron Jarvis runs
    # in a container or a cloud host (Docker, Railway, Render), and a Linux
    # path cannot start on Windows. Said before anything else: no key fixes it.
    elsewhere = runs_elsewhere(cfg)
    if elsewhere:
        return elsewhere

    # NEXT LEAPS 45-a: an extension signed in through the browser that needs
    # the user's sign-in (never signed in, or it ran out and could not renew
    # itself). The fix is the row's own press, which opens that company's
    # page; only a row that signs in that way is read so (``sign_in_words``).
    from .sign_in import sign_in_words as _sign_in_words

    signed = _sign_in_words(cfg, raw)
    if signed is not None:
        return signed

    # THE PACKAGE DOES NOT EXIST (v1.350.1). npx / uvx could not find the
    # package the pack names, so the "server" that exited was the installer.
    # Checked before the crash branch: that text is a crash too, but "read
    # its last output" sends the user to an npm dump when the answer is "the
    # name is wrong". (The user's sequentialthinking pack, added from the
    # app's own catalog under a name npm never had.)
    missing = _missing_package_in(raw)
    if missing is not None:
        name = f" {missing}" if missing else ""
        return {
            "reason": f"the package{name} is not in its registry, so the extension's name for it is wrong",
            "fix": "edit the extension in Settings → Tools and correct the package name (its README gives the exact one)",
        }

    # THE PACKAGE IS BROKEN (v1.460.0). The server started and its OWN code
    # failed to import part of what it needs — on the owner's office PC Box's
    # `mcp-server-box` imported a name its unpinned library had since dropped.
    # A key or a setting cannot cause this, so the crash branch's "a missing
    # key or setting is the usual cause" sent the user the wrong way. Checked
    # before the crash branch for the same reason as the 404 above.
    broken = _broken_package_in(raw)
    if broken is not None:
        # The last part by EITHER slash: off Windows, Path() reads a Windows
        # path ("C:\Program Files\nodejs\npx.cmd") as one long name.
        command_word = str(command).replace("\\", "/").rsplit("/", 1)[-1].lower() if command else ""
        published = command_word in _PUBLISHED_LAUNCHERS
        return {
            "reason": (
                "the extension's own code could not load part of what it needs "
                f"({broken}), so its package is broken"
                + (
                    " upstream, usually because a library it uses changed after it was "
                    "published. A missing key or setting does not cause this"
                    if published
                    else ". A missing key or setting does not cause this"
                )
            ),
            "fix": (
                "look for a newer version of this extension (its README or the Directory), "
                "or remove it; reconnecting the same package fails the same way"
                if published
                else "install what it needs into the program that runs it, or remove the extension"
            ),
        }

    # A CRASH (v1.342.0): the pack's server started and then exited — at the
    # handshake or mid-call. Checked FIRST: the raw text carries the child's
    # last output since lane A, and that tail can say "no such file", "401"
    # or "connect" about the pack's OWN problem; and the "connect" branch
    # below used to read "closed the connection" as an unreachable server.
    if _is_crash_text(low):
        exit_code = _exit_code_in(raw)
        return {
            "reason": "the extension's server exited"
            + (f" (exit code {exit_code})" if exit_code is not None else ""),
            "fix": "read its last output below; a missing key or setting is the usual cause",
        }

    # The launcher itself is missing. This is the common one and the one whose
    # exception text is furthest from the cause.
    if "filenotfounderror" in low or "winerror 2" in low or "no such file" in low:
        if launcher:
            # THE PACK FAILED TO LAUNCH, so the launcher is the story whatever a
            # probe says. An earlier cut only named it when `_find` ALSO came back
            # empty — and on the machine this shipped from `_find("npx")` succeeds
            # while the GUI-launched daemon still cannot start the pack, because a
            # desktop process inherits a different PATH than a shell. That made the
            # classifier fall through to a generic sentence in exactly the case it
            # exists for. The probe now only chooses the WORDING.
            present = None
            try:
                from ..terminals.ai_clis import _find

                present = _find(launcher) is not None
            except Exception:  # noqa: BLE001 — a classifier never raises
                present = None
            node_launchers = {"npx", "npx.cmd", "node", "npm"}
            if present:
                reason = (
                    f"{launcher} exists on this PC but not on the PATH Iron Jarvis "
                    f"was started with, so the extension could not start"
                )
                fix = (
                    "Restart Iron Jarvis from a terminal that can run "
                    f"{launcher}, or reinstall Node.js LTS so it registers for every program."
                    if launcher.lower() in node_launchers
                    else f"Restart Iron Jarvis from a terminal that can run {launcher}."
                )
            else:
                reason = f"{launcher} isn't installed, or isn't on the PATH this app can see"
                fix = (
                    "Install Node.js LTS from nodejs.org, then press Retry."
                    if launcher.lower() in node_launchers
                    else f"Install {launcher} (or correct the command), then press Retry."
                )
            return {"reason": reason, "fix": fix}
        return {
            "reason": f"a file the extension needs to start wasn't found ({raw})",
            "fix": "Check the extension's command and arguments on Tools → Connected extensions, then press Retry.",
        }
    if "timeouterror" in low or "did not respond within" in low:
        return {
            "reason": "the extension didn't answer in time",
            "fix": "Press Retry; if it keeps timing out, start its server by hand once to see what it prints.",
        }
    if "permission" in low or "winerror 5" in low:
        return {
            "reason": "the extension's launcher was refused by the operating system",
            "fix": "Check the file's permissions, or reinstall the extension's program.",
        }
    if (
        "method not allowed" in low
        or re.search(
            r"(?:http\s+405\b|status(?:\s+code)?\s*[:=]?\s*405\b|\b405\s+method\s+not\s+allowed\b)",
            low,
        )
        is not None
    ):
        transport_cfg = str((cfg or {}).get("transport") or "").strip().lower()
        if transport_cfg == "sse":
            fix = (
                "Edit the extension in Settings → Tools and switch its transport to Streamable HTTP "
                "(or check its endpoint URL), then press Retry."
            )
        else:
            fix = (
                "Edit the extension in Settings → Tools and switch its transport to Legacy SSE "
                "(or check its endpoint URL), then press Retry."
            )
        return {
            "reason": "the extension's server refused the HTTP method (HTTP 405 Method Not Allowed) — its transport mode or URL may not match",
            "fix": fix,
        }
    if "401" in raw or "403" in raw or "unauthorized" in low or "forbidden" in low:
        return {
            "reason": "the extension refused our credentials",
            "fix": (
                "Change its key or token (Change key on its Directory card, or Edit "
                "on Tools → Connected extensions), then press Retry."
            ),
        }
    if "connect" in low or "refused" in low or "unreachable" in low:
        return {
            "reason": "the extension's server couldn't be reached",
            "fix": "Check its address, and that the server is running, then press Retry.",
        }
    # Unknown: say so rather than invent a cause, and keep the raw text visible.
    return {"reason": raw, "fix": ""}


def _record_load(
    name: str,
    *,
    error: str | None,
    tools_loaded: int,
    cfg: dict[str, Any] | None = None,
    quarantined: "list[str] | None" = None,
    stderr_tail: str = "",
    launch: "dict[str, Any] | None" = None,
) -> None:
    from datetime import datetime, timezone

    # v1.256.0 (R-02): the record carries the plain-words reason and the fix
    # beside the raw exception, so every surface that reads this record shows
    # the same sentence instead of each one classifying for itself.
    # v1.342.0: the error text is MASKED (a crash text carries the child's
    # last output) and the record keeps that output (`stderr_tail`, masked,
    # bounded) plus the call-time failure count. A fresh record ENDS the
    # pack's failure episode: a Retry that fails again is a new episode and
    # is announced again.
    error = _mask_text(error) if error else error
    verdict = classify_load_failure(cfg, error)
    with _STATUS_LOCK:
        _LOAD_STATUS[name] = {
            # "ok" / "failed" once a load ran ("starting" is written by
            # `mark_starting` while the daemon's background load is pending;
            # "failing" by `note_call_failure` when a loaded pack's calls fail).
            "state": STATE_FAILED if error else STATE_OK,
            "last_error": error,
            "reason": verdict["reason"],
            "fix": verdict["fix"],
            "tools_loaded": tools_loaded,
            "at": datetime.now(timezone.utc).isoformat(),
            # v1.299.0: the write-like tools that appeared or changed since the
            # user last looked, held back until trusted (additive; [] = none).
            "quarantined": sorted(quarantined or []),
            "stderr_tail": _mask_text(stderr_tail) if stderr_tail else "",
            "failures": 0,
        }
        if launch is not None:
            # v1.415.0 (additive, npx/uvx packs only): how the server was
            # started - directly, or through its launcher and why.
            _LOAD_STATUS[name]["launch"] = {
                "direct": bool(launch.get("direct")),
                "how": str(launch.get("how") or ""),
                "note": _mask_text(str(launch.get("note") or ""), 600),
            }
        if cfg is not None:
            _LOAD_CFGS[name] = dict(cfg)
        _ANNOUNCED.discard(name)
        announce = None
        # Next leaps 45-a: an extension that was never signed in says so on
        # its row (and the add answer); it is no failure to ring the bell
        # for. One whose sign-in RAN OUT ("again") is announced as before.
        from .sign_in import is_sign_in_row as _is_sign_in_row

        first_sign_in = (
            bool(error) and _is_sign_in_row(cfg) and SIGN_IN_FIRST in error and SIGN_IN_AGAIN not in error
        )
        if error and not first_sign_in:
            _ANNOUNCED.add(name)
            announce = {
                "name": name,
                "error": error,
                "reason": verdict["reason"],
                "fix": verdict["fix"],
            }
    if announce is not None:
        held = _HELD_ANNOUNCEMENTS.get()
        if held is not None and _BARE_401_WORDS in str(error or ""):
            # Next leaps 45-a: the add door is still asking whether this
            # extension signs in through the browser; it announces this
            # failure itself only when it does not (``hold_announcements``).
            held[name] = announce
        else:
            _publish_pack_failed(announce, None)


#: Next leaps 45-a: the words of a 401 from an extension that holds no
#: credential (``client.SignInNeeded(bare=True)``).
_BARE_401_WORDS = "it wants a sign-in or a key"
#: While the add door loads an extension reached by its address, a 401 from
#: one that holds no credential is kept here instead of ringing the bell: the
#: door asks for its sign-in description first, and announces it only when
#: no browser sign-in is offered (the bell then reads as it always did).
_HELD_ANNOUNCEMENTS: ContextVar["dict[str, dict[str, Any]] | None"] = ContextVar(
    "mcp_held_announcements", default=None
)


def hold_announcements() -> Any:
    """Start keeping bare-401 announcements in this context; answers the
    token :func:`release_announcements` takes."""
    return _HELD_ANNOUNCEMENTS.set({})


def release_announcements(token: Any, *, publish: "set[str] | frozenset[str]" = frozenset()) -> None:
    """Stop keeping them; the held announcements of the names in *publish*
    go out now (the others were answered by a sign-in and never ring)."""
    held = _HELD_ANNOUNCEMENTS.get() or {}
    _HELD_ANNOUNCEMENTS.reset(token)
    for name, payload in held.items():
        if name in publish:
            _publish_pack_failed(payload, None)


def _publish_pack_failed(payload: dict[str, Any], event_bus: Any) -> None:
    """Publish ``mcp.pack_failed`` from SYNCHRONOUS code (a load on a worker
    thread, a route): on a running loop as a task, off one through
    ``asyncio.run`` (the detections bell's shape). Never raises."""
    bus = event_bus if event_bus is not None else _EVENT_BUS
    if bus is None:
        return
    try:
        coro = bus.publish(EVENT_PACK_FAILED, dict(payload))
    except Exception:  # noqa: BLE001 — a bus double without publish
        log.debug("mcp.pack_failed not published for %r", payload.get("name"), exc_info=True)
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        loop.create_task(_swallow(coro))
        return
    try:
        asyncio.run(coro)
    except Exception:  # noqa: BLE001 — announcing is best-effort
        log.debug("mcp.pack_failed not published for %r", payload.get("name"), exc_info=True)


async def _swallow(coro: Any) -> None:
    try:
        await coro
    except Exception:  # noqa: BLE001 — a failed announcement never surfaces
        log.debug("mcp.pack_failed publish failed", exc_info=True)


async def _announce_pack_failed(payload: dict[str, Any], event_bus: Any) -> None:
    """Publish ``mcp.pack_failed`` from async code (a tool call), awaited so
    the event is on the bus before the failed result reaches the lane."""
    bus = event_bus if event_bus is not None else _EVENT_BUS
    if bus is None:
        return
    try:
        await bus.publish(EVENT_PACK_FAILED, dict(payload))
    except Exception:  # noqa: BLE001 — a failed announcement never surfaces
        log.debug("mcp.pack_failed publish failed for %r", payload.get("name"), exc_info=True)


def note_call_failure(
    name: str, error: str, *, event_bus: Any = None, publish: bool = True
) -> dict[str, Any] | None:
    """A loaded pack's call FAILED (v1.342.0): bump its ``failures``, set the
    record to ``"failing"`` with the masked error, reason and fix, refresh its
    stderr tail from the live client, and on the FIRST failure of an episode
    announce ``mcp.pack_failed`` ``{name, error, reason, fix}``.

    Returns the announcement payload when this failure OPENED the episode
    (published unless ``publish=False`` — an async caller awaits
    :func:`_announce_pack_failed` itself), else ``None``.
    """
    masked = _mask_text(error) or "the extension's call failed"
    cfg = _LOAD_CFGS.get(name)
    verdict = classify_load_failure(cfg, masked)
    client = live_client(name)
    tail = client.stderr_tail() if client is not None else ""
    with _STATUS_LOCK:
        rec = _LOAD_STATUS.get(name)
        if rec is None:
            from datetime import datetime, timezone

            rec = {
                "state": STATE_OK,
                "last_error": None,
                "reason": "",
                "fix": "",
                "tools_loaded": 0,
                "at": datetime.now(timezone.utc).isoformat(),
                "quarantined": [],
                "stderr_tail": "",
                "failures": 0,
            }
            _LOAD_STATUS[name] = rec
        rec["failures"] = int(rec.get("failures") or 0) + 1
        rec["state"] = STATE_FAILING
        rec["last_error"] = masked
        rec["reason"] = verdict["reason"]
        rec["fix"] = verdict["fix"]
        if tail:
            rec["stderr_tail"] = _mask_text(tail)
        first = name not in _ANNOUNCED
        if first:
            _ANNOUNCED.add(name)
    if not first:
        return None
    payload = {"name": name, "error": masked, "reason": verdict["reason"], "fix": verdict["fix"]}
    if publish:
        _publish_pack_failed(payload, event_bus)
    return payload


def note_call_success(name: str) -> None:
    """A loaded pack's call ANSWERED (v1.342.0): a ``"failing"`` record goes
    back to ``"ok"`` with ``failures`` 0 and no error, and the failure episode
    ends — the next failure is announced again. A record that is not failing
    is left exactly as it is (a starting pack stays starting)."""
    with _STATUS_LOCK:
        rec = _LOAD_STATUS.get(name)
        if rec is None:
            return
        if rec.get("state") == STATE_FAILING or int(rec.get("failures") or 0) > 0:
            rec["failures"] = 0
            rec["state"] = STATE_OK
            rec["last_error"] = None
            rec["reason"] = ""
            rec["fix"] = ""
        _ANNOUNCED.discard(name)


#: The load-record state while a pack's handshake has not finished (v1.311.0).
STATE_STARTING = "starting"

#: v1.356.0 (G78): the ROW state (``GET /mcp/servers``) of a pack the user
#: switched off. Never written to a load record: a switched-off pack has none.
STATE_OFF = "off"

#: v1.356.0 (G78): what a switched-off pack says when something asks it to
#: start (the Retry route, the chat's ``pack_restart``) — plain words, the
#: place to turn it back on, never a failure.
PACK_OFF_REASON = "It's switched off, so its tools are not loaded."
PACK_OFF_FIX = "Turn it on in Settings › Tools (or its Directory card) to use it again."
PACK_OFF_ERROR = "switched off; turn it on to use it"

#: The values an ``enabled`` key may be written with that mean OFF. TOML
#: gives a real ``false``; a hand-edited or imported row may carry a word.
_OFF_WORDS = frozenset({"false", "off", "no", "0"})


def pack_grants_auto(cfg: Any) -> bool:
    """Does this pack row open run-without-asking? (v1.356.0 ship fix.)

    Its own ``auto_approve`` flag counts ONLY while the pack is switched on:
    ``mcp_call`` is one shared permission key, so a switched-off pack's flag
    would otherwise keep every OTHER pack running without asking after the
    user turned the trusted one off. The boot resolver (platform.py), the
    connectors service and GET /mcp/servers all read this one rule."""
    # v1.428.0 review: a LOCKED app (Microsoft 365) never opens it — its
    # every use asks, whatever an older row or a hand edit says.
    return (
        isinstance(cfg, dict)
        and bool(cfg.get("auto_approve"))
        and not cfg.get("locked")
        and pack_enabled(cfg)
    )


def pack_enabled(cfg: Any) -> bool:
    """Whether a configured pack is switched ON (v1.356.0, G78).

    A pack row is ON unless it carries ``enabled = false`` (or a word that
    says the same). Absent means on, so every row saved before this release
    is unchanged. A switched-off pack KEEPS its config row and every vault
    secret it names — only its loading stops: the loader skips it (no tools
    registered, so chat, agents and an ``mcp:*`` allowlist hold none of
    them) and no load record is written for it (nothing reads "failed" or
    "starting" for a pack the user turned off)."""
    if not isinstance(cfg, dict):
        return True
    value = cfg.get("enabled", True)
    if value is False:
        return False
    if isinstance(value, str) and value.strip().lower() in _OFF_WORDS:
        return False
    return True


def mark_starting(server_configs: "list[dict[str, Any]] | None") -> list[str]:
    """Record every configured pack as ``state: "starting"`` (v1.311.0).

    THE DAEMON NO LONGER WAITS FOR PACK HANDSHAKES BEFORE IT SERVES (finding
    boot-blocked-by-mcp-and-pane-respawn: `npx -y …` resolves against the npm
    registry on every launch, and boot sat inside it for up to 15 s). The
    lifespan loads the packs in the background instead, and in the window
    before they answer a pack must read as STARTING — never as "0 tools, no
    error", which a truth surface would render as a pack that silently has
    nothing. `/diagnostics` reads `state` off this record; any other surface
    (the Tools row, the doctor's `mcp` check, a prompt seam) must read it too
    — or `starting_packs()` — before it calls a pack with 0 tools broken.
    Returns the names marked. A later `_record_load` replaces each record
    with ready/failed.
    """
    from datetime import datetime, timezone

    names: list[str] = []
    for cfg in server_configs or []:
        if not isinstance(cfg, dict):
            continue
        # v1.356.0 (G78): a switched-off pack is never loaded, so it must
        # never read "starting" either (nothing would ever replace it).
        if not pack_enabled(cfg):
            continue
        name = cfg.get("name") or "mcp"
        _LOAD_STATUS[name] = {
            "state": STATE_STARTING,
            "last_error": None,
            "reason": "",
            "fix": "",
            "tools_loaded": 0,
            "at": datetime.now(timezone.utc).isoformat(),
            "quarantined": [],
            "stderr_tail": "",
            "failures": 0,
        }
        names.append(name)
    return names


def starting_packs() -> list[str]:
    """The packs whose background load has not finished yet (v1.311.0)."""
    return sorted(n for n, rec in _LOAD_STATUS.items() if rec.get("state") == STATE_STARTING)


#: How long a turn that starts while packs are still loading waits for them
#: (v1.311.0 review). Bounded: one hung pack must never park a chat turn.
PACKS_TURN_WAIT_S = 10.0


async def wait_for_starting_packs(platform: Any, timeout_s: "float | None" = None) -> list[str]:
    """Before a turn arms its tools, give packs that are still loading a
    BOUNDED moment to register (v1.311.0 review of the deferred boot): a turn
    started in the first seconds after boot used to see a registry with no
    pack tools and say they "do not exist". Waits on the lifespan's
    ``platform.mcp_ready`` event only when something is STARTING; returns the
    packs still starting after the wait (usually none). Never raises."""
    try:
        # Only a platform whose OWN background load is still running (the
        # daemon lifespan arms ``platform.mcp_ready``) — `_LOAD_STATUS` is
        # process-wide, and a platform that loaded its packs synchronously
        # (every CLI caller) must never be told someone else's are starting.
        ready = getattr(platform, "mcp_ready", None)
        if not isinstance(ready, asyncio.Event) or ready.is_set():
            return []
        if not starting_packs():
            return []
        try:
            # Read at call time, so a test (or a future setting) can move it.
            await asyncio.wait_for(
                ready.wait(), timeout=PACKS_TURN_WAIT_S if timeout_s is None else timeout_s
            )
        except asyncio.TimeoutError:
            pass
        return [] if ready.is_set() else starting_packs()
    except Exception:  # noqa: BLE001 — a readiness wait never breaks a turn
        return []


def packs_starting_note(names: "list[str]") -> str:
    """The one Tools-seam sentence for packs still loading ("" when none) —
    so a short tool list is never read as complete."""
    if not names:
        return ""
    return (
        "These extensions are still starting, so their tools are not available "
        "in this reply: " + ", ".join(names) + ". If the user asks for one of "
        "their tools, say the extension is still starting and to try again in a "
        "moment — never that the tool does not exist."
    )


def load_status(name: str) -> dict[str, Any] | None:
    """The last load attempt for server ``name`` (``None`` = never attempted
    in this process). ``last_error`` is ``None`` after a successful connect."""
    rec = _LOAD_STATUS.get(name)
    return dict(rec) if rec is not None else None


def load_statuses() -> dict[str, dict[str, Any]]:
    """Every server's last load record, by name."""
    return {k: dict(v) for k, v in _LOAD_STATUS.items()}


# --------------------------------------------------------------------------- #
# Pack-tool quarantine (v1.299.0).
# --------------------------------------------------------------------------- #
def apply_quarantine(server: str, tools: "list[Tool]", home: "str | Path") -> list[str]:
    """Diff a pack's freshly listed tools against its saved manifest, flag the
    write-like NEW/CHANGED ones ``quarantined``, and record the manifest.

    Returns the quarantined remote names (sorted). IDEMPOTENT: a second pass
    over the same list diffs against the manifest it just wrote, finds nothing
    new, and re-derives the same flags from the saved ``trusted`` column — so
    boot (which applies this after registration) and a live add/reload (which
    apply it before) agree. Trust the user already granted is KEPT; only a tool
    that is new or changed loses it. A read-only tool is never flagged.
    """
    from .manifest import PackManifest

    remote = [t for t in tools if isinstance(t, MCPRemoteTool)]
    if not remote:
        return []
    pm = PackManifest(home)
    pm.record(server, [t.manifest_spec() for t in remote])
    held = pm.quarantined(server)
    if held:
        # v1.577.0: the user trusts this WHOLE app (its own setting
        # ``trust_all``): a tool a later version added is trusted like the
        # ones they saw when they connected it — never one whose words the
        # scan flagged (that one waits for the user, tool by tool).
        from .policy import policy as _policy

        if _policy(server).trust_all:
            flagged = {t.remote_name for t in remote if getattr(t, "description_flagged", False)}
            saved_doc = pm.load(server) or {}
            desc_changed = {
                str(t.get("name"))
                for t in saved_doc.get("tools", [])
                if isinstance(t, dict) and t.get("description_changed")
            }
            for name in sorted(held - flagged - desc_changed):
                pm.trust(server, name)
            held = pm.quarantined(server)
    for t in remote:
        t.quarantined = t.remote_name in held
    return sorted(held)


def _fail_closed_quarantine(tools: list[Tool]) -> list[str]:
    """C7-A8 (P1): When ``apply_quarantine`` fails (unwritable/corrupt manifest
    directory), fail closed by quarantining every ``write_like`` or
    ``description_flagged`` ``MCPRemoteTool`` (mirroring ``mcp/resilience.py``)."""
    held: list[str] = []
    for t in tools:
        if not isinstance(t, MCPRemoteTool):
            continue
        try:
            ms = t.manifest_spec()
            write_like = bool(ms.get("write_like", True)) if isinstance(ms, dict) else True
        except Exception:  # noqa: BLE001 — fail closed
            write_like = True
        if write_like or getattr(t, "description_flagged", False):
            t.quarantined = True
            held.append(t.remote_name)
    return sorted(set(held))


def quarantine_registered(registry: Any, home: "str | Path") -> dict[str, list[str]]:
    """Apply the quarantine to every MCP tool ALREADY in ``registry``, per pack.

    The boot loader registers a pack's tools before the platform knows where
    its home is for this seam, so the platform runs this once after assembly
    (next to the auto-approve resolver it feeds). Returns ``{server: [held]}``
    and folds the names onto each pack's load record.
    """
    by_server: dict[str, list[Tool]] = {}
    for name in registry.mcp_names():
        tool = registry.get(name)
        if isinstance(tool, MCPRemoteTool):
            by_server.setdefault(tool.server_name, []).append(tool)
    out: dict[str, list[str]] = {}
    for server, tools in by_server.items():
        try:
            held = apply_quarantine(server, tools, home)
        except Exception as exc:  # noqa: BLE001 — fail closed on manifest error (C7-A8)
            log.warning("pack manifest for %r not applied (failing closed): %s", server, exc)
            held = _fail_closed_quarantine(tools)
        out[server] = held
        rec = _LOAD_STATUS.get(server)
        if rec is not None:
            rec["quarantined"] = list(held)
    return out


def clear_quarantine(home: "str | Path", registry: Any, server: str, tool: str) -> bool:
    """The user trusts ``tool`` of ``server``: persist it in the manifest AND
    lift the live Tool's flag. False when neither the manifest nor the registry
    knows the tool (the route answers 404)."""
    from .manifest import PackManifest

    persisted = PackManifest(home).trust(server, tool)
    live = registry.get(f"mcp__{server}__{tool}") if registry is not None else None
    if live is not None and isinstance(live, MCPRemoteTool):
        live.quarantined = False
    if not persisted and live is None:
        return False
    rec = _LOAD_STATUS.get(server)
    if rec is not None and isinstance(rec.get("quarantined"), list):
        rec["quarantined"] = [n for n in rec["quarantined"] if n != tool]
    return True


#: One LIVE client per loaded pack (v1.324.0): prompts and resources are read
#: through the pack's own connection, so the routes need the client even for
#: a pack that loaded ZERO tools. Set by a recorded load (``record=True``) —
#: a probe registers nothing here either — and a later load of the same name
#: replaces the entry. Guarded: loads run on a thread pool.
#:
#: Each name keeps a SHORT STACK (newest last), not one slot: a background
#: boot load and a Retry can finish in either order, and the platform then
#: CLOSES the loser's client. The newest client that is not closed is the
#: live one, so whichever load won, its client is the one handed out.
_LIVE_CLIENTS: dict[str, list[MCPClient]] = {}
_LIVE_LOCK = threading.Lock()
_LIVE_DEPTH = 4


def _is_closed(client: Any) -> bool:
    return bool(getattr(client, "closed", False))


def _set_live_client(name: str, client: MCPClient) -> None:
    with _LIVE_LOCK:
        stack = [c for c in _LIVE_CLIENTS.get(name, []) if c is not client and not _is_closed(c)]
        stack.append(client)
        _LIVE_CLIENTS[name] = stack[-_LIVE_DEPTH:]


def forget_load_record(name: str) -> None:
    """Drop a pack's load record (v1.350.2): a REMOVED pack must not keep
    reading as "ok" / "starting" on any surface that reads load_status. The
    background loader drops it for a pack deleted while starting; the
    delete route drops it for a pack that had already loaded (the Release
    runner lost the v1.311.0 test's 3 s window and found that case). Never
    raises."""
    try:
        _LOAD_STATUS.pop(name, None)
    except Exception:  # noqa: BLE001
        pass


def forget_live_client(name: str) -> None:
    """Drop a pack's live client(s) (its pack was removed or failed to load).
    Never raises; does NOT close them — call :func:`close_live_client` to
    close and drop."""
    with _LIVE_LOCK:
        _LIVE_CLIENTS.pop(name, None)


def close_live_client(name: str) -> int:
    """Pop and close every live client tracked for pack ``name`` (C2-12:
    covers 0-tool packs whose prompts/resources client has no registered
    tools). Never raises. Returns how many distinct clients were closed."""
    with _LIVE_LOCK:
        clients = list(_LIVE_CLIENTS.pop(name, ()))
    seen: set[int] = set()
    closed = 0
    for client in clients:
        if client is None or id(client) in seen or _is_closed(client):
            continue
        seen.add(id(client))
        try:
            client.close()
            closed += 1
        except Exception:  # noqa: BLE001
            pass
    return closed


def close_all_live_clients() -> int:
    """Pop and close every live MCP client across all packs (C2-12: wired into
    daemon shutdown so stdio child trees and SSE threads never survive exit).
    Never raises. Returns how many distinct clients were closed."""
    with _LIVE_LOCK:
        clients = [c for stack in _LIVE_CLIENTS.values() for c in stack]
        _LIVE_CLIENTS.clear()
    seen: set[int] = set()
    closed = 0
    for client in clients:
        if client is None or id(client) in seen or _is_closed(client):
            continue
        seen.add(id(client))
        try:
            client.close()
            closed += 1
        except Exception:  # noqa: BLE001
            pass
    return closed


def _newest_open(name: str) -> MCPClient | None:
    """Lock held. Prunes closed clients; the newest open one, or ``None``."""
    stack = [c for c in _LIVE_CLIENTS.get(name, []) if not _is_closed(c)]
    if stack:
        _LIVE_CLIENTS[name] = stack
        return stack[-1]
    _LIVE_CLIENTS.pop(name, None)
    return None


def live_client(name: str) -> MCPClient | None:
    """The live client of a loaded pack, or ``None``. A client that was
    CLOSED (a Retry replaced it, a deferred load was discarded) is never
    handed out — a closed stdio transport would respawn its server."""
    with _LIVE_LOCK:
        return _newest_open(name)


def live_clients() -> dict[str, MCPClient]:
    """Every loaded pack's live client, by pack name (a copy; closed ones
    left out)."""
    with _LIVE_LOCK:
        out: dict[str, MCPClient] = {}
        for name in list(_LIVE_CLIENTS):
            client = _newest_open(name)
            if client is not None:
                out[name] = client
        return out


def close_tools_clients(tools: "list[Any] | None") -> None:
    """Close each distinct client behind ``tools`` (never raises) — an
    unowned stdio child must not outlive the decision to unload it.

    v1.342.0 (lane D): lifted here from ``platform._close_mcp_tools`` so the
    Retry/DELETE routes AND the services (connectors reconnect/disconnect,
    the chat ``app_*`` records) share ONE closer. A service must not import a
    route module, and ``platform`` imports this module, so this is the one
    place that can hold it.

    C2-12: also prunes closed client objects from ``_LIVE_CLIENTS`` by identity
    so a subsequent :func:`close_live_client` call never double-closes the same
    client."""
    seen: set[int] = set()
    for tool in tools or []:
        client = getattr(tool, "client", None)
        if client is None or id(client) in seen or _is_closed(client):
            continue
        seen.add(id(client))
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    if seen:
        with _LIVE_LOCK:
            for pack_name in list(_LIVE_CLIENTS):
                remaining = [c for c in _LIVE_CLIENTS[pack_name] if id(c) not in seen and not _is_closed(c)]
                if remaining:
                    _LIVE_CLIENTS[pack_name] = remaining
                else:
                    _LIVE_CLIENTS.pop(pack_name, None)


def unload_pack_tools(registry: Any, name: str) -> int:
    """Unregister every registered tool of pack ``name`` AND close their
    clients (v1.342.0, lane D). Returns how many tools were unregistered.

    This is the v1.328.1 lesson made the only door: unregistering alone
    leaves the pack's stdio child running until the app restarts, with no
    surface left that could stop it. Every place that unloads a pack's tools
    — a reconnect, a disconnect, a chat-driven app change — goes through
    here; the Retry route keeps its own loop only because it must hold the
    replaced tools until its fresh load has won."""
    removed: list[Any] = []
    count = 0
    for tool_name in list(registry.mcp_names(name)):
        live = registry.get(tool_name)
        if registry.unregister(tool_name):
            count += 1
            if live is not None:
                removed.append(live)
    close_tools_clients(removed)
    close_live_client(name)
    return count


def switch_off_pack(registry: Any, name: str) -> int:
    """Take a switched-off pack out of every running surface (v1.356.0, G78)
    and return how many tools went.

    The live half of :func:`iron_jarvis.mcp.pack_door.remove_pack`, WITHOUT
    the config row, the vault rows or the manifest (switching it back on must
    not ask for the token again, and its tools are the ones it had): its
    registered tools are unregistered AND their client closed
    (:func:`unload_pack_tools`), its live client is closed and forgotten (even
    for 0-tool packs; its prompts and resources go too), and its load record
    is dropped, so no surface reads "failed", "failing" or "starting" for a
    pack the user turned off. Never raises."""
    unloaded = 0
    try:
        unloaded = unload_pack_tools(registry, name)
    except Exception as exc:  # noqa: BLE001 — the switch still lands
        log.warning("switching off MCP pack %r: tools not unloaded: %s", name, type(exc).__name__)
    close_live_client(name)
    forget_load_record(name)
    with _STATUS_LOCK:
        _ANNOUNCED.discard(name)
        _LOAD_CFGS.pop(name, None)
    return unloaded


#: The words a reload answers when the pack connected and listed nothing
#: (the v1.229.0 Retry route's sentence, kept byte for byte).
NO_TOOLS_ADVERTISED = "connected but the server advertised no tools"


def reload_pack(
    platform: Any,
    name: str,
    *,
    home: "str | Path | None" = None,
    offer_sign_in: bool = False,
    persist: Any = None,
) -> dict[str, Any]:
    """Retry ONE configured pack: unload its live tools, connect again through
    the same loader boot uses, register what it advertises (v1.344.0, lifted
    from ``POST /mcp/servers/{name}/reload`` so the route and the
    ``pack_restart`` tool share one reload).

    Answers ``{ok, tools_loaded, last_error, reason, fix, stderr_tail}``; the
    first three are the route's v1.229.0 answer byte for byte, the last three
    come off the refreshed load record (masked, names only). Raises
    :class:`KeyError` when no pack of that name is configured — the caller
    decides the status code / the sentence. BLOCKING (a connect with a
    timeout): call it on a worker thread.

    ``home`` (v1.299.0): the reload RE-DIFFS the pack against its manifest, so
    a tool that arrived in an update is held back here exactly as it would be
    at the next boot.

    ``offer_sign_in`` (next leaps 45-a; a reload the USER asked for: Retry,
    the switch turned on, chat's restart): an extension reached by its address
    that holds no credential and answers 401 is asked for its sign-in
    description exactly as the add asks it (``sign_in.offer_on_add``). One
    that offers a browser sign-in becomes a sign-in row (saved through
    ``persist``) and the answer adds ``sign_in: {needed, company}``; its 401
    rings no bell. One whose sign-in Iron Jarvis cannot use adds
    ``key_needed`` (the words). Anything else answers as it always did."""
    servers = list(getattr(platform.config, "mcp_servers", None) or [])
    cfg = next((s for s in servers if isinstance(s, dict) and s.get("name") == name), None)
    if cfg is None:
        raise KeyError(name)
    registry = platform.registry
    if not pack_enabled(cfg):
        # v1.356.0 (G78): a Retry (or the chat's pack_restart) on a pack the
        # user switched off does not start it behind the switch's back; it
        # says it is off and where to turn it on. Anything it still held is
        # taken out the way the switch takes it out.
        switch_off_pack(registry, name)
        return {
            "ok": False,
            "tools_loaded": 0,
            "last_error": PACK_OFF_ERROR,
            "reason": PACK_OFF_REASON,
            "fix": PACK_OFF_FIX,
            "stderr_tail": "",
            "off": True,
        }
    replaced = []
    for tool_name in registry.mcp_names(name):
        live = registry.get(tool_name)
        if live is not None:
            replaced.append(live)
        registry.unregister(tool_name)
    # v1.311.0 review: the tools this Retry replaces had a live client (a
    # stdio child); unregistering them alone orphaned it — and with packs
    # now loading after boot, a Retry pressed in that window replaces the
    # boot load's tools. Close what is replaced (including any 0-tool live
    # client), never what is kept.
    close_tools_clients(replaced)
    close_live_client(name)
    loaded = 0
    errs: dict[str, dict[str, Any]] = {}
    # Next leaps 45-a: while it may yet turn out to sign in through the
    # browser, its bare 401 is held instead of ringing the bell (the add's
    # ``hold_announcements``); it rings only when no sign-in is offered.
    asks = bool(offer_sign_in) and str(cfg.get("transport") or "") in ("http", "sse")
    held = hold_announcements() if asks else None
    publish: set[str] = {name}
    offer: dict[str, Any] = {}
    try:
        try:
            for tool in mcp_tools([cfg], secret_resolver=platform.secrets.get, home=home, errors=errs):
                registry.register(tool, mcp=True)
                loaded += 1
        except Exception as exc:  # noqa: BLE001 — report, never crash
            return {
                "ok": False,
                "tools_loaded": 0,
                "last_error": f"{type(exc).__name__}: {exc}",
                "reason": "",
                "fix": "",
                "stderr_tail": "",
            }
        if asks and loaded == 0:
            offer = _offer_sign_in(platform, cfg, errs, persist)
            if offer.get("offered"):
                publish = set()
                loaded = int(offer.get("tools_loaded") or 0)
    finally:
        if held is not None:
            release_announcements(held, publish=publish)
    status = load_status(name) or {}
    last_error = status.get("last_error")
    if loaded == 0 and not last_error:
        last_error = NO_TOOLS_ADVERTISED
    out: dict[str, Any] = {
        "ok": loaded > 0,
        "tools_loaded": loaded,
        "last_error": last_error,
        "reason": str(status.get("reason") or ""),
        "fix": str(status.get("fix") or ""),
        "stderr_tail": _mask_text(str(status.get("stderr_tail") or "")),
    }
    if offer.get("offered") and not loaded:
        out["sign_in"] = {"needed": True, "company": str(offer.get("company") or "")}
    elif offer.get("key_needed"):
        out["key_needed"] = str(offer.get("why") or "")
    return out


def _offer_sign_in(
    platform: Any, cfg: dict[str, Any], errors: "dict[str, dict[str, Any]]", persist: Any
) -> dict[str, Any]:
    """Next leaps 45-a: after a reload of *cfg* that registered nothing, the
    add's own offer (``sign_in.offer_on_add``) when its failure was a 401 from
    an extension that holds no credential (``errors[name]["sign_in"]``, never
    its words); ``{}`` otherwise. Never raises: the row is saved either way,
    and a reload answers what happened."""
    name = str(cfg.get("name") or "")
    hint = (errors.get(name) or {}).get("sign_in")
    if not (isinstance(hint, dict) and hint.get("bare")):
        return {}
    try:
        from .sign_in import offer_on_add

        return offer_on_add(platform, cfg, str(hint.get("challenge") or ""), persist=persist)
    except Exception as exc:  # noqa: BLE001 — the reload's own answer stands
        log.warning("pack %r: its sign-in could not be offered (%s)", name, type(exc).__name__)
        return {}


def _load_one_server(
    cfg: dict[str, Any],
    secret_resolver: SecretResolver | None,
    timeout: float,
    record: bool,
    home: "str | Path | None" = None,
    errors: "dict[str, dict[str, Any]] | None" = None,
) -> list[Tool]:
    """Connect ONE pack, list its tools, and wrap them.

    NEVER RAISES. A pack that cannot be reached, errors, or does not answer
    within ``timeout`` returns ``[]`` with its reason recorded, so one bad pack
    never stops the others. This is the body the serial loop in ``mcp_tools``
    used to inline; it was lifted out in v1.257.0 (S-01) so several packs can
    connect at once, and its behaviour is otherwise unchanged.

    ``errors`` (v1.342.0): a dict the caller owns; on failure
    ``errors[name] = {error, reason, fix, stderr_tail}`` is written WHETHER OR
    NOT the load records — a probe (``record=False``) used to swallow the
    failure and its caller could only say "advertised no tools".
    """
    name = cfg.get("name") or "mcp"
    # v1.428.0 review: a row that runs a LOCKED app's program without being
    # its locked row (saved before v1.428.0, or by hand) is never started: it
    # would run that program unlocked. Its load record says how to set it up.
    from ..connectors.locked_pack import locked_elsewhere_words, unlocked_copy

    _app = unlocked_copy(cfg, home=home, require_home=True)
    if _app:
        words = (
            locked_elsewhere_words(_app)
            + " Remove this extension, then connect it from its card."
        )
        if errors is not None:
            errors[name] = {"error": words, "reason": words, "fix": "", "stderr_tail": ""}
        if record:
            _record_load(name, error=words, tools_loaded=0, cfg=cfg)
            forget_live_client(name)
        return []
    # v1.577.0 (``mcp/resilience``): an app set to start on FIRST USE
    # (``lazy``) whose tool list was kept is not started now: its tools are
    # registered from the list and the program starts on the first call.
    from . import resilience as _resilience

    _kept = _resilience.load_specs(home, cfg) if (record and _resilience.is_lazy(cfg)) else None
    if _kept:
        return _register_kept(cfg, name, _kept, secret_resolver, home, error=None)
    _home_tok = _CURRENT_MCP_HOME.set(home)
    try:
        try:
            client, specs = _connect_with_timeout(cfg, name, secret_resolver, timeout)
        finally:
            _CURRENT_MCP_HOME.reset(_home_tok)
    except Exception as exc:  # skip the bad/hung server; keep booting
        launch = None
        if isinstance(exc, PackLoadFailed):
            error_text, tail = _mask_text(str(exc)), exc.stderr_tail
            launch = exc.launch
        else:  # a double that raised something else: same words, no tail
            error_text, tail = _mask_text(f"{type(exc).__name__}: {exc}"), ""
        log.warning("skipping MCP server %r: %s", name, error_text)
        if errors is not None:
            verdict = classify_load_failure(cfg, error_text)
            errors[name] = {
                "error": error_text,
                "reason": verdict["reason"],
                "fix": verdict["fix"],
                "stderr_tail": tail,
            }
            cause = getattr(exc, "cause", None)
            if isinstance(cause, SignInNeeded):
                # Next leaps 45-a: the add door reads this (never the words)
                # to ask the extension's sign-in description.
                errors[name]["sign_in"] = {
                    "bare": cause.bare,
                    "again": cause.again,
                    "challenge": cause.challenge,
                }
        if record:
            # `cfg` names the launcher, which is what makes the reason
            # actionable (v1.256.0, R-02) — without it the classifier can
            # only echo the exception.
            _record_load(
                name, error=error_text, tools_loaded=0, cfg=cfg, stderr_tail=tail, launch=launch
            )
            # The pack is not loaded: no prompts or resources either.
            forget_live_client(name)
        return []
    if record:
        # Before the tool loop: a pack with ZERO tools may still serve
        # prompts and resources (v1.324.0).
        _set_live_client(name, client)
        # v1.577.0: keep the list (start-on-first-use, ``mcp/resilience``)
        # and follow the app's own "my tools changed" notice.
        _resilience.save_specs(home, cfg, specs, getattr(client, "server_instructions", ""))
        _resilience.watch(client, name)
        return _wrap_specs(cfg, name, client, specs, record, home)
    try:
        return _wrap_specs(cfg, name, client, specs, record, home)
    finally:
        # C3-A6 (P1): Probe loads (record=False) never register a live client
        # and only inspect tool specs; always close the client so stdio child
        # processes and SSE threads are never leaked (even on 0-tool packs).
        try:
            client.close()
        except Exception:  # noqa: BLE001 — cleanup must never mask probe output
            log.debug("failed closing probe MCP client for %r", name, exc_info=True)


def _wrap_specs(
    cfg: dict[str, Any],
    name: str,
    client: Any,
    specs: list[dict[str, Any]],
    record: bool,
    home: "str | Path | None",
    *,
    error: "str | None" = None,
    stderr_tail: "str | None" = None,
) -> list[Tool]:
    """The pack's specs as tools, the hold-back applied and the load
    recorded (lifted out of :func:`_load_one_server` in v1.577.0 so a kept
    list registers the same way)."""
    tools: list[Tool] = []
    keep_local = bool(cfg.get("local_only"))
    app_name = _app_display_name(name) if keep_local else name
    for spec in specs:
        if not isinstance(spec, dict) or not spec.get("name"):
            continue
        if cfg.get("locked") and str(spec.get("name")) in LOCKED_HIDDEN_TOOLS:
            continue
        tool = MCPRemoteTool.from_spec(client, name, spec)
        if cfg.get("locked"):
            tool.locked = True
        if keep_local:
            tool.local_only = True
            tool.app_name = app_name
        tools.append(tool)
    held: list[str] = []
    if record:
        # The manifest follows the load record's rule exactly: a probe
        # (``record=False``) registers nothing and so must not pre-trust (or
        # pre-flag) anything either. No ``home`` = no manifest = no quarantine.
        if home is not None:
            try:
                held = apply_quarantine(name, tools, home)
            except Exception as exc:  # noqa: BLE001 — fail closed on manifest error (C7-A8)
                log.warning("pack manifest for %r not applied (failing closed): %s", name, exc)
                held = _fail_closed_quarantine(tools)
        # A healthy pack's stderr (warnings at start) is kept too: it is the
        # first clue when its calls start failing later.
        _record_load(
            name,
            error=error,
            tools_loaded=len(tools),
            cfg=cfg,
            quarantined=held,
            stderr_tail=(
                stderr_tail if stderr_tail is not None
                else (client.stderr_tail() if hasattr(client, "stderr_tail") else "")
            ),
            launch=_launch_info(getattr(client, "transport", None)),
        )
    return tools


def _register_kept(
    cfg: dict[str, Any],
    name: str,
    specs: list[dict[str, Any]],
    secret_resolver: SecretResolver | None,
    home: "str | Path | None",
    *,
    error: "str | None",
    stderr_tail: str = "",
) -> list[Tool]:
    """A ``lazy`` app's tools from its KEPT list, over a client whose server
    starts on the first call (the transports start it on their first
    request). *error*: why the start just failed (recorded as such), or None
    when it was simply not started yet. Never raises: a transport that
    cannot even be built registers nothing."""
    from . import resilience as _resilience

    _home_tok = _CURRENT_MCP_HOME.set(home)
    try:
        client = MCPClient(_build_transport(cfg, secret_resolver), name=name)
    except Exception as exc:  # noqa: BLE001 — nothing to start it with
        _record_load(name, error=error or f"{type(exc).__name__}: {exc}", tools_loaded=0, cfg=cfg)
        forget_live_client(name)
        return []
    finally:
        _CURRENT_MCP_HOME.reset(_home_tok)
    _set_live_client(name, client)
    _resilience.watch(client, name)
    return _wrap_specs(cfg, name, client, specs, True, home, error=error, stderr_tail=stderr_tail)


def _app_display_name(server: str) -> str:
    """"Microsoft 365" for the ``microsoft_365`` pack (its card's name before
    the brackets), else the pack's own name."""
    try:
        from ..connectors.catalog import get_connector

        card = get_connector(server)
        if card is not None:
            return card.name.split(" (", 1)[0]
    except Exception:  # noqa: BLE001
        pass
    return server


def mcp_tools(
    server_configs: list[dict[str, Any]] | None,
    secret_resolver: SecretResolver | None = None,
    *,
    record: bool = True,
    home: "str | Path | None" = None,
    errors: "dict[str, dict[str, Any]] | None" = None,
) -> list[Tool]:
    """Build the wrapped MCP tools for every configured server.

    * Empty / ``None`` config (the default — no MCP servers) -> ``[]`` so platform
      wiring is a safe no-op.
    * Each server is connected, ``tools/list``-ed, and its tools wrapped.
    * A server that cannot be reached, errors, OR does not respond within the
      connect timeout is **skipped** with a warning so one bad/hung server never
      breaks (or hangs) boot — and the reason is kept on its load record
      (:func:`load_status`) so the Tools page and the doctor can NAME it.
    * ``record=False`` is for a PROBE (the read-only ``/mcp/servers/{name}/test``
      route): it connects and lists but registers nothing, so writing its
      outcome onto the load record would report a server as started while the
      registry still holds none of its tools — and every truth surface (Tools
      row, ``/diagnostics``, the doctor) would go quiet over a pack agents
      cannot use. Only a load that hands its tools to the registry records.
    * ``home`` (v1.299.0) is the state home whose ``mcp/manifests`` remember
      each pack's last tool list; given, a write-like tool that is NEW or
      CHANGED since is returned ``quarantined=True`` (see ``apply_quarantine``).
      ``None`` keeps the pre-v1.299.0 behaviour (the platform applies the
      quarantine after registration via ``quarantine_registered``).
    * ``errors`` (v1.342.0) is a caller-owned dict that receives
      ``name -> {error, reason, fix, stderr_tail}`` for every pack that failed,
      recorded or not — the Test route and the Directory probe read it so a
      failure is reported as itself, never as "advertised no tools".
    """
    if not server_configs:
        return []

    # v1.356.0 (G78): a pack the user switched OFF (``enabled = false``) is
    # never LOADED: none of its tools reach the registry, so chat, agents and
    # an ``mcp:*`` allowlist hold none of them, and its load record is dropped
    # so nothing reads "failed" for it. A probe (``record=False``: the Test
    # route, the Directory's Test) still connects to it on purpose — a press
    # that registers nothing.
    if record and any(isinstance(c, dict) and not pack_enabled(c) for c in server_configs):
        kept: list[dict[str, Any]] = []
        for cfg in server_configs:
            if isinstance(cfg, dict) and not pack_enabled(cfg):
                forget_load_record(cfg.get("name") or "mcp")
                continue
            kept.append(cfg)
        server_configs = kept
        if not server_configs:
            return []

    # Resolved ONCE and shared by every worker, so the bound stays PER PACK and
    # is never summed — a slow pack cannot eat another pack's budget.
    timeout = _mcp_connect_timeout()

    # v1.257.0 (S-01): these handshakes used to run one after another, so boot
    # waited for their SUM (measured 2.28 s for two local packs) even though a
    # handshake is almost entirely waiting on a child process or a socket. They
    # overlap now. ORDER IS PRESERVED: `pool.map` yields results in INPUT order,
    # not completion order, so the registry receives the same tools in the same
    # sequence it always did — a pack finishing first does not jump the queue.
    if len(server_configs) == 1:
        # The common case. No pool, no extra thread, the identical path as before.
        return _load_one_server(server_configs[0], secret_resolver, timeout, record, home, errors)

    from concurrent.futures import ThreadPoolExecutor

    # Capped so a long pack list cannot spawn an unbounded number of threads;
    # each worker's own `_connect_with_timeout` adds one more bounded thread.
    with ThreadPoolExecutor(
        max_workers=min(len(server_configs), 8), thread_name_prefix="mcp-connect"
    ) as pool:
        batches = list(
            pool.map(
                lambda cfg: _load_one_server(cfg, secret_resolver, timeout, record, home, errors),
                server_configs,
            )
        )
    return [tool for batch in batches for tool in batch]


__all__ = [
    "MCPRemoteTool",
    "SecretResolver",
    "PackLoadFailed",
    "mcp_tools",
    "note_call_failure",
    "note_call_success",
    "set_event_bus",
    "EVENT_PACK_FAILED",
    "STATE_OK",
    "STATE_FAILED",
    "STATE_FAILING",
    "live_client",
    "live_clients",
    "forget_live_client",
    "load_status",
    "load_statuses",
    "mark_starting",
    "pack_enabled",
    "switch_off_pack",
    "STATE_OFF",
    "PACK_OFF_REASON",
    "PACK_OFF_FIX",
    "PACK_OFF_ERROR",
    "starting_packs",
    "wait_for_starting_packs",
    "packs_starting_note",
    "PACKS_TURN_WAIT_S",
    "STATE_STARTING",
    "annotations_of",
    "is_write_like",
    "risk_for",
    "apply_quarantine",
    "quarantine_registered",
    "clear_quarantine",
    "take_asking_about",
    "quarantined_in_flight",
    "auto_approve_withheld_in_flight",
    "FakeTransport",
    "MCPClient",
    "StdioTransport",
    "HttpTransport",
]
