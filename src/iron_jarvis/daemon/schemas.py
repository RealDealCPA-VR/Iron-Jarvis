"""Request models for the daemon API (moved out of daemon/app.py).

Pure pydantic request/whitelist declarations shared by app.py and the
routes/ domain modules.
"""

from __future__ import annotations

import re

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from ..core.models import SESSION_MAX_STEPS_MAX, SESSION_MAX_STEPS_MIN

#: What an ``origin`` tag may look like (v1.166.0): the TX-01 provenance values
#: ("job:agents", "schedule:<name>", "self_dev", …) all fit, and nothing that
#: could smuggle markup/control characters into the audit timeline does.
_ORIGIN_RE = re.compile(r"[A-Za-z0-9:_\-. ]{1,64}")


def _clean_origin(value: str | None) -> str | None:
    r"""Normalize an ``origin`` tag: strip; blank -> None (unattributed);
    anything outside ``[A-Za-z0-9:_\-. ]`` or over 64 chars is a 422, never
    silently truncated/laundered."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if not _ORIGIN_RE.fullmatch(value):
        raise ValueError(
            "origin must be 1-64 characters of letters, digits, spaces, "
            "or ':' '_' '-' '.'"
        )
    return value


def _clean_max_steps(value: Any) -> int | None:
    """Validate a per-session step budget (v1.174.0, Contract 4).

    ``None`` means "use ``config.max_agent_steps``" — the absent-param default,
    byte-identical to pre-v1.174.0 behavior. Anything outside
    ``SESSION_MAX_STEPS_MIN..MAX`` is a 422, deliberately NOT clamped: a job
    posted with ``max_steps: 1000`` that quietly runs 200 and then reports
    "reached max steps" is a run measured against a budget nobody set.

    Runs in ``mode="before"`` and does its OWN type narrowing, because pydantic
    would otherwise have already coerced the interesting cases away: ``bool``
    is an ``int`` subclass, so a JSON ``true`` arrives at an "after" validator
    as a 1-step budget that strands every run at its first tool call. A
    fractional number is a 422 too — a request asking for 2.5 steps is a
    request nobody can honestly satisfy.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("max_steps must be a whole number, not a boolean")
    if isinstance(value, int):
        steps = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError("max_steps must be a whole number")
        steps = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ValueError("max_steps must be a whole number")
        steps = int(text)
    else:
        raise ValueError("max_steps must be a whole number")
    if steps < SESSION_MAX_STEPS_MIN or steps > SESSION_MAX_STEPS_MAX:
        raise ValueError(
            f"max_steps must be between {SESSION_MAX_STEPS_MIN} and "
            f"{SESSION_MAX_STEPS_MAX} (omit it to use the configured default)"
        )
    return steps


#: PRIOR TOOL RESULTS RIDE THE ESCALATION (v1.344.0, lane P). When a chat turn
#: escalates, its response / done frame carries what the turn already ran
#: (``prior_tool_results``), the page hands that list to ``POST /sessions``,
#: ``create_session`` stores it under ``options["prior_tool_results"]`` and
#: the runtime shows it to the agent as DATA once, right after the task, so
#: the agent does not redo reads the chat already made. The caps below are
#: THE contract: the chat lanes build to them (``chat_turn``), this schema
#: refuses past them (422), the orchestrator normalises to them again and
#: the runtime renders no more than them. Newest entries are kept when a
#: list is cut.
PRIOR_RESULTS_MAX_ENTRIES = 12
PRIOR_RESULTS_MAX_CHARS = 12_000
PRIOR_RESULT_ARGS_CHARS = 200
PRIOR_RESULT_OUTPUT_CHARS = 1_500
PRIOR_RESULT_TOOL_CHARS = 120


class PriorToolResult(BaseModel):
    """One tool call a chat turn already made before it escalated. ``tool``
    is the registry name, ``args_summary`` the REDACTED argument display the
    chat frames already use, ``ok`` whether the call ran, ``output_head`` the
    masked head of what it answered (a failure's error text). Never a secret
    value: the lanes mask every text with ``detections.redact.mask`` before
    it lands here, and the runtime fences each row as untrusted data."""

    tool: str
    args_summary: str = ""
    ok: bool = False
    output_head: str = ""

    @field_validator("tool")
    @classmethod
    def _validate_tool(cls, v: str) -> str:
        name = " ".join(str(v or "").split())
        if not name:
            raise ValueError("every prior tool result needs a tool name")
        if len(name) > PRIOR_RESULT_TOOL_CHARS:
            raise ValueError(
                f"a prior tool result's tool name is longer than {PRIOR_RESULT_TOOL_CHARS} characters"
            )
        return name

    @field_validator("args_summary")
    @classmethod
    def _validate_args_summary(cls, v: str) -> str:
        text = str(v or "")
        if len(text) > PRIOR_RESULT_ARGS_CHARS:
            raise ValueError(
                f"a prior tool result's args_summary is longer than {PRIOR_RESULT_ARGS_CHARS} characters"
            )
        return text

    @field_validator("output_head")
    @classmethod
    def _validate_output_head(cls, v: str) -> str:
        text = str(v or "")
        if len(text) > PRIOR_RESULT_OUTPUT_CHARS:
            raise ValueError(
                f"a prior tool result's output_head is longer than {PRIOR_RESULT_OUTPUT_CHARS} characters"
            )
        return text


def prior_results_chars(rows: list) -> int:
    """How much of the ``PRIOR_RESULTS_MAX_CHARS`` budget *rows* use: the
    tool name, the args summary and the output head of every row (dicts or
    :class:`PriorToolResult` rows)."""
    total = 0
    for row in rows or []:
        get = row.get if isinstance(row, dict) else lambda k, _r=row: getattr(_r, k, "")
        total += len(str(get("tool") or "")) + len(str(get("args_summary") or ""))
        total += len(str(get("output_head") or ""))
    return total


def _clean_prior_tool_results(rows: Any) -> list[PriorToolResult] | None:
    """The list cap and the total-chars cap, in one plain sentence each
    (the per-row caps live on :class:`PriorToolResult`). ``None`` and ``[]``
    are the no-carry case and pass through."""
    if rows is None:
        return None
    if len(rows) > PRIOR_RESULTS_MAX_ENTRIES:
        raise ValueError(
            f"prior_tool_results holds more than {PRIOR_RESULTS_MAX_ENTRIES} entries"
        )
    if prior_results_chars(rows) > PRIOR_RESULTS_MAX_CHARS:
        raise ValueError(
            f"prior_tool_results is longer than {PRIOR_RESULTS_MAX_CHARS} characters in all"
        )
    return list(rows)


class SessionCreate(BaseModel):
    task: str
    agent_type: str = "builder"
    provider: str | None = None
    model: str | None = None
    wait: bool = True
    # Opt-in self-development: run a Maintainer on a worktree of Iron Jarvis's
    # OWN source (gated by config.self_dev_enabled; review-gated, never auto-merge).
    self_dev: bool = False
    # Context spine: tag into a project ("" = the ACTIVE project, if any).
    project_id: str = ""
    # Per-session bundled tool grant (perm_keys) the user approved up front —
    # "ask" tools in this list run without re-prompting for THIS session only.
    allow_tools: list[str] = []
    # THE POSTURE RIDES THE ESCALATION (v1.232.0, audit A7). The chat's
    # approval dropdown (``approve_for_me`` | ``always_ask`` | ``yolo``):
    # ``approve_for_me`` lets the tools armed at escalation (``allow_tools``)
    # run without a pause and asks for every other ask-tier call;
    # ``always_ask`` asks for every ask-tier call, the armed list
    # notwithstanding; ``yolo`` is NEVER inherited — it lands as
    # ``approve_for_me`` (``runtime.inherited_approval_mode``). "" = default.
    approval_mode: str = ""
    # THE FOLDER THE WORK IS ABOUT (v1.189.0). When set (and valid — see the
    # route's guard), the session runs DIRECTLY in this folder instead of a
    # scratch workspace, exactly like a project-folder task. This is the field
    # a CHAT ESCALATION rides: chat's own tools operate in the grounded folder,
    # and the session the turn escalates into must not lose it — measured
    # (session_a63b0a4f): 27 tax documents, rename_file refusing every path as
    # outside a scratch workspace the user had never heard of, and the agent
    # filing a capability request for a tool it already had.
    workspace_root: str = ""
    # TX-01 provenance the CALLER asserts ("job:agents", …). None/blank =
    # unattributed; validated (see _clean_origin) so the audit timeline stays
    # clean.
    origin: str | None = None
    # Per-session STEP BUDGET (v1.174.0, Contract 4). None/absent = the
    # configured ``max_agent_steps`` — today's behavior for every existing
    # caller. A big job ("rename all 26 files in this folder") can ask for the
    # room it needs without raising the global default for every small task.
    max_steps: int | None = None
    # LOCAL ONLY RIDES THE ESCALATION (v1.332.0): a local-only chat's
    # hand-off is a local-only session. Stored on the row (options_json),
    # refused at creation (409) when the session's provider leaves this
    # network, and inherited by every child run like ``inherited_trust``.
    local_only: bool = False
    # WHAT THE CHAT ALREADY DID (v1.344.0, lane P): the escalating turn's
    # tool outcomes, as the done frame / POST /chat response carried them
    # (``prior_tool_results``). None/[] = nothing to carry (today's body).
    # Past the caps (``PRIOR_RESULTS_MAX_ENTRIES`` / ``_CHARS`` and the
    # per-row ones) the body is a 422 with one plain sentence, never cut.
    prior_tool_results: list[PriorToolResult] | None = None
    # THE CHAT THIS WORK WAS ASKED IN (v1.345.0, lane T): the SAVED chat
    # thread id the page escalated from. Stored under
    # ``options["chat_thread_id"]`` (never an empty key); every terminal
    # path of the run appends ONE line (the reply, its files, its receipt)
    # to that chat through ``daemon.chat_append`` so the answer comes home
    # even when the user has left for another chat. "" = today's body.
    chat_thread_id: str = ""
    #: v1.424.0 (review): the Iron-Proxy account the chat that hands this
    #: work over runs on (``ChatBody.account``; "" = none). Checked by the
    #: one rule (``iron_proxy.choice``: a 409 in words before any session),
    #: kept in the run's options (``options["account"]``: a continue or rerun
    #: keeps it) and armed for the WHOLE run by the runtime — every lease on
    #: that account or a plain refusal, never another login.
    account: str = ""
    #: v1.529.0: THE CHAT TURN THAT HANDS THIS WORK OFF (the reply's name,
    #: the page's ``turnId``; "" = none, exactly today's body). Two windows on
    #: one chat each post the hand-off; the daemon starts at most ONE run per
    #: name and answers the second with the first run
    #: (``agents.hand_off_guard``). Stored on the row, so it holds across a
    #: restart.
    handed_from_turn: str = ""
    #: Intent-first release 5: the user's OWN words for this run (a chat's
    #: hand-off sends the message the user typed; the task it sends also
    #: holds a recap the model wrote). Kept in the run's options for the
    #: understanding step (``capability_search/task_step``); "" = the task
    #: itself when the run is unattributed (the New task box), else none.
    own_words: str = ""

    @field_validator("own_words", mode="before")
    @classmethod
    def _own_words_text(cls, v: Any) -> str:
        return "" if not isinstance(v, str) else v[:4000]

    @field_validator("account", mode="before")
    @classmethod
    def _account_text(cls, v: Any) -> Any:
        return "" if v is None else " ".join(str(v).split())[:120]

    @field_validator("handed_from_turn", mode="before")
    @classmethod
    def _handed_from_turn_text(cls, v: Any) -> str:
        from ..agents.hand_off_guard import clean_turn

        return clean_turn(v)

    @field_validator("origin")
    @classmethod
    def _validate_origin(cls, v: str | None) -> str | None:
        return _clean_origin(v)

    @field_validator("max_steps", mode="before")
    @classmethod
    def _validate_max_steps(cls, v: Any) -> int | None:
        return _clean_max_steps(v)

    @field_validator("prior_tool_results")
    @classmethod
    def _validate_prior_tool_results(cls, v: Any) -> list[PriorToolResult] | None:
        return _clean_prior_tool_results(v)


class MissionCreate(BaseModel):
    """One objective for the whole team (v1.307.0, the Agents page's mission
    door). Becomes a SUPERVISOR session stamped ``origin="job:mission"`` (an
    ATTENDED origin — its asks wait for the user) with the run option
    ``deliverable: true``, so the coordinator's final message is the work
    product itself."""

    objective: str
    project_id: str = ""
    workspace_root: str = ""
    provider: str | None = None
    model: str | None = None
    allow_tools: list[str] = []
    approval_mode: str = ""
    max_steps: int | None = None
    #: Idea 39 (39-b): "Start it here" in a chat — the chat it was pressed in
    #: (its result comes home there, its live card is written there) and the
    #: chat turn whose request it starts (one run per request).
    chat_thread_id: str = Field(default="", max_length=200)
    request_turn: str = Field(default="", max_length=200)

    @field_validator("max_steps", mode="before")
    @classmethod
    def _validate_max_steps(cls, v: Any) -> int | None:
        return _clean_max_steps(v)


class RunNoteBody(BaseModel):
    """``POST /sessions/{id}/note`` (idea 39, 39-b): a note for a run while
    it works, read at its next step as the user's own words."""

    text: str = Field(default="", max_length=100_000)


class DocEnhanceBody(BaseModel):
    """AI pass over a document draft BEFORE creation: better name + content."""

    filename: str = ""
    content: str = ""
    provider: str = ""
    model: str = ""


class LessonCreateBody(BaseModel):
    text: str
    scope: str = "user"


class LiveDocCreate(BaseModel):
    """A living document: prompt + format + optional refresh schedule."""

    name: str
    prompt: str
    format: str = "md"  # md | html | docx | pdf
    cron: str | None = None  # e.g. "0 7 * * 1" — omit for manual-only
    interval_seconds: int | None = None
    provider: str = ""
    model: str = ""


class SkillApplyBody(BaseModel):
    """Use a skill directly: the skill's playbook + this request, one shot."""

    request: str
    provider: str = ""
    model: str = ""


class ChatMessageBody(BaseModel):
    role: str  # user | assistant
    content: str


class ChatResourceRef(BaseModel):
    """One resource the user attached from a pack (v1.324.0, the "@" picker's
    "From your apps"): read when the message is sent, scanned, injected like
    an attachment. ``name`` is optional — only the label the receipt and the
    scan source use (the URI otherwise)."""

    pack: str = Field(min_length=1, max_length=200)
    uri: str = Field(min_length=1, max_length=2000)
    name: str = Field(default="", max_length=200)


#: Bounds of :class:`PageContext` (v1.325.0). The dashboard caps the text at
#: the same 12,000 with its own "…(cut)" marker; the daemon cuts again rather
#: than trusting a client — and CUTS, never 422s, because a page that ran long
#: is not a malformed request.
PAGE_CONTEXT_TITLE_CHARS = 200
PAGE_CONTEXT_PATH_CHARS = 300
PAGE_CONTEXT_TEXT_CHARS = 12_000
#: What a text the DAEMON had to cut ends with (inside the bound), so the
#: model never reads a clipped page as the whole page.
PAGE_CONTEXT_CUT_MARKER = "\n…(cut: the rest of the page was not included)"


class PageContext(BaseModel):
    """The dashboard page the user asked about ("Ask Jarvis about this page",
    v1.325.0): its title, its path and its visible text, captured once and
    sent with ONE message. Injected for that turn only, as untrusted data
    (``chat_turn._page_context_section``). Every field is truncated to its
    bound instead of refused."""

    title: str = ""
    path: str = ""
    text: str = ""

    @field_validator("title", "path", "text", mode="before")
    @classmethod
    def _none_is_empty(cls, v: Any) -> Any:
        return "" if v is None else v

    @field_validator("title")
    @classmethod
    def _cut_title(cls, v: str) -> str:
        return v[:PAGE_CONTEXT_TITLE_CHARS]

    @field_validator("path")
    @classmethod
    def _cut_path(cls, v: str) -> str:
        return v[:PAGE_CONTEXT_PATH_CHARS]

    @field_validator("text")
    @classmethod
    def _cut_text(cls, v: str) -> str:
        if len(v) <= PAGE_CONTEXT_TEXT_CHARS:
            return v
        # The marker sits INSIDE the bound: a cut text must not come back
        # longer than an uncut one is allowed to be.
        keep = PAGE_CONTEXT_TEXT_CHARS - len(PAGE_CONTEXT_CUT_MARKER)
        return v[:keep] + PAGE_CONTEXT_CUT_MARKER


#: Bounds of :class:`PointedElement` (v1.400.9). Everything here was read off a
#: page the user does not control, so every field is CUT to its bound — never
#: refused: a long accessible name is not a malformed request.
POINTED_SHORT_CHARS = 40
POINTED_NAME_CHARS = 200
POINTED_TEXT_CHARS = 300
POINTED_CSS_CHARS = 300


EXCEL_NOW_NAME_CHARS = 120
EXCEL_NOW_SELECTION_CHARS = 60


class OfficeDocNow(BaseModel):
    """One Office document in front (idea 32-a): its name, and how much of it is
    selected in words ("40 words selected"), never the words themselves."""

    document: str = ""
    selection: str = ""

    @field_validator("document", "selection", mode="before")
    @classmethod
    def _none_is_empty(cls, v: Any) -> Any:
        return "" if v is None else str(v)


class OfficeNow(BaseModel):
    """What the user has in front of them in Word (idea 32-a) and PowerPoint
    (idea 32-c: ``powerpoint``, the deck's name as ``document`` and the slide
    shown as ``selection``, "slide 3"), as the chat's "In front" line showed it
    when the message was sent, sent only while the user switched "Use it in
    this chat" on. NAMES ONLY. BOTH lanes arm the look at the open document or
    deck for that turn and say the name to the model, scanned, as data
    (``chat_turn._office_now_section``)."""

    word: OfficeDocNow | None = None
    powerpoint: OfficeDocNow | None = None


class ExcelNow(BaseModel):
    """What the user has in front of them in Excel (v1.468.0): the workbook,
    the sheet and the selected range, as the chat's "Working with Excel"
    line showed them when the message was sent. NAMES ONLY, never a cell's
    content. The page sends it only while the user has switched "use Excel
    in this chat" on. BOTH lanes arm the look at the open workbook for that
    turn and say these three names to the model, scanned, as data
    (``chat_turn._excel_now_section``). Every field is cut to its bound."""

    workbook: str = ""
    sheet: str = ""
    selection: str = ""

    @field_validator("workbook", "sheet", "selection", mode="before")
    @classmethod
    def _none_is_empty(cls, v: Any) -> Any:
        return "" if v is None else str(v)

    @field_validator("workbook", "sheet")
    @classmethod
    def _cut_name(cls, v: str) -> str:
        return v[:EXCEL_NOW_NAME_CHARS]

    @field_validator("selection")
    @classmethod
    def _cut_selection(cls, v: str) -> str:
        return v[:EXCEL_NOW_SELECTION_CHARS]


#: Bounds of :class:`CanvasSelection` (next leaps 34-a). CUT, never refused.
CANVAS_PATH_CHARS = 1_000
CANVAS_IDS = 50
CANVAS_TEXT_CHARS = 4_000
#: 34-c: a sheet's name (Excel allows 31 characters) and a range, cut.
CANVAS_SHEET_CHARS = 100
CANVAS_RANGE_CHARS = 40


class CanvasSelection(BaseModel):
    """The part of a document the user selected on the canvas beside the chat
    (next leaps 34-a): the file, the selected block ids (``p:3``, ``t:1``,
    ``l:4-9``), the words highlighted, and the file's sha256 the selection
    was made on. BOTH lanes read the selected blocks from the file itself,
    say them to the model as data (``chat_turn._canvas_section``) and arm the
    change by block. Every field is cut to its bound."""

    path: str = ""
    block_ids: list[str] = Field(default_factory=list)
    text: str = ""
    sha256: str = ""
    #: 34-c: cells selected on the sheet canvas (a workbook): the sheet's
    #: name and the range ("B2:D5"); checked by ``chat_turn.sheet_selection_of``.
    sheet: str = ""
    range: str = ""
    #: 34-c: the chart on the canvas (a ``.chart.json`` file) was selected.
    chart: bool = False

    @field_validator("path", "text", "sha256", "sheet", "range", mode="before")
    @classmethod
    def _none_is_empty(cls, v: Any) -> Any:
        return "" if v is None else str(v)

    @field_validator("sheet")
    @classmethod
    def _cut_sheet(cls, v: str) -> str:
        return v[:CANVAS_SHEET_CHARS]

    @field_validator("range")
    @classmethod
    def _cut_range(cls, v: str) -> str:
        return v[:CANVAS_RANGE_CHARS]

    @field_validator("chart", mode="before")
    @classmethod
    def _chart_bool(cls, v: Any) -> bool:
        return v is True

    @field_validator("block_ids", mode="before")
    @classmethod
    def _ids(cls, v: Any) -> Any:
        if not isinstance(v, (list, tuple)):
            return []
        return [str(x)[:20] for x in list(v)[:CANVAS_IDS]]

    @field_validator("path")
    @classmethod
    def _cut_path(cls, v: str) -> str:
        return v[:CANVAS_PATH_CHARS]

    @field_validator("text")
    @classmethod
    def _cut_text(cls, v: str) -> str:
        return v[:CANVAS_TEXT_CHARS]

    @field_validator("sha256")
    @classmethod
    def _cut_sha(cls, v: str) -> str:
        return v.strip().lower()[:64]


class BlockEditBody(BaseModel):
    """What the user typed into one part of a document on the canvas (next
    leaps 34-b, ``POST /documents/blocks/edit``): the file, the block id, the
    part's whole new text, the sha256 of the file the canvas showed, and for a
    table the cell (row and column from 1). ``documents/user_edit.type_into``
    checks and bounds every field; a text past its bound is refused there in
    words, never cut."""

    path: str = Field(default="", max_length=CANVAS_PATH_CHARS)
    block: str = Field(default="", max_length=20)
    text: str = Field(default="", max_length=400_000)
    base_sha256: str = Field(default="", max_length=64)
    row: int | None = Field(default=None, ge=1, le=100_000)
    column: int | None = Field(default=None, ge=1, le=10_000)


class SheetEditBody(BaseModel):
    """What the user typed into one cell on the sheet canvas (next leaps 34-c,
    ``POST /documents/sheet/edit``): the workbook, the sheet, the cell
    ("B3"), the cell's whole new text and the sha256 of the workbook the
    canvas showed. ``documents/sheet_canvas.type_cell`` checks every field;
    a text past a cell's bound is refused there in words, never cut."""

    path: str = Field(default="", max_length=CANVAS_PATH_CHARS)
    sheet: str = Field(default="", max_length=CANVAS_SHEET_CHARS)
    cell: str = Field(default="", max_length=12)
    text: str = Field(default="", max_length=40_000)
    base_sha256: str = Field(default="", max_length=64)


class PointedElement(BaseModel):
    """The element the user pointed at in the browser sidebar ("Point at it",
    v1.400.9): they clicked it in the page, the add-on's picker read what a
    snapshot would read about it (its role, accessible name, tag, the visible
    text outside any field — never a field's value), and the next message
    carries it. Injected for THAT turn only, scanned and fenced as untrusted
    data (``chat_turn._pointed_section``), at the attachments seam of BOTH
    lanes. Every field is cut to its bound instead of refused."""

    tab_id: int | None = None
    url: str = ""
    title: str = ""
    role: str = ""
    name: str = ""
    tag: str = ""
    input_type: str = ""
    text: str = ""
    css: str = ""
    #: Whether the role and name above match exactly ONE control on the page
    #: right now — the picker counted. When they do, a ``{"role", "name"}``
    #: target reaches it and the risk door reads its name; when they do not,
    #: the css selector (checked unique by the picker) is the way to it.
    unique_name: bool = False
    #: Next leaps 38-c: the user pointed at a row or card on the IRON JARVIS
    #: page they have open, with Chat beside's Point (``url`` is then that
    #: page's path). It is no web page's element: the lanes say so in their own
    #: words and drop the add-on's targets (tab, selector, unique name). Only a
    #: real ``true`` counts; the add-on's panel never passes it
    #: (``browser.panel.POINTED_KEYS``).
    dashboard: bool = False

    @field_validator("dashboard", mode="before")
    @classmethod
    def _only_true(cls, v: Any) -> bool:
        return v is True

    @field_validator(
        "url", "title", "role", "name", "tag", "input_type", "text", "css", mode="before"
    )
    @classmethod
    def _none_is_empty(cls, v: Any) -> Any:
        return "" if v is None else v

    @field_validator("tab_id", mode="before")
    @classmethod
    def _tab_or_none(cls, v: Any) -> Any:
        if isinstance(v, bool) or not isinstance(v, int):
            return None
        return v

    @field_validator("role", "tag", "input_type")
    @classmethod
    def _cut_short(cls, v: str) -> str:
        return v[:POINTED_SHORT_CHARS]

    @field_validator("name", "title")
    @classmethod
    def _cut_name(cls, v: str) -> str:
        return v[:POINTED_NAME_CHARS]

    @field_validator("text")
    @classmethod
    def _cut_text(cls, v: str) -> str:
        return v[:POINTED_TEXT_CHARS]

    @field_validator("url")
    @classmethod
    def _cut_long(cls, v: str) -> str:
        return v[:POINTED_CSS_CHARS]

    @field_validator("css")
    @classmethod
    def _whole_or_nothing(cls, v: str) -> str:
        # A selector is exact or it is nothing: a cut one can match a DIFFERENT
        # element (``div > a:nth-of-type(3)`` cut to ``div > a`` matches every
        # link). The picker never sends a longer one; a body that does gets no
        # selector rather than a wrong one.
        return v if len(v) <= POINTED_CSS_CHARS else ""

    @model_validator(mode="before")
    @classmethod
    def _cut_name_is_not_unique(cls, data: Any) -> Any:
        # A name past its bound is cut, and a cut name matches no control — so
        # the block must not tell the model to target by it.
        if isinstance(data, dict):
            name = data.get("name")
            if isinstance(name, str) and len(name) > POINTED_NAME_CHARS:
                return {**data, "unique_name": False}
        return data


class ThreadQueueBody(BaseModel):
    """``PUT /chat/threads/{id}/queue`` (v1.336.0): the messages waiting for
    the chat's running reply, as the page holds them (at most 3)."""

    items: list[dict[str, Any]] = []


class TurnSteerBody(BaseModel):
    """``POST /chat/turns/{turn_id}/steer`` (v1.278.0): one note for a running turn."""

    text: str


class ChatBody(BaseModel):
    """A DIRECT conversational turn — frontier-chat style: full history in,
    one reply out. No agent loop, no workspace; fast."""

    messages: list[ChatMessageBody]
    provider: str = ""
    model: str = ""
    #: A builtin persona name (see /chat/personas) or FREE TEXT used verbatim
    #: as the persona ("" = the configured ``default_persona`` setting, which
    #: itself defaults to the built-in assistant).
    persona: str = ""
    #: Workspace/absolute paths of uploaded files to ground this turn on.
    attachments: list[str] = []
    #: THE CONVERSATION'S FILES (v1.251.0, C-01) — everything this chat has
    #: been given or has made, as the Files rail already lists it, MINUS this
    #: turn's own ``attachments``. The user's report: attach a return, ask for
    #: a summary, then say "now turn that into a memo" — the second turn had
    #: no file at all, because history is sent as ``{role, content}`` text and
    #: only the CURRENT message's attachments ride. The daemon names these
    #: files (and their absolute paths) so "it" / "that return" resolve, and
    #: counts them when arming tools so "edit it" gets the editing verbs.
    #: Their TEXT is not re-extracted — naming them is what was missing.
    thread_files: list[str] = []
    #: A skill to invoke this turn (the "/" picker) — instructions injected.
    skill: str = ""
    #: v1.417.0 (skill parity): the words typed after "/name" — the skill's
    #: ARGUMENTS (``$ARGUMENTS``, ``$0``…; Claude Code's own filling). None:
    #: the turn's last user message is (the chat page sends the words as the
    #: message itself).
    skill_args: "str | None" = Field(default=None, max_length=100_000)
    #: Tools the user ARMED via the "+" menu (registry names, max 6). When set,
    #: the chat runs a small tool loop (up to 4 rounds) with JUST these tools.
    tools: list[str] = []
    #: Ground THIS turn in a SPECIFIC project (instructions + knowledge + brief)
    #: — an in-project conversation, independent of the globally-active project.
    #: "" = NO project grounding at all: the main chat is project-agnostic and
    #: the globally-active project never leaks in (it has never fallen back).
    project_id: str = ""
    #: The chat's WORKSPACE folder (absolute). When set + allowed, armed file
    #: tools run there so created/edited files land in the folder the user is
    #: browsing (the Build-like workspace). "" = project root / uploads default.
    workspace_dir: str = ""
    #: Seamless arming: let the daemon read the request and fill the free tool
    #: slots (under the same 6-tool cap) from a curated safe set — files,
    #: documents, web retrieval, local image tools. Explicit ``tools`` always
    #: come first; the reply's tools_used stays the honest record of what RAN.
    auto_tools: bool = False
    #: Per-conversation permission POSTURE for the mid-turn ask (v1.188.0):
    #: "always_ask" | "approve_for_me" | "yolo". "" / unknown = approve_for_me
    #: (v1.187.0's behaviour). The STREAM lane cards by it. The plain lane
    #: has nobody present to answer a card, so it REFUSES what the posture
    #: would have asked about (the eased postures since v1.406.0, "always_ask"
    #: since v1.511.0), and yolo from a caller that never showed the user a
    #: dropdown would be a grant nobody made.
    approval_mode: str = ""
    #: Connectors the user TOGGLED ON for this conversation (the "+" menu).
    #: An MCP connector arms its whole tool group (additive to ``tools``,
    #: separately bounded); a memory connector (an LTM source, e.g. an
    #: MCP-served brain) grounds the turn with that store's top hits.
    connectors: list[str] = []
    #: WHICH Build pane this turn came from (v1.236.0) — the pane's stable
    #: `term_*` id, or "" for a surface that is not a pane (the main chat page,
    #: the phone lane, an MCP caller).
    #:
    #: THIS IS THE MISSING LINK a pane-scoped rule needs. Until now a chat
    #: request carried ``workspace_dir`` — the pane's FOLDER — and nothing
    #: identifying the pane itself, so a per-pane capability had nothing to key
    #: on: two panes open on the same folder are indistinguishable by
    #: ``workspace_dir``, and a folder is not an identity anyway (the user can
    #: repoint a pane). ``_filter_browser_tools`` reads it (plan 11.2 gate 2)
    #: and ``_browser_section`` passes it on.
    #:
    #: OPTIONAL AND DEFAULTED, deliberately: every existing caller — the chat
    #: page, the phone lane, `/agents`, an older packaged dashboard talking to a
    #: newer daemon — keeps today's behaviour byte for byte. Absent, the turn is
    #: treated as a pane-LESS surface where gate 2 does not apply and the global
    #: gate still does. It is never a permission by itself: an unknown or
    #: forged id resolves to no pane, and no gate anywhere WIDENS on it.
    pane_id: str = ""
    #: A CALLER-CHOSEN name for this streaming turn (v1.241.0), so it can be
    #: stopped from somewhere other than the connection running it:
    #: ``POST /chat/turns/{turn_id}/stop``.
    #:
    #: THE SILENT FAILURE THIS PREVENTS: a Stop button that does nothing.
    #: Stopping a turn was CONNECTION-BOUND — drop the HTTP response and
    #: Starlette cancels the generator — which is unavailable to any caller
    #: that has no connection to drop (a browser side panel asks the daemon to
    #: run the turn; docs/BROWSER-SIDEBAR-PLAN.md §4).
    #:
    #: OPTIONAL AND DEFAULTED, deliberately, exactly like ``pane_id``: absent,
    #: NOTHING registers and the turn behaves byte for byte as it did before —
    #: the dashboard's existing stop-by-disconnect is untouched. The daemon
    #: never mints one, because an id the caller did not choose has nobody to
    #: use it. It is not a credential and grants nothing: the stop route takes
    #: the ordinary install bearer like every other ``/chat/*`` route, and an
    #: unknown or finished id is a 404, never a silent success.
    turn_id: str | None = None
    # Calm UI redesign S3: the dashboard's device id (localStorage
    # ``ij_device_id``) so a per-device setting changed from chat lands on
    # the device that asked.
    device_id: str | None = None
    #: v1.263.0: the reasoning level the user picked for this turn — "low" /
    #: "medium" / "high", or "" for the model's own default. Applied only when
    #: the serving model offers one (``providers.reasoning``); the route
    #: object reports what was applied.
    reasoning: str = ""
    #: v1.312.0: the tools the user allowed "for this conversation" on an
    #: approval card — the page keeps them in the thread setup and sends them
    #: on every turn. A GRANT, never an arming: a name here is honoured for
    #: THIS turn only when the turn armed or ask-armed it by some other path
    #: (``chat_turn._conversation_grants``), so it skips the card and nothing
    #: more. Uncapped on purpose — the 6-tool limit is about what the model is
    #: SHOWN, and a grant shows the model nothing. Before this field the only
    #: way to keep that answer was to arm the tool, which did nothing at all
    #: once six tools were already in the composer.
    granted_tools: list[str] = []
    #: v1.324.0: resources the user attached from their apps ("@" → "From
    #: your apps"), at most 8. BOTH lanes read them (off the loop, ≤15 s
    #: each), scan them and inject them at the attachments seam; the done
    #: frame / POST response carry ``resources: [{pack, uri, ok, note}]``.
    resources: list[ChatResourceRef] = Field(default_factory=list, max_length=8)
    #: v1.324.0: this client renders the apps' question/model-request cards.
    #: Only then may a pack ask during the turn; every other caller (a Build
    #: pane, the browser sidebar, an older page) gets an instant decline.
    mcp_cards: bool = False
    #: v1.325.0: the dashboard page the user asked about ("Ask Jarvis about
    #: this page"). BOTH lanes inject it for THIS turn only, at the
    #: attachments seam, scanned and fenced as untrusted data; empty or
    #: whitespace text injects nothing. No receipt field.
    page_context: PageContext | None = None
    #: v1.400.9: the element the user pointed at in the browser sidebar
    #: ("Point at it"). BOTH lanes inject it for THIS turn only, at the
    #: attachments seam (the page context's helper), scanned and fenced as
    #: untrusted data. The browser sidebar sends it, and (next leaps 38-c)
    #: Chat beside's Point, with ``dashboard: true``. No receipt field.
    pointed: PointedElement | None = None
    #: v1.468.0: what the user has in front of them in Excel, sent only while
    #: they switched "use Excel in this chat" on (names only). BOTH lanes arm
    #: the look at the open workbook and say the names as data. No receipt.
    excel_now: ExcelNow | None = None
    #: Idea 32-a: what the user has in front of them in Word, sent only while
    #: they switched "Use it in this chat" on (names only). BOTH lanes arm the
    #: look at the open document and say its name as data. No receipt.
    office_now: OfficeNow | None = None
    #: Next leaps 34-a: the part of a document the user selected on the
    #: canvas beside the chat. BOTH lanes read it from the file and say it as
    #: data, and arm the change that touches only that part. No receipt.
    canvas: CanvasSelection | None = None
    #: v1.326.0: saved chats the user pointed to with "@" (thread ids). BOTH
    #: lanes read at most 3 of them (``chat_refs.read_thread_refs``) at the
    #: attachments seam as fenced reference material; extras, unknown ids and
    #: the current chat are left out and REPORTED, never a 422. Cleaned here
    #: (stripped, cut to 80 chars, blanks and duplicates dropped); the list
    #: bound only keeps a request small. The done frame / POST response carry
    #: ``thread_refs: [{id, title, chars, ok, note}]`` ALWAYS.
    thread_refs: list[str] = Field(default_factory=list, max_length=20)
    #: v1.326.0: the id of the saved chat this message is sent FROM ("" = a
    #: chat not saved yet). Read only to keep that chat out of
    #: ``thread_refs``; it grants and grounds nothing.
    thread_id: str = ""
    #: v1.332.0 LOCAL ONLY: nothing in this turn may reach a model off the
    #: user's own network (``providers/egress``). The turn is local only when
    #: this is true OR the saved chat ``thread_id`` names says so — a client
    #: that leaves it out cannot switch a saved local-only chat off.
    local_only: bool = False
    #: v1.332.0: the ONE cloud provider the user said yes to for THIS message
    #: ("" = none). Honoured only when it equals the turn's chosen provider
    #: and only for this turn; never remembered.
    allow_cloud_once: str = ""
    #: v1.424.0 (D6): the Iron-Proxy account the user chose for this chat in
    #: the model menu ("" = none: Iron-Proxy's normal pick, exactly as
    #: before). BOTH lanes pin every lease of the turn to it
    #: (``iron_proxy.pin.AccountPin`` — that account or a plain refusal,
    #: never the next one) after ``iron_proxy.choice.check`` admits it: one
    #: Iron-Proxy lists, turned on, of the vendor the turn's model runs on —
    #: anything else is a 409 in words before the turn starts. The route
    #: object then ends with ``account: {id, name}``.
    account: str = ""
    #: Next leaps 04-b: the open item the owner pressed "Continue" on (its id,
    #: ``open_<12 hex>``; "" = none). Read ONLY in the shared grounding
    #: gather (``chat_turn._gather_grounding``, the work hop), so both lanes
    #: get it from one place: the work block tells that item, marked as the
    #: one the owner picked, wherever it is on the folder's list. An id that
    #: is not an open item of the turn's own folder marks nothing. It grants
    #: and arms nothing.
    pick_up_item: str = ""
    #: Next leaps 04-d: the earlier piece of work the card's Compare named
    #: (a work record id, ``<kind>:<ref>``; "" = none). Read ONLY in the
    #: shared grounding gather (the work hop), so both lanes get it from one
    #: place: the work block tells that piece's line and current recap when
    #: it is in the turn's own folder or the turn's own confirmed client's
    #: alone, and says it cannot be told otherwise. It grants and arms
    #: nothing.
    compare_with: str = ""

    @field_validator("compare_with", mode="before")
    @classmethod
    def _compare_with_text(cls, v: Any) -> Any:
        text = "" if v is None else str(v).strip()
        return text if re.fullmatch(r"(?:chat|code|tool_code|run|outside|handed):[^\s]{1,200}",
                                    text) else ""

    @field_validator("account", mode="before")
    @classmethod
    def _account_text(cls, v: Any) -> Any:
        return "" if v is None else " ".join(str(v).split())[:120]

    @field_validator("pick_up_item", mode="before")
    @classmethod
    def _pick_up_item_text(cls, v: Any) -> Any:
        text = "" if v is None else str(v).strip()
        return text if re.fullmatch(r"open_[0-9a-f]{12}", text) else ""

    @field_validator("allow_cloud_once", mode="before")
    @classmethod
    def _allow_once_text(cls, v: Any) -> Any:
        return "" if v is None else " ".join(str(v).split())[:80]

    @field_validator("thread_refs", mode="before")
    @classmethod
    def _clean_thread_refs(cls, v: Any) -> Any:
        if v is None:
            return []
        if not isinstance(v, (list, tuple)):
            return v  # pydantic answers the wrong type
        return [x for x in v if isinstance(x, str)]

    @field_validator("thread_refs")
    @classmethod
    def _dedupe_thread_refs(cls, v: list[str]) -> list[str]:
        from .chat_refs import clean_ids

        return clean_ids(v)

    @field_validator("thread_id", mode="before")
    @classmethod
    def _thread_id_text(cls, v: Any) -> Any:
        return "" if v is None else str(v).strip()[:80]


class ChatCompactBody(BaseModel):
    """Compact this conversation NOW because the user chose to (v1.153.0).

    The same message list a turn would post. The daemon covers everything but
    the most recent ``KEEP_RECENT`` messages, has a model write a structured
    summary, verifies every checkable claim against the transcript and the
    execution ledger, and caches the result against a hash of exactly what it
    covers — so the next ordinary turn picks it up with no further calls and no
    thread id needed.

    This is the 70% path. Past the auto threshold the same thing happens inside
    the turn without asking, because by then there is no headroom left to ask in.
    """

    messages: list[ChatMessageBody]
    provider: str = ""
    model: str = ""
    #: v1.332.0: compact a LOCAL-ONLY chat under its scope (``ChatBody.
    #: local_only``'s rule: this OR the saved chat ``thread_id`` says so).
    local_only: bool = False
    thread_id: str = ""
    #: v1.424.0 (review): the Iron-Proxy account the chat runs on
    #: (``ChatBody.account``; "" = none): the summary is written on that
    #: account, or refused in words (409) — never on another login.
    account: str = ""

    @field_validator("account", mode="before")
    @classmethod
    def _account_text(cls, v: Any) -> Any:
        return "" if v is None else " ".join(str(v).split())[:120]


class ChatRememberBody(BaseModel):
    """Commit a saved chat thread to long-term memory. ``mode`` distill = a
    faithful one-shot LLM distillation of what is worth remembering (falls
    back to a verbatim excerpt when no real model is connected — never a
    fabricated summary); full = the verbatim transcript. ``source`` targets a
    registered LTM store ("" = the default brain)."""

    mode: str = "distill"  # distill | full
    source: str = ""  # LTM source name ("" = default brain)
    provider: str = ""  # distill-mode LLM override ("" = default)
    model: str = ""
    #: v1.332.0: the chat is local only (OR its saved setup says so).
    local_only: bool = False


class ChatCrystallizeBody(BaseModel):
    """Turn a saved chat thread into a reusable workflow DRAFT (v1.120.0).

    The one-shot model generalizes what actually happened in the conversation
    into 2-6 ordered steps. Nothing is saved — the client renders the draft as
    a card and the user decides (suggest-don't-act)."""

    provider: str = ""  # one-shot LLM override ("" = default)
    model: str = ""
    #: v1.332.0: the chat is local only (OR its saved setup says so).
    local_only: bool = False


class DocumentOpenBody(BaseModel):
    """Open a document with its OS-associated app (preview panel's button)."""

    path: str


class ExcelGotoBody(BaseModel):
    """Show one cell of a workbook that is open in Excel (v1.467.0)."""

    workbook: str = ""
    sheet: str = ""
    cell: str = ""


class ChatShareBody(BaseModel):
    """Render a saved chat thread for sharing. ``mode`` full = the verbatim
    transcript; compact = a faithful one-shot LLM digest. Read-only — the
    daemon returns text; nothing leaves the machine unless the user does it."""

    mode: str = "full"  # full | compact
    format: str = "markdown"  # markdown | html (self-contained page)
    provider: str = ""  # compact-mode LLM override ("" = default)
    model: str = ""
    #: v1.332.0: the chat is local only (OR its saved setup says so).
    local_only: bool = False


class ChatArchiveBody(BaseModel):
    """``POST /chat/threads/{id}/archive`` (v1.328.0). ``stop`` = stop what
    the chat is running first (the same stop the Stop button sends), then
    archive. Without it, a chat with work in flight answers 409 and lists
    what is running, so the user decides."""

    stop: bool = False


class ProjectCreate(BaseModel):
    """A context-spine project: brief + activity shared across all surfaces."""

    name: str
    brief: str = ""
    root: str = ""


class ProjectPatch(BaseModel):
    name: str | None = None
    brief: str | None = None
    root: str | None = None
    status: str | None = None  # active | archived
    instructions: str | None = None  # per-project custom instructions
    default_provider: str | None = None  # per-project default model halves
    default_model: str | None = None
    #: LTM source names this project reads from (v1.110.0). [] = every base,
    #: which is the default; naming bases NARROWS recall to them.
    memory_sources: list[str] | None = None
    #: The project's Brain Profile (v1.406.0): "" = follow the app's choice,
    #: "off" = no primary brain here, else a profile id (checked to exist).
    brain_profile: str | None = None


class ProjectKnowledgeBody(BaseModel):
    """Add a knowledge item to a project: a pasted note (``text``), or a file
    (``content_b64`` — extracted to text server-side). ``name`` labels it."""

    name: str = ""
    text: str = ""
    content_b64: str = ""
    filename: str = ""


class ContinueBody(BaseModel):
    message: str
    wait: bool = True
    # GRANTS RIDE THE CONTINUE TOO (v1.232.0, audit A6). The chat page sends
    # its armed set on the opener only; a tool granted on a card AFTER the
    # opener ("Allow for this conversation") reached no later turn, and this
    # body could not even carry it. UNIONED with the stored grant — a
    # continue can widen what run 1 was allowed, never narrow it.
    allow_tools: list[str] = []
    # The posture for the follow-up run (v1.232.0, audit A7); "" = inherit
    # the parent's. Same vocabulary and the same yolo rule as SessionCreate.
    approval_mode: str = ""
    # A RESUME, not a follow-up (v1.309.0): ``message`` is the app's own
    # "pick up where you left off" (the bell's / the mission screen's
    # Continue after a restart), so a mission's continuation keeps the
    # PARENT's display objective instead of listing that instruction as
    # what the user asked for. False = the user's own words (contract 3).
    resume: bool = False
    # Same contract as SessionCreate.prior_tool_results (v1.344.0): the chat
    # page sends the escalating turn's tool outcomes on a follow-up too.
    prior_tool_results: list[PriorToolResult] | None = None
    # Same contract as SessionCreate.chat_thread_id (v1.345.0): a follow-up
    # carries ITS OWN chat, never the parent's.
    chat_thread_id: str = ""
    # Same contract as SessionCreate.handed_from_turn (v1.529.0): a chat
    # hand-off that continues the chat's earlier run names its turn too, so
    # two windows start one follow-up, not two.
    handed_from_turn: str = ""

    @field_validator("prior_tool_results")
    @classmethod
    def _validate_prior_tool_results(cls, v: Any) -> list[PriorToolResult] | None:
        return _clean_prior_tool_results(v)

    @field_validator("handed_from_turn", mode="before")
    @classmethod
    def _handed_from_turn_text(cls, v: Any) -> str:
        from ..agents.hand_off_guard import clean_turn

        return clean_turn(v)


class UploadBody(BaseModel):
    filename: str
    content_b64: str


class WorkfolderBody(BaseModel):
    """``POST /documents/workfolder`` (v1.244.0) — a no-project conversation's
    own visible folder. ``files`` are paths ``/documents/upload`` returned;
    ``title`` names a NEW folder; ``prefer`` is the folder the chat is already
    pointed at (kept when the app can work in it); ``into`` is a folder this
    route made earlier for the same conversation (later attachments join it)."""

    files: list[str] = []
    title: str = ""
    prefer: str = ""
    into: str = ""


class FolderCheckBody(BaseModel):
    """``POST /documents/folder-check`` (v1.443.0) — may the chat work in the
    folder the user just picked? ``path`` is that folder, as picked."""

    path: str = Field(default="", max_length=4096)


class BatchFolderBody(BaseModel):
    """``POST /documents/batch/preview`` and ``/documents/batch`` (v1.251.0,
    C-04) — "a folder of documents becomes one summary sheet".

    ``folder`` is the folder the conversation is pointed at (absolute).
    ``instructions`` is what the sheet should cover. ``output`` is the
    deliverable format the batch tool accepts (``xlsx`` | ``docx`` | ``both``).
    ``max_files`` bounds the run; the preview reports the same bound so the
    card can state the cap BEFORE the user spends anything.

    ``workspace_dir`` is where the deliverables land — the conversation's own
    folder (v1.244.0), so the sheet appears beside the documents it summarises
    instead of in a hidden scratch dir. Empty falls back to the folder itself.

    ``session_id`` tags the progress events so the page can tell THIS
    conversation's batch from any other.
    """

    folder: str = ""
    instructions: str = ""
    output: str = "both"
    max_files: int = 25
    workspace_dir: str = ""
    session_id: str = "chat"
    #: v1.332.0: the batch runs for a LOCAL-ONLY chat (this, OR the saved chat
    #: ``thread_id`` names says so): every per-document model call stays on
    #: this network, and a run that could only go off it is refused (409).
    local_only: bool = False
    thread_id: str = ""


class SettingsBody(BaseModel):
    values: dict[str, Any]


class ProfileBody(BaseModel):
    """PUT /profile — a PARTIAL update of the user profile (v1.144.0).

    Same ``{"values": {...}}`` envelope as SettingsBody on purpose: both are
    "write some of the user's preferences", and one shape means the dashboard's
    save helpers, the error handling, and the mental model are shared. Keys the
    store doesn't know are ignored rather than 400ing, so an older client can
    never blank a field a newer one added (see ``profile.store.save``)."""

    values: dict[str, Any]


class ProfileAccessibilityBody(BaseModel):
    """POST /profile/accessibility — turn a mode on (``""`` turns it off)."""

    mode: str = ""


class WritingSampleBody(BaseModel):
    """POST /profile/samples — one piece of the user's own writing (v1.145.0).

    Either ``text`` (pasted) or ``content_b64`` + ``filename`` (a document,
    converted through the same ``document_to_markdown`` path /ltm/ingest-document
    uses — one converter, not two)."""

    label: str = ""
    text: str = ""
    filename: str = ""
    content_b64: str = ""


class TranscribeBody(BaseModel):
    """Server-side dictation fallback (the packaged desktop app has no Web
    Speech engine): a short audio clip, base64-encoded — same wire pattern as
    UploadBody (JSON body, no multipart dependency)."""

    audio_b64: str
    mime: str = "audio/webm"
    language: str = ""  # optional ISO-639-1 hint, e.g. "en"


class RepairBody(BaseModel):
    #: db_integrity | db_vacuum | prune_events | backup_now | clear_media |
    #: purge_trash | recheck  (clear_media/purge_trash: v1.256.0, R-01)
    action: str
    older_than_days: int = 30


class RestoreBody(BaseModel):
    """``POST /maintenance/restore`` (v1.229.0): the archive's file NAME as
    listed by ``GET /maintenance/backups`` — never a path."""

    name: str


#: Whitelist of config keys the Settings UI may read/write. Since the calm UI
#: redesign (S1/S2) it is GENERATED from the one settings schema
#: (``iron_jarvis.settings.schema``) — the hand-kept list it replaces drifted
#: (``comm_trust`` was rendered by the page and missing here until v1.320.2).
from ..settings.schema import daemon_keys as _daemon_keys  # noqa: E402

_SETTINGS_KEYS = _daemon_keys()


class ConnectionKeyBody(BaseModel):
    key: str


class CreativePublishBody(BaseModel):
    """Publish media to Pixio's public CDN → a permanent public url.

    Exactly one source: a gallery ``name`` (artifact), a local ``path``, or a
    remote ``url`` to mirror. ``endpoint``: 'media' (any media, default) or
    'images' (images only)."""

    name: str = ""
    version: int | None = None
    path: str = ""
    url: str = ""
    endpoint: str = "media"


class CreativeTranscodeBody(BaseModel):
    """Re-encode a video to a universally-playable MP4 (H.264 / yuv420p /
    +faststart). Exactly one source: a gallery ``name`` or a local ``path``."""

    name: str = ""
    version: int | None = None
    path: str = ""


class CreativeIntakeBody(BaseModel):
    """Ask for clarifying questions to sharpen a generation brief. The model
    proposes a few targeted questions (duration, style, aspect, …) with quick
    options, given the brief + chosen skill/model."""

    brief: str = ""
    skill: str = ""
    provider: str = ""
    model: str = ""


class CreativeUploadBody(BaseModel):
    """Add a media file to the Creative gallery (same b64-JSON wire pattern as
    UploadBody — no multipart dependency). ``publish=True`` also pushes it to
    Pixio's CDN and returns the permanent public url."""

    filename: str
    content_b64: str
    publish: bool = False
    #: v1.200.0: scope the saved artifact to a project (Media view). Optional —
    #: the Studio has no project picker yet, so callers may omit it.
    project_id: str | None = None


#: File deliverables the project-task composer may request — each maps to a
#: write_document suffix (markdown structure becomes REAL structure in
#: docx/pdf/pptx/html; list-of-rows becomes real cells in xlsx/csv).
PROJECT_TASK_OUTPUTS = ("chat", "md", "txt", "docx", "xlsx", "pptx", "pdf", "csv", "html")


class ProjectTaskBody(BaseModel):
    """Run a plain-text task INSIDE a project's folder, with a chosen
    deliverable: an in-chat answer (the session summary) or a real file
    (Excel/Word/Markdown/PDF/…) written into the folder."""

    text: str
    output: str = "chat"  # one of PROJECT_TASK_OUTPUTS
    filename: str = ""  # optional file stem; defaults to a slug of the task
    # Bundled tool grant (perm_keys) the user approved for this task after the
    # /task/plan step — these run without per-call prompts.
    allow_tools: list[str] = []
    # v1.174.0: the per-session step budget (Contract 4). The measured failure
    # was posted through THIS surface, so a budget that only POST /sessions
    # could set would never have reached it. None = config.max_agent_steps.
    max_steps: int | None = None
    # v1.296.0: name WHO does it and the task becomes an ASSIGNMENT — a
    # durable job queued for that agent, run by the dispatcher when the
    # agent is free — instead of a session started right now. Empty keeps
    # today's behaviour byte-for-byte. A builtin type or an existing custom
    # agent's name (bare or ``custom:<name>``); anything else is a 422.
    assignee: str = ""

    @field_validator("max_steps", mode="before")
    @classmethod
    def _v_max_steps(cls, v: Any) -> int | None:
        return _clean_max_steps(v)


#: The ONLY keys an assignment's payload may carry (v1.296.0). They are the
#: session-creation knobs the dispatcher forwards verbatim; anything else is a
#: typo or a smuggled setting, and is refused by name rather than ignored.
ASSIGNMENT_PAYLOAD_KEYS = ("allow_tools", "workspace_root", "max_steps", "provider", "model")
ASSIGNMENT_PRIORITY_MIN = -10
ASSIGNMENT_PRIORITY_MAX = 10


class AssignmentCreate(BaseModel):
    """Give an agent a job and let the job wait for it (v1.296.0).

    ``assignee`` is a builtin agent type or an existing custom agent's name;
    ``task`` is the plain-text ask. ``priority`` orders a queue (-10..10,
    higher first; outside is a 422, never clamped — a job posted at 99 that
    quietly runs at 10 was ordered by a number nobody set).
    ``idempotency_key`` lets a caller re-post the same job safely: the store
    coalesces it onto the queued row. ``payload`` carries only the session
    knobs in ``ASSIGNMENT_PAYLOAD_KEYS``."""

    assignee: str
    task: str
    project_id: str = ""
    reason: str = ""
    priority: int = 0
    idempotency_key: str = ""
    payload: dict[str, Any] = {}
    #: Next leaps 42-b: where it may run: "here" (this PC, the default),
    #: "any" (any of my computers) or a paired computer's name (this PC or
    #: that computer). Resolved to a pairing by the route.
    where: str = ""

    @field_validator("where")
    @classmethod
    def _v_where(cls, v: str) -> str:
        return " ".join(str(v or "").split())[:80]

    @field_validator("assignee")
    @classmethod
    def _v_assignee(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("assignee is required — a builtin agent type or a custom agent's name")
        return v

    @field_validator("task")
    @classmethod
    def _v_task(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("task is required — say what the agent should do")
        return v

    @field_validator("priority", mode="before")
    @classmethod
    def _v_priority(cls, v: Any) -> int:
        if v is None:
            return 0
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError(
                f"priority must be a whole number between {ASSIGNMENT_PRIORITY_MIN} "
                f"and {ASSIGNMENT_PRIORITY_MAX}"
            )
        if v < ASSIGNMENT_PRIORITY_MIN or v > ASSIGNMENT_PRIORITY_MAX:
            raise ValueError(
                f"priority must be between {ASSIGNMENT_PRIORITY_MIN} and "
                f"{ASSIGNMENT_PRIORITY_MAX} (higher runs first); got {v}"
            )
        return v

    @field_validator("payload", mode="before")
    @classmethod
    def _v_payload(cls, v: Any) -> dict[str, Any]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError(
                "payload must be an object with only "
                + ", ".join(ASSIGNMENT_PAYLOAD_KEYS)
            )
        stray = [k for k in v if k not in ASSIGNMENT_PAYLOAD_KEYS]
        if stray:
            raise ValueError(
                f"payload does not accept {', '.join(repr(k) for k in stray)} — "
                f"only {', '.join(ASSIGNMENT_PAYLOAD_KEYS)}"
            )
        out: dict[str, Any] = {}
        if "allow_tools" in v:
            tools = v["allow_tools"]
            if tools is None:
                tools = []
            if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
                raise ValueError("payload.allow_tools must be a list of tool names")
            out["allow_tools"] = [t.strip() for t in tools if t.strip()]
        if "workspace_root" in v:
            root = v["workspace_root"]
            if root is not None and not isinstance(root, str):
                raise ValueError("payload.workspace_root must be a folder path")
            out["workspace_root"] = (root or "").strip()
        if "max_steps" in v:
            out["max_steps"] = _clean_max_steps(v["max_steps"])
        for key in ("provider", "model"):
            if key in v:
                val = v[key]
                if val is not None and not isinstance(val, str):
                    raise ValueError(f"payload.{key} must be a name")
                out[key] = (val or "").strip()
        return out


class ToolPlanBody(BaseModel):
    """Ask the model which tools a plain-text task will likely need, so the UI
    can request permission for the whole bundle at once."""

    text: str


class StudioStartBody(BaseModel):
    """Start a Creative Studio session: open a managed terminal in ``cwd``
    (it shows up on the Build page like any other) and launch the chosen AI
    CLI in it. ``autopilot`` adds the CLI's run-without-prompts flag."""

    cli: str  # an id from GET /terminals/ai-clis (must be installed)
    cwd: str  # absolute destination folder — generations save here
    skill: str = ""  # preferred skill name ("" = let the agent pick)
    autopilot: bool = True


class StudioSayBody(BaseModel):
    """Type one chat-style message into a studio terminal. The FIRST message
    is wrapped with the working brief (skill, save-here, run-to-completion)."""

    text: str
    first: bool = False
    skill: str = ""
    save_dir: str = ""


class CreativeIngestBody(BaseModel):
    """Copy a LOCAL media file (e.g. a Studio generation on disk) into the
    durable gallery (artifact store)."""

    path: str
    #: v1.200.0: scope the saved artifact to a project (Media view). Optional —
    #: the Studio has no project picker yet, so callers may omit it.
    project_id: str | None = None


class FsMkdirBody(BaseModel):
    """Create a folder (e.g. a new subfolder for a generation batch)."""

    path: str


class GraphNodeDeleteBody(BaseModel):
    """Delete one memory-graph node by its composite id (POST body, not a URL
    segment — wm keys legally contain ':' and '/' and URL-escaping those is a
    bug farm)."""

    id: str


class GraphLinkBody(BaseModel):
    """Connect or disconnect two memory-graph nodes (opaque node ids)."""

    a: str
    b: str


class OAuthCompleteBody(BaseModel):
    """Manual-code OAuth completion: the pasted code may embed state (code#state)."""

    code: str
    state: str = ""


class SkillCreate(BaseModel):
    """Author a new user skill from the dashboard."""

    name: str
    description: str = ""
    instructions: str


class ChannelCreate(BaseModel):
    """Add a comm channel. ``config`` carries every field (secret + non-secret);
    the server routes ``secret`` fields to the vault by name."""

    name: str
    type: str
    config: dict[str, Any] = {}


class CommThreadSendBody(BaseModel):
    """Desktop reply fan-out (v1.136.0): one user message into a daemon-owned
    comm thread — runs the same chat turn and ALSO sends the reply out the
    thread's bound destination (the phone)."""

    text: str


class IntegrationCreate(BaseModel):
    """Add a custom REST integration (its key stored in the vault).

    v1.455.0 (Wave H item 31): ``auth_kind`` bearer (default) | header |
    basic; ``auth_header`` the header the key goes in, ``auth_user`` the
    basic sign-in's username. ``auth_token`` is still the KEY (the password
    for basic), written only to the vault."""

    name: str
    base_url: str
    description: str = ""
    auth_token: str = ""
    auth_kind: str = "bearer"
    auth_header: str = ""
    auth_user: str = ""


class TerminalAIBody(BaseModel):
    """Per-terminal AI assist: a question + an optional per-PANE model choice.

    ``skill``: "" = AUTO (search the skill library for the best match to the
    prompt and inject it), "none" = no skill injection, anything else = force
    that exact skill by name. Injection is PROMPT-side, so every provider
    (Claude, OpenAI, Grok, Ollama, custom) can use every discovered skill.
    """

    prompt: str
    provider: str = ""
    model: str = ""
    skill: str = ""
    #: Other terminal ids whose recent output to INCLUDE as context — share
    #: what's happening in one terminal with another (and with whatever model
    #: THIS pane uses). Bounded server-side (max 3 terminals, ~4KB each).
    include_terminals: list[str] = []


class ComputerUseEnable(BaseModel):
    enabled: bool = False
    domain_allowlist: list[str] | None = None
    action_allowlist: list[str] | None = None


class TerminalCreate(BaseModel):
    cwd: str | None = None
    shell: str | None = None
    cols: int = 80
    rows: int = 24

    @field_validator("cols", mode="before")
    @classmethod
    def _default_cols(cls, v: Any) -> Any:
        return 80 if v is None else v

    @field_validator("rows", mode="before")
    @classmethod
    def _default_rows(cls, v: Any) -> Any:
        return 24 if v is None else v
    #: v1.217.0 additive. `name` is the pane's human handle (agents address
    #: panes by it); `agent_cli` is what the caller is about to start in it,
    #: which beats sniffing the scrollback for the same answer. Both optional
    #: — an ordinary hand-opened terminal carries neither.
    name: str | None = None
    agent_cli: str | None = None
    #: v1.238.0 additive — what this pane is allowed to do (plan 4.2, D20):
    #: `files`, `shell`, `browser`, `extensions`, `memory`. Typed `Any` rather
    #: than `bool` on purpose: the server normalises through ONE fail-closed
    #: reader (`terminals.session.normalise_pane_capabilities`), and pydantic
    #: coercing some strings to True while 422-ing others would put a second,
    #: looser opinion in front of it. Absent means no capabilities.
    capabilities: dict[str, Any] | None = None
    #: The launch recipe to prepare before the shell starts (plan 13.3), named
    #: by `cli_id`. When set, the pane is spawned with a capability token in its
    #: environment. Absent = today's behaviour exactly: no recipe, no token.
    recipe: str | None = None
    #: v1.302.0 additive — which subscription account each vendor CLI in this
    #: pane runs as: Iron-Proxy provider (`anthropic` / `openai` / `xai`) ->
    #: `"<profile id>"` or `"default"` (this PC's own login). A provider not
    #: named gets Iron-Proxy's first free account while Iron-Proxy is on, and
    #: nothing at all while it is off (`terminals.pane_accounts`). An account
    #: that cannot be used is a 409 sentence and no pane. Fixed for the pane's
    #: life — not in TerminalUpdate.
    accounts: dict[str, str | None] | None = None


class TerminalLaunch(BaseModel):
    """`POST /terminals/launch` (v1.302.0): a NEW pane on an account, with a
    catalog CLI started in it (typed + Enter — the click is the consent).

    `cli` is a Launch-catalog id (`terminals.ai_clis.AI_CLIS`); `account` is
    the profile id (or `"default"`) for THAT CLI's provider (claude ->
    anthropic, codex -> openai, grok -> xai) — a CLI with no account provider
    takes none. `cwd` defaults to the `near` pane's folder; `name` to
    "<CLI label> · <account title>"."""

    cli: str
    account: str | None = None
    cwd: str | None = None
    name: str | None = None
    near: str | None = None
    cols: int = 100
    rows: int = 30

    @field_validator("cols", mode="before")
    @classmethod
    def _default_launch_cols(cls, v: Any) -> Any:
        return 100 if v is None else v

    @field_validator("rows", mode="before")
    @classmethod
    def _default_launch_rows(cls, v: Any) -> Any:
        return 30 if v is None else v


class TerminalUpdate(BaseModel):
    """A PARTIAL update to a live pane (v1.217.0).

    Partial, not a re-POST of the create body: `None` means "leave it", so a
    rename cannot drop the pane's `agent_cli` and recording a launch cannot
    wipe the name the user typed. The remote-agent registry learned this the
    expensive way — a re-post there silently destroyed a credential — and the
    same shape of bug here would quietly un-name the pane an agent is
    addressing. To CLEAR a field, send an empty string.
    """

    name: str | None = None
    agent_cli: str | None = None
    #: v1.245.0: the CLI that was running here before the daemon restarted —
    #: the pane's Resume offer. Send "" to dismiss it (clicking Resume records
    #: the CLI in `agent_cli` and clears this in the same PATCH).
    resume_cli: str | None = None
    #: Claude Code conversation UUID minted when launching Claude Code in an
    #: existing pane (`--session-id <uuid>`) so handoff/Continue can find it.
    claude_session_id: str | None = None
    #: v1.238.0. PARTIAL twice over: omitting the field keeps every capability,
    #: and a mapping that names only some of the five keeps the rest. The
    #: Capabilities popover toggles one box at a time, so a whole-mapping
    #: replacement here would clear four capabilities the user never touched.
    capabilities: dict[str, Any] | None = None


class CodeArtifactSave(BaseModel):
    """Hand-saving a script into the Code Lab (v1.95.0)."""

    name: str = "untitled"
    language: str = "python"
    source: str
    description: str = ""
    project_id: str | None = None


class CodeArtifactRun(BaseModel):
    """Optional overrides for a re-run. ``timeout_s`` is clamped to the same
    ceiling run_code enforces (300s) inside execute_script."""

    timeout_s: int | None = None


class MemoryImportPreviewBody(BaseModel):
    """Turn a pasted memory dump OR an uploaded export file into CANDIDATE
    memories (v1.123.0). Nothing is saved — the commit route does that."""

    text: str = ""  # pasted "everything you remember about me" reply
    path: str = ""  # server path of an uploaded export (zip/json/txt)
    provider: str = ""  # chatgpt | claude | gemini | grok | other (label only)
    llm_provider: str = ""  # distillation override ("" = default)
    model: str = ""


class MemoryImportEntry(BaseModel):
    """One reviewed candidate with the structure the categorized export
    prompt preserves (v1.129.0): its category and original date."""

    text: str
    category: str = ""  # Instructions | Identity | Career | Projects | Preferences | ""
    date: str = ""  # YYYY-MM-DD from the source model, "" when unknown


class MemoryImportCommitBody(BaseModel):
    """Commit reviewed candidates into a provenance-tagged memory base.
    ``entries`` carries category+date (v1.129.0); plain ``items`` still
    works for uncategorized imports."""

    items: list[str] = []
    entries: list[MemoryImportEntry] = []
    provider: str = "other"


class DesktopIncidentBody(BaseModel):
    """One desktop-shell incident (v1.130.0): the Electron renderer watchdog
    reports freezes / renderer crashes / GPU-process deaths here so they land
    in the same event log as everything else instead of vanishing."""

    kind: str
    detail: str = ""


class SystemIdleBody(BaseModel):
    """17-c: the desktop app's word on how long the PC has had no keyboard or
    mouse input (``powerMonitor.getSystemIdleTime()``, seconds), sent every
    5 minutes while a missed night's review waits for the PC to be idle.
    Kept in memory only (``improve/night_review.note_pc_idle``)."""

    seconds: float = 0.0


class MemoryWrite(BaseModel):
    """Body of the (single) POST /memory. ``layer`` defaults to "user" — the
    layer that endpoint has always actually written to; this model once
    defaulted to "project" but sat behind a duplicate registration and never
    served a request, so "project" was never the live behavior."""

    layer: str = "user"  # whatever layers MemoryLayers accepts
    key: str
    text: str
    scope_id: str | None = None


class WorkflowRunBody(BaseModel):
    toml: str | None = None
    name: str | None = None
    #: v1.170.0 — ``name`` ALONE (steps omitted) runs the SAVED def: the server
    #: resolves stored steps + the project pin via ``WorkflowStore.load_def``
    #: (404 when unknown). ``name`` + ``steps`` keeps its ad-hoc meaning.
    steps: list[dict] | None = None
    #: Explicit project pin for THIS run. None inherits the saved def's pin
    #: (matched by name); "" forces an unpinned run.
    project_id: str | None = None
    #: v1.170.0 — run inputs: each becomes a pre-seeded ``completed`` output
    #: under its name (kind "input"), so ``{{name}}`` templating just works.
    #: None (the default) keeps the legacy call byte-identical.
    inputs: dict[str, str] | None = None


class WorkflowPatchBody(BaseModel):
    """Rename / re-describe a saved workflow (v1.170.0) WITHOUT re-posting its
    steps. ``None`` leaves a field alone (the PATCH convention every other
    editor here follows); ``new_name`` moves the def AND its project-pin row
    — 409 when the target name is already taken."""

    new_name: str | None = None
    description: str | None = None


class WorkflowAnswerBody(BaseModel):
    """Answer a parked (waiting) run's ask-step question (v1.121.0)."""

    answer: str


class WorkflowSaveBody(BaseModel):
    name: str
    steps: list[dict] = []
    description: str = ""
    #: Explicit project pin. None PRESERVES an existing pin (a UI that doesn't
    #: know about pins must not silently unpin on re-save); "" unpins.
    project_id: str | None = None


class WorkflowGenerateBody(BaseModel):
    """Build/refine a workflow from a natural-language description via an agent."""

    description: str
    name: str = ""
    current: list[dict] = []  # existing steps to refine (optional)
    provider: str = ""
    model: str = ""


class TerminalWorkflowBody(BaseModel):
    """Turn a terminal session's transcript into a repeatable workflow."""

    note: str = ""  # optional hint: "what this session was doing"
    provider: str = ""
    model: str = ""


class FeedbackBody(BaseModel):
    rating: str = "up"  # up | down | neutral
    comment: str = ""


class ChatFeedbackBody(BaseModel):
    """v1.320.0: a 👍 / 👎 on a chat reply (chat turns have no session row)."""

    rating: str = "up"  # up | down
    comment: str = ""
    thread_id: str = ""


class DocWriteBody(BaseModel):
    path: str
    content: str
    kind: str | None = None


class SaveCopyBody(BaseModel):
    """Copy a produced document out of the confined workspace to a real folder.

    Chat's tools write inside the uploads scratch dir (or the grounded project
    folder), so a finished file lands somewhere the user did not choose. This
    is the "where do you want it?" answer.
    """

    source: str
    #: Absolute destination FOLDER (the picker and the place buttons both send one).
    dest_dir: str
    #: Optional rename; empty keeps the source filename.
    name: str = ""
    overwrite: bool = False


class RedactScanBody(BaseModel):
    """STEP 1 of PII redaction: list what was found so a human can approve it.

    Detection is deterministic (regex + Luhn), so this returns candidates, not
    a verdict — the point is that the user sees every item BEFORE anything is
    written.
    """

    path: str
    #: Extra literal strings to flag (names, employers) — regex can't see these.
    extra_terms: list[str] = []
    #: Optional category subset (ssn, ein, email, …); empty = all.
    categories: list[str] = []


class RedactApplyBody(BaseModel):
    """STEP 2: redact EXACTLY the confirmed values into a chosen destination.

    ``terms`` is the approved list from the scan. It is deliberately required
    to be non-empty at the route: an empty list here would silently fall back
    to auto-detection and redact things the user never approved.
    """

    path: str
    #: The exact values the user ticked. Nothing else is touched.
    terms: list[str]
    #: black = █ blocks (default), label = [SSN] tags, remove = delete.
    style: str = "black"
    #: Absolute destination. Empty = "<name>.redacted.<ext>" beside the source.
    output_path: str = ""
    #: Refuse to clobber an existing file unless the user said so.
    overwrite: bool = False


class SecretSet(BaseModel):
    name: str
    value: str
    kind: str = "generic"
    description: str = ""


class NotifyBody(BaseModel):
    message: str
    channels: list[str] | None = None


class IntegrationConfigBody(BaseModel):
    config: dict = {}


class IntegrationEnableBody(BaseModel):
    enabled: bool = True


class ScheduleAdd(BaseModel):
    """``POST /schedules``. ``payload`` is a free dict; a ``task`` kind reads
    ``task``, ``agent_type``, ``provider``, ``model``, ``project_id``,
    ``notify*`` and (v1.299.0) the five KNOBS validated by
    ``scheduling/knobs.validate_knobs``: ``skills`` (names in the registry),
    ``workspace_root`` (a usable folder), ``context_from`` (another schedule's
    name), ``script`` (``{command, timeout_s ≤ 120, cwd: workspace|home}``,
    user-made schedules only) and ``skip_memory`` (bool)."""

    name: str
    cron: str | None = None
    run_at: str | None = None
    interval_seconds: int | None = None
    kind: str = "workflow"
    payload: dict = {}


class SchedulePatch(BaseModel):
    """``PATCH /schedules/{name}`` (v1.299.0): every ``ScheduleAdd`` field
    optional (``None`` = leave alone; a trigger field given REPLACES the
    trigger), plus ``payload_set`` (keys merged over the stored payload) and
    ``payload_unset`` (keys removed — wins over ``payload_set`` for the same
    key). The MERGED payload is re-validated with the add-time rules."""

    cron: str | None = None
    run_at: str | None = None
    interval_seconds: int | None = None
    kind: str | None = None
    enabled: bool | None = None
    payload_set: dict = {}
    payload_unset: list[str] = []


class SentinelAdd(BaseModel):
    name: str
    path: str
    glob: str | None = None
    task: str = ""
    kind: str = "file"
    agent_type: str = "builder"
    risk: str = "low"  # low | med


class SentinelPatch(BaseModel):
    """PARTIAL edit of a watcher (v1.449.0, Wave D item 34): omitted = keep,
    given = replace; ``glob`` "" removes the pattern. The name is the row's
    key and is not in the body (rename = remove and add)."""

    path: str | None = None
    glob: str | None = None
    task: str | None = None
    agent_type: str | None = None
    risk: str | None = None
    enabled: bool | None = None


class TemplateCreateBody(BaseModel):
    name: str
    task: str
    agent_type: str = "builder"
    provider: str | None = None
    model: str | None = None
    description: str = ""  # "use this when…" — makes the template self-explanatory


class TemplateUpdateBody(BaseModel):
    """Edit a saved template (v1.128.0). ``None`` leaves a field alone;
    ``clear_model`` drops a pinned provider/model back to the session default
    (None can't express "unset")."""

    name: str | None = None
    task: str | None = None
    agent_type: str | None = None
    provider: str | None = None
    model: str | None = None
    description: str | None = None
    clear_model: bool = False


class ToolGenerateBody(BaseModel):
    """Describe the tool you want in plain language; an LLM designs it."""

    description: str
    provider: str = ""
    model: str = ""


class PersonaSaveBody(BaseModel):
    """Create or update a chat persona. ``name`` (slug id) is taken from the URL;
    editing a built-in name writes an override. ``title`` is the display name."""

    title: str = ""
    description: str = ""
    prompt: str = ""


class PersonaCreateBody(BaseModel):
    """Create a NEW persona; the slug id is derived from ``title`` (or ``name``)."""

    name: str = ""
    title: str = ""
    description: str = ""
    prompt: str = ""


class RoutingEnableBody(BaseModel):
    """Turn ON Auto routing. ``routing_model`` ("provider:model") is the cheap
    classifier; blank = use the suggested cheapest connected model."""

    routing_model: str = ""


class RoutingDisableBody(BaseModel):
    """Turn OFF Auto routing and pin a concrete default model. Blank = revert to
    the suggested/first connected model."""

    provider: str = ""
    model: str = ""


class ConnectorConnectBody(BaseModel):
    """One-tap connect for a marketplace connector. ``values`` carries the
    connector's field inputs (MCP token/env/arg fields), or ``{"key": "..."}``
    for an api-key connector. OAuth connectors need no values."""

    values: dict[str, str] = {}


class ReflexRuleBody(BaseModel):
    """A Reflex rule: bind an inbound signal (webhook slug / comm keyword) to an
    action (run a workflow / remote agent / session)."""

    name: str = ""
    source: str = "webhook"       # webhook | comm
    match: str = ""               # webhook slug, or comm keyword
    action: str = "workflow"      # workflow | remote_agent | session
    target: str = ""              # workflow name / remote agent name
    task_template: str = ""
    enabled: bool = True
    #: Context spine (v1.200.0): ground this rule's work in a project. A
    #: session action spawns carrying it; a workflow action uses it only when
    #: the def has no pin of its own. None/"" = ungrounded.
    project_id: str | None = None
    #: Leap 05-a: a file rule's folder (``path``, ``glob``), a download rule's
    #: site (``match_site``), the custom agent that does the work, the folder
    #: it works in, and how often it may start in an hour (12 when omitted).
    path: str | None = None
    glob: str | None = None
    match_site: str | None = None
    agent_name: str | None = None
    workspace_root: str | None = None
    max_fires_per_hour: int | None = None
    #: Next leaps 07-c: "jarvis" when its runs use the Jarvis browser with
    #: nobody there, inside each site's consent.
    browser: str | None = None
    #: Leap 05-b: a "when another task fails" rule (``source`` run_ended):
    #: which kind of task, its name ("" = any of that kind) and how it ended.
    what: str | None = None
    what_name: str | None = None
    outcome: str | None = None
    #: ... and whether it runs that schedule or workflow once more ("try
    #: once more").
    again: bool | None = None
    #: 10-c: "Send its files to my phone" (a run it starts; off unless ticked).
    send_files: bool = False


class JarvisBrowserUseBody(BaseModel):
    """Next leaps 07-c review: a rule's or a goal's use of the Jarvis browser
    from its row: ``""`` turns it off, ``"jarvis"`` back on (its Undo)."""

    browser: str = ""


class ReflexToggleBody(BaseModel):
    """Partial update. ``enabled`` flips the rule; ``project_id`` re-grounds it.

    Three intents, kept distinct (the remote-agent-token lesson): omit the
    field (None) = UNCHANGED, ``""`` = CLEAR the grounding, non-empty = set it.
    An unedited form that never mentions ``project_id`` must not clear one.

    v1.449.0 (Wave D item 34): the rule's OTHER fields are editable the same
    way — omitted = keep, given = replace — and the MERGED rule is checked by
    exactly the add-time rules, so an edit can never land what an add would
    refuse. ``match`` / ``target`` / ``task_template`` "" clear (a keyword
    rule may be "every message"; a session action has no target).
    """

    enabled: bool | None = None
    project_id: str | None = None
    name: str | None = None
    source: str | None = None
    match: str | None = None
    action: str | None = None
    target: str | None = None
    task_template: str | None = None
    #: Leap 05-a (omitted = keep, given = replace).
    path: str | None = None
    glob: str | None = None
    match_site: str | None = None
    agent_name: str | None = None
    workspace_root: str | None = None
    max_fires_per_hour: int | None = None
    #: Leap 05-b (omitted = keep, given = replace).
    what: str | None = None
    what_name: str | None = None
    outcome: str | None = None
    again: bool | None = None
    #: 10-c: "Send its files to my phone" (omitted = keep).
    send_files: bool | None = None


class RehearsalBody(BaseModel):
    """``POST /rehearsals`` (leap 06-a): what to rehearse — ``kind`` is
    ``rule``, ``schedule``, ``workflow`` or ``goal`` (leap 06-b); ``id`` its
    id or its name."""

    kind: str
    id: str


class McpAuthBody(BaseModel):
    """An HTTP pack's bearer-style auth (v1.343.0): the header to send, the
    format the value is wrapped in (must contain ``{value}``) and the VALUE —
    which the route moves to the vault (``mcp.<name>.auth.value``) and never
    stores or echoes."""

    header: str = "Authorization"
    format: str = "Bearer {value}"
    value: str = ""


class McpServerBody(BaseModel):
    """An external MCP server to register (prebuilt from the catalog, or custom).

    v1.343.0 (additive, every new field optional): ``transport`` picks the
    shape — ``stdio`` (the default; ``command`` required, the stored row is
    byte-identical to before) or ``http`` / ``sse`` (``url`` required, plus
    optional ``headers`` and ``auth``). A header whose NAME matches
    ``mcp.secrets.SECRET_KEY_RX`` and the auth value go to the vault; the
    stored row keeps names only.
    """

    name: str
    command: str = ""
    args: list[str] = []
    env: dict[str, str] = {}
    cwd: str | None = None
    #: When true, the headless daemon runs this server's tools without an
    #: interactive prompt, so autonomous agents can use it (chat already
    #: approves-by-arming). Coarse — enabling it trusts every connected MCP
    #: tool — and applied at the next daemon restart. Default off (fail-closed).
    auto_approve: bool = False
    transport: str = "stdio"
    url: str | None = None
    headers: dict[str, str] = {}
    auth: McpAuthBody | None = None
    #: v1.428.0: set only by a LOCKED Directory card (``connectors.service.
    #: locked_body``): ``local_only`` = its tools run only in a turn on the
    #: user's own models; ``locked`` = the ``connectors.locked_pack`` key the
    #: program was installed from. Both are kept by an edit, and an edit of a
    #: locked pack's shape is refused (change it from its card).
    local_only: bool = False
    locked: str = ""
    #: v1.343.0 (lane J), the npm/GitHub door: ``launcher`` is one of
    #: ``mcp.import_config.LAUNCHERS`` (npx / uvx / pipx / node / python /
    #: command) and ``package`` a bare package reference. With ``package``
    #: and no ``command`` the daemon builds the command line itself
    #: (``build_launch``), guessing the launcher (``guess_launcher``) when
    #: none was named. Either field marks the body as the npm door's: the
    #: route then normalises the name with ``safe_name``.
    launcher: str = ""
    package: str = ""

    @model_validator(mode="after")
    def _shape_matches_transport(self) -> "McpServerBody":
        from ..mcp.import_config import LAUNCHERS, build_launch, guess_launcher

        kind = (self.transport or "stdio").strip().lower()
        if kind in ("streamable-http", "streamable_http"):
            kind = "http"
        if kind not in ("stdio", "http", "sse"):
            raise ValueError("transport must be stdio, http or sse")
        self.transport = kind
        launcher = (self.launcher or "").strip().lower()
        if launcher and launcher not in LAUNCHERS:
            raise ValueError("launcher must be one of " + ", ".join(LAUNCHERS))
        self.launcher = launcher
        self.package = (self.package or "").strip()
        if kind == "stdio" and self.package and not (self.command or "").strip():
            self.launcher = launcher or guess_launcher(self.package)
            self.command, self.args = build_launch(self.package, self.launcher)
        if kind == "stdio":
            if not (self.command or "").strip():
                raise ValueError("an extension that runs on this PC needs a command")
        else:
            url = (self.url or "").strip()
            if not url:
                raise ValueError("an extension reached at a web address needs a url")
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError("the url must start with http:// or https://")
            self.url = url
        if (self.locked or "").strip():
            raise ValueError(
                "locked extensions can only be set up from Settings › Connections"
            )
        if self.auth is not None:
            if "{value}" not in (self.auth.format or ""):
                raise ValueError("the auth format must contain {value}")
            if not (self.auth.header or "").strip():
                raise ValueError("the auth header needs a name")
        return self


class McpServerPatchBody(BaseModel):
    """Edit a connected MCP pack, PARTIALLY (v1.343.0, lane J; the auto-approve
    flip is v1.103.0's and keeps its shape).

    Omitted = keep; ``""`` is a value, never a clear (the v1.164.0 rule).
    ``env`` and ``headers`` are MERGED onto the stored ones key by key (a
    secret-named key's value goes to the vault, the row keeps its name);
    ``clear_secrets`` / ``clear_headers`` name the keys to drop (vault row
    and row entry); ``auth: null`` clears the token, ``auth`` with a value
    replaces it, ``auth`` with no value keeps the stored one and changes the
    header/format. ``name`` may only repeat the path's name (a rename is
    refused: the name is the pack's identity). A body carrying nothing but
    ``auto_approve`` behaves exactly as before this release (no reload).
    """

    name: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    cwd: str | None = None
    transport: str | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    auth: McpAuthBody | None = None
    auto_approve: bool | None = None
    clear_secrets: list[str] = []
    clear_headers: list[str] = []

    @model_validator(mode="after")
    def _normalise(self) -> "McpServerPatchBody":
        if self.transport is not None:
            kind = self.transport.strip().lower()
            if kind in ("streamable-http", "streamable_http"):
                kind = "http"
            if kind not in ("stdio", "http", "sse"):
                raise ValueError("transport must be stdio, http or sse")
            self.transport = kind
        if self.auth is not None:
            if "{value}" not in (self.auth.format or ""):
                raise ValueError("the auth format must contain {value}")
            if not (self.auth.header or "").strip():
                raise ValueError("the auth header needs a name")
        # NOTE: nothing below assigns a field. An assignment inside an
        # `after` validator marks the field as SET on pydantic v2, and
        # `only_auto_approve` reads `model_fields_set` to tell the v1.103.0
        # flip from an edit — the clear lists are normalised by the two
        # accessors instead.
        return self

    def cleared_secrets(self) -> list[str]:
        """``clear_secrets`` stripped, blanks dropped."""
        return [str(k).strip() for k in (self.clear_secrets or []) if str(k).strip()]

    def cleared_headers(self) -> list[str]:
        """``clear_headers`` stripped, blanks dropped."""
        return [str(h).strip() for h in (self.clear_headers or []) if str(h).strip()]

    def clears_auth(self) -> bool:
        """``auth: null`` was SENT (a token Clear) — not merely omitted."""
        return "auth" in self.model_fields_set and self.auth is None

    def only_auto_approve(self) -> bool:
        """Nothing but ``auto_approve`` (or nothing at all) was sent: the
        v1.103.0 path, byte for byte."""
        return self.model_fields_set <= {"auto_approve"}


#: The v1.103.0 name, kept for importers.
McpServerPatch = McpServerPatchBody


class McpSettingsPatch(BaseModel):
    """The GLOBAL MCP auto-approve switch (v1.127.0) — the Tools page checkbox.
    ``None`` reads the current state without changing anything."""

    auto_approve: bool | None = None


class McpPolicyBody(BaseModel):
    """One app's own settings (v1.577.0, ``mcp.policy``). PARTIAL: an
    omitted field keeps what is saved. Applied to the next call, no restart.

    ``approval``: "" (as set for the chat), "ask" (before every tool),
    "writes" (only before a tool that can change things) or "server" (the app
    asks in its own window). ``trust_all``: tools a later version of the app
    adds are not held back. ``pinned_tools``: the app's own tool names that
    join every reply and run it is part of. ``resource_timeout_s`` /
    ``resource_chars``: how long one resource read may take and how much of
    it the model is shown (0 = the default)."""

    approval: str | None = None
    trust_all: bool | None = None
    pinned_tools: list[str] | None = None
    resource_timeout_s: float | None = None
    resource_chars: int | None = None
    #: Start the app on its first use instead of at Iron Jarvis's start (once
    #: its tool list has been kept by one successful start).
    lazy: bool | None = None


class McpSuggestBody(BaseModel):
    description: str
    provider: str = ""
    model: str = ""


class McpImportPreviewBody(BaseModel):
    """``POST /mcp/import/preview`` (v1.343.0): pasted text — a config block,
    a command line, a URL. The answer lists names only, never a value."""

    text: str = ""


class McpImportApplyBody(BaseModel):
    """``POST /mcp/import/apply`` (v1.343.0): add the chosen packs out of a
    paste (``text``) or one of the scanned config files (``source``) — the
    daemon re-parses server-side, so values never round-trip through the
    browser except ``overrides`` (``{name: {KEY: value}}``), the values the
    user typed for keys the paste did not carry. ``replace`` lets an
    existing name be removed and re-added; otherwise it is skipped."""

    text: str = ""
    source: str = ""
    names: list[str] = []
    overrides: dict[str, dict[str, str]] = {}
    auto_approve: bool = False
    replace: bool = False


class SkillProposalApproveBody(BaseModel):
    """Approve a learned-skill proposal (v1.135.0). ``body_md`` carries an
    edited SKILL.md that wins over the stored draft; ``None`` approves the
    draft as distilled."""

    body_md: str | None = None


class SkillLearningSettingsPatch(BaseModel):
    """The Skills page's two learning toggles (v1.135.0) — real persisted
    settings, the v1.127.0 MCP-auto-approve pattern: ``None`` means "leave
    alone", so a UI flipping one switch can't blank the other."""

    enabled: bool | None = None
    auto_approve: bool | None = None


class SessionsClearBody(BaseModel):
    """Bulk-clear finished sessions (never touches active ones)."""

    statuses: list[str] = ["completed"]  # completed | failed | cancelled


class LTMAppend(BaseModel):
    title: str
    content: str
    # LTM source name; None/empty -> the default (brain) source. This field was
    # MISSING while the handler read body.source — every append 500'd.
    source: str | None = None


class IngestDocumentBody(BaseModel):
    """A base64 document (PDF/office/HTML/text) to convert to Markdown and store
    durably in long-term memory (the knowledge base), not just chat grounding."""

    filename: str
    content_b64: str
    title: str = ""  # defaults to the filename stem
    source: str | None = None  # LTM source name; None -> the brain source


class LTMSourceBody(BaseModel):
    name: str
    kind: str = "markdown"  # see ltm.sources.SOURCE_KINDS
    path: str = ""  # local folder (markdown) / remote path (ssh) / folder scope (cloud)
    database_id: str = ""
    token_secret: str = ""  # existing vault secret name (notion/ssh), if reusing one
    # SSH (remote) source:
    host: str = ""
    port: int = 22
    username: str = ""
    key_path: str = ""  # local private-key file (alternative to a password)
    password: str = ""  # a NEW SSH password to store in the vault (write-only)
    # Offsite HTTP RAG source:
    endpoint_url: str = ""  # query URL of the external RAG service (http_rag)
    config: dict[str, Any] = {}  # HttpRagConfig overrides (http_rag)
    token: str = ""  # a NEW bearer/API token to store in the vault (write-only, http_rag)


#: The approval postures a custom agent may be HIRED with (v1.295.0). The
#: same two the session door accepts plus "" (= the platform default). ``yolo``
#: is refused at the route with a sentence, never mapped: see
#: ``runtime.inherited_approval_mode`` for why a background run never inherits
#: a chat's auto-approve.
AGENT_APPROVAL_MODES = ("", "approve_for_me", "always_ask")


class AgentCreate(BaseModel):
    """Hire a custom agent (v1.295.0: an employee has a job card, a monthly
    allowance and a day off).

    Every employee field below is validated AT THE ROUTE (``routes/agents.py``,
    ``_employee_fields``) with a plain-words 422 — ``reports_to`` needs the
    registry (the manager must exist) and the rest keep the same wording
    beside it. The one exception is ``max_steps``, which reuses the session
    door's own ``_clean_max_steps`` so the bounds can never drift from
    ``POST /sessions``.
    """

    name: str
    system_prompt: str
    tools: list[str] = []
    description: str = ""
    provider: str = ""
    model: str = ""
    # The builtin whose lifecycle/roster this agent borrows; never "supervisor"
    # (the builtin supervisor would run and discard the custom prompt).
    base_type: str = "builder"
    # "" | "approve_for_me" | "always_ask" — the posture every spawn starts in
    # unless the spawn body states one.
    approval_mode: str = ""
    # Per-run step budget, same bounds as SessionCreate; None = configured default.
    max_steps: int | None = None
    # Monthly allowance (calendar month): 0 = unlimited.
    allowance_tokens: int = 0
    allowance_usd: float = 0.0
    # Who this agent reports to: "" = the user, a builtin type name, or
    # "custom:<name>" of an EXISTING custom agent (never itself).
    reports_to: str = ""
    # The job card: skill names it is hired for, and tools it must never hold.
    skills: list[str] = []
    deny_tools: list[str] = []
    # The model team (v1.394.0): one or more ROLES (read, code, review, test)
    # make the agent a team member; ``account`` is the Iron-Proxy account its
    # runs use ("" = the provider's normal pick). Validated at the route.
    roles: list[str] = []
    account: str = ""

    @field_validator("max_steps", mode="before")
    @classmethod
    def _validate_max_steps(cls, v: Any) -> int | None:
        return _clean_max_steps(v)


class CustomToolCreate(BaseModel):
    name: str
    description: str = ""
    parameters: list[dict] = []
    command: list[str] = []
    timeout_seconds: int = 60


class WebhookCreate(BaseModel):
    slug: str
    direction: str = "inbound"  # inbound | outbound
    target_url: str = ""
    event_types: list[str] = []
    secret_name: str = ""


class SpawnBody(BaseModel):
    task: str
    # wait=false returns immediately (run continues in the background) so the
    # UI can jump to the live session view instead of blocking on the run.
    wait: bool = True
    # Parity with SessionCreate (v1.166.0) so the Agents-page job poster can
    # dispatch a dynamic agent exactly like POST /sessions. An explicit
    # ``provider``/``model`` wins over the dynamic record's pinned pair.
    provider: str | None = None
    model: str | None = None
    project_id: str = ""
    allow_tools: list[str] = []
    # Same contract as SessionCreate.approval_mode (v1.232.0) — the chat's
    # posture rides a custom-agent escalation exactly as a builtin one.
    approval_mode: str = ""
    # Same contract as SessionCreate.workspace_root (v1.189.0) — a spawned
    # dynamic agent escalated from a folder-grounded chat works IN that folder.
    workspace_root: str = ""
    origin: str | None = None
    # Same contract as SessionCreate.local_only (v1.332.0).
    local_only: bool = False
    # Same contract as SessionCreate.prior_tool_results (v1.344.0).
    prior_tool_results: list[PriorToolResult] | None = None
    # Same contract as SessionCreate.chat_thread_id (v1.345.0).
    chat_thread_id: str = ""
    # Same contract as SessionCreate.handed_from_turn (v1.529.0): a turn that
    # hands off to one of YOUR agents, posted by two windows, starts one run.
    handed_from_turn: str = ""
    # Same contract as SessionCreate.own_words (intent-first release 5).
    own_words: str = ""

    @field_validator("own_words", mode="before")
    @classmethod
    def _own_words_text(cls, v: Any) -> str:
        return "" if not isinstance(v, str) else v[:4000]

    @field_validator("origin")
    @classmethod
    def _validate_origin(cls, v: str | None) -> str | None:
        return _clean_origin(v)

    @field_validator("prior_tool_results")
    @classmethod
    def _validate_prior_tool_results(cls, v: Any) -> list[PriorToolResult] | None:
        return _clean_prior_tool_results(v)

    @field_validator("handed_from_turn", mode="before")
    @classmethod
    def _handed_from_turn_text(cls, v: Any) -> str:
        from ..agents.hand_off_guard import clean_turn

        return clean_turn(v)


class UpdateBody(BaseModel):
    # Whether to rebuild the dashboard (pnpm install && pnpm build) after pulling.
    build_dashboard: bool = True


class GoalBody(BaseModel):
    text: str
    category: str = "general"
    priority: int = 3
    autonomy_level: str = "suggest"  # suggest | act_low | act_all
    source: str = "user"


class GoalPatch(BaseModel):
    text: str | None = None
    category: str | None = None
    priority: int | None = None
    autonomy_level: str | None = None  # the per-goal dial
    status: str | None = None  # active | paused | done | abandoned
    action_budget: int | None = None
    spend_budget: int | None = None
    actions_taken: int | None = None  # set to 0 to reset the rolling counter
    tokens_spent: int | None = None


class GoalContractCreate(BaseModel):
    """Create one GOAL CONTRACT (v1.208.0, the ``goals/`` package) —
    ``POST /goals`` (routes/goals.py).

    NOT the motivation-era ``GoalBody`` above: that lightweight intent shape
    belongs to the Motivation Layer and now answers at ``POST /autonomy/goals``.
    This model is deliberately a THIN wire shape: every rule with a WHY
    (deny-floor grants, budget must be bounded or explicitly unlimited, a
    ``checks`` verifier must check something) lives in ``GoalStore.create``,
    and the route relays its ``ValueError`` text verbatim as the 400 — one
    rule set, one wording, no drift."""

    name: str = ""  # blank falls back to the contract's first 60 chars
    contract_text: str  # the goal, stated checkably — required
    agent_type: str = "builder"
    project_id: str | None = None  # context spine; None/blank = ungrounded
    schedule: str = ""  # cron for the kind="goal" dispatch; "" = run-now only
    allowed_grants: list[str] = Field(default_factory=list)
    budget: dict[str, Any] | None = None  # store-validated (bound or unlimited)
    verifier: dict[str, Any] | None = None  # store-validated; None = manual
    #: Idea 39 (39-a): the saved chat the goal card was pressed in; each try
    #: reports there. "" (a page, an older card) = it reports nowhere.
    chat_thread_id: str = ""
    #: Leap 08-a: who works on it (one of the user's own agents by name; ""
    #: = ``agent_type``), checked at the door.
    agent_name: str = ""
    #: Leap 08-a: "Done when" in the owner's words. Sent (even "") by the
    #: chat's goal card: with no ``verifier``, the daemon then picks the
    #: default checker (D-08.1, ``goals/checker.default_verifier``). None (a
    #: page, an older card) = the verifier as sent, as before.
    done_when: str | None = None
    #: Leap 08-c: what wakes it (``goals/wake``): ``[{kind, match?, url?}]``,
    #: kind one of page_changed, file, download, email, calendar, webhook,
    #: run_ended. None/[] = nothing wakes it (its schedule and Run now still
    #: do). Checked at the door: a public page, a start this computer hears.
    wake_on: list[dict[str, Any]] | None = None
    #: Leap 08-c: "on_change" (default) or "less" (Tell me less).
    tell: str = ""


class GoalTellPatch(BaseModel):
    """Leap 08-c: ``POST /goals/{id}/tell``: "less" (Tell me less: only its
    finish and what needs you) or "on_change" (Tell me when something
    changes). Recorded with its Undo."""

    tell: str


class GoalBudgetPatch(BaseModel):
    """Leap 08-a: Add budget — ``PATCH /goals/{id}`` with a new budget
    (store-validated: bounded, and more than the goal has used). A goal that
    paused at its budget carries on; one the user paused stays paused."""

    budget: dict[str, Any]


class GoalGrantsPatch(BaseModel):
    """Extend a goal contract's ``allowed_grants`` (v1.209.0 —
    ``PATCH /goals/{id}/grants``, the trust ladder's acceptance door).

    Add-only ON PURPOSE: the offer flow grants; revoking is an edit with
    different stakes and gets its own verb when it exists. The merged list is
    validated by the store's own ``grants_violation`` (deny-floor tools 400
    verbatim) — this model stays a thin wire shape."""

    add: list[str] = Field(default_factory=list)
    #: v1.299.0: EXACT grants — ``[{tool, args_hash, label?}]`` — live only
    #: in the standing-grant store (``core/grants.py``), scope ``goal``;
    #: the per-tool ``add`` list ALSO lands a store row (``args_hash == ""``)
    #: beside the compat ``allowed_grants`` append.
    add_exact: list[dict[str, Any]] = Field(default_factory=list)
    #: Days until the minted rows expire; ``null`` = never (goal scope only).
    expires_days: int | None = 30


class KillBody(BaseModel):
    enabled: bool = True  # engage (True) or release (False) the global kill switch


class ProposalRejectBody(BaseModel):
    """``POST /proposals/{id}/reject`` (next leaps 03-a): ``stop_kind`` = the
    answer "Stop suggesting this kind" on a suggestion from the record: the
    No, plus that kind's switch turned off (through the settings writer,
    with Undo). No body = a plain No, as before."""

    stop_kind: bool = False


class ProposalApproveBody(BaseModel):
    """``POST /proposals/{id}/approve`` (next leaps 03-b): ``chat_thread_id``
    = the saved chat whose line under a reply was answered Yes, so a run it
    starts writes its last line home there (39-a's one writer). Checked
    (``chat_delivery.stampable_chat``); no body = as before."""

    chat_thread_id: str = ""


class RemoteAgentCreate(BaseModel):
    """Register a remote agent the user runs elsewhere (§11/§12)."""

    name: str
    base_url: str
    kind: str = "http-task"  # http-task | openai-chat
    model: str = ""  # model id for openai-chat endpoints
    token: str = ""  # bearer credential — stored in the vault, never returned
    enabled: bool = True
    timeout_s: int = 120


class RemoteAgentPatch(BaseModel):
    """Fix a registered remote agent WITHOUT re-entering everything (§11/§12).

    Every field is optional and ``None`` means "leave it alone" — the point of a
    PATCH here rather than reusing the create body. The bearer token cannot be
    prefilled by any UI (it is stored encrypted and never returned), so a form
    that posted the full record would send an empty token and wipe a working
    credential. Omitting ``token`` keeps the stored one; ``clear_token`` removes
    it deliberately.

    ``name`` is absent on purpose: it is the identity panels and threads refer
    to (``participantKey("remote", name)``), so renaming would orphan those
    references silently. Deleting and re-adding is the honest way to rename.
    """

    base_url: str | None = None
    kind: str | None = None
    model: str | None = None
    token: str | None = None  # a new credential; omit to keep the existing one
    clear_token: bool = False  # explicit removal, so it can never be accidental
    enabled: bool | None = None
    timeout_s: int | None = None
    #: v1.285.0: where the remote is told to message back (see
    #: ``RemoteAgentRecord.inbound_url``). Omit to keep; "" is refused.
    inbound_url: str | None = None


class RemoteAgentRun(BaseModel):
    task: str


class RemoteInboundEnable(BaseModel):
    """Turn a remote's inbound on (v1.285.0). ``url`` overrides the address
    derived from this request — for a daemon reached through a tunnel or a
    reverse proxy the remote sees a different host than the dashboard does."""

    url: str = ""


class TaskDoorEnable(BaseModel):
    """Turn on this computer's task door (v1.357.0, G61): another computer
    running Iron Jarvis may then send it tasks. ``name`` is what to call that
    computer (its runs are stamped ``remote:<name>``; blank keeps the name
    already given, else "another computer"); ``url`` overrides the address
    derived from this request — for a tunnel or a reverse proxy."""

    name: str = ""
    url: str = ""


class AgentPatch(BaseModel):
    """Edit a dynamic agent in place (only the provided fields change).

    ``None`` means "keep what is stored" for EVERY field — the route passes
    only the provided ones to ``DynamicAgentRegistry.register`` (v1.295.0),
    which keeps an omitted kwarg's existing value. Before this, the route
    re-passed the record's own ``provider``/``model``/``base_type``, so those
    three could not be edited at all without delete-and-recreate.
    """

    system_prompt: str | None = None
    tools: list[str] | None = None
    description: str | None = None
    provider: str | None = None
    model: str | None = None
    base_type: str | None = None
    # Employee fields (v1.295.0) — same validation as AgentCreate, at the route.
    approval_mode: str | None = None
    max_steps: int | None = None
    allowance_tokens: int | None = None
    allowance_usd: float | None = None
    reports_to: str | None = None
    skills: list[str] | None = None
    deny_tools: list[str] | None = None
    # The model team (v1.394.0) — same validation as AgentCreate, at the route.
    # ``roles: []`` takes the agent off the team; ``account: ""`` clears it.
    roles: list[str] | None = None
    account: str | None = None
    # ``max_steps: null`` means KEEP on a PATCH, so clearing a stored budget
    # (back to the configured default) needs its own explicit flag — the same
    # reason RemoteAgentPatch has ``clear_token``. Sent together with a
    # ``max_steps`` value it is a 422: the two say opposite things.
    clear_max_steps: bool = False

    @field_validator("max_steps", mode="before")
    @classmethod
    def _validate_max_steps(cls, v: Any) -> int | None:
        return _clean_max_steps(v)


class PauseBody(BaseModel):
    """Give a custom agent a day off (v1.295.0, ``POST /agents/{name}/pause``).

    ``reason`` is what every refused spawn will say back; blank gets the
    route's default wording so a paused agent is never paused "for no reason".
    """

    reason: str = ""


class StackApplyBody(BaseModel):
    """``POST /documents/stack/{plan_id}/apply`` (v1.564.0, idea 31-a): the
    user pressed Confirm on a sorting plan's card. ``documents`` is the plan
    as the user left it (``[{pages, name, folder}]``); left out, the plan's
    own is written."""

    documents: list[dict[str, Any]] | None = None
    thread_id: str = ""


class StackMoveBody(BaseModel):
    """``POST /documents/stack/{plan_id}/move`` (idea 31-b): the user pressed
    Confirm on a FOLDER's sorting plan. ``rows`` are the rows the user changed
    (``[{from, to, trash}]``, by ``from``); left out, the plan's own move."""

    rows: list[dict[str, Any]] | None = None
    thread_id: str = ""


class StackPileBody(BaseModel):
    """``POST /documents/stack/{plan_id}/pile`` (idea 31-b): on a FOLDER's
    plan, "Sort it into documents" for one of the PDFs the card offers
    (``path``, as the card gave it). Makes that PDF's own plan (31-a)."""

    path: str
    thread_id: str = ""
    local_only: bool | None = None


class StackReadMoreBody(BaseModel):
    """``POST /documents/stack/{plan_id}/read-more`` (v1.564.0): the user
    pressed "Read N more pages with <model>?". ``provider`` is the model the
    card named; the pages go to that model only (none named: nothing sent)."""

    provider: str = ""
    thread_id: str = ""
    local_only: bool | None = None


class RecordingNotesBody(BaseModel):
    """``POST /documents/recording/{id}/notes`` (idea 33-a): the user pressed
    "Write the notes with <model>?" on a recording's card. ``provider`` and
    ``model`` are the ones the card named; the chat's id and its Local only
    are read at the press."""

    provider: str = ""
    model: str | None = None
    thread_id: str = ""
    local_only: bool = False
