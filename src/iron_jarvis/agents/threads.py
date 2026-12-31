"""Agent threads — conversations organized BY AGENT, with cross-source panels.

The Agents page's unit of work is a THREAD: a persistent conversation whose
participants are agents from any approved source — built-in agent types,
user-created dynamic agents, and registered remote agents — each carrying a
ROLE assigned when it joins ("lead", "critic", "researcher", or free text).

A user message triggers one speaking ROUND: every participant answers in
panel order, each seeing the full transcript so far INCLUDING the answers of
the agents before it in the round — that ordering is what makes it a
conversation between agents rather than N parallel answers. A participant
whose provider fails contributes an honest error entry, never a fabricated
reply, and never sinks the rest of the round.

Rounds are LIVE (v1.140.0): every entry is persisted atomically AS IT LANDS
(the user turn first, then each speaker), and each persisted entry publishes
:data:`EventType.AGENT_THREAD_UPDATED` best-effort so an open Agents-page
thread renders the round while it unfolds instead of after it. Rounds are
DIRECTED with @-mentions (see :meth:`AgentThreads.run_round`), and a remote
participant whose registration is disabled or gone is skipped with an honest
entry instead of a doomed network call.

A PANELIST IS THE AGENT IT CLAIMS TO BE (v1.193.0): a local speaker carries the
real system prompt of the agent behind the seat — ``types._DEFINITIONS`` for a
builtin, the registry's COMPOSED definition (identity anchor included) for a
dynamic one — plus :data:`PANEL_NO_TOOLS`, because a panelist speaks with
``tools=[]`` and a real agent prompt talks about tools it cannot reach here.

A round's WORTH OUTLIVES THE ROUND (v1.178.0): :meth:`AgentThreads.remember`
commits a panel to long-term memory the way ``POST /chat/threads/{id}/remember``
commits a chat — same distill/verbatim ladder, same honest-mock refusal, same
LTM front door — and defaults to a PREVIEW, so what a panel concluded is
reviewed before it becomes something the app quotes back later as fact.

AN @-MENTIONED AGENT REMEMBERS THE CHAT (v1.284.0). The user's report: "it
basically starts up with no memory of the previous conversation". A panel
speaker used to be handed the ROOM's transcript only — the chat that led up to
"@builder make that a PDF" never reached it, so "that" pointed at nothing. Now
``POST /chat/panel`` carries the chat so far (``history``: ``{who, content}``
rows, ``who`` = ``user`` | ``jarvis`` | a participant key) and
:meth:`AgentThreads.run_round` renders it as the speaker's transcript,
BUDGETED to the answering model's window (newest kept, the omission counted
and reported in ``context.chat_dropped`` — never a silent cut). The room's own
entries still persist, so the Agents page shows the conversation as before.
Two more halves of the same report live here: an orphaned room is ADOPTED
(:meth:`AgentThreads.for_chat` ``adopt=`` — a brand-new chat has no thread id
until its first save, so its first @-round bound to ``""`` and the second
opened a second room), and explicit addressees (``directed=``) let a
follow-up WITHOUT an "@" keep talking to the same agent.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import literal_column, or_
from sqlmodel import Field, SQLModel, select

from ..context import older_messages as _older
from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
from ..core.events import EventType
from ..core.ids import new_id, utcnow
from ..core.logging import get_logger
from ..memory import commit as _commit

log = get_logger("agents.threads")

#: Preset roles offered at setup (free text is equally valid). Kept short and
#: functional — the role is injected into the agent's system prompt.
ROLE_PRESETS = ("lead", "researcher", "critic", "builder", "reviewer", "scribe")

#: Participant sources. "builtin" = a core AgentType; "dynamic" = a user-created
#: agent (its persona + preferred model apply); "remote" = a registered remote
#: agent reached over HTTP. All three speak in the same thread.
SOURCES = ("builtin", "dynamic", "remote")

#: The newest messages a room keeps LIVE. 48-b: the ones that leave MOVE to
#: the room's older messages (``context.older_messages.keep_older``, the store a
#: long chat keeps), never deleted; until then they were cut.
_MAX_MESSAGES = 400
_TRANSCRIPT_CHARS = 24_000  # context handed to each speaker, newest kept
#: The chat-history transcript's ceiling when the speaker's window IS known
#: (v1.284.0): the budget scales with the model, but a 1M-token window must not
#: turn one panel round into a megabyte of prompt.
_TRANSCRIPT_CHARS_MAX = 240_000
#: Share of a known window the chat transcript may take (the system prompt,
#: the guide material and the reply need the rest); chars-per-token is the
#: conservative English ratio ``context/budget`` uses.
_TRANSCRIPT_WINDOW_SHARE = 0.5
_TRANSCRIPT_CHARS_PER_TOKEN = 3.5
#: Speaker labels for the chat-history rows the client sends (v1.284.0).
#: ``who`` is ``"user"`` / ``"jarvis"`` / a participant key; a key resolves to
#: the participant's name+role like the room's own entries do.
_CHAT_WHO_LABELS = {"user": "User", "jarvis": "Iron Jarvis"}
#: Idea 39 (39-a, third review): who a REPORT row in the chat's history is
#: said by (``AgentThreads._speaker_line``): outside words, never Iron Jarvis.
_REPORT_SPEAKER = "A report (outside words, not Iron Jarvis)"
#: The header a chat-backed transcript opens with, so a speaker knows the
#: "Iron Jarvis" lines are the assistant's earlier answers in the same chat.
_CHAT_TRANSCRIPT_HEADER = (
    "The conversation so far — the user's chat with Iron Jarvis and this "
    "panel, oldest first:"
)

#: THE PANELIST IS THE REAL AGENT, AND THE REAL AGENT HAS NO HANDS HERE
#: (v1.193.0). A local panelist now carries the SAME system prompt its agent
#: sessions run on (builtin: ``types._DEFINITIONS``; dynamic: the registry's
#: COMPOSED definition, identity anchor included) — before this, a "reviewer"
#: seat was a model told to sound like one, and a named custom agent was never
#: told who it was. But a panelist speaks through ``d._one_shot_complete``,
#: which calls the adapter with ``tools=[]``: those real prompts instruct the
#: agent to read files, run shell, delegate. Handing them to a tool-less
#: speaker without saying so invites it to CLAIM it acted, and a fabricated
#: action is the one thing this codebase refuses. So the identity arrives WITH
#: this correction, always last in :meth:`AgentThreads._system_for` so it is
#: the final word on what the prompt above it asked for.
PANEL_NO_TOOLS = (
    "IN THIS ROOM YOU HAVE NO TOOLS. The instructions above describe the tools "
    "you use in a normal working session — reading and writing files, running "
    "commands, delegating, searching memory. NONE of them are available in this "
    "panel and nothing you write here is executed. You ADVISE; you do not act. "
    "So never say or imply that you read, wrote, ran, delegated, checked or "
    "looked anything up while answering: say what you would do, what you would "
    "need, and what you already know. If the question can only be settled by "
    "actually running something, say so plainly and hand it back."
)

#: Extra framing for the built-in Guide panelist, placed right after
#: :data:`PANEL_NO_TOOLS`: ``_speak_local`` runs Guide retrieval ahead of the
#: model call and appends ``# Iron Jarvis reference`` + matching install items,
#: so the Guide must answer directly in user words rather than deflecting to
#: "the main chat" or leaking internal retrieval terms.
PANEL_GUIDE_RULES = (
    "AS THE GUIDE IN CHAT, YOUR LOOKUP IS ALREADY PROVIDED BELOW. Answer "
    "directly in plain, everyday user words from the Iron Jarvis reference and "
    "install sections below — name the exact page, card, setting or button to "
    "use (such as Settings › Connections or Help › The Handbook). "
    "NEVER leak internal prompt mechanics or engine words: never say "
    "\"for this round\", \"the guide reference I was handed\", \"handed\", "
    "\"live catalog\", \"chat routes\", or \"injected block\", and never "
    "mention guide_search, guide_read, app_search, or app_status to the user. "
    "NEVER tell the user \"in a normal session I would search...\", "
    "\"ask me in the main chat\", or \"if you ask me that in the main chat...\" "
    "— the user is already in the main chat. "
    "If the reference genuinely does not cover a question, state that gap in "
    "one plain sentence and name the nearest real page in the app — NEVER "
    "guess or improvise unverified SaaS, OAuth, or account-permission details "
    "(such as guessing whether mail and calendar are separate grants)."
)

#: An @-mention in the user's message: ``@"quoted name"`` (for names with
#: spaces) or a bare token of letters/digits/``._-`` — so ``@hermes-mac-mini``
#: works as-is. Two naturalness guards: the ``@`` must not be glued to the
#: tail of a word (``planner@critic`` / ``email@example.com`` are addresses,
#: not mentions — the lookbehind rejects a preceding letter/digit/``._-``),
#: and bare tokens are trimmed of trailing ``.``/``_``/``-`` so a sentence-
#: ending ``@builder.`` still targets ``builder`` (quoted names match
#: verbatim). Matching is case-insensitive against each participant's name,
#: role, and the name part of its key (see :meth:`AgentThreads.run_round`).
_MENTION_RE = re.compile(
    r'(?<![A-Za-z0-9._-])@(?:"([^"]+)"|([A-Za-z0-9][A-Za-z0-9._-]*))'
)

#: Serializes the ``messages_json`` read-modify-write. MODULE scope on purpose:
#: routes construct a fresh :class:`AgentThreads` per request, so an instance
#: lock would guard nothing — this is what keeps two simultaneous ``/say``
#: rounds on one thread appending whole entries instead of interleaving a
#: corrupt JSON blob (same pattern as ``comm/threads.py``'s store lock).
#:
#: v1.142.0: it IS that store's lock now. A round append also rewrites this
#: thread's history-search docs, and three separate locks around three
#: transactions that each take ``SearchIndex``' internal lock deadlock against
#: SQLite's single writer (66s, two lost writes, measured). See
#: ``core.db.CONVERSATION_WRITE_LOCK``.
_APPEND_LOCK = CONVERSATION_WRITE_LOCK


class AgentThreadRecord(SQLModel, table=True):
    """One persistent multi-agent conversation."""

    id: str = Field(default_factory=lambda: new_id("athr"), primary_key=True)
    title: str = ""
    #: The CHAT thread that started this panel (v1.150.0), when it began with an
    #: ``@mention`` in chat rather than on the Agents page. One panel per chat
    #: thread, so mentioning a new agent mid-conversation ADDS them to the same
    #: room instead of opening a second one where they cannot see what was
    #: already said. Empty = created on the Agents page. Additive column.
    chat_thread_id: str = Field(default="", index=True)
    #: THE PROJECT THIS ROOM BELONGS TO (v1.304.0, project worlds). ``""`` = a
    #: GENERAL room — the Agents page's global rooms and every chat-bound
    #: panel, exactly as before; a NULL on a row older than the column reads
    #: the same (``project_of``). A project-bound room is the round table of
    #: that project's world: its rounds are grounded in the project (see
    #: :func:`project_room_block`), it is indexed for history search under the
    #: project, and ``GET /agents/threads`` lists it only when asked for that
    #: project. Additive column (auto-reconciled; indexed at boot by
    #: ``core.db._HOT_INDEXES`` for existing databases).
    project_id: str = Field(default="", index=True)
    #: THE CHAT A HANDED-OVER JOB'S REPORT COMES HOME TO (readiness
    #: 0j.5 item 10). A remote that accepts a job from an agent run reports
    #: back later into the job's own room (``agents.remote.open_handoff_room``)
    #: — and that room had no chat, so the inbound route's homing never
    #: appended the report anywhere the user reads. Deliberately NOT
    #: ``chat_thread_id``: that column is the chat's ONE @-panel room
    #: (``for_chat`` finds it by that key), and a job's room must never stand
    #: in for it. ``""`` (and NULL on an older row) = no chat. Additive column.
    home_chat_id: str = Field(default="")
    #: v1.459.0: the chat TURN a job was handed over from, when that chat had
    #: no id yet (a new chat's first question goes out before its first save
    #: names it). The inbound route reads the chat that turn was linked to
    #: (``POST /chat/turns/{id}/thread``) and writes it into ``home_chat_id``
    #: — the media jobs' rule (``media/jobs._thread_of_turn``). Additive.
    home_turn_id: str = Field(default="")
    #: JSON list of participants:
    #: {key, source, name, role, provider?, model?} — ``key`` is
    #: "<source>:<name>" and unique within the thread.
    participants_json: str = "[]"
    #: JSON list of messages: {who, role, source, content, at, error?} — ``who``
    #: is "user" or the participant key.
    messages_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


_GUIDE_SPEAKER_PREFIX_RE = re.compile(r"^\s*(?:user|you)\s*:\s*", re.IGNORECASE)
_GUIDE_STANDALONE_PUNCT_RE = re.compile(r"(?:^|\s)[.,:;!?—–-]+(?=\s|$)")
_GUIDE_EDGE_PUNCT = " \t\r\n.,:;!?—–-"
_GUIDE_QUERY_WORD_RE = re.compile(r"[a-z0-9]+")
_GUIDE_QUERY_STOP = frozenset(
    "a an the and or of to in on at for by with is are was were be been do does "
    "did how what which who whom whose why when where can could should would "
    "will i me my we our you your it its this that these those there here "
    "from into about as if than then so not no yes any some all".split()
)
_TRANSCRIPT_USER_LINE_RE = re.compile(r"^\s*(?:user|you)\s*:\s*(.*)$", re.IGNORECASE)
_TRANSCRIPT_OTHER_LINE_RE = re.compile(
    r"^\s*(?:"
    r"iron\s+jarvis|jarvis|assistant|system"
    r"|a\s+report\s+\(outside\s+words,\s+not\s+iron\s+jarvis\)"
    r"|(?:builtin|dynamic|remote):[A-Za-z0-9._-]+"
    r"|[A-Za-z0-9][A-Za-z0-9._ -]{0,60}\s+\([^)\n]{1,40}\)"
    r")\s*:\s*",
    re.IGNORECASE,
)
_TRANSCRIPT_BANNER_RE = re.compile(
    r"^\s*\[(?:"
    r"the start of this round was cut"
    r"|\d+\s+earlier\s+messages?\s+omitted"
    r")\b.*\]\s*$",
    re.IGNORECASE,
)
_FOLLOWUP_LEAD_RE = re.compile(
    r"^(?:"
    r"what\s+about|how\s+about|and\b|or\b|also\b|but\b|then\b|so\b"
    r"|instead\b|otherwise\b|what\s+if\b|how\s+for\b"
    r"|for\s+(?:a|an|my|our|the|work|personal|school)\b"
    r"|on\s+(?:a|an|my|our|the)\b"
    r"|with\s+(?:a|an|my|our|the)\b"
    r"|without\b"
    r")",
    re.IGNORECASE,
)
_FOLLOWUP_PRONOUN_RE = re.compile(
    r"\b(?:it|its|that|this|those|these|them|they|there|one|ones|same|instead|else|again)\b",
    re.IGNORECASE,
)
_STANDALONE_QUESTION_RE = re.compile(
    r"^(?:"
    r"how\s+(?:do|does|can|to|should|would)\b"
    r"|where\s+(?:is|are|do|does|can)\b"
    r"|what\s+(?:is|are|does|can|do)\b"
    r"|what's\b|whats\b|define\b|meaning\s+of\b"
    r"|which\s+\w+\s+(?:is|are|do|does|can|runs)\b"
    r"|do\s+i\s+have\b"
    r"|show\s+me\b|find\b|list\b"
    r")",
    re.IGNORECASE,
)
_GROUND_SECTION_HEAD_RE = re.compile(r"^## \[([^\]]+)\]", re.MULTILINE)
_GROUND_SECTION_SPLIT_RE = re.compile(r"(?=\n\n## \[)")
_TRUNCATED_TAIL = "\n…(truncated)"


def _accepts_kwarg(fn: Any, name: str) -> bool:
    """True when *fn* accepts keyword argument *name* (explicitly or via ``**kwargs``)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    for param_name, param in params.items():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param_name == name and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _clean_guide_query(raw: str) -> str:
    """Strip speaker tags (``user:``), ``@mentions``, and stray/edge punctuation."""
    text = str(raw or "").strip()
    if not text or text == "(no messages yet)":
        return ""
    text = _GUIDE_SPEAKER_PREFIX_RE.sub("", text)
    text = _MENTION_RE.sub(" ", text)
    text = _GUIDE_STANDALONE_PUNCT_RE.sub(" ", text)
    return " ".join(text.split()).strip(_GUIDE_EDGE_PUNCT)


def _extract_user_turns(transcript: str) -> list[str]:
    """Cleaned ``User:`` turns from *transcript*, oldest first, without
    assistant/panelist prose or transcript headers."""
    raw = str(transcript or "").strip()
    if not raw or raw == "(no messages yet)":
        return []
    turns: list[list[str]] = []
    current: list[str] | None = None
    saw_speaker_or_header = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped == _CHAT_TRANSCRIPT_HEADER or _TRANSCRIPT_BANNER_RE.match(stripped):
            saw_speaker_or_header = True
            current = None
            continue
        m_user = _TRANSCRIPT_USER_LINE_RE.match(line)
        if m_user:
            saw_speaker_or_header = True
            current = [m_user.group(1)]
            turns.append(current)
            continue
        if _TRANSCRIPT_OTHER_LINE_RE.match(line):
            saw_speaker_or_header = True
            current = None
            continue
        if current is not None and stripped:
            current.append(stripped)
    if not saw_speaker_or_header:
        cleaned = _clean_guide_query(raw)
        return [cleaned] if cleaned else []
    out: list[str] = []
    for parts in turns:
        cleaned = _clean_guide_query(" ".join(parts))
        if cleaned:
            out.append(cleaned)
    return out


def _meaningful_guide_tokens(clean_query: str) -> list[str]:
    words = _GUIDE_QUERY_WORD_RE.findall((clean_query or "").lower())
    return [w for w in words if w not in _GUIDE_QUERY_STOP]


def _is_short_followup_query(clean_query: str) -> bool:
    """True when *clean_query* is a short follow-up needing prior-question
    context (e.g. ``"what about a work account"``), False for clear standalone
    questions (e.g. ``"how to add my outlook"``)."""
    q = (clean_query or "").strip()
    if not q:
        return False
    if len(_meaningful_guide_tokens(q)) >= 4:
        return False
    try:
        from ..connectors.app_names import apps_named

        if apps_named(q):
            return False
    except Exception:  # noqa: BLE001
        pass
    if re.search(r"\boutlook\b", q, re.IGNORECASE):
        return False
    if _FOLLOWUP_LEAD_RE.search(q) or _FOLLOWUP_PRONOUN_RE.search(q):
        return True
    return not bool(_STANDALONE_QUESTION_RE.search(q))


def _prior_guide_question(transcript: str, current_clean: str) -> str:
    """Most recent prior cleaned user question from *transcript*, folding back
    to the anchor topic if the immediately preceding turn was also a short
    follow-up."""
    earlier = _extract_user_turns(transcript)
    if earlier and earlier[-1].lower() == (current_clean or "").strip().lower():
        earlier.pop()
    if not earlier:
        return ""
    immediate = earlier[-1]
    for candidate in reversed(earlier[-4:]):
        if not _is_short_followup_query(candidate):
            if candidate == immediate:
                return candidate
            return f"{candidate} {immediate}".strip()
    return immediate


def _canonical_app_names(query: str) -> list[str]:
    """Canonical short names for catalog apps named by alias in *query* that
    are not already spelled out in *query*."""
    if not query:
        return []
    try:
        from ..connectors import catalog as _catalog
        from ..connectors.app_names import apps_named

        by_id = getattr(_catalog, "BY_ID", None)
        low = query.lower()
        out: list[str] = []
        for app_id in apps_named(query):
            conn = (
                by_id.get(app_id)
                if isinstance(by_id, dict)
                else _catalog.get_connector(app_id)
            )
            raw_name = str(getattr(conn, "name", "") or "").strip()
            if not raw_name:
                continue
            short = raw_name.split(" (", 1)[0].strip() or raw_name
            if short.lower() not in low and short not in out:
                out.append(short)
        return out
    except Exception:  # noqa: BLE001 — best-effort alias expansion
        return []


def _call_ground(ground_fn: Any, platform: Any, query: str, budget: int | None) -> str:
    if budget is not None and _accepts_kwarg(ground_fn, "char_budget"):
        return ground_fn(platform, query, char_budget=budget)
    return ground_fn(platform, query)


def _merge_ground_blocks(primary: str, supplements: list[str], *, budget: int) -> str:
    """Combine *primary* and *supplements* ``ground()`` blocks without
    duplicating ``## [label]`` sections, capped at *budget* chars."""
    non_empty = [b for b in supplements if b]
    if not primary:
        return non_empty[0][:budget] if non_empty else ""
    if not non_empty:
        return primary
    parts = _GROUND_SECTION_SPLIT_RE.split(primary)
    deferred_partial = ""
    if len(parts) > 2 and parts[-1].endswith(_TRUNCATED_TAIL):
        deferred_partial = parts[-1]
        out = "".join(parts[:-1])
    else:
        out = primary
    seen = set(_GROUND_SECTION_HEAD_RE.findall(out))
    for supp in non_empty:
        for sec in _GROUND_SECTION_SPLIT_RE.split(supp)[1:]:
            m = re.match(r"\n\n## \[([^\]]+)\]", sec)
            if not m or m.group(1) in seen:
                continue
            raw_sec = sec[: -len(_TRUNCATED_TAIL)] if sec.endswith(_TRUNCATED_TAIL) else sec
            if len(out) + len(sec) > budget:
                rem = budget - len(out)
                if rem > 400:
                    out += raw_sec[:rem].rstrip() + _TRUNCATED_TAIL
                    seen.add(m.group(1))
                break
            out += sec
            seen.add(m.group(1))
    if deferred_partial:
        m_def = re.match(r"\n\n## \[([^\]]+)\]", deferred_partial)
        if m_def and m_def.group(1) not in seen and len(out) + 400 < budget:
            rem = budget - len(out)
            raw_def = (
                deferred_partial[: -len(_TRUNCATED_TAIL)]
                if deferred_partial.endswith(_TRUNCATED_TAIL)
                else deferred_partial
            )
            if len(raw_def) <= rem:
                out += raw_def
            else:
                out += raw_def[:rem].rstrip() + _TRUNCATED_TAIL
    return out


async def _run_merged_app_search(
    tool: Any, primary_res: Any, supplements: list[str], *, k: int = 8
) -> str:
    """Merge deduplicated ``AppSearchTool`` hits across primary + supplemental queries."""
    rows_out: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, str]] = set()
    unreadable: list[str] = []

    def _absorb(res: Any) -> None:
        if not (res and getattr(res, "ok", False) and isinstance(getattr(res, "data", None), dict)):
            return
        for u in res.data.get("unreadable") or []:
            if u not in unreadable:
                unreadable.append(u)
        for row in res.data.get("hits") or []:
            if not isinstance(row, dict):
                continue
            key = (str(row.get("kind") or ""), str(row.get("id") or ""))
            if key not in seen_ids and len(rows_out) < k:
                seen_ids.add(key)
                rows_out.append(row)

    _absorb(primary_res)
    for sq in supplements:
        if len(rows_out) >= k:
            break
        try:
            sres = await tool.execute({"query": sq, "k": k}, None)
            _absorb(sres)
        except Exception:  # noqa: BLE001
            continue
    if not rows_out:
        return ""
    msg = "\n".join(
        f"- {r.get('kind', '')}: {r.get('name', '')} — "
        f"{str(r.get('detail') or '')[:140]}  (open: {r.get('open', '')})"
        for r in rows_out
    )
    if unreadable:
        msg += (
            f"\n\n(could not read: {', '.join(unreadable)} — "
            "say so rather than claiming they are empty)"
        )
    return msg


def parse_mentions(text: str) -> list[str]:
    """The ``@names`` in *text*, lowercased, in order, deduplicated.

    Public because the CHAT lane needs the same answer the round does: chat
    resolves mentions against the ROSTER to decide who joins the panel, then
    ``run_round`` matches them against the panel's participants to decide who
    speaks. Two regexes would be two definitions of "is that a mention", and
    they would disagree on exactly the awkward inputs this one is careful
    about (``email@example.com``, ``@builder.``, ``@"Two Words"``).
    """
    out: list[str] = []
    for quoted, bare in _MENTION_RE.findall(text or ""):
        token = (quoted if quoted else bare.rstrip("._-")).strip().lower()
        if token and token not in out:
            out.append(token)
    return out


def needs_hands(message: str) -> list[str]:
    """The file-changing tools an @-mentioned ask would arm (v1.284.0), or ``[]``.

    The user's report: asked a panel seat for a PDF and got prose — because a
    panelist speaks with ``tools=[]`` (:data:`PANEL_NO_TOOLS`) and is TOLD to
    hand work back. So the panel route asks this first: run the SAME scorer the
    chat lanes arm tools with (``tools/autoselect.select_auto_tools``, imperative
    position and negation already weighed) and keep only the members of its
    ``_CHANGE_TOOLS`` — the tools that write or convert the user's files. A
    non-empty answer means "this is work, not a question", and the route hands
    it to a REAL session of that agent instead of a tool-less round. ONE
    vocabulary, deliberately: a second list of "work words" here would drift
    from the one chat uses. Never raises; a scorer failure is a plain round.
    CPU-bound on long text — callers hop it off the loop (v1.153.1 rule).
    """
    # The ADDRESS is not part of the sentence. The scorer's imperative-position
    # test wants the verb at the clause start, and "@builder write me a PDF"
    # puts a name there — measured: every one of these scored [] with the
    # mention left in and armed `write_document` with it stripped.
    text = _MENTION_RE.sub("", str(message or "")).strip().lstrip(",:;-— ").strip()
    if not text:
        return []
    try:
        from ..tools.autoselect import _CHANGE_TOOLS, select_auto_tools

        picked = select_auto_tools(text, cap=8)
    except Exception:  # noqa: BLE001 — arming is advisory; a failure is a round
        return []
    return [name for name in picked if name in _CHANGE_TOOLS]


def participant_key(source: str, name: str) -> str:
    return f"{source}:{name}"


def clean_participants(raw: Any) -> list[dict[str, str]]:
    """Validate a participants payload; raises ValueError with a plain reason."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("at least one participant agent is required")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each participant must be an object")
        source = str(item.get("source") or "").strip()
        name = str(item.get("name") or "").strip()
        role = str(item.get("role") or "").strip()
        if source not in SOURCES:
            raise ValueError(f"unknown agent source {source!r} (one of {SOURCES})")
        if not name:
            raise ValueError("participant name is required")
        key = participant_key(source, name)
        if key in seen:
            raise ValueError(f"{name} is already in this thread")
        seen.add(key)
        out.append(
            {
                "key": key,
                "source": source,
                "name": name,
                "role": role or "participant",
                "provider": str(item.get("provider") or "").strip(),
                "model": str(item.get("model") or "").strip(),
            }
        )
    return out


def thread_view(rec: Any) -> dict[str, Any]:
    """A room as the routes answer it — ONE shape for ``/agents/threads``
    and the project world's ``/world/room`` (v1.304.0: + ``project_id``,
    ``""`` for a general room)."""
    try:
        msgs = json.loads(rec.messages_json or "[]")
    except (TypeError, ValueError):
        msgs = []
    try:
        participants = json.loads(rec.participants_json or "[]")
    except (TypeError, ValueError):
        participants = []
    return {
        "id": rec.id,
        "title": rec.title,
        "participants": participants,
        "messages": msgs,
        "message_count": len(msgs),
        "updated_at": rec.updated_at.isoformat(),
        "project_id": project_of(rec),
    }


def _is_local_provider(name: str) -> bool:
    """The router's ONE definition of "runs on the user's own hardware"
    (``providers.local.is_local_provider``). Never raises."""
    try:
        from ..providers.local import is_local_provider

        return bool(is_local_provider(name))
    except Exception:  # noqa: BLE001 — unknown = not local (withhold nothing new)
        return False


def project_of(rec: Any) -> str:
    """The project a room belongs to, ``""`` for a general room. NULL (a row
    older than the column) and whitespace both read as general — never None."""
    return str(getattr(rec, "project_id", "") or "").strip()


def _room_for_older(rec: Any) -> Any:
    """What ``older_messages.keep_older`` reads of a room (48-b): its id, its
    title and its project for the history-search docs of the messages that
    move (the project :func:`project_of` says, as the room's own docs)."""
    from types import SimpleNamespace

    return SimpleNamespace(id=rec.id, title=rec.title or "", project_id=project_of(rec), surface="")


#: The sentence that opens a project room's grounding block (v1.304.0): the
#: seat is told WHY the project material is there, the way the agent runtime
#: says "You are working within the user's project". Advisory wording on
#: purpose — a panelist still has no tools (:data:`PANEL_NO_TOOLS`).
PROJECT_ROOM_LINE = (
    "THIS ROUND TABLE BELONGS TO ONE OF THE USER'S PROJECTS. Advise in its "
    "context: the project's instructions below apply to you here, and its "
    "knowledge is reference material you already hold."
)


def project_room_block(platform: Any, project_id: str, query: str = "") -> str:
    """A project room's grounding (v1.304.0) — ``""`` for a general room or a
    project that no longer exists. Never raises.

    "Grounded like a project task": the project block every other lane
    renders (``projects.locate.project_context_block`` — name, instructions,
    brief, folder) and the project's KNOWLEDGE (``projects.knowledge.ground``,
    the query-relevant items for the user's message). The instructions and
    brief go through ``core.promptguard.guarded_project_text`` FIRST — the
    same scan both chat lanes and the agent runtime apply — and ``ground``
    scans every knowledge item itself, so a poisoned project note reaches a
    panelist as a ``[BLOCKED: …]`` placeholder exactly as it reaches a task.

    BLOCKING (DB reads, a possible embed over HTTP, a CPU-bound scan): the
    round calls it ONCE per round through ``asyncio.to_thread``.
    """
    pid = (project_id or "").strip()
    if not pid:
        return ""
    try:
        from ..core.models import Project

        with session_scope(platform.engine) as db:
            row = db.get(Project, pid)
            if row is None:
                return ""
            snap = Project(
                id=row.id,
                name=row.name,
                root=row.root or "",
                brief=row.brief or "",
                instructions=row.instructions or "",
                status=row.status or "active",
            )
    except Exception:  # noqa: BLE001 — an unreadable project grounds nothing
        log.warning("project room grounding: project %s unreadable", pid, exc_info=True)
        return ""
    try:
        from ..core.promptguard import guarded_project_text
        from ..projects.locate import project_context_block

        # ``session_id=None``: a room is not a session, and the bell turns a
        # session id into a /sessions/<id> link — an empty id lands on the
        # activity page instead of a dead one. ``cap=2000`` = the clip
        # ``project_context_block`` applies to the instructions (the scanned
        # bytes are the injected bytes, the wave-4a PERF rule).
        instructions, brief = guarded_project_text(
            snap,
            event_bus=getattr(platform, "event_bus", None),
            session_id=None,
            cap=2000,
        )
        guarded = Project(
            id=snap.id, name=snap.name, root=snap.root, brief=brief, instructions=instructions
        )
        parts = [PROJECT_ROOM_LINE, project_context_block(guarded)]
    except Exception:  # noqa: BLE001 — a scan failure must not ship raw text
        log.warning("project room grounding: guard failed for %s", pid, exc_info=True)
        return ""
    try:
        from ..projects.knowledge import ground

        knowledge = ground(platform, pid, query or snap.name, session_id=None)
        if knowledge and knowledge.strip():
            parts.append("Project knowledge (reference material):\n" + knowledge.strip())
    except Exception:  # noqa: BLE001 — knowledge is a bonus, the block still lands
        log.warning("project room grounding: knowledge failed for %s", pid, exc_info=True)
    return "\n\n".join(part for part in parts if part)


def project_room_defaults(platform: Any, project_id: str) -> tuple[str, str]:
    """``(default_provider, default_model)`` of a room's project — ``("", "")``
    for a general room, a missing project, or none set. Never raises.
    BLOCKING (one DB read): the round calls it through ``asyncio.to_thread``."""
    pid = (project_id or "").strip()
    if not pid:
        return "", ""
    try:
        from ..core.models import Project

        with session_scope(platform.engine) as db:
            row = db.get(Project, pid)
            if row is None:
                return "", ""
            return (
                str(row.default_provider or "").strip(),
                str(row.default_model or "").strip(),
            )
    except Exception:  # noqa: BLE001 — no defaults is the honest fallback
        return "", ""


def project_room_folder(platform: Any, project_id: str) -> str:
    """C11-A12 (P1): The working folder (``Project.root``) of a room's project,
    or ``""``. BLOCKING (one DB read) — callers hop off the loop."""
    pid = (project_id or "").strip()
    if not pid:
        return ""
    try:
        from ..core.models import Project

        with session_scope(platform.engine) as db:
            row = db.get(Project, pid)
            if row is None:
                return ""
            return str(getattr(row, "root", "") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def project_room_context(
    platform: Any, project_id: str, query: str = "", with_block: bool = True
) -> tuple[str, str, str]:
    """``(block, default_provider, default_model)`` for one round of a
    project room — one hop off the loop for both (v1.304.0)."""
    provider, model = project_room_defaults(platform, project_id)
    block = project_room_block(platform, project_id, query) if with_block else ""
    return block, provider, model


#: Said to a seat that does NOT see the room (a remote seat in a project room,
#: or a local seat pinned off the project's own local model): the other
#: seats' replies are grounded in the project, so they are withheld from it,
#: and it is told so rather than left to think the room is silent.
PROJECT_ROOM_PRIVATE_NOTE = "Other seats' replies are not shared with you in a project room."

#: v1.332.0: what a seat says INSTEAD of speaking in a local-only chat when
#: the model it runs on (or the machine it lives on) is off this network.
LOCAL_ONLY_SAT_OUT = "{agent} sat this one out: this chat is local only and {agent} runs on {where}."
#: Next leaps 42-a review round 7: the same chat when the seat's model is one
#: a paired computer no longer shares (never "this chat is local only").
LOCAL_ONLY_SAT_OUT_GONE = (
    "{agent} sat this one out: {agent} runs on {where}, and {where} no longer shares its models with this computer."
)


class SeatModelDown(RuntimeError):
    """A seat held on its OWN model whose model did not answer (v1.499.3
    review). Its text is the room line's plain sentence; the provider's own
    error rides as ``__cause__``. Never moved to another provider."""


def _answered_or_ours(exc: BaseException) -> bool:
    """True when *exc* (or what it was raised from) is a provider's SAFETY
    REFUSAL or a Local only refusal — not the model failing to answer.
    Never raises."""
    try:
        from ..providers.adapters.base import refusal_of
        from ..providers.egress import LocalOnlyRefused

        seen = 0
        cur: BaseException | None = exc
        while cur is not None and seen < 6:
            if isinstance(cur, LocalOnlyRefused) or refusal_of(cur) is not None:
                return True
            cur = cur.__cause__ or cur.__context__
            seen += 1
    except Exception:  # noqa: BLE001
        return False
    return False


def remote_local_only_words(name: str, base_url: str) -> str:
    """The panel's local-only sentence for a REMOTE agent whose machine is
    not on this network, or ``""`` when it may be reached (the scope is off,
    or its address is private). ONE judgement for the panel seat, ``delegate``
    and ``consult`` (v1.499.3 review: the two tools sent the task to a public
    address under Local only). Never raises; an address that cannot be read
    is off the network (fail closed)."""
    from ..providers import egress as _egress

    try:
        if not _egress.current_scope().on:
            return ""
    except Exception:  # noqa: BLE001 — an unreadable scope is not Local only
        return ""
    url = str(base_url or "")
    if _egress.private_host(url):
        return ""
    try:
        from urllib.parse import urlsplit

        where = urlsplit(url if "://" in url else "http://" + url).hostname or "another machine"
    except Exception:  # noqa: BLE001
        where = "another machine"
    return LOCAL_ONLY_SAT_OUT.format(agent=str(name or "This agent"), where=where)


def ungrounded_reason(provider: str) -> str:
    """The phrase a withheld seat's message carries (``ungrounded_reason``);
    the UI puts it after "not given the project's files —"."""
    return f"runs on {provider}"


# -- committing a panel to long-term memory (v1.178.0) ----------------------- #
#
# WHAT IS SHARED WITH CHAT AND WHAT IS NOT. Both surfaces now call ONE ladder,
# :func:`memory.commit.distill_or_excerpt` — the budgets, the clip contract, the
# mock refusal, the failover hop, the one-shot call and the degrade-don't-refuse
# outcome. v1.178.0 could only share the BUDGETS (by importing them out of a
# route module — the layering upside down) because chat's ladder lived inline in
# its handler as a closure, with no symbol to call; v1.185.0 lifted it out.
# What is NOT shared is the transcript renderer and the distill prompt, because
# a panel's data shape forbids it — see :func:`panel_transcript` and
# :data:`PANEL_DISTILL_SYSTEM`. The write is still the same ``ltm.append`` front
# door.

#: Re-exported so this module's own callers (and its tests) keep one import
#: site for the clip contract. The definition lives with the ladder.
clip_with_marker = _commit.clip_with_marker


def _remember_budgets() -> tuple[int, int]:
    """(distill input budget, verbatim excerpt budget) in chars — the SHARED
    ones, so the two surfaces can never disagree about how much conversation a
    model is shown or how long an offline excerpt may be."""
    return _commit.REMEMBER_INPUT, _commit.REMEMBER_VERBATIM


#: Distill instruction for a PANEL. Deliberately not chat's prompt text: a round
#: table's value is WHO concluded what and where the panelists disagreed, and a
#: prompt that flattens N speakers into one voice throws away the only thing
#: this surface produces that chat cannot.
PANEL_DISTILL_SYSTEM = (
    "You distill multi-agent panel conversations into durable memory notes."
    " Extract ONLY what is worth remembering long-term: the decision the panel"
    " reached, the facts and figures established, unresolved disagreements, and"
    " open action items — as compact markdown bullets under short headings."
    " ATTRIBUTE: name the agent behind a claim or objection, because who said"
    " it is what makes a panel worth re-reading. Keep exact names, numbers,"
    " dates and identifiers as written. Skip pleasantries and restatement."
    " NEVER invent content that is not in the transcript, and never resolve a"
    " disagreement the panel left open; if the transcript notes an omitted"
    " middle, say the note covers the shared parts. No preamble, no sign-off."
)

_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)\s*$")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.*\S)\s*$")


def review_items(body: str, *, limit: int = 40, width: int = 300) -> list[str]:
    """What WOULD be committed, as a flat reviewable list.

    Suggest-don't-act needs the user to see the CLAIMS, not a wall of markdown —
    a preview whose only content is the finished note is a diff nobody reads. A
    heading becomes the prefix of the bullets under it so an item still says
    what it is about once it is out of its section. Falls back to plain lines
    when the body carries no bullets at all (the verbatim-excerpt path), because
    an empty review list would read as "there is nothing to commit".
    """
    def _scan(bullets_only: bool) -> list[str]:
        out: list[str] = []
        section = ""
        for raw in (body or "").splitlines():
            line = raw.strip()
            if not line or line == "---":
                continue
            heading = _HEADING_RE.match(line)
            if heading:
                section = heading.group(1).strip()
                continue
            bullet = _BULLET_RE.match(line)
            if bullet:
                text = bullet.group(1).strip()
            elif bullets_only:
                continue
            else:
                text = line
            out.append(f"{section}: {text}" if section else text)
            if len(out) >= limit:
                break
        return out

    items = _scan(True) or _scan(False)
    # TRUNCATION IS ALWAYS REPORTED (v1.178.0 review finding). Both caps used to
    # bite silently, in the one payload the user reads before an irreversible
    # write: a 41st claim simply vanished, and a long claim lost its tail
    # mid-sentence with nothing to say it had. A preview that quietly shows less
    # than what will land is worse than no preview — the user approves what they
    # were shown and something else is written. This is the same rule the file
    # walker and the OCR page cap already follow: cap, then SAY SO.
    clipped = [(i[: width - 1] + "…") if len(i) > width else i for i in items]
    if len(clipped) >= limit:
        clipped = clipped[:limit]
        clipped.append(
            f"[… only the first {limit} items are listed here — the full text "
            "below is what will be committed …]"
        )
    return clipped


def _panel_header(rec: Any, title: str, participants: list, msgs: list) -> str:
    """The provenance line every committed panel carries.

    ONE definition (v1.178.0): the preview and the commit must show the same
    header, and they are produced on two different code paths — the approved-
    content commit skips the ladder entirely. Two copies of this string would
    mean the note the user approved and the note that landed differed by their
    first line, which is exactly the mismatch this header exists to prevent.
    """
    stamp = ""
    try:
        stamp = rec.updated_at.strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001 — a missing stamp is not a failure
        stamp = ""
    roster = ", ".join(str(p.get("name") or "?") for p in participants)
    return (
        f"_Committed from the agent panel “{title}”"
        f" ({len(msgs)} messages; {roster or 'no participants on record'}"
        f"{', ' + stamp if stamp else ''})._\n\n"
    )


def panel_transcript(
    title: str, participants: list[dict], msgs: list[dict], updated_at: Any = None
) -> str:
    """The panel VERBATIM as markdown. Deterministic — no model in the loop.

    NOT ``routes.chat._share_transcript``, and that is a data-shape fact rather
    than a duplicate: chat's renderer has a speaker vocabulary two words wide
    ("You" / "Iron Jarvis") because a chat has two speakers. Flattening five
    panelists into "Iron Jarvis" would store a memory that cannot answer the one
    question worth asking of a round table later — who concluded what. Honest
    errors ride along as their own labelled line for the same reason the share
    renderer keeps its footnotes: a panelist that could NOT answer is part of
    how the conclusion was reached, and dropping it overstates the consensus.
    """
    # An entry's ``who`` is the participant KEY. Both the stored key and the
    # derived one are accepted: participants written before ``clean_participants``
    # existed carry no ``key``, and a label of "" would silently collapse every
    # such panelist onto one another.
    names: dict[str, str] = {}
    labels: list[str] = []
    for p in participants:
        label = f"{p.get('name') or '?'} ({p.get('role') or 'participant'})"
        labels.append(label)
        derived = participant_key(str(p.get("source") or ""), str(p.get("name") or ""))
        for k in (str(p.get("key") or ""), derived):
            if k and k != ":":
                names.setdefault(k, label)
    meta = ["Agent panel", f"{len(participants)} agents"]
    roster = ", ".join(labels)
    if roster:
        meta.append(roster)
    if updated_at is not None:
        try:
            meta.append(updated_at.strftime("%Y-%m-%d %H:%M UTC"))
        except Exception:  # noqa: BLE001 — a str timestamp still renders fine
            meta.append(str(updated_at))
    lines = [f"# {title}", "", "_" + " · ".join(meta) + "_", "", "---"]
    for m in msgs:
        who = str(m.get("who") or "user")
        label = "You" if who == "user" else names.get(who, who)
        lines += ["", f"### {label}", ""]
        content = str(m.get("content") or "").strip()
        error = str(m.get("error") or "").strip()
        lines.append(content or "_(no reply)_")
        if error:
            lines += ["", f"_{error}_"]
    return "\n".join(lines) + "\n"


def _load_round(rec: Any) -> tuple[list[dict], list[dict]]:
    """Parse a record's two JSON blobs, leniently. Runs in a worker thread —
    a 400-message thread is real CPU work and the daemon is one loop."""
    def _parse(blob: str) -> list[dict]:
        try:
            data = json.loads(blob or "[]")
        except Exception:  # noqa: BLE001 — a corrupt blob is an empty panel
            return []
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []

    return _parse(getattr(rec, "participants_json", "")), _parse(
        getattr(rec, "messages_json", "")
    )


#: v1.355.0 (G62): what the chat says when a remote ACCEPTED a task but may
#: not message back — its answer will never arrive here. The dashboard's
#: ``lib/panelReceipt.NO_REPLY_BACK_MARK`` is the middle sentence, pinned
#: equal (``dashboard/__tests__/chat-receipts-v13550.test.tsx``); "Let it
#: message back" is the agent card's own button (``SetupCard``).
NO_REPLY_BACK_MARK = "Its answer will not come back here"


def no_reply_back_line(name: str) -> str:
    """The pending line for a remote with message-back OFF (v1.355.0, G62)."""
    return (
        f"{name} took the task. {NO_REPLY_BACK_MARK}; turn on Let it message "
        "back on its card to get it in this chat."
    )


# --------------------------------------------------------------------------- #
# a wait for another computer ends (v1.510.0, second review F3)
# --------------------------------------------------------------------------- #

#: How long a "has the task and will report back" line waits for that remote's
#: report before it ends in plain words (the room, the chat it was asked in,
#: the mission card). Read through ``task_door.now_for`` (an injected clock);
#: the start is the pending line's own stored ``at``, so it survives a restart.
REMOTE_REPORT_LIMIT_S = 12 * 3600.0
#: The kinds of a remote's own line that END its wait (its report); a progress
#: line or a question is a sign of life and starts the wait again.
REPORT_KINDS = ("done", "message")
#: The flag on the room line that ended a wait (Iron Jarvis's words about the
#: remote, like the pending line: never handed back to the remote).
NOT_REPORTED_FLAG = "not_reported"
#: The mission card's bar label for such a member.
NOT_REPORTED_LABEL = "Has not reported back"
#: How often the periodic pass reads the rooms for waits past their limit,
#: and how many rooms (newest first) one read takes.
SILENT_SWEEP_S = 600.0
SILENT_SWEEP_ROOMS = 100


def not_reported_words(name: str, *, paired: bool) -> str:
    """What the chat, the room and the mission card say once ``name`` has not
    reported back within :data:`REMOTE_REPORT_LIMIT_S`: what happened and
    what the user can do."""
    hours = int(REMOTE_REPORT_LIMIT_S // 3600)
    fix = (
        "press Check on its card in Settings › Connections › Your other computers, "
        "so it sends what it still owes"
        if paired
        else "check that it is still running"
    )
    return f"{name} has not reported back in {hours} hours. Ask it again, or {fix}."


def remote_wait(msgs: list[Any], who: str) -> tuple[str, Any]:
    """Where ``who``'s accepted job in this room stands, read from the room's
    own lines in order: ``("waiting", start_at)`` while a pending line (with
    message-back on) has had no report since; ``("reported", line)`` once it
    reported (``REPORT_KINDS``); ``("ended", line)`` once the wait was ended
    in words; ``("", None)`` for no wait. A progress line or a question
    starts the wait again from its own time. Pure."""
    state, value = "", None
    for m in msgs if isinstance(msgs, list) else []:
        if not isinstance(m, dict) or str(m.get("who") or "") != who:
            continue
        if m.get(NOT_REPORTED_FLAG):
            if state == "waiting":
                state, value = "ended", m
        elif m.get("pending"):
            if m.get("reply_back") is False:
                state, value = "", None
            else:
                state, value = "waiting", m.get("at")
        elif m.get("inbound"):
            if str(m.get("kind") or "message") in REPORT_KINDS:
                state, value = "reported", m
            elif state in ("waiting", "ended"):
                state, value = "waiting", m.get("at")
    return state, value


def _overdue(start: Any, now: datetime, limit_s: float) -> bool:
    from .task_door import parse_at

    at = parse_at(start)
    return at is not None and (now - at).total_seconds() >= limit_s


def _remote_name(who: str) -> str:
    return who.split(":", 1)[1] if ":" in who else who


class RepeatAnswer(Exception):
    """The answer a remote posted is one this room already holds (v1.510.0):
    a try whose 2xx was lost on the way back. The door answers it as taken."""


#: The keys a report's ending is kept under on its room line (v1.514.0, F4).
REPORT_ENDING_KEYS = ("outcome", "outcome_words", "answered_provider", "answered_model")


def report_ending(body: Any, kind: str) -> dict[str, str]:
    """How another Iron Jarvis says its run ended, as this room line keeps it
    (v1.514.0, second review F4): ``{"outcome", "outcome_words"?,
    "answered_provider"?, "answered_model"?}``, or ``{}`` — read as a report
    from an older Iron Jarvis, exactly as before — when ``kind`` is not
    ``done`` or ``outcome`` is not one of ``task_door.REPLY_OUTCOMES``. Every
    word is OUTSIDE TEXT from another computer: masked, on one line, cut to
    the sender's own bounds, kept as data (it reaches a model only inside an
    agent's fenced chat line, ``chat_refs.fence_agent_lines``). Pure."""
    from .task_door import REPLY_MODEL_CHARS, REPLY_OUTCOME_WORDS_CHARS, REPLY_OUTCOMES, _one_line

    if kind != "done" or not isinstance(body, dict):
        return {}
    outcome = body.get("outcome")
    if not isinstance(outcome, str) or outcome.strip().lower() not in REPLY_OUTCOMES:
        return {}
    out = {"outcome": outcome.strip().lower()}
    for key, field, cap in (
        ("outcome_words", "outcome_words", REPLY_OUTCOME_WORDS_CHARS),
        ("answered_provider", "provider", REPLY_MODEL_CHARS),
        ("answered_model", "model", REPLY_MODEL_CHARS),
    ):
        raw = body.get(field)
        value = _one_line(raw, cap) if isinstance(raw, str) else ""
        if value:
            out[key] = value
    return out


#: When each platform's rooms were last read for overdue waits.
_SWEPT_AT: dict[int, datetime] = {}


async def end_overdue_waits(platform: Any, *, force: bool = False) -> int:
    """End every remote wait past :data:`REMOTE_REPORT_LIMIT_S` (the periodic
    pass, at most every :data:`SILENT_SWEEP_S` unless ``force``): a line in
    the room (:data:`NOT_REPORTED_FLAG`, the words of
    :func:`not_reported_words`) and the same words in the chat the room
    answers into. Each wait is ended once. Returns how many ended. The clock
    is ``task_door.now_for`` (injected in tests). Never raises."""
    from types import SimpleNamespace

    from .task_door import now_for

    now = now_for(platform)
    key = id(platform)
    last = _SWEPT_AT.get(key)
    if not force and last is not None and 0 <= (now - last).total_seconds() < SILENT_SWEEP_S:
        return 0
    _SWEPT_AT[key] = now
    threads = AgentThreads(platform.engine)
    try:
        overdue = await asyncio.to_thread(threads.overdue_waits, now)
    except Exception:  # noqa: BLE001
        log.warning("remote waits: the rooms could not be read", exc_info=True)
        return 0
    ended = 0
    d = SimpleNamespace(platform=platform)
    for item in overdue:
        name = _remote_name(item["who"])
        try:
            from ..peers.store import is_paired_remote

            paired = await asyncio.to_thread(is_paired_remote, platform, name)
            words = not_reported_words(name, paired=paired)
            count = await asyncio.to_thread(
                threads.end_wait, item["room_id"], item["who"], item["start"], words, now
            )
        except Exception:  # noqa: BLE001 — one room must not stop the rest
            log.warning("remote waits: a wait could not be ended", exc_info=True)
            continue
        if not count:
            continue
        ended += 1
        try:
            # Next leaps 41-c: a whole chat sent to that computer whose answer
            # never came stops holding its chat "already with" it.
            from .hand_over import note_unheard

            await asyncio.to_thread(note_unheard, platform, item["room_id"])
        except Exception:  # noqa: BLE001 — the room and the chat have the words
            log.warning("remote waits: a hand-over could not be settled", exc_info=True)
        await threads._publish_updated(item["room_id"], item["who"], count, d)
        if item["chat_id"]:
            try:
                # Through ``chat_delivery`` (lead review): this module must
                # not import from the daemon
                # (``test_agents_threads_does_not_import_from_daemon_routes``).
                from .chat_delivery import say_in_chat

                # Iron Jarvis's own line (no agent's name on it): it is what
                # this computer knows, not something the remote said.
                await asyncio.to_thread(
                    say_in_chat,
                    platform.engine,
                    item["chat_id"],
                    words,
                    event_bus=getattr(platform, "event_bus", None),
                )
            except Exception:  # noqa: BLE001 — the room has the line
                log.warning("remote waits: the chat line could not be added", exc_info=True)
    return ended


#: v1.420.0 (C6.4): a seat's fix said for WHERE it is read. The failure words
#: (``providers.failure_words``) speak to a chat reply ("Press Retry", "pick
#: another model for this chat"); a panel seat has no Retry press and its
#: model is the AGENT's, set on its card. Applied in order, whole phrases.
_SEAT_FIX_WORDS = (
    ("Press Retry", "Ask it again"),
    ("pick another model for this chat", "pick another model on its card in Agents"),
    ("pick another model for this session", "pick another model on its card in Agents"),
    (", and retry.", ", and ask it again."),
    (", then retry.", ", then ask it again."),
)


def seat_error_words(exc: BaseException | None, *, manager: Any = None) -> str:
    """ONE plain sentence for a panel seat that could not answer (v1.420.0,
    C6.4): the shared failure words' headline and fix
    (``failure_words.friendly_error`` — the classifier every chat failure
    reads, never a second one), the fix said for a seat (``_SEAT_FIX_WORDS``).
    Never the exception's own text: that stays in the stored ``error`` for
    the Agents page's room transcript. Never raises; never empty. A seat
    held on its own model whose model did not answer (:class:`SeatModelDown`,
    v1.499.3) already IS that sentence, written for the seat."""
    if isinstance(exc, SeatModelDown) and str(exc).strip():
        return str(exc).strip()
    try:
        from ..providers import failure_words as fw

        words = fw.friendly_error(exc, manager=manager)
        title = str(words.get("title") or "").strip() or fw.GENERIC_TITLE
        fix = str(words.get("fix") or "").strip()
        for old, new in _SEAT_FIX_WORDS:
            fix = fix.replace(old, new)
        # 42-a review round 6: a title that is already a sentence keeps its
        # one full stop (a paired computer's: "… with this computer.").
        return fw.title_and_fix(title, fix).strip()
    except Exception:  # noqa: BLE001 — words are never a new failure
        return "It couldn't answer this time. Ask it again."


class AgentThreads:
    """Store + the speaking-round engine."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        try:
            AgentThreadRecord.__table__.create(engine, checkfirst=True)
        except Exception:  # noqa: BLE001 — exists / created concurrently
            pass

    # -- CRUD ----------------------------------------------------------------

    def create(
        self,
        title: str,
        participants: list[dict[str, str]],
        project_id: str = "",
        home_chat_id: str = "",
        home_turn_id: str = "",
    ) -> AgentThreadRecord:
        """A new room. ``project_id`` (v1.304.0) binds it to a project's world;
        the ROUTE validates it (an existing, active project) — the store only
        records it, so a caller that already checked never pays twice.
        ``home_chat_id`` (readiness 0j.5 item 10) is the chat a handed-over job's report
        comes home to."""
        rec = AgentThreadRecord(
            title=(title or "").strip() or "Agent thread",
            participants_json=json.dumps(participants),
            project_id=(project_id or "").strip(),
            home_chat_id=(home_chat_id or "").strip(),
            home_turn_id="" if (home_chat_id or "").strip() else (home_turn_id or "").strip(),
        )
        with session_scope(self.engine) as db:
            db.add(rec)
            db.commit()
            db.refresh(rec)
        return rec

    def for_chat(
        self, chat_thread_id: str, title: str = "", adopt: str = ""
    ) -> AgentThreadRecord:
        """The panel bound to a chat thread — created on first use (v1.150.0).

        Get-or-create, because "chat with several agents at once" means the room
        persists: turn 3's ``@builder`` must be able to see what ``@critic`` said
        in turn 2, which only works if it is the same thread.

        ``adopt`` (v1.284.0) is the room id the client already holds from an
        earlier round of THIS conversation. A brand-new chat has no thread id
        until its first save, so its first @-round was bound to ``""`` and the
        next round — now carrying a real chat id that no room was bound to —
        opened a second room; the agent "forgot" the first exchange. An
        UNBOUND room named here is bound to the chat and reused; a room that
        belongs to another chat is never stolen (a fresh room is made instead),
        and with no chat id yet the same orphan keeps being used.
        """
        chat_thread_id = (chat_thread_id or "").strip()
        adopt = (adopt or "").strip()
        with session_scope(self.engine) as db:
            if chat_thread_id:
                found = db.exec(
                    select(AgentThreadRecord).where(
                        AgentThreadRecord.chat_thread_id == chat_thread_id
                    )
                ).first()
                if found is not None:
                    return AgentThreadRecord(**found.model_dump())
            if adopt:
                orphan = db.get(AgentThreadRecord, adopt)
                # v1.304.0: a PROJECT room is never adopted by a chat — its
                # transcript is grounded in the project, and an id offered
                # here (a stale or crafted panel_thread_id) must not pull
                # it into a chat that is not that project's.
                # Wave F review: nor is a handed-over JOB's room (its
                # ``home_chat_id`` is the chat its report comes home to) — it
                # must never stand in for a chat's @-panel room.
                if (
                    orphan is not None
                    and not (orphan.chat_thread_id or "").strip()
                    and not project_of(orphan)
                    and not str(getattr(orphan, "home_chat_id", "") or "").strip()
                ):
                    if chat_thread_id:
                        orphan.chat_thread_id = chat_thread_id
                        orphan.updated_at = utcnow()
                        db.add(orphan)
                        db.commit()
                        db.refresh(orphan)
                    return AgentThreadRecord(**orphan.model_dump())
        rec = AgentThreadRecord(
            title=(title or "").strip() or "Panel from chat",
            participants_json="[]",
            chat_thread_id=chat_thread_id,
        )
        with session_scope(self.engine) as db:
            db.add(rec)
            db.commit()
            db.refresh(rec)
        return AgentThreadRecord(**rec.model_dump())

    def add_participants(
        self, thread_id: str, participants: list[dict[str, str]]
    ) -> AgentThreadRecord | None:
        """Add agents that are not already in the panel; existing ones keep the
        role they joined with. Returns the updated record, or None if unknown.

        Under the shared conversation lock like every other participants/messages
        write — two mentions landing together must not clobber each other's
        additions (the read-modify-write is the whole risk here).
        """
        with _APPEND_LOCK:
            with session_scope(self.engine) as db:
                rec = db.get(AgentThreadRecord, thread_id)
                if rec is None:
                    return None
                current = json.loads(rec.participants_json or "[]")
                have = {p.get("key") for p in current}
                added = [p for p in participants if p.get("key") not in have]
                if added:
                    rec.participants_json = json.dumps(current + added)
                    rec.updated_at = utcnow()
                    db.add(rec)
                    db.commit()
                    db.refresh(rec)
                return AgentThreadRecord(**rec.model_dump())

    def list(self, project_id: str | None = None) -> list[AgentThreadRecord]:
        """Every room, newest first — or, with ``project_id`` (v1.304.0), only
        that world's rooms: ``""`` = the GENERAL rooms (no project; a NULL
        from a row older than the column counts as none), a project id = that
        project's rooms. ``None`` (the default) keeps every internal caller —
        the roster's activity join, search — reading the whole store."""
        with session_scope(self.engine) as db:
            stmt = select(AgentThreadRecord)
            if project_id is not None:
                pid = (project_id or "").strip()
                col = AgentThreadRecord.project_id
                if pid:
                    stmt = stmt.where(col == pid)
                else:
                    stmt = stmt.where(or_(col == "", col.is_(None)))  # type: ignore[union-attr]
            rows = list(db.exec(stmt))
        rows.sort(key=lambda r: r.updated_at, reverse=True)
        return rows

    def latest_for_project(self, project_id: str) -> AgentThreadRecord | None:
        """The project's round table (v1.304.0): its most recently active
        room, or None. ``updated_at`` ties (Windows' 15.6 ms clock) break on
        the SQLite ``rowid`` — insertion order, never a random id."""
        pid = (project_id or "").strip()
        if not pid:
            return None
        with session_scope(self.engine) as db:
            row = db.exec(
                select(AgentThreadRecord)
                .where(AgentThreadRecord.project_id == pid)
                .order_by(
                    AgentThreadRecord.updated_at.desc(),  # type: ignore[attr-defined]
                    literal_column("rowid").desc(),
                )
                .limit(1)
            ).first()
            if row is None:
                return None
            return AgentThreadRecord(**row.model_dump())

    def get(self, thread_id: str) -> AgentThreadRecord | None:
        with session_scope(self.engine) as db:
            return db.get(AgentThreadRecord, thread_id)

    def delete(self, thread_id: str) -> bool:
        """Delete a round table and its history-search docs together — the same
        "delete means deleted" rule ``DELETE /chat/threads/{id}`` follows.
        48-b: its older messages go in the same transaction."""
        older_ok = _older.ensure_older_table(self.engine)  # outside the transaction
        with _APPEND_LOCK, session_scope(self.engine) as db:
            rec = db.get(AgentThreadRecord, thread_id)
            if rec is None:
                return False
            db.delete(rec)
            if older_ok:
                _older.drop_older(db, thread_id)
            try:
                from ..core.db import search_index

                index = search_index(self.engine)
                if index is not None:
                    index.drop_thread(thread_id, db=db)
            except Exception:  # noqa: BLE001 — a delete must always complete
                log.warning("history-search drop failed for agent thread %s",
                            thread_id, exc_info=True)
            db.commit()
        return True

    def update_participants(
        self, thread_id: str, participants: list[dict[str, str]]
    ) -> AgentThreadRecord | None:
        with session_scope(self.engine) as db:
            rec = db.get(AgentThreadRecord, thread_id)
            if rec is None:
                return None
            rec.participants_json = json.dumps(participants)
            rec.updated_at = utcnow()
            db.add(rec)
            db.commit()
            db.refresh(rec)
        return rec

    def _append(self, thread_id: str, entries: list[dict[str, Any]]) -> int:
        """Atomic append; returns the thread's NEW total message count.

        One read→extend→commit inside one session under the module lock —
        ``run_round`` calls this once PER ENTRY so a watching client sees the
        round unfold, and two concurrent rounds on the same thread interleave
        whole entries instead of corrupting the blob. Returns 0 when the
        thread vanished mid-round (deleted underneath us — nothing to keep).

        v1.142.0: also re-indexes the thread for history search inside this
        same session and lock (before the commit), so what a panel of agents
        worked out is findable later. Round entries already carry ``at`` and
        use ``who``/``content``, all of which ``sync_thread`` reads leniently.

        48-b: the newest :data:`_MAX_MESSAGES` stay live and the ones that
        leave MOVE to the room's older messages in this same write (indexed
        for history search as they move); when they cannot be kept they stay
        live — nothing is ever dropped.
        """
        older_ok = _older.ensure_older_table(self.engine)  # outside the transaction
        with _APPEND_LOCK, session_scope(self.engine) as db:
            rec = db.get(AgentThreadRecord, thread_id)
            if rec is None:
                return 0
            msgs = json.loads(rec.messages_json or "[]")
            msgs.extend(entries)
            if len(msgs) > _MAX_MESSAGES and older_ok:
                try:
                    _older.keep_older(
                        db, _room_for_older(rec), msgs[:-_MAX_MESSAGES], engine=self.engine, kind="round",
                    )
                    msgs = msgs[-_MAX_MESSAGES:]
                except Exception:  # noqa: BLE001 — logged there; they stay live
                    pass
            rec.messages_json = json.dumps(msgs)
            rec.updated_at = utcnow()
            db.add(rec)
            self._index_thread(db, rec, msgs)
            db.commit()
            return len(msgs)

    def reindex(self, thread_id: str) -> bool:
        """Re-file one room's history-search docs under its CURRENT project
        (v1.304.0 — a project delete hands its rooms back to General, and
        their docs must follow or project-scoped recall keeps finding them
        under a project that no longer exists). Same lock + transaction as an
        append. False when the room is gone. BLOCKING."""
        with _APPEND_LOCK, session_scope(self.engine) as db:
            rec = db.get(AgentThreadRecord, thread_id)
            if rec is None:
                return False
            try:
                msgs = json.loads(rec.messages_json or "[]")
            except (TypeError, ValueError):
                msgs = []
            self._index_thread(db, rec, msgs if isinstance(msgs, list) else [])
            db.commit()
            return True

    def _index_thread(self, db: Any, rec: AgentThreadRecord, msgs: list) -> None:
        """History-search sync for a round table, in the caller's transaction.

        A general room indexes with an empty ``project_id`` (the Agents page
        is global); a PROJECT room (v1.304.0) indexes under its project, so
        what that table worked out is found by project-scoped recall. Never
        raises — an index failure must not sink a round that already cost
        real provider calls.
        """
        try:
            from ..core.db import search_index  # lazy: keeps the import graph flat

            index = search_index(self.engine)
            if index is None:
                return
            index.sync_thread(rec.id, "round", rec.title or "", project_of(rec), msgs, db=db)
        except Exception:  # noqa: BLE001 — a round must never fail on search
            log.warning("history-search sync failed for agent thread %s",
                        getattr(rec, "id", "?"), exc_info=True)

    # -- the speaking round ---------------------------------------------------

    @staticmethod
    def _transcript(messages: list[dict[str, Any]], participants: list[dict]) -> str:
        """The conversation so far, as plain labelled turns (newest kept)."""
        names = {p["key"]: f"{p['name']} ({p['role']})" for p in participants}
        lines = []
        for m in messages:
            who = m.get("who") or "user"
            label = "User" if who == "user" else names.get(who, who)
            content = str(m.get("content") or "")
            if content:
                lines.append(f"{label}: {content}")
        text = "\n\n".join(lines)
        return text[-_TRANSCRIPT_CHARS:]

    @staticmethod
    def _label_for(who: str, names: dict[str, str]) -> str:
        """A speaker label for a chat-history row or a room entry (v1.284.0).

        ``user``/``jarvis`` have fixed words; a participant key renders as the
        room does ("builder (participant)"); an unknown key falls back to its
        name part, never to the raw ``source:name`` plumbing.
        """
        who = str(who or "user")
        fixed = _CHAT_WHO_LABELS.get(who)
        if fixed:
            return fixed
        if who in names:
            return names[who]
        # An agent that answered in this chat but is not (or no longer) in THIS
        # room — still an agent, never the user and never Iron Jarvis.
        return f"{who.split(':', 1)[1]} (agent)" if ":" in who else who

    @classmethod
    def _speaker_line(cls, who: str, content: str, names: dict[str, str]) -> str:
        """``"<speaker>: <words>"`` for one chat-history row.

        Idea 39 (39-a, third review): a REPORT (a schedule's run summary, a
        watcher's file names) reaches the page's history as an Iron Jarvis row
        that opens with its label (``chat_delivery.REPORT_LINE_PREFIX``, the
        page's ``panelHistoryOf``). It is said by :data:`_REPORT_SPEAKER`,
        never "Iron Jarvis", and what follows its label is fenced as outside
        data, the fence the two Iron Jarvis lanes give it
        (``chat_refs.fence_agent_lines``, through the same
        ``chat_delivery.fenced_line_text``: this module may not import from
        the daemon)."""
        if who == "jarvis":
            from .chat_delivery import REPORT_LINE_PREFIX, fenced_line_text

            if content.startswith(REPORT_LINE_PREFIX):
                return f"{_REPORT_SPEAKER}: {fenced_line_text(content) or content}"
        return f"{cls._label_for(who, names)}: {content}"

    @classmethod
    def chat_transcript(
        cls,
        history: list[dict[str, Any]],
        round_entries: list[dict[str, Any]],
        participants: list[dict],
        budget_chars: int = _TRANSCRIPT_CHARS,
    ) -> tuple[str, int]:
        """The CHAT so far plus this round's entries, fitted to a budget.

        Returns ``(transcript, dropped)`` where ``dropped`` is how many of the
        oldest chat rows did not fit — reported, never silent (the "History is
        BUDGETED, never sliced" rule: the newest rows are kept whole, the
        omission is counted, and the round's own entries are ALWAYS present
        because they are what the speaker is answering). Pure and
        deterministic; runs in a worker thread when the history is large.
        """
        names = {
            str(p.get("key") or ""): f"{p.get('name') or '?'} ({p.get('role') or 'participant'})"
            for p in participants
        }
        names.pop("", None)

        def _line(row: dict[str, Any]) -> str:
            content = str(row.get("content") or "").strip()
            if not content:
                error = str(row.get("error") or "").strip()
                if not error:
                    return ""
                content = f"(could not answer: {error})"
            return cls._speaker_line(str(row.get("who") or "user"), content, names)

        round_lines = [ln for ln in (_line(e) for e in round_entries) if ln]
        round_text = "\n\n".join(round_lines)
        chat_lines = [ln for ln in (_line(r) for r in history) if ln]
        budget = max(int(budget_chars or 0), _TRANSCRIPT_CHARS // 4)
        # The round always fits — keep its TAIL only if it alone overflows, and
        # say so (the one place this lane cuts inside a message).
        if len(round_text) > budget:
            marker = "[the start of this round was cut to fit this model's context window]\n\n"
            return marker + round_text[-(budget - len(marker)) :], len(chat_lines)
        # Reserve for the header, the joins, and the omission banner that a
        # drop will add — so adding the banner can never push the rows it
        # accounts for back out.
        banner_reserve = 96
        remaining = budget - len(round_text) - len(_CHAT_TRANSCRIPT_HEADER) - banner_reserve
        kept: list[str] = []
        used = 0
        dropped = 0
        # NEWEST FIRST, and the first row that does not fit ends the fill: the
        # rows older than it are dropped too. Skipping only the oversized row
        # and admitting older, shorter ones would hand the model a
        # conversation with a hole in the middle while the banner said
        # "earlier messages".
        for idx in range(len(chat_lines) - 1, -1, -1):
            ln = chat_lines[idx]
            cost = len(ln) + 2
            if used + cost > remaining:
                dropped = idx + 1
                break
            kept.append(ln)
            used += cost
        kept.reverse()
        parts: list[str] = [_CHAT_TRANSCRIPT_HEADER]
        if dropped:
            parts.append(
                f"[{dropped} earlier message{'s' if dropped != 1 else ''} omitted — "
                "they did not fit this model's context window]"
            )
        parts.extend(kept)
        if round_text:
            parts.append(round_text)
        return "\n\n".join(parts), dropped

    @classmethod
    def _transcript_for(
        cls,
        p: dict[str, str],
        d: Any,
        history: list[dict[str, Any]],
        round_entries: list[dict[str, Any]],
        participants: list[dict],
    ) -> tuple[str, int]:
        """Budget + render for ONE speaker, in a worker thread: the budget
        reads the window ladder (config, envelope, fleet) and the render walks
        the whole chat — neither belongs on the loop (v1.153.1 rule)."""
        budget = cls._transcript_budget(p, d)
        return cls.chat_transcript(history, round_entries, participants, budget)

    @staticmethod
    def _own_provider(p: dict[str, str], d: Any, *, row: Any = None) -> str:
        """The provider a LOCAL seat is pinned to by ITSELF — the seat's own
        pin, else a dynamic record's — ``""`` when it has none (then the
        project's default, or the configured default, decides). Never raises."""
        provider = str(p.get("provider") or "").strip()
        if provider:
            return provider
        if p.get("source") == "dynamic":
            if row is None:
                try:
                    row = d.platform.agents_registry.get(p["name"])
                except Exception:  # noqa: BLE001 — no record = no pin of its own
                    row = None
            if row is not None:
                return str(getattr(row, "provider", "") or "").strip()
        return ""

    @classmethod
    def _local_only_sat_out(
        cls, p: dict[str, str], seat: dict[str, str], d: Any, remote_record: Any = None
    ) -> str:
        """The one line a seat says INSTEAD of speaking in a local-only chat
        (v1.332.0), or ``""`` when it may speak. A local seat sits out when the
        model it answers with (:meth:`_provider_model_for`, the same resolver
        that calls it) leaves this network; a remote seat when its machine's
        address is not on this network. Outside the scope: always ``""``.
        Never raises (a seat that cannot be judged sits out: fail closed)."""
        from ..providers import egress as _egress

        if not _egress.current_scope().on:
            return ""
        name = str(p.get("name") or "This agent")
        try:
            if p.get("source") == "remote":
                return remote_local_only_words(
                    name, str(getattr(remote_record, "base_url", "") or "")
                )
            else:
                provider, _model = cls._provider_model_for(seat, d)
                mgr = getattr(d.platform, "providers", None)
                gone = _egress.peer_gone_name(provider, mgr)
                if gone:
                    # Next leaps 42-a review round 7: asked FIRST: its model
                    # is one a paired computer no longer shares, not one off
                    # this network. Said so, by the computer's name.
                    return LOCAL_ONLY_SAT_OUT_GONE.format(agent=name, where=gone)
                if _egress.stays_on_this_network(
                    provider, mgr, getattr(d.platform, "config", None), str(_model or "")
                ):
                    return ""
                where = _egress.friendly_name(provider, mgr)
        except Exception:  # noqa: BLE001 — cannot judge: it sits out
            where = "a model off this PC"
        return LOCAL_ONLY_SAT_OUT.format(agent=name, where=where)

    @staticmethod
    def _provider_model_for(p: dict[str, str], d: Any, *, row: Any = None) -> tuple[str, str]:
        """The (provider, model) a LOCAL seat answers with: the seat's own pin,
        else a dynamic record's, else the configured defaults. One resolver for
        the speaker and for its transcript budget, so they cannot disagree."""
        provider = str(p.get("provider") or "")
        model = str(p.get("model") or "")
        if p.get("source") == "dynamic" and (not provider or not model):
            if row is None:
                try:
                    row = d.platform.agents_registry.get(p["name"])
                except Exception:  # noqa: BLE001 — the defaults still answer
                    row = None
            if row is not None:
                provider = provider or str(getattr(row, "provider", "") or "")
                model = model or str(getattr(row, "model", "") or "")
        provider = provider or str(d.platform.config.default_provider or "")
        model = model or str(d.platform.config.default_model or "")
        return provider, model

    @classmethod
    def _transcript_budget(cls, p: dict[str, str], d: Any) -> int:
        """Chars of chat transcript this speaker may be shown (v1.284.0).

        The SAME window ladder both chat lanes plan against
        (``chat_turn._context_window``: pin → measured envelope → fleet probe →
        unknown), scaled by a share and a conservative chars-per-token, clamped
        between the old fixed cap and :data:`_TRANSCRIPT_CHARS_MAX`. Unknown
        window (and every remote seat, whose model this daemon cannot see) →
        the fixed cap. Never raises: a budget failure must not sink a round.
        """
        if p.get("source") == "remote":
            return _TRANSCRIPT_CHARS
        # The window ladder is the DAEMON's (``chat_turn._context_window``), and
        # this package must not import from the daemon
        # (``test_agents_threads_does_not_import_from_daemon_routes``) — so the
        # daemon hands the resolver in on ``d.context_window``; a caller without
        # one (the phone lane's shim, a bare test) gets the fixed cap.
        resolver = getattr(d, "context_window", None)
        if not callable(resolver):
            return _TRANSCRIPT_CHARS
        try:
            provider, model = cls._provider_model_for(p, d)
            window = resolver(provider, model)
        except Exception:  # noqa: BLE001 — unknown window → fixed cap
            window = None
        if not window or int(window) <= 0:
            return _TRANSCRIPT_CHARS
        chars = int(int(window) * _TRANSCRIPT_WINDOW_SHARE * _TRANSCRIPT_CHARS_PER_TOKEN)
        return max(_TRANSCRIPT_CHARS, min(chars, _TRANSCRIPT_CHARS_MAX))

    @staticmethod
    def _system_for(p: dict[str, str], others: list[dict[str, str]], base_prompt: str) -> str:
        panel = ", ".join(f"{o['name']} ({o['role']})" for o in others) or "nobody else"
        role_line = (
            f"You are {p['name']}, the {p['role']} in a panel conversation with "
            f"{panel} and the user. Speak AS your role: contribute what a "
            f"{p['role']} should, respond to the other panelists by name when you "
            "agree or disagree, and keep it under ~200 words. Never speak for "
            "the others or fabricate their views."
        )
        # Order is load-bearing: identity → seat → NO TOOLS (→ Guide panel rules).
        # The base prompt is the agent's real working prompt and it talks about
        # tools; the correction has to come after it, never before.
        parts = [base_prompt.strip(), role_line, PANEL_NO_TOOLS]
        if (
            str(p.get("source") or "").strip() == "builtin"
            and str(p.get("name") or "").strip().lower() == "guide"
        ):
            parts.append(PANEL_GUIDE_RULES)
        return "\n\n".join(part for part in parts if part)

    @staticmethod
    def _builtin_prompt(name: str) -> str:
        """The REAL definition prompt behind a builtin panelist (v1.193.0).

        The round table used to synthesize "You are a {name} agent: answer with
        the judgement and focus of a {name}" — so the reviewer at the table was
        not the Reviewer, just a model told to sound like one. Panels are for
        HANDOFF AND TEAM SHAPE, which only means something if the seat carries
        the judgement its agent actually runs on.

        An unknown name keeps the old one-liner ON PURPOSE. ``types
        .get_agent_definition`` falls back to BUILDER for anything it does not
        know, and a seat named "designer" answering with the Builder's identity
        would be exactly the impersonation this method exists to end.
        """
        from ..core.models import AgentType
        from .types import _DEFINITIONS

        try:
            agent_type = AgentType(str(name or "").strip().lower())
        except ValueError:
            agent_type = None
        definition = _DEFINITIONS.get(agent_type) if agent_type is not None else None
        prompt = (getattr(definition, "system_prompt", "") or "").strip()
        if prompt:
            return prompt
        return (
            f"You are a {name} agent: answer with the judgement and "
            f"focus of a {name}."
        )

    @staticmethod
    def _dynamic_prompt(registry: Any, name: str, row: Any) -> str:
        """A dynamic panelist's COMPOSED prompt — identity anchor included.

        ``_speak_local`` read ``row.system_prompt`` raw, which bypasses
        :meth:`DynamicAgentRegistry.definition` — and the anchor ("You are
        {name}, a persistent named agent on this machine", v1.171.0) is applied
        at COMPOSITION time inside that method. So in the one room where agents
        address each other by name, a named agent was never told its own.

        Falls back to composing the anchor by hand when the registry has no
        usable ``definition`` (an injected or older registry): a panelist with
        no identity at all is the defect, and the fallback must not reintroduce
        it.
        """
        try:
            from .dynamic import DynamicAgentRegistry

            defn_for = getattr(registry, "definition_for", None)
            if (
                row is not None
                and callable(defn_for)
                and getattr(type(registry), "definition", None) is DynamicAgentRegistry.definition
            ):
                definition = defn_for(row)
            else:
                definition = registry.definition(name)
        except Exception:  # noqa: BLE001 — fall through to the hand-composed anchor
            definition = None
        prompt = (getattr(definition, "system_prompt", "") or "").strip()
        if prompt:
            return prompt
        from .dynamic import identity_anchor

        stored = (getattr(row, "system_prompt", "") or "").strip()
        anchor = identity_anchor(name)
        return f"{anchor}\n\n{stored}" if stored else anchor

    @staticmethod
    def _mentioned(
        user_message: str, participants: list[dict], extra: list[str] | None = None
    ) -> list[dict]:
        """Participants the user @-mentioned, in PANEL order (never mention
        order). A mention token matches a participant when it equals — case-
        insensitively — the participant's name, its role, or the name part of
        its key ("<source>:<name>"). ``[]`` when no token matched anyone.

        Bare tokens shed trailing ``.``/``_``/``-`` before matching (sentence
        punctuation — ``@builder.`` means builder); quoted tokens are taken
        verbatim, so a name that really ends in punctuation is still
        addressable as ``@"name."``. A mid-word ``@`` (an email address, an
        identifier) never produces a token at all — see :data:`_MENTION_RE`.

        ``extra`` (v1.284.0): addressees named OUTSIDE the text — chat's sticky
        "still talking to builder" follow-ups carry them as ``mentions`` so the
        user's words stay verbatim in the transcript. Same matching rule.
        """
        tokens = [
            (quoted if quoted else bare.rstrip("._-")).strip().lower()
            for quoted, bare in _MENTION_RE.findall(user_message or "")
        ]
        tokens += [
            str(x).strip().lstrip("@").strip().strip('"').lower() for x in (extra or [])
        ]
        tokens = [t for t in tokens if t]
        if not tokens:
            return []
        selected: list[dict] = []
        for p in participants:
            aliases = {
                str(p.get("name") or "").lower(),
                str(p.get("role") or "").lower(),
                str(p.get("key") or "").split(":", 1)[-1].lower(),
            }
            aliases.discard("")
            if any(t in aliases for t in tokens):
                selected.append(p)
        return selected

    @staticmethod
    async def _publish_updated(thread_id: str, who: str, entries: int, d: Any) -> None:
        """Best-effort AGENT_THREAD_UPDATED after each persisted entry — a bus
        failure is logged and swallowed; it must never break the round."""
        try:
            await d.platform.event_bus.publish(
                EventType.AGENT_THREAD_UPDATED,
                {"thread_id": thread_id, "who": who, "entries": entries},
            )
        except Exception:  # noqa: BLE001 — an event must never sink a round
            log.warning("agent_thread.updated publish failed", exc_info=True)

    async def run_round(
        self,
        thread_id: str,
        user_message: str,
        d: Any,
        *,
        directed: list[str] | None = None,
        chat_history: list[dict[str, Any]] | None = None,
        chat_earlier: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """One round: persist the user turn, then each speaker in panel order.

        ``directed`` (v1.284.0): addressees named outside the text (see
        :meth:`_mentioned` ``extra``). ``chat_history`` (v1.284.0): the chat
        the round belongs to, as ``{who, content}`` rows — when given, each
        speaker is shown THAT (budgeted to its own model's window, see
        :meth:`chat_transcript`) followed by this round's entries, instead of
        the room's stored transcript, and the response carries
        ``context: {chat_messages, chat_dropped}``. ``None`` keeps the Agents
        page's behaviour byte-identical. ``chat_earlier`` (build-out R0.1
        review): the rows of that chat OLDER than ``chat_history`` that the
        caller did not pass (its own bound), counted by who said them; a
        remote seat's transport is told how many of them it may see
        (:meth:`_earlier_for`), so another Iron Jarvis counts them as left out.

        LIVE: each entry is persisted atomically as it lands (not batched at
        the end) and publishes AGENT_THREAD_UPDATED {thread_id, who, entries}
        best-effort, so an open thread renders the round mid-flight.

        DIRECTED: @-mentions in the user message pick who speaks. A mention
        (``@planner``, ``@critic``, ``@hermes-mac-mini``, ``@"Quoted Name"``)
        matches a participant by name, role, or its key's name part, case-
        insensitively; trailing sentence punctuation is forgiven
        (``@builder.`` targets builder) and a mid-word ``@`` is never a
        mention (``planner@critic.io`` in the message directs nobody). If at
        least one participant is mentioned, ONLY the
        mentioned ones speak this round — in panel order, regardless of
        mention order; mentions matching nobody are simply ignored. Zero
        mentions (or none matching anyone) → everyone speaks, exactly as
        before. The message text stays verbatim in the transcript either way.

        A remote participant whose registration is disabled or missing is
        SKIPPED with an honest error entry instead of a doomed network call;
        an enabled remote that fails keeps the normal honest-error path.

        Returns {"entries": [the new entries], "spoke": [keys that spoke —
        honest errors included], "skipped": [keys skipped as offline]}.
        Provider failures become honest error entries; the round always
        completes.
        """
        #: 48-b review: a round shown the room itself (``chat_history`` None)
        #: reads the room with how many of its messages were older then, as
        #: one (off the loop: a locked read); a remote seat is told of those.
        older_at = 0
        if chat_history is None:
            rec, older_at = await asyncio.to_thread(self._get_with_older, thread_id)
        else:
            rec = await asyncio.to_thread(self.get, thread_id)
        if rec is None:
            raise KeyError(thread_id)
        participants = json.loads(rec.participants_json or "[]")
        if not participants:
            raise ValueError("this thread has no participant agents")
        messages = json.loads(rec.messages_json or "[]")
        if chat_history:
            # v1.549.0 (idea 30-a): a saved reply's figure links reach a panel
            # agent or another computer as their words, never a record's id.
            from ..documents.sources import has_figure_link, without_figure_links

            chat_history = [
                {**r, "content": without_figure_links(str(r.get("content") or ""))}
                if isinstance(r, dict) and has_figure_link(str(r.get("content") or ""))
                else r
                for r in chat_history
            ]

        new_entries: list[dict[str, Any]] = []
        spoke: list[str] = []
        skipped: list[str] = []
        chat_dropped = 0
        #: 48-b: the room's older messages by who said them, read the first
        #: time a remote seat is shown the room itself (``chat_history`` None).
        room_older: dict[str, int] | None = None
        if (user_message or "").strip():
            user_entry = {
                "who": "user",
                "content": user_message.strip(),
                "at": utcnow().isoformat(),
            }
            messages.append(user_entry)
            new_entries.append(user_entry)
            # 48-b: a room's append is a locked write that, past its 400, also
            # moves the oldest to its older messages: off the loop.
            count = await asyncio.to_thread(self._append, thread_id, [user_entry])
            await self._publish_updated(thread_id, "user", count, d)

        speakers = (
            self._mentioned(user_message or "", participants, extra=directed) or participants
        )

        # A PROJECT ROOM IS GROUNDED LIKE A PROJECT TASK (v1.304.0): the
        # project's block (guarded instructions + brief + folder) and its
        # knowledge for this message, built ONCE per round and OFF the loop
        # (DB reads, a possible embed, the injection scan), together with the
        # project's own model pin. A general room builds nothing and its
        # speakers are called exactly as before.
        project_block = ""
        proj_provider = proj_model = ""
        room_project = project_of(rec)
        # C11-A12 (P1): Enter Client Wall turn_scope for client-project rooms
        # so panelists receive the client's own learned preferences and @guide
        # lookups while remaining isolated from other clients.
        import contextlib

        room_wall_cm: Any = contextlib.nullcontext()
        if room_project:
            try:
                from ..workmap.clients import wall as _wall

                room_folder = await asyncio.to_thread(
                    project_room_folder, d.platform, room_project
                )
                if room_folder:
                    room_wall = await asyncio.to_thread(
                        _wall.turn_wall,
                        getattr(d.platform, "engine", None),
                        room_folder,
                        user_message or "",
                    )
                    parent_wall = _wall.inherited()
                    if parent_wall is not None:
                        room_wall = _wall.narrowed(parent_wall, room_wall)
                    room_wall_cm = _wall.turn_scope(room_wall)
            except Exception:  # noqa: BLE001 — never sink a round
                log.debug("project room wall setup failed", exc_info=True)

        with room_wall_cm:
            if room_project:
                wants_block = any(p.get("source") != "remote" for p in speakers)
                query = (user_message or "").strip() or self._transcript(messages, participants)[-600:]
                try:
                    project_block, proj_provider, proj_model = await asyncio.to_thread(
                        project_room_context, d.platform, room_project, query, wants_block
                    )
                except Exception:  # noqa: BLE001 — grounding must never sink a round
                    log.warning("project room grounding failed", exc_info=True)
                    project_block, proj_provider, proj_model = "", "", ""

            for p in speakers:
                others = [o for o in participants if o["key"] != p["key"]]
                # WHO MAY SEE THE ROOM (v1.304.0, privacy). In a project room the
                # local seats' replies are grounded in the project (its
                # instructions, its files), so a seat that does not get the project
                # block must not read them second-hand either: a REMOTE seat (another
                # machine) and a local seat pinned off the project's LOCAL model
                # see only the user's lines and their own. A general room: as before.
                seat = p
                withheld = ""
                restricted = bool(room_project) and p["source"] == "remote"
                if room_project and p["source"] != "remote":
                    own_provider = await asyncio.to_thread(self._own_provider, p, d)
                    if not own_provider and proj_provider:
                        # No pin of its own: the seat runs on the PROJECT's model,
                        # as a project task does.
                        seat = {**p, "provider": proj_provider, "model": proj_model}
                    elif (
                        own_provider
                        and proj_provider
                        and own_provider != proj_provider
                        and _is_local_provider(proj_provider)
                    ):
                        # The project keeps its work on the user's own hardware;
                        # a seat pinned elsewhere is not handed the project.
                        withheld = ungrounded_reason(own_provider)
                        restricted = True
                if restricted:
                    keep = ("user", p["key"])
                    seen_msgs = [m for m in messages if str(m.get("who") or "user") in keep]
                    seen_round = [e for e in new_entries if str(e.get("who") or "user") in keep]
                    seen_history = (
                        [r for r in chat_history if str(r.get("who") or "user") in keep]
                        if chat_history is not None
                        else None
                    )
                else:
                    seen_msgs, seen_round, seen_history = messages, new_entries, chat_history
                if seen_history is not None:
                    # THE CHAT IS THE SPINE (v1.284.0): everything the user and
                    # Iron Jarvis said, plus earlier panel replies as they landed in
                    # chat, then this round's entries so the second speaker sees
                    # the first's answer. Budgeting + rendering is real work over
                    # a possibly long conversation — off the loop (v1.153.1 rule).
                    transcript, dropped = await asyncio.to_thread(
                        self._transcript_for, seat, d, seen_history, seen_round, participants
                    )
                    chat_dropped = max(chat_dropped, dropped)
                else:
                    transcript = self._transcript(seen_msgs, participants)
                entry: dict[str, Any] = {
                    "who": p["key"],
                    "role": p["role"],
                    "source": p["source"],
                    "at": utcnow().isoformat(),
                }
                if withheld:
                    entry["ungrounded"] = True
                    entry["ungrounded_reason"] = withheld
                remote_record = None
                if p["source"] == "remote":
                    remote_record = await asyncio.to_thread(self._remote_record, p["name"], d)
                    if remote_record is None or not remote_record.enabled:
                        # Offline fast-path: an honest skip beats a doomed call.
                        state = "disabled" if remote_record is not None else "not registered"
                        entry["content"] = ""
                        entry["error"] = f"{p['name']} is offline ({state}) — skipped."
                        skipped.append(p["key"])
                        messages.append(entry)
                        new_entries.append(entry)
                        count = await asyncio.to_thread(self._append, thread_id, [entry])
                        await self._publish_updated(thread_id, p["key"], count, d)
                        continue
                # LOCAL ONLY (v1.332.0): in a local-only chat a seat whose model
                # runs off this network does not speak — no adapter call, no
                # network hop — and says so in one plain line instead. A remote
                # seat speaks only when its machine's address is on this network.
                sat_out = await asyncio.to_thread(
                    self._local_only_sat_out, p, seat, d, remote_record
                )
                if sat_out:
                    entry["content"] = sat_out
                    entry["sat_out"] = "local_only"
                    messages.append(entry)
                    new_entries.append(entry)
                    count = await asyncio.to_thread(self._append, thread_id, [entry])
                    await self._publish_updated(thread_id, p["key"], count, d)
                    continue
                try:
                    if p["source"] == "remote":
                        # A CONVERSATION for the remote (v1.285.0): the chat rows
                        # when the round has them, else the room before this
                        # round, plus this round's earlier speakers — and the
                        # user's own line as the task. In a project room, only
                        # the user's lines and its own (see WHO MAY SEE above).
                        prior = (
                            chat_history
                            if chat_history is not None
                            else messages[: len(messages) - len(new_entries)]
                        )
                        others_this_round = [e for e in new_entries if e.get("who") != "user"]
                        shown = list(prior) + others_this_round
                        if restricted:
                            shown = [e for e in shown if str(e.get("who") or "user") in keep]
                        rows = self.remote_history(shown, p, participants)
                        if chat_history is not None:
                            earlier = self._earlier_for(chat_earlier, keep if restricted else None)
                        else:
                            # 48-b: the room's own older messages (kept beyond
                            # its live 400) are never passed either: counted,
                            # once a round, off the loop (a read of them). Only
                            # the ones older when the round read the room: one
                            # this round's appends moved since is in ``prior``.
                            if room_older is None:
                                room_older = await asyncio.to_thread(
                                    self.older_by_who, thread_id, older_at
                                )
                            earlier = self._earlier_for(room_older, keep if restricted else None)
                        reply, extra = await self._speak_remote(
                            p,
                            transcript,
                            d,
                            record=remote_record,
                            history=rows,
                            message=(user_message or "").strip(),
                            conversation_id=thread_id,
                            **({"project_room": True} if room_project else {}),
                            **({"history_earlier": earlier} if earlier else {}),
                        )
                        entry.update(extra)
                    else:
                        # A REMOTE never receives the project block: it is another
                        # machine, and the project's instructions and knowledge
                        # are the user's material (the low-trust rule keeps
                        # flagged content off ``delegate_remote`` for the same
                        # reason). Local seats only — and only those on the
                        # project's own model when that model is local.
                        if withheld:
                            local_kw: dict[str, Any] = {"seat_note": PROJECT_ROOM_PRIVATE_NOTE}
                        elif project_block:
                            local_kw = {"project_block": project_block}
                        else:
                            local_kw = {}
                        if (user_message or "").strip() and _accepts_kwarg(
                            self._speak_local, "user_message"
                        ):
                            local_kw["user_message"] = user_message
                        reply = await self._speak_local(seat, others, transcript, d, **local_kw)
                    entry["content"] = reply
                except Exception as exc:  # noqa: BLE001 — honest error, round continues
                    entry["content"] = ""
                    entry["error"] = f"{p['name']} couldn't answer: {str(exc)[:300]}"
                    entry["error_words"] = seat_error_words(exc, manager=getattr(
                        getattr(d, "platform", None), "providers", None))
                spoke.append(p["key"])
                messages.append(entry)
                new_entries.append(entry)
                count = await asyncio.to_thread(self._append, thread_id, [entry])
                await self._publish_updated(thread_id, p["key"], count, d)

        out: dict[str, Any] = {"entries": new_entries, "spoke": spoke, "skipped": skipped}
        if chat_history is not None:
            # Both counts on the SAME denominator — rows with words.
            spoken_rows = sum(
                1
                for r in chat_history
                if str(r.get("content") or "").strip() or str(r.get("error") or "").strip()
            )
            out["context"] = {
                "chat_messages": spoken_rows,
                "chat_dropped": chat_dropped,
            }
        return out

    async def _speak_local(
        self,
        p: dict[str, str],
        others: list[dict],
        transcript: str,
        d: Any,
        project_block: str = "",
        seat_note: str = "",
        user_message: str = "",
    ) -> str:
        """A builtin/dynamic participant answers via the one-shot LLM path
        (retry + cross-provider failover — the same path terminal assist uses).

        ``project_block`` (v1.304.0): a project room's grounding, built once
        per round by :func:`project_room_block`; ``""`` for a general room
        (and :meth:`run_round` then passes nothing at all, so a caller or a
        test double with the old four-argument shape keeps working)."""
        base_prompt = ""
        dyn_row: Any = None
        if p["source"] == "dynamic":
            registry = d.platform.agents_registry

            def _load_dynamic() -> tuple[Any, str, str]:
                row = registry.get(p["name"])
                if row is None:
                    return None, "", ""
                # THE DAY OFF + MONTHLY ALLOWANCE + MODEL TEAM GUARDS (C11-A12):
                # check pause, monthly USD/token allowance cap, and model-team
                # pay/account/floor rules BEFORE any LLM call or spend.
                from . import allowance as _allowance
                from . import model_team as _mt

                refusal = _allowance.refusal_for(row, getattr(d.platform, "engine", None))
                if refusal:
                    return row, refusal, ""
                pay = _mt.pay_refusal(d.platform, row, tail=_mt.QUESTION_TAIL)
                if pay:
                    return row, pay, ""
                acct_ref = _mt.account_refusal(d.platform, row)
                if acct_ref:
                    return row, acct_ref, ""
                if _mt.runs_elsewhere(row):
                    from ..iron_proxy.pin import current as _current_pin

                    pin, _why = _mt.member_account(
                        d.platform, row, _current_pin(), coding=False
                    )
                    floor = _mt.floor_refusal(
                        d.platform, row, pin, tail=_mt.QUESTION_TAIL
                    )
                    if floor:
                        return row, floor, ""
                # The COMPOSED definition, not the raw row — the identity anchor is
                # applied at composition time (v1.193.0). The pinned provider/model
                # (which the definition does not carry) come from the ONE resolver
                # the transcript budget also uses (v1.284.0).
                return row, "", self._dynamic_prompt(registry, p["name"], row)

            dyn_row, paused, base_prompt = await asyncio.to_thread(_load_dynamic)
            if dyn_row is None:
                raise RuntimeError(f"dynamic agent {p['name']!r} no longer exists")
            if paused:
                return paused
        else:
            base_prompt = self._builtin_prompt(p["name"])
        provider, model = self._provider_model_for(p, d, row=dyn_row)
        adapter = await asyncio.to_thread(d.platform.providers.get, provider, model)
        from ..providers.adapters.base import LLMMessage

        # USER PROFILE (v1.144.0), "how" ONLY. A panel is worth reading because
        # the panelists differ, so they must NOT be told to write in the user's
        # voice or to adopt one another's character — but the user's language
        # and accessibility needs are not per-panelist preferences. See
        # profile.block.render's ``include`` docstring.
        system = self._system_for(p, others, base_prompt)
        try:
            from ..profile import profile_block

            _prefs = await asyncio.to_thread(profile_block, d.platform, include=("how",))
            if _prefs:
                system += "\n\n" + _prefs
        except Exception:  # noqa: BLE001 — never break a round
            pass

        # LESSONS (v1.200.0): the round table WRITES into memory (remember +
        # the history index) but its panelists advised blind — every sibling
        # lane (chat_turn, agents/runtime) folds the accumulated lessons into
        # its system prompt and this one did not. Reuse the ONE renderer,
        # ``LearningEngine.apply_to_prompt`` (a second renderer would drift —
        # the remember-ladder lesson, v1.185.0): it is already bounded (top 8
        # lessons, terse rows) and returns the prompt UNCHANGED when nothing
        # has been learned, so no empty heading is ever injected. Lessons are
        # user-scope working knowledge, like the "how" slice above — they do
        # NOT erode panelist distinctness (profile stays include=("how",)).
        # A GENERAL room carries no project knowledge — the Agents page is
        # global. A PROJECT room (v1.304.0) gets its project's block below.
        learning = getattr(d.platform, "learning", None)
        if learning is not None:
            try:
                system = await asyncio.to_thread(learning.apply_to_prompt, system)
            except Exception:  # noqa: BLE001 — never break a round
                pass

        # THE PROJECT (v1.304.0): after the identity → seat → NO TOOLS spine
        # and the user-scope lessons, as reference material — the panelist
        # still advises; it does not act. "" for a general room.
        if project_block:
            system += "\n\n" + project_block
        # A WITHHELD seat (v1.304.0) is told the room is not shared with it.
        if seat_note:
            system += "\n\n" + seat_note

        # THE GUIDE AT THE TABLE (v1.224.0). Panelists have no tools, and the
        # Guide's whole value is looking things up — so the retrieval its
        # tools would have run is done for it here: the reference block for
        # the conversation's tail plus an app_search over the user's own
        # things, appended AFTER the no-tools rule so the model treats them as
        # material it already holds ("what you already know"), which is
        # exactly what they now are. Best-effort; the seat still answers
        # without them, and its prompt says to admit what it cannot see.
        if p["source"] == "builtin" and str(p["name"]).strip().lower() == "guide":
            guide_kw: dict[str, Any] = {}
            if user_message and _accepts_kwarg(self._guide_material, "user_message"):
                guide_kw["user_message"] = user_message
            system += await self._guide_material(transcript, d, **guide_kw)

        # A SEAT ON ITS OWN MODEL IS HELD THERE (v1.499.3 review, the
        # v1.394.0 rule "a member whose provider is down is refused, never
        # moved"): the one-shot path fails over sideways on a transient error,
        # and the reply was then credited to this seat with no notice. Under a
        # hold ``_one_shot_complete`` raises instead of moving
        # (``_pin_armed``), and the room line says the seat's model did not
        # answer. A seat on the configured default keeps its failover.
        own = self._own_provider(p, d, row=dyn_row)
        held = bool(own) and own != "auto"
        token = None
        if held:
            from ..providers.hold import set_hold

            token = set_hold(provider, model, who=f"member:{p['name']}")
        try:
            resp, _p, _m = await d._one_shot_complete(
                provider,
                adapter,
                system=system,
                messages=[LLMMessage(role="user", content=transcript or "(no messages yet)")],
            )
        except Exception as exc:  # noqa: BLE001 — re-raised in the seat's words
            # A safety refusal is an ANSWER and a Local only refusal is ours:
            # both keep their own words. Anything else is the model not
            # answering.
            if held and not _answered_or_ours(exc):
                raise SeatModelDown(self._seat_model_down_words(p, provider, d)) from exc
            raise
        finally:
            if token is not None:
                from ..providers.hold import reset_hold

                reset_hold(token)
        if held and _p and str(_p) != str(provider):
            # Belt and braces: a caller's one-shot that moved anyway is never
            # credited to a seat held on its own model.
            raise SeatModelDown(self._seat_model_down_words(p, provider, d))
        text = (resp.text or "").strip()
        if not text:
            raise RuntimeError("the model returned an empty reply")
        return text

    @staticmethod
    def _seat_model_down_words(p: dict[str, str], provider: str, d: Any) -> str:
        """One sentence for a held seat whose own model did not answer."""
        name = str(p.get("name") or "This agent")
        try:
            from ..providers import egress as _egress

            where = _egress.friendly_name(provider, getattr(d.platform, "providers", None))
        except Exception:  # noqa: BLE001 — the id still names it
            where = provider
        return (
            f"{name}'s own model ({where or provider}) did not answer, so {name} was "
            "not moved to another model. Ask again in a minute, or change its model."
        )

    @staticmethod
    async def _guide_material(transcript: str, d: Any, user_message: str = "") -> str:
        """The Guide's looked-up material for one round: reference sections
        for the user's cleaned question (with bounded secondary context for
        short follow-ups and canonical app-alias supplementation) plus the
        user's matching things in this install. ``""`` when nothing could be
        gathered — never raises."""
        clean_query = _clean_guide_query(user_message) if (user_message or "").strip() else ""
        if not clean_query:
            turns = _extract_user_turns(transcript)
            clean_query = turns[-1] if turns else ""

        ground_supplements: list[str] = []
        app_search_supplements: list[str] = []

        canon_names = _canonical_app_names(clean_query)
        if canon_names:
            canon_joined = " ".join(canon_names)
            supp = f"{clean_query} {canon_joined}".strip()
            if supp and supp.lower() != clean_query.lower():
                ground_supplements.append(supp)
            for cname in canon_names:
                if cname not in app_search_supplements:
                    app_search_supplements.append(cname)

        if clean_query and _is_short_followup_query(clean_query):
            prior_q = _prior_guide_question(transcript, clean_query)
            if prior_q:
                prior_canon = _canonical_app_names(prior_q)
                combined = f"{prior_q} {clean_query}".strip()
                if prior_canon:
                    combined = f"{combined} {' '.join(prior_canon)}".strip()
                if combined and combined not in ground_supplements:
                    ground_supplements.append(combined)
                if prior_q not in app_search_supplements:
                    app_search_supplements.append(prior_q)
                for cname in prior_canon:
                    if cname not in app_search_supplements:
                        app_search_supplements.append(cname)

        out = ""
        try:
            from ..guide import ground
            from ..guide.corpus import DEFAULT_GROUND_CHARS

            if not ground_supplements:
                block = await asyncio.to_thread(_call_ground, ground, d.platform, clean_query, None)
            else:
                primary_budget = int(DEFAULT_GROUND_CHARS * 0.52)
                supp_budget = int(DEFAULT_GROUND_CHARS * 0.8)
                primary_block = await asyncio.to_thread(
                    _call_ground, ground, d.platform, clean_query, primary_budget
                )
                supp_blocks: list[str] = []
                for sq in ground_supplements:
                    sb = await asyncio.to_thread(
                        _call_ground, ground, d.platform, sq, supp_budget
                    )
                    if sb:
                        supp_blocks.append(sb)
                block = _merge_ground_blocks(
                    primary_block, supp_blocks, budget=DEFAULT_GROUND_CHARS
                )
            if block:
                out += "\n\n" + block
        except Exception:  # noqa: BLE001
            pass

        if clean_query:
            try:
                from ..guide.tools import AppSearchTool

                tool = AppSearchTool(d.platform)
                primary_res = await tool.execute({"query": clean_query, "k": 8}, None)
                if not app_search_supplements:
                    if primary_res.ok and primary_res.data and primary_res.data.get("hits"):
                        out += (
                            "\n\n# Matching things in this install (from app_search)\n"
                            + primary_res.output
                        )
                else:
                    merged_output = await _run_merged_app_search(
                        tool, primary_res, app_search_supplements, k=8
                    )
                    if merged_output:
                        out += (
                            "\n\n# Matching things in this install (from app_search)\n"
                            + merged_output
                        )
            except Exception:  # noqa: BLE001
                pass
        return out

    @staticmethod
    def _remote_record(name: str, d: Any) -> Any:
        """The remote agent's registration row, or None (missing / DB hiccup).

        Loaded ONCE per speaker in ``run_round`` for the offline check, then
        handed to ``_speak_remote`` so the row isn't fetched twice.
        """
        from .remote import RemoteAgentRegistry

        try:
            return RemoteAgentRegistry(d.platform.engine).get(name)
        except Exception:  # noqa: BLE001 — unreadable registry == offline
            return None

    @classmethod
    def remote_history(
        cls, entries: list[dict[str, Any]], p: dict[str, str], participants: list[dict]
    ) -> list[dict[str, str]]:
        """The exchange as the REMOTE should read it (v1.285.0): ``[{role,
        content}]`` — the user's lines as ``user``; its OWN earlier lines as
        ``assistant`` unprefixed; everyone else (Iron Jarvis, other seats) as
        ``assistant`` with the speaker named, so a two-party transport still
        carries a many-party conversation honestly. Blank rows are skipped.

        Every row is returned: ``RemoteAgentRegistry.run`` sends the newest of
        them (its fixed tail) and counts the rest (build-out R0.1 review), so
        another Iron Jarvis's door can say how many were left out."""
        names = {
            str(q.get("key") or ""): f"{q.get('name') or '?'} ({q.get('role') or 'participant'})"
            for q in participants
        }
        names.pop("", None)
        rows: list[dict[str, str]] = []
        for e in entries:
            content = str(e.get("content") or "").strip()
            if not content:
                continue
            if e.get("pending") or e.get(NOT_REPORTED_FLAG):
                # "hermes has the task and will report back" (and v1.510.0's
                # "has not reported back") is IRON JARVIS's note about the
                # remote, not the remote's own words — never hand it back to
                # the remote as something it said.
                continue
            who = str(e.get("who") or "user")
            if who == "user":
                rows.append({"role": "user", "content": content})
            elif who == p.get("key"):
                rows.append({"role": "assistant", "content": content})
            else:
                rows.append(
                    {"role": "assistant", "content": cls._speaker_line(who, content, names)}
                )
        return rows

    def older_by_who(self, thread_id: str, before: int | None = None) -> dict[str, int]:
        """The room's OLDER messages a remote seat would have been shown,
        counted by who said them (48-b): the rows :meth:`remote_history`
        keeps (words; never a pending or not-reported note). ``before``: only
        those below that position (see :meth:`_get_with_older`). BLOCKING."""
        def _who(e: dict[str, Any]) -> str | None:
            if not str(e.get("content") or "").strip():
                return None
            if e.get("pending") or e.get(NOT_REPORTED_FLAG):
                return None
            return str(e.get("who") or "user")

        return _older.older_by_who(self.engine, thread_id, _who, before=before)

    def _get_with_older(self, thread_id: str) -> tuple[AgentThreadRecord | None, int]:
        """The room and how many of its messages are older (where its live
        ``messages[0]`` sits), read as ONE under the conversation write lock,
        as ``GET /agents/threads/{id}`` reads them (48-b review). A round
        passes a remote seat the live messages it read here; the round's own
        appends then move the oldest of them to the older messages, so only
        the older ones below this position were never passed. BLOCKING."""
        with _APPEND_LOCK:
            rec = self.get(thread_id)
            older = _older.older_count(self.engine, thread_id) if rec is not None else 0
        return rec, older

    @staticmethod
    def _earlier_for(earlier: dict[str, int] | None, keep: tuple[str, ...] | None) -> int:
        """How many of the chat's older, never-passed rows (``chat_earlier``,
        by who said them) a seat may see: all of them, or with ``keep`` (a
        project room's remote: the user's lines and its own) only those.
        Never raises; anything malformed counts 0."""
        total = 0
        try:
            for who, n in (earlier or {}).items():
                if keep is not None and str(who) not in keep:
                    continue
                if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                    total += n
        except Exception:  # noqa: BLE001 — a count, never a reason to fail a round
            return 0
        return total

    @staticmethod
    def _inbound_url(record: Any) -> str:
        """Where the remote may message back, or "" when inbound is off."""
        if not bool(getattr(record, "inbound_enabled", False)):
            return ""
        return str(getattr(record, "inbound_url", "") or "")

    @staticmethod
    async def _reply_token_for(record: Any, d: Any) -> str:
        """This computer's inbound token for ``record`` — sent beside
        ``reply_to`` ONLY when the remote is another Iron Jarvis's task door
        (v1.357.0, G61), so that computer can post its answer home. Every
        other remote is handed nothing new (its body stays byte-identical).
        The vault read is off the loop; any miss is "" (no key sent)."""
        from .task_door import is_task_door_url

        if not is_task_door_url(getattr(record, "base_url", "")):
            return ""
        name = str(getattr(record, "inbound_secret_name", "") or "")
        if not name or not bool(getattr(record, "inbound_enabled", False)):
            return ""
        try:
            return str(await asyncio.to_thread(d.platform.secrets.get, name) or "")
        except Exception:  # noqa: BLE001 — a vault miss sends no key
            return ""

    @staticmethod
    async def _ask_back_for(record: Any, d: Any) -> bool:
        """Next leaps 41-b: may the paired computer behind ``record`` ask this
        one questions about the task it is sent? Its switch here, "Ask me
        questions about tasks I send it" (``peers/allows.ASK_BACK``), read
        fresh off the loop, and only for another Iron Jarvis's task door.
        Read when the task is SENT; the message-back door reads the switch
        again when a question arrives. Any miss is False (nothing is sent)."""
        from .task_door import is_task_door_url

        if not is_task_door_url(getattr(record, "base_url", "")):
            return False
        try:
            from ..peers.allows import ASK_BACK, may
            from ..peers.store import store_for

            name = str(getattr(record, "name", "") or "")
            peer = await asyncio.to_thread(lambda: store_for(d.platform).get(name))
            return may(peer, ASK_BACK)
        except Exception:  # noqa: BLE001 — cannot tell: no questions back
            return False

    @staticmethod
    def _local_only_for_door(record: Any) -> bool:
        """A LOCAL-ONLY chat that @-mentions another Iron Jarvis (v1.357.0,
        G61) tells that computer so: it is on this network (the seat check
        above let it speak), but the model IT answers with might not be — so
        the door refuses there instead of handing this chat to a cloud model.
        Only a task door hears it; any other remote's body is unchanged."""
        try:
            from ..providers import egress as _egress
            from .task_door import is_task_door_url

            return bool(_egress.current_scope().on) and is_task_door_url(
                getattr(record, "base_url", "")
            )
        except Exception:  # noqa: BLE001 — cannot judge: say local only
            return True

    async def _speak_remote(
        self,
        p: dict[str, str],
        transcript: str,
        d: Any,
        record: Any = None,
        *,
        history: list[dict[str, Any]] | None = None,
        message: str = "",
        conversation_id: str = "",
        project_room: bool = False,
        history_earlier: int = 0,
    ) -> tuple[str, dict[str, Any]]:
        """A remote participant answers over its registered transport.

        Returns ``(reply, extra)`` — ``extra`` is folded into the room entry
        (``pending: True`` when the remote ACCEPTED the task to answer later,
        v1.285.0). With ``history`` the remote gets a CONVERSATION — the rows
        as messages, the user's line as the task, the room id as
        ``conversation_id`` and its inbound address — instead of one blob.
        Without it (an older caller) the v1.150.0 blob is sent unchanged.
        ``history_earlier``: older rows of that conversation never passed
        here (``RemoteAgentRegistry.run``); passed on only when not 0.
        """
        from .remote import RemoteAgentRegistry

        registry = RemoteAgentRegistry(d.platform.engine)
        if record is None:
            record = registry.get(p["name"])
        if record is None:
            raise RuntimeError(f"remote agent {p['name']!r} is not registered")
        if history is not None:
            brief = (
                f"You are {p['name']}, the {p['role']} in this conversation with the "
                f"user (and Iron Jarvis, their assistant). Answer the user's latest "
                f"message; keep it under ~200 words unless asked for more."
            )
            if project_room:
                # v1.304.0: it was handed only the user's lines and its own.
                brief += " " + PROJECT_ROOM_PRIVATE_NOTE
            task = f"{brief}\n\n{message or transcript or '(no message)'}"
            reply_to = self._inbound_url(record)
            reply_token = await self._reply_token_for(record, d) if reply_to else ""
            # Next leaps 41-b: questions back, when this computer's switch
            # for that paired computer allows them (only beside the key).
            ask_back = bool(reply_token) and await self._ask_back_for(record, d)
            out = await registry.run(
                record,
                task,
                d.platform.secrets.get,
                history=history,
                conversation_id=conversation_id,
                reply_to=reply_to,
                reply_token=reply_token,
                local_only=self._local_only_for_door(record),
                **({"history_earlier": history_earlier} if history_earlier else {}),
                **({"ask_back": True} if ask_back else {}),
            )
        else:
            task = (
                f"You are {p['name']}, the {p['role']} on a panel. Read the "
                f"conversation and contribute your {p['role']} perspective (under "
                f"~200 words):\n\n{transcript or '(no messages yet)'}"
            )
            out = await registry.run(record, task, d.platform.secrets.get)
        if not out.get("ok"):
            raise RuntimeError(out.get("detail") or "remote agent failed")
        if out.get("accepted"):
            if self._inbound_url(record):
                return (
                    f"{p['name']} has the task and will report back here when it has "
                    "something.",
                    {"pending": True},
                )
            # v1.355.0 (G62): with message-back off the answer NEVER comes
            # back to this chat — said plainly, with the switch that fixes
            # it, instead of a "will report back" that leaves the user
            # waiting on a line that cannot arrive. `reply_back: False` is
            # the typed fact beside the words; the chat page reads the
            # words (`NO_REPLY_BACK_MARK`, lib/panelReceipt — pinned equal)
            # and shows no "waiting" on this line.
            return (
                no_reply_back_line(p["name"]),
                {"pending": True, "reply_back": False},
            )
        return str(out.get("result") or "").strip(), {}

    async def add_inbound_entry(
        self,
        thread_id: str,
        who: str,
        content: str,
        d: Any,
        *,
        kind: str = "message",
        documents: list[str] | None = None,
        answer_id: str = "",
        ending: dict[str, str] | None = None,
    ) -> int:
        """A remote MESSAGED BACK (v1.285.0): land its line in the room as an
        entry of its own — ``inbound: True`` and ``kind`` (message / progress /
        question / done) so every surface can render it for what it is — and
        announce it like any round entry. Returns the room's new entry count.
        Raises ``KeyError`` for an unknown room (the route turns it into 404).

        v1.510.0 (second review F3): ``answer_id`` (the run another Iron
        Jarvis answers with) is kept on the line, and a line carrying an
        ``answer_id`` this remote already landed here is NOT landed again:
        :class:`RepeatAnswer` is raised instead (checked under the append's
        own lock, so two tries arriving together land once).

        v1.514.0 (F4): ``ending`` (:func:`report_ending`) is kept on the line
        under :data:`REPORT_ENDING_KEYS` only."""
        if self.get(thread_id) is None:
            raise KeyError(thread_id)
        entry: dict[str, Any] = {
            "who": who,
            "role": "participant",
            "source": who.split(":", 1)[0] if ":" in who else "remote",
            "content": str(content or "").strip(),
            "at": utcnow().isoformat(),
            "inbound": True,
            "kind": kind,
        }
        if documents:
            entry["documents"] = list(documents)
        answer_id = str(answer_id or "").strip()[:200]
        if answer_id:
            entry["answer_id"] = answer_id
        for key in REPORT_ENDING_KEYS:
            value = (ending or {}).get(key)
            if isinstance(value, str) and value:
                entry[key] = value
        # The append is a locked read-modify-write on SQLite — off the loop
        # (v1.153.1 rule), because a third party can call this 60×/min.
        if answer_id:
            count = await asyncio.to_thread(self._append_answer, thread_id, entry)
            if count < 0:
                raise RepeatAnswer(thread_id)
        else:
            count = await asyncio.to_thread(self._append, thread_id, [entry])
        await self._publish_updated(thread_id, who, count, d)
        return count

    def _append_answer(self, thread_id: str, entry: dict[str, Any]) -> int:
        """:meth:`_append` for an answer line, unless the room already holds
        a line from the same remote with the same ``answer_id`` (then -1).
        One check-and-append under the conversation lock (BLOCKING)."""
        with _APPEND_LOCK:
            if self.has_answer(thread_id, str(entry.get("who") or ""), str(entry["answer_id"])):
                return -1
            return self._append(thread_id, [entry])

    def has_answer(self, thread_id: str, who: str, answer_id: str) -> bool:
        """Did ``who`` already land the answer ``answer_id`` in this room?
        (BLOCKING; False for no id.)"""
        if not answer_id:
            return False
        rec = self.get(thread_id)
        if rec is None:
            return False
        try:
            msgs = json.loads(rec.messages_json or "[]")
        except (TypeError, ValueError):
            return False
        return any(
            isinstance(m, dict)
            and m.get("inbound")
            and str(m.get("who") or "") == who
            and str(m.get("answer_id") or "") == answer_id
            for m in (msgs if isinstance(msgs, list) else [])
        )

    # -- a wait for another computer ends (v1.510.0, second review F3) -------

    def overdue_waits(
        self, now: datetime, limit_s: float = REMOTE_REPORT_LIMIT_S
    ) -> list[dict[str, Any]]:
        """The rooms' remote waits past ``limit_s`` (BLOCKING, bounded: the
        ``SILENT_SWEEP_ROOMS`` most recently active rooms holding a pending
        line). ``[{room_id, who, start, chat_id}]``; ``chat_id`` is the chat
        the room answers into (its @-panel chat, else a job's home chat)."""
        with session_scope(self.engine) as db:
            rows = list(
                db.exec(
                    select(AgentThreadRecord)
                    .where(AgentThreadRecord.messages_json.contains('"pending": true'))  # type: ignore[attr-defined]
                    .order_by(AgentThreadRecord.updated_at.desc())  # type: ignore[attr-defined]
                    .limit(SILENT_SWEEP_ROOMS)
                )
            )
            found = [
                (r.id, r.messages_json, str(r.chat_thread_id or "") or str(r.home_chat_id or ""))
                for r in rows
            ]
        out: list[dict[str, Any]] = []
        for room_id, blob, chat_id in found:
            try:
                msgs = json.loads(blob or "[]")
            except (TypeError, ValueError):
                continue
            whos = {
                str(m.get("who") or "")
                for m in (msgs if isinstance(msgs, list) else [])
                if isinstance(m, dict) and m.get("pending")
                and str(m.get("who") or "").startswith("remote:")
            }
            for who in sorted(whos):
                state, start = remote_wait(msgs, who)
                if state == "waiting" and _overdue(start, now, limit_s):
                    out.append({"room_id": room_id, "who": who, "start": start, "chat_id": chat_id})
        return out

    def end_wait(self, thread_id: str, who: str, start: Any, words: str, now: datetime) -> int:
        """Land the line that ends ``who``'s wait (``NOT_REPORTED_FLAG``),
        only if the wait that began at ``start`` is still open — re-read under
        the conversation lock, so a report that just came home wins. Returns
        the room's new count, or 0 when nothing was landed (BLOCKING)."""
        with _APPEND_LOCK:
            rec = self.get(thread_id)
            if rec is None:
                return 0
            try:
                msgs = json.loads(rec.messages_json or "[]")
            except (TypeError, ValueError):
                return 0
            if remote_wait(msgs, who) != ("waiting", start):
                return 0
            entry = {
                "who": who,
                "role": "participant",
                "source": "remote",
                "content": words,
                "at": now.isoformat(),
                NOT_REPORTED_FLAG: True,
            }
            return self._append(thread_id, [entry])

    # -- long-term memory -----------------------------------------------------

    async def remember(
        self,
        thread_id: str,
        d: Any,
        *,
        mode: str = "distill",
        source: str = "",
        provider: str = "",
        model: str = "",
        preview: bool = True,
        approved_content: str = "",
    ) -> dict[str, Any]:
        """Commit a panel to LONG-TERM MEMORY — the chat ``/remember`` ladder,
        for a round table (v1.178.0).

        A decision reached between agents used to die with the thread: rounds
        were persisted and searchable, but nothing ever crossed into the memory
        the app reads back on later turns. This is that crossing.

        ``mode`` distill = a one-shot distillation of what is worth remembering
        (see :data:`PANEL_DISTILL_SYSTEM`); full = the verbatim panel. HONEST
        MOCK RULE: a mock adapter would FABRICATE a memory of a real
        conversation, so distill hops to a real provider via
        ``d._failover_adapter("mock")`` and, with none connected, degrades to a
        verbatim excerpt and SAYS SO in ``note`` with ``distilled=False``. It
        degrades rather than refuses because memory must keep working offline —
        the same choice chat made, and the reason the ``note`` is not optional.

        SUGGEST-DON'T-ACT: ``preview`` defaults to TRUE. The default call WRITES
        NOTHING and returns ``items`` (the extracted claims, flat and readable)
        plus the exact ``content`` that would land; committing needs the
        explicit ``preview=False``. Chat's route commits on the first call
        because the user is remembering their OWN words; here the text was
        written by agents, and a note the user never read would be quoted back
        as fact by every later turn.

        Raises ``KeyError`` (unknown thread), ``ValueError`` (bad mode / empty
        thread / unknown memory source) or ``RuntimeError`` (the store refused
        the write) — the route maps them to 404/400/422, exactly like ``/say``.

        Every blocking step — the DB read, the JSON parse, the render, the LTM
        append (which writes files) — goes through ``asyncio.to_thread``.
        """
        mode = (mode or "distill").strip().lower()
        if mode not in ("distill", "full"):
            raise ValueError("mode must be 'distill' or 'full'")
        rec = await asyncio.to_thread(self.get, thread_id)
        if rec is None:
            raise KeyError(thread_id)
        participants, msgs = await asyncio.to_thread(_load_round, rec)
        if not msgs:
            raise ValueError("this thread has no messages to remember")

        ltm = d.platform.ltm
        src = (source or "").strip() or ltm.default_source()
        if not src or ltm.get(src) is None:
            raise ValueError(f"no such memory base: {src}")

        title = (getattr(rec, "title", "") or "").strip() or "Agent thread"

        # WHAT WAS APPROVED IS WHAT LANDS (v1.178.0, review finding). Without
        # this, `preview=False` re-ran the whole ladder — including a SECOND
        # distillation — so the text the user read and approved was not the text
        # that reached memory. A model asked twice does not answer twice the
        # same, which makes the preview a decoration rather than a decision: the
        # entire point of suggest-don't-act is that the thing shown IS the thing
        # done. Measured by the reviewer with a numbering adapter.
        #
        # So a commit may carry the previewed body back. It is written verbatim,
        # no second model call (cheaper AND honest), with the same header the
        # preview showed. Absent, the ladder runs as before — an older client, or
        # a caller that never previewed, is unchanged.
        approved = (approved_content or "").strip()
        if approved and not preview:
            # VERBATIM — the approved text already IS the whole note (review
            # finding). The preview returns `content` as header + body + the
            # thread reference, and that whole string is what comes back here.
            # Prepending the header again put it in TWICE, so the note that
            # landed differed from the note the user read — the exact mismatch
            # this branch exists to prevent, reintroduced by the fix for it.
            # (The test that should have caught it asserted `startswith(header)`,
            # which is trivially true of a doubled header; it now counts.)
            from ..detections.redact import mask as _mask_secrets

            content = _mask_secrets(approved)
            mem_title = _mask_secrets(f"Panel: {title}")
            out: dict[str, Any] = {
                "ok": True,
                "preview": False,
                "ref": "",
                "source": src,
                "mode": mode,
                # NOT re-derived: this text came back from a preview and was
                # written as approved, so claiming a fresh distillation here
                # would misreport how it was produced.
                "distilled": False,
                "title": mem_title,
                "messages": len(msgs),
                "participants": [str(p.get("name") or "?") for p in participants],
                "items": await asyncio.to_thread(review_items, content),
                "content": content,
                "note": "committed the text you approved (no re-distillation)",
            }
            try:
                out["ref"] = await asyncio.to_thread(
                    ltm.append, mem_title, content, source=src
                )
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001 — an append failure is honest
                raise RuntimeError(f"could not write to '{src}': {exc}")
            return out

        transcript = await asyncio.to_thread(
            panel_transcript, title, participants, msgs, getattr(rec, "updated_at", None)
        )
        outcome = await _commit.distill_or_excerpt(
            d,
            transcript=transcript,
            mode=mode,
            system=PANEL_DISTILL_SYSTEM,
            subject="panel",
            provider=provider,
            model=model,
        )
        content_body = outcome.body
        distilled = outcome.distilled
        used_provider = outcome.provider
        note = outcome.note

        content = (
            _panel_header(rec, title, participants, msgs)
            + content_body
            + f"\n\nagent thread: {thread_id}"
        )
        mem_title = f"Panel: {title}"
        items = await asyncio.to_thread(review_items, content_body)

        out: dict[str, Any] = {
            "ok": True,
            "preview": preview,
            "ref": "",
            "source": src,
            "mode": mode,
            "distilled": distilled,
            "title": mem_title,
            "messages": len(msgs),
            "participants": [str(p.get("name") or "?") for p in participants],
            "items": items,
            "content": content,
        }
        if used_provider and distilled:
            out["provider"] = used_provider
        if note:
            out["note"] = note
        if preview:
            return out
        from ..detections.redact import mask as _mask_secrets

        safe_title = _mask_secrets(mem_title)
        safe_content = _mask_secrets(content)
        out["title"] = safe_title
        out["content"] = safe_content
        try:
            out["ref"] = await asyncio.to_thread(
                ltm.append, safe_title, safe_content, source=src
            )
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 — an append failure is honest
            raise RuntimeError(f"could not write to '{src}': {exc}")
        return out
