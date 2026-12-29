"""Tool interface (§19).

Every tool exposes name/description/input schema and a permission key, and runs
inside a ``ToolContext`` scoped to a session's isolated workspace (§15).
"""

from __future__ import annotations

import asyncio
import os
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # avoid import cycles at runtime
    from collections.abc import Callable

    from sqlalchemy import Engine

    from ..core.config import Config
    from ..core.events import EventBus


@dataclass
class ToolContext:
    workspace: Path
    session_id: str
    agent_run_id: str
    config: "Config"
    event_bus: "EventBus"
    engine: "Engine"
    #: The grounded project, when the caller resolved one (v1.200.0). Chat runs
    #: as session_id="chat" — not a Session row — so artifact sinks could never
    #: inherit a project from the session table; this field is how a
    #: project-grounded chat turn's generations reach the project's Media view
    #: instead of stranding in the global gallery with project_id NULL.
    project_id: str | None = None
    #: The chat turn this call belongs to (v1.276.0) — the panel's `turn_id`
    #: for a sidebar turn, "" elsewhere. A browser tool's risk door hands it
    #: to the approval resolver, which answers only for ITS OWN turn: a card
    #: for a chat-page click must never land in the sidebar.
    turn_id: str = ""
    #: The device the chat turn came from (calm UI redesign S3): per-device
    #: settings (theme, approval default…) changed from chat land on THIS
    #: device. "" when the caller sent none (headless, an older client).
    device_id: str = ""
    #: The SAVED chat this call was asked in (v1.346.0, media in chat): both
    #: chat lanes set it from ``body.thread_id``, the agent runtime from the
    #: run's ``options["chat_thread_id"]`` (v1.345.0). A generation that
    #: finishes in the background comes home to THIS chat; "" = no chat is
    #: waiting (an unsaved chat, a schedule), so nothing is appended anywhere.
    thread_id: str = ""
    #: The name the MODEL used for this call when an IJ harness dialect
    #: translated it (v1.366.0, ``harness/dialects.py``) — ``Read`` for a call
    #: that ran ``read_file``. The registry records it on the ledger row
    #: (``ToolInvocation.called_as``); "" when the model used the real name.
    called_as: str = ""
    #: The shell language the MODEL WROTE this call's command in (v1.386.0):
    #: ``"bash"`` for the IJ harness's Claude dialect's ``Bash`` (set by
    #: ``HarnessTurn.ctx_for``, never from a model argument) — the shell and
    #: program tools then run it in Git for Windows' bash on Windows
    #: (``sandbox/git_bash``). "" = the platform's own shell, as always
    #: (cmd.exe on Windows, POSIX sh elsewhere).
    shell_syntax: str = ""
    #: v1.425.0 (Wave 5, C4): an IJ harness turn's IMAGE READ — Claude
    #: Code's ``Read`` (or Qwen Code's ``read_file``) of a picture, Codex's
    #: ``view_image`` — carries the ``(provider, model)`` that SERVED the
    #: round asking for it (set by ``HarnessTurn.ctx_for``, never from a
    #: model argument). ``view_image`` then hands the PICTURE back as the
    #: native tools do when that model takes one in a tool result
    #: (``providers.adapters.base.carries_tool_pictures``), and describes it
    #: otherwise, saying so. None = every other call: ``view_image`` answers
    #: a question about the picture with a vision model, exactly as before.
    picture_read: "tuple[str, str] | None" = None
    #: v1.449.0 (G54): this call runs where NOBODY can show a card — the POST
    #: chat lane (the phone, an API caller). The website risk door
    #: (``core/risk_door.resolver_for``) then asks no resolver at all and
    #: refuses in plain words ("this needs your OK on the chat page"), never
    #: a queue id. False everywhere a card can be drawn.
    cannot_ask: bool = False
    #: v1.481.0: the task's required files and write rules, read by Iron
    #: Jarvis from the user's own message (``deliverables.scope``). With one,
    #: ``registry.invoke`` refuses a write outside the folders the task may
    #: write, into a read-only folder, or a helper script into a deliverable
    #: folder, and ``safe_path`` lets a file tool use the task's scratch
    #: folder. None everywhere else: nothing changes.
    task_scope: Any = None
    #: v1.549.0 (idea 30-a): the chat turn's record of what it read
    #: (``documents/sources.SourceTurn``), set by both chat lanes. After a
    #: reader's ledger row the registry writes the figures it read there, so
    #: the reply can link each one to its page, line or cell. None (an agent
    #: run, a schedule): no figure is recorded.
    source_turn: Any = None
    #: Leap 06-a: the REHEARSAL this call belongs to ("" = a real call). Set
    #: only by a lane from its run's own options (``options["rehearsal_id"]``,
    #: ``tools/rehearsal.rehearsal_of``), never from a model argument. With
    #: one, ``registry.invoke`` runs a call that only reads and HOLDS every
    #: other: nothing executes, one ``rehearsed`` ledger row says what it
    #: would have done (``tools/rehearsal.holds``).
    rehearsal_id: str = ""
    #: Idea 33-a: the ``(provider, model)`` the chat turn uses, as both chat
    #: lanes resolve it (the body's pick, else the project's default; ""
    #: when the chat follows the default route). A recording's notes are
    #: offered to THIS model when nothing on this PC or your network can
    #: write them (D-33.1). None outside a chat turn.
    chat_model: "tuple[str, str] | None" = None
    #: Next leaps 16-a: this call belongs to a reply on the dashboard's CHAT
    #: PAGE, which can draw a card under the reply (the search-by-meaning
    #: offer). Set only by the stream lane, for its own chat (session "chat",
    #: the dashboard's route, not a Build pane); False for a Build pane, a
    #: Build session, the sidebar, the POST lane and every agent run, which
    #: draw no such card.
    chat_page: bool = False
    #: v1.804.0: True ONLY for tool calls made during a local coding harness
    #: turn (set by ``HarnessTurn.ctx_for`` when ``harness.is_local`` is True,
    #: never from a model argument). Enables opt-in local coding enhancements
    #: (``related_files_hint`` default on ``read_file``, structured command
    #: output distillation on verbose ``shell`` output) without altering plain
    #: tool unit tests, cloud turns, or non-coding chat.
    local_coding: bool = False
    #: The intelligence plan, release 7: the tools armed on this chat reply
    #: ONLY because they stayed for the chat (no message of this reply asked
    #: for them). Such a tool does no NEW work beyond reading this PC's data:
    #: a workbook reader does not open the workbook that is open in Excel,
    #: and a file reader starts no new reading of a scan. Set by both chat
    #: lanes (``chat_prefix.StableTurn.stayed_only``); empty everywhere else
    #: (agent runs, scripts, coding sessions), where nothing changes.
    stayed_only: "frozenset[str]" = frozenset()
    #: Next leaps 07-c: this call belongs to a run a schedule, a rule or a
    #: goal let use the Jarvis browser with nobody there (the run's OWN
    #: options, ``browser/unattended.RUN_OPTION``, read by the agent runtime;
    #: never a model argument). Its browser tools then work in the Jarvis
    #: browser only, inside each site's consent (``browser/unattended``).
    #: False everywhere else: nothing changes.
    jarvis_run: bool = False
    #: An id of this context's own (the intelligence plan, release 1). Both
    #: chat lanes build ONE context per message, so for a chat call that names
    #: no chat and no turn (a script against the API) this is what its kept
    #: values are filed under (``tools/registry.values_key``): they last for
    #: that message and no other message finds them. ``dataclasses.replace``
    #: copies it, so a per-call copy of the context shares the same place.
    own_id: str = field(
        default_factory=lambda: os.urandom(8).hex(), compare=False, repr=False
    )
    #: Current agent step number when invoked from ``AgentRuntime``, avoiding
    #: an on-loop SQLite lookup in ``ToolRegistry._current_step`` on every
    #: cached file read. ``None`` outside an agent run (or for legacy callers).
    step: "int | None" = None


@dataclass
class SpendCheck:
    """A tool's own answer to "will this call cost money, and should a human
    be asked first?" (v1.346.0, media in chat).

    ``ask`` True = show the approval card whatever the posture (a paid or
    unknown price asks before EVERY spend — the user's rule); False = this
    call is free by the provider's own verdict (Pixio's Maker allowance, a
    plan-covered model) and runs without a card. ``words`` is the sentence the
    card shows (``Generate 1 image on Pixio for 12 credits (your price)``);
    ``cost_note`` the short form the tool output, the ledger row and the bell
    carry (``free (Maker: 4 left today)``). Never carries a key.

    ``once_only`` (v1.375.0, a Build session's branch — ``harness/git_guard``):
    with ``ask``, the card offers "Allow once" and Deny only, every time — a
    wider answer is read as once and no grant is recorded, so approving one
    ``git push`` never approves the next. ``reason`` names why for the card
    (``"git"``); "" for a spend.
    """

    ask: bool
    words: str = ""
    cost_note: str = ""
    once_only: bool = False
    reason: str = ""
    #: v1.407.2 (Ask first's guard for Git's and Iron Jarvis's own files —
    #: ``core/auto_approve.guarded_edit``): "Don't ask" (``yolo``) drops this
    #: verdict, so the call runs exactly as it did before (the user chose that
    #: posture). A spend and the git guard keep False: they card even there.
    dont_ask_skips: bool = False
    #: v1.407.2: only an ATTENDED run (``runtime.ATTENDED_ORIGINS``) may be
    #: asked; an unattended door (a schedule, a goal, a rule, the phone…)
    #: refuses the call in words instead of parking it for a phone answer.
    attended_only: bool = False
    #: v1.466.0 review: THIS call cannot be undone although its tool can (a
    #: live-Excel change that deletes rows). The approval card's "You can undo
    #: this" comes from the tool's own contract (``tools/reversible``), so a
    #: deletion's card promised an Undo right beside "this cannot be undone".
    irreversible: bool = False
    #: The owner, 2026-12-04 ("if it is on auto mode it should simply do the
    #: work"): Auto drops this verdict, so the call is decided like any other
    #: under Auto's own rules. The git guard sets it for everyday git and
    #: GitHub work (``harness/git_guard.auto_runs``), and next leaps 21-b's
    #: ``suggestion_answer`` for a fix's Keep the branch and Not now (a card
    #: with words, never one Auto did not ask before); what cannot be put back
    #: keeps False and cards in every level.
    auto_skips: bool = False
    #: Next leaps 23-c: a card the approval shows IN FULL instead of the
    #: one-line ``words`` (the council's start card, ``council.Prepared.card``):
    #: the stream lane's ``approval`` frame carries it as ``start_card``.
    #: ``words`` still says the same facts (the POST lane's refusal, the
    #: ledger). None on every other check.
    card: "dict[str, Any] | None" = None
    #: H-11: what the card shows on THIS PC's own screen only (a coding
    #: session's Send names its uncommitted files). Never in ``words``, the
    #: card's frame, an event, the ledger or a phone channel: the stream lane
    #: holds it under the card's id (:func:`hold_pc_detail`) and the page
    #: reads it from ``GET /peers/asks/{id}/names``, a door the phone's
    #: refuses (``phone/allowed``, "computers"). None = nothing more.
    pc_detail: "dict[str, Any] | None" = None
    #: H-16: called when :attr:`pc_detail` is no longer kept on this PC (a
    #: newer card pushed it out of :data:`PC_DETAILS_KEPT`): the card's Send
    #: can no longer go as what the card named (``send_to_computer`` drops
    #: the card's mark, so its Send is refused). Passed by the stream lane to
    #: :func:`hold_pc_detail`; None = nothing to tell.
    pc_dropped: "Callable[[], None] | None" = None


#: H-11: :attr:`SpendCheck.pc_detail` by the card's id, the newest few, each
#: with what to tell when it goes (H-16, :attr:`SpendCheck.pc_dropped`).
_PC_DETAILS: "dict[str, tuple[dict[str, Any], Callable[[], None] | None]]" = {}
PC_DETAILS_KEPT = 32


def hold_pc_detail(ask_id: str, detail: "dict[str, Any] | None",
                   dropped: "Callable[[], None] | None" = None) -> None:
    """Keep ``detail`` for the card ``ask_id`` (the newest
    :data:`PC_DETAILS_KEPT`; an older one goes, and its ``dropped`` is
    called: H-16, the card's Send is refused once its names are gone). On
    the event loop only."""
    if not ask_id or not isinstance(detail, dict):
        return
    _PC_DETAILS.pop(str(ask_id), None)
    _PC_DETAILS[str(ask_id)] = (dict(detail), dropped)
    while len(_PC_DETAILS) > PC_DETAILS_KEPT:
        _gone, tell = _PC_DETAILS.pop(next(iter(_PC_DETAILS)))
        if tell is not None:
            try:
                tell()
            except Exception:  # noqa: BLE001 — a card's own bookkeeping never stops a turn
                pass


def pc_detail_of(ask_id: str) -> "dict[str, Any] | None":
    """What :func:`hold_pc_detail` keeps for the card ``ask_id``, or None."""
    got = _PC_DETAILS.get(str(ask_id or ""))
    return dict(got[0]) if got is not None else None


@dataclass
class ToolResult:
    ok: bool
    output: str = ""
    data: dict[str, Any] | None = None
    error: str | None = None
    #: Files this call CREATED whose names it could not predict (v1.157.0).
    #:
    #: ``capture_undo`` runs BEFORE ``execute``, so a tool that learns its
    #: filenames from the work itself — a remote agent's reply, a batch job —
    #: has no way to journal them, and anything derived from the journal
    #: (``agents/outcome``, the run's result card, the preview rail) never
    #: hears about them. Reporting them here lets the registry journal the
    #: creations after the fact, through the same path every other file
    #: mutation takes. Absolute paths.
    created_paths: list[str] | None = None
    #: Pictures the MODEL should see with this result (v1.371.0,
    #: ``page_screenshot``): ``[{"media_type": "image/png", "data_b64": …}]``.
    #: Both chat lanes put them on the ``role="tool"`` message; an adapter
    #: that can carry an image in a tool result (Claude, Codex, Anthropic)
    #: sends it there, every other adapter sends the text alone — so the text
    #: must still say what the picture is and where its file is. Never
    #: persisted (the ledger keeps ``output`` and ``data``).
    images: list[dict[str, str]] | None = None
    #: The WHOLE text of ``output`` when the tool's own cap cut it (the
    #: intelligence plan, release 8): ``read_document`` and ``extract_pdf``
    #: still answer with their first 16,000 characters and the words that say
    #: so, and put the uncut answer here beside it. Only a lane that can KEEP
    #: a long result reads it (``tools/kept_results.hold``): it then shows the
    #: start and keeps the rest of the whole, instead of losing everything
    #: past the tool's cap. Every other caller reads ``output`` and gets
    #: exactly what it always got. None when nothing was cut. The ledger
    #: keeps ``output``, never this.
    whole: str | None = None
    #: H-31 (review 10): the FIRST words of this result that are the tool's
    #: own and the call's own (what was done, the copy's absolute path, the
    #: words the call was asked to write or find), set by :func:`own_words`.
    #: Only the words after them were read from the file, and only those are
    #: fenced and scanned (``computeruse.safety.fence_outside_words``). Kept
    #: ONLY from a tool whose class declares :attr:`Tool.marks_own_words` in
    #: code: the registry clears it on every other tool's result
    #: (:func:`keep_declared_marks`) and the fence reads it only with a
    #: declaring tool. Never in ``data``: a bridge (an extension, the browser
    #: add-on, another computer, another coding tool) fills ``data`` from
    #: outside. Never persisted.
    own_words: str | None = None
    #: H-35 (part A): set by the registry on a result that came from the
    #: tool's own ``execute`` (or an exception it raised), never on one of
    #: the registry's own refusals (not armed, denied, a bad shape, a
    #: rehearsal) nor on a chat lane's own words. Only such a FAILED result
    #: of a ``returns_untrusted_content`` tool is outside text
    #: (:func:`failure_is_outside_text`). Never persisted.
    tool_ran: bool = False


#: H-31: the key a FAILED result carries when its words may quote the file
#: the tool read (a deck's shape names, a form's field names, a paragraph
#: outside the selected part). Both chat lanes then fence and scan the
#: failure as they fence a ``returns_untrusted_content`` tool's success (the
#: agent runtime fences every failure of such a tool already); a registry
#: refusal of the same tool, which never comes from ``execute``, stays bare.
QUOTES_CONTENT_KEY = "quotes_the_file"


def quoting_content(result: ToolResult) -> ToolResult:
    """*result*, when it FAILED, marked as words that may quote the file the
    tool read (:data:`QUOTES_CONTENT_KEY`); a result that succeeded, as it
    is. A new result; never mutated."""
    if result.ok:
        return result
    from dataclasses import replace

    return replace(result, data={**(result.data or {}), QUOTES_CONTENT_KEY: True})


#: H-31 (review 7): set on an ``execute`` that :func:`marks_its_failures`
#: wrapped, so :func:`failures_marked` can tell.
_MARKS_FAILURES = "_marks_failures"


def marks_its_failures(cls: type) -> type:
    """Class decorator (H-31, review 7): every result *cls*'s ``execute``
    gives passes through :func:`quoting_content`, so each FAILURE is marked
    as words that may quote the file the tool read and both chat lanes fence
    it, as the agent runtime fences every failure of a
    ``returns_untrusted_content`` tool. An exception still goes to the
    registry, which reports it in its own words (unmarked)."""
    import functools

    run = cls.execute

    @functools.wraps(run)
    async def execute(self, args, ctx):
        return quoting_content(await run(self, args, ctx))

    setattr(execute, _MARKS_FAILURES, True)
    cls.execute = execute
    return cls


def failures_marked(tool: Any) -> bool:
    """Is the ``execute`` *tool* runs one :func:`marks_its_failures`
    wrapped? A subclass's own ``execute`` that was not wrapped is not."""
    return getattr(getattr(type(tool), "execute", None), _MARKS_FAILURES, False) is True


def reads_untrusted_content(tool: Any) -> bool:
    """Whether *tool* reads external/untrusted content — either fenced by the
    lanes (``returns_untrusted_content``) or self-fenced by the tool itself
    (``outside_source``, e.g. ``web_fetch`` under its title/URL header)."""
    return bool(
        getattr(tool, "returns_untrusted_content", False)
        or getattr(tool, "outside_source", False)
    )


def should_fence_tool_result(tool: Any, result: Any) -> bool:
    """Whether chat/agent/swarm lanes should wrap *result* in the outer
    untrusted fence: always for ``returns_untrusted_content`` tools, and on
    failures for self-fencing ``outside_source`` tools whose error text was
    not wrapped by their success formatter."""
    if getattr(tool, "returns_untrusted_content", False):
        return True
    return failure_is_outside_text(tool, result)


def failure_is_outside_text(tool: Any, result: Any) -> bool:
    """H-35 (part A): is this FAILED *result* of *tool* outside text, to be
    fenced and scanned like an answer? Yes for every failure of a tool marked
    ``returns_untrusted_content`` or ``outside_source``: another computer's
    HTTP body (``delegate_remote`` / ``web_fetch``), an extension's ``isError``
    answer, a failing command's output and a file's own words all ride
    ``result.error``. The agent runtime fences every such failure (v1.98.1);
    both chat lanes ask this ONE helper so they cannot drift (it used to be
    extensions and the failures marked by :func:`quoting_content` only). Only a
    failure the tool itself produced (``ToolResult.tool_ran``, set by the
    registry after ``execute``) or one it marked as quoting the file: the
    registry's own refusals (not armed, denied, an approval that timed out, a
    bad shape) and a lane's own words are Jarvis's and stay bare. A result that
    succeeded, no result at all and a tool without the mark are not.
    Never raises."""
    if result is None or getattr(result, "ok", True) is not False:
        return False
    if not reads_untrusted_content(tool):
        return False
    return failure_quotes_content(result) or getattr(result, "tool_ran", False) is True


def failure_quotes_content(result: Any) -> bool:
    """Did the tool mark this FAILED result as quoting the file it read? Only
    an exact ``True`` under :data:`QUOTES_CONTENT_KEY` on a result that is not
    ok counts. Never raises."""
    data = getattr(result, "data", None)
    return (getattr(result, "ok", True) is False and isinstance(data, dict)
            and data.get(QUOTES_CONTENT_KEY) is True)


#: H-31 (review 9, review 10): a result of a ``returns_untrusted_content``
#: tool may mark its FIRST words as the tool's own and the call's own (what
#: was done, the copy's absolute path, the words the call was asked to write
#: or find; ``ToolResult.own_words``) when only the words after them, if any,
#: were read from the file. Both chat lanes and the agent runtime then fence
#: and scan only those (``computeruse.safety.fence_outside_words``): the
#: user's own words never lower the turn, and a change that was made is never
#: withheld with its path. Review 10: the mark was a key of ``data``, which a
#: remote extension's answer IS (``MCPRemoteTool``), so a server could pass
#: its own words as Iron Jarvis's. It is a field no bridge sets now, kept
#: only from a tool whose class declares :attr:`Tool.marks_own_words`; this
#: key is never read, and the registry takes it off every result's ``data``.
#: The registry drops the mark from a call a script's kept value filled
#: (``_from_script``) too: those words are a script's, not the model's.
OWN_WORDS_KEY = "own_words"

#: v1.502.0 (D5): the key a result carries when it is a coding session's OWN
#: repository text (``tools.builtins.is_own_source``): every fence lets it
#: through. Review 10: kept only from a tool whose class declares
#: :attr:`Tool.marks_own_source` (``read_file``, ``grep``, ``shell``,
#: ``kept_result_read``); the registry takes it off every other result, so a
#: remote extension cannot skip the fence by sending it.
OWN_SOURCE_KEY = "own_source"


def declares_own_words(tool: Any) -> bool:
    """Does *tool*'s CLASS declare, in code, that its results may mark their
    first words as its own (:attr:`Tool.marks_own_words`)? An attribute set
    on the instance does not count. Never raises."""
    return tool is not None and getattr(type(tool), "marks_own_words", False) is True


def declares_own_source(tool: Any) -> bool:
    """Does *tool*'s CLASS declare, in code, that its results may be a
    session's own source (:attr:`Tool.marks_own_source`)? Never raises."""
    return tool is not None and getattr(type(tool), "marks_own_source", False) is True


def keep_declared_marks(tool: Any, result: ToolResult, *, filled_by_script: bool = False) -> ToolResult:
    """*result* as the registry hands it on (H-31, review 10, THE ONE GATE):
    the own-words mark (``ToolResult.own_words``) only from a tool that
    declares it and a call no script's kept value filled; ``data``'s
    :data:`OWN_SOURCE_KEY` only from a tool that declares it; ``data``'s
    :data:`OWN_WORDS_KEY` never. Every other tool (every extension, the
    browser add-on, another computer, another coding tool, a plugin, a
    skill) has them taken off, whatever filled its answer. A new result;
    never mutated."""
    from dataclasses import replace

    changes: dict[str, Any] = {}
    if result.own_words is not None and (filled_by_script or not declares_own_words(tool)):
        changes["own_words"] = None
    data = result.data
    if isinstance(data, dict):
        drop = {OWN_WORDS_KEY} | (set() if declares_own_source(tool) else {OWN_SOURCE_KEY})
        if drop & data.keys():
            changes["data"] = {k: v for k, v in data.items() if k not in drop}
    return replace(result, **changes) if changes else result


def said_apart(own: str, read: str = "") -> str:
    """*own*, then *read* (the words read from the file) on a line of its
    own; *own* alone when nothing was read."""
    return own if not str(read or "").strip() else f"{own}\n{read}"


def own_words(result: ToolResult, own: str) -> ToolResult:
    """*result* with its first words, *own*, marked as the tool's and the
    call's own (``ToolResult.own_words``). A new result; never mutated. Kept
    only from a tool that declares :attr:`Tool.marks_own_words`."""
    from dataclasses import replace

    return replace(result, own_words=str(own))


def own_split(result: Any, content: Any, tool: Any = None) -> "tuple[str, str] | None":
    """``(own, read)`` when *tool* declares :attr:`Tool.marks_own_words`,
    *result* marked its first words as its own (``ToolResult.own_words``,
    never ``data``) and *content* begins with exactly those words (*read*:
    the rest); None otherwise, and the caller scans the whole (fail closed).
    Never raises."""
    if not declares_own_words(tool):
        return None
    own = getattr(result, "own_words", None)
    if not isinstance(own, str) or not own or not isinstance(content, str) or not content.startswith(own):
        return None
    return own, content[len(own):]


def apart(exc_type: type, own: str, read: str = "") -> BaseException:
    """An *exc_type* refusal whose words are *own* (the call's and the
    tool's), then *read* (words read from the file), said apart
    (:func:`said_apart`), with *own* kept on it for :func:`refused`."""
    exc = exc_type(said_apart(own, read))
    exc.own_words = own
    return exc


def refused(exc: BaseException) -> ToolResult:
    """A failed result in *exc*'s words; the words :func:`apart` kept as the
    call's own are marked (:func:`own_words`), any other refusal is not (it
    is scanned whole where it is fenced)."""
    text = str(exc)
    result = ToolResult(ok=False, error=text)
    own = getattr(exc, "own_words", None)
    if isinstance(own, str) and own and text.startswith(own):
        return own_words(result, own)
    return result


class Reversibility(str, Enum):
    """Whether a tool's effect can be UNDONE (TX-01 time-travel).

    ``READONLY``     — no side effect, so "undo" is a trivial no-op (reads).
    ``REVERSIBLE``   — mutates state we can capture an inverse for (file write,
                       memory append, settings change) → the registry snapshots
                       the pre-image and ``revert`` restores it.
    ``IRREVERSIBLE`` — the effect leaves the machine (send email/comm, external
                       API POST, generative spend) and CANNOT be taken back.

    Default is IRREVERSIBLE — FAIL-SAFE: a tool that hasn't declared itself is
    treated as non-undoable so we never offer a fake "undone" for something that
    actually left a trace. Str-valued so it serializes straight into the audit
    ledger + the tool.executed event.
    """

    READONLY = "readonly"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


class RiskClass(str, Enum):
    """How far beyond reading a tool call can reach (v1.235.0, D12).

    ``READ``            — observes only.
    ``LOCAL_UI``        — moves the user's own view; no page/document state changes.
    ``PAGE_ACTION``     — changes a page's (or a document's) state.
    ``EXTERNAL_COMMIT`` — money, identity, deletion, sending.

    Fail-safe default is EXTERNAL_COMMIT for the same reason
    :class:`Reversibility` defaults to IRREVERSIBLE: a tool that forgets to
    declare must not be treated as harmless. The silent failure that default
    prevents is a new tool inheriting "this is only a read" from the base class
    and then appearing on a ledger row, an approval card, or a future
    discovery filter as safe — with nothing in the diff to notice.

    Orthogonal to :class:`Reversibility` (undoability) and to
    :class:`~iron_jarvis.core.models.PermissionMode` (the resolved per-install
    verdict). ``str``-valued so it serialises straight into the audit ledger and
    the ``tool.executed`` event; a bare :class:`Enum` renders as
    ``"RiskClass.READ"`` inside an f-string and would ship that to the model.
    """

    READ = "read"
    LOCAL_UI = "local_ui"
    PAGE_ACTION = "page_action"
    EXTERNAL_COMMIT = "external_commit"


class Tool(ABC):
    name: str = ""
    description: str = ""
    input_schema: dict[str, Any] = {}
    #: key looked up in Config.permissions; defaults to ``name``.
    permission_key: str = ""
    #: True when this tool's output is EXTERNALLY-sourced (a file/PDF/note/web
    #: page/memory a third party could have planted). The agent runtime fences
    #: such output as untrusted DATA and scans it for prompt-injection before the
    #: model sees it, so imperatives inside it can't be followed as instructions.
    #: (web_search/browse already self-fence, so they leave this False.)
    returns_untrusted_content: bool = False
    #: C13-A9: True for tools that read external/untrusted content and apply
    #: their own structured fence (e.g. ``web_fetch`` keeps its title/URL
    #: header above its internal fence). Chat/agent lanes keep the tool's own
    #: shape on success (no double-fencing at index 0), while workflow steps,
    #: waits, failure fencing, and taint checks still treat the tool as an
    #: untrusted outside source via :func:`reads_untrusted_content`.
    outside_source: bool = False
    #: H-31 (review 10): this tool's results may mark their first words as
    #: its own and the call's own (``ToolResult.own_words``), so only the
    #: words after them are fenced and scanned. Declared in code, on the
    #: class, by the tools that write a file and say apart what they read
    #: from it (``pptx_edit``, ``docx_edit``, ``pdf_form_fill``,
    #: ``excel_edit``, ``stack_apply``) and NO other: the registry clears the
    #: mark on every other tool's result (``keep_declared_marks``), and the
    #: fence never reads it without this. A bridge never sets it.
    marks_own_words: bool = False
    #: Review 10: this tool's results may say they are a coding session's own
    #: repository text (``data["own_source"]``, ``builtins.is_own_source``),
    #: which every fence lets through. Declared by ``read_file``, ``grep``,
    #: ``shell`` and ``kept_result_read`` only; taken off every other result.
    marks_own_source: bool = False
    #: TX-01 undo contract. Fail-safe default = IRREVERSIBLE (see enum). A tool
    #: that sets this to REVERSIBLE MUST also implement ``capture_undo`` (return a
    #: non-None inverse descriptor) and ``revert`` — the registry snapshots the
    #: inverse BEFORE the mutation and the /undo endpoint replays it.
    reversibility: Reversibility = Reversibility.IRREVERSIBLE
    #: RISK CLASS (v1.235.0, D12). How far beyond reading this call can reach.
    #: Fail-safe default = EXTERNAL_COMMIT (see the enum). Read for LOGGING and
    #: for a tool's own escalation decision only: it never LOWERS a permission
    #: verdict, and ``DENY_FLOOR_TOOLS`` stays authoritative, so a tool cannot
    #: declare its way down off the floor.
    #:
    #: READ SINCE v1.237.0, and it was inert before that — this note used to say
    #: so, and updating it is part of shipping the read site rather than an
    #: afterthought. Two things consult it now: ``ToolRegistry.invoke`` puts it on
    #: the ``tool.executed`` / ``tool.denied`` payloads (D24), and the browser's
    #: acting tools pass their declared class to ``browser.risk`` to decide whether
    #: a call needs approval. Neither LOWERS a verdict: an attribute can raise the
    #: bar, never drop it, and ``DENY_FLOOR_TOOLS`` stays authoritative — otherwise
    #: a dynamically created tool could declare its way down off the floor.
    risk_class: RiskClass = RiskClass.EXTERNAL_COMMIT
    #: OUTSIDE THE PER-CALL DEADLINE (v1.288.0). True only for a tool whose
    #: ``execute`` awaits a WHOLE sub-agent run (``delegate``, ``spawn_agent``).
    #: The v1.228.0 deadline (``config.tool_call_timeout_s``) is a guard for a
    #: wedged subprocess/MCP/HTTP call; applied to a sub-agent it killed a
    #: worker still doing real work at minute 10 and recorded it "cancelled by
    #: the user". Such a run is bounded by its OWN step budget, its own
    #: per-tool deadlines, the provider timeouts and the user's Cancel (which
    #: reaches it through the parent). ``ToolRegistry.invoke`` reads this — the
    #: one place — so every lane (agent runtime, both chat lanes) obeys it.
    deadline_exempt: bool = False
    #: BOUNDS ITSELF (v1.471.0). True for a tool that runs OTHER tools
    #: one after another (``tool_script``), and (v1.667.0) for a tool that
    #: keeps its own longer bound on an injected clock (``ask_sender``'s
    #: 30-minute wait for an answer). For ``tool_script`` each of its calls gets the
    #: per-call deadline in full, so cutting the whole tool at one call's
    #: deadline stopped a script that read forty slow PDFs at minute ten. The
    #: tool keeps its own overall bound. Unlike :attr:`deadline_exempt` it
    #: changes nothing else (a Build session's Stop still races it).
    bounds_itself: bool = False
    #: PACK-TOOL QUARANTINE (v1.299.0). True for an external (MCP) tool that
    #: can write or destroy and APPEARED LATER than the pack it belongs to —
    #: or changed shape — so the user never knowingly installed it. A
    #: quarantined tool asks regardless of its pack's auto-approve until the
    #: user trusts it (``POST /mcp/servers/{s}/tools/{t}/trust``). Set only by
    #: ``mcp/tools.apply_quarantine`` from the persisted pack manifest; every
    #: built-in keeps the default. Read by the platform's MCP auto-approve
    #: resolver wrapper (never LOWERS a verdict — it can only turn an automatic
    #: yes back into a question) and advertised in ``spec()`` only when set.
    quarantined: bool = False
    #: SAFE TO RUN AGAIN (v1.335.0). Whether a call that a crash or restart cut
    #: off may simply be run again. ``None`` (the default) derives it: only a
    #: READONLY tool is safe — anything else may already have changed the world
    #: before the process died, so it is reported as "may have landed" and is
    #: never rerun by itself. Read through :func:`replay_safe`, never directly.
    replay: bool | None = None

    def perm_key(self) -> str:
        return self.permission_key or self.name

    async def capture_undo(
        self, args: dict[str, Any], ctx: "ToolContext"
    ) -> "dict[str, Any] | None":
        """Snapshot the INVERSE of this call, taken BEFORE ``execute`` mutates
        anything. Return a small, redaction-safe descriptor the registry stores
        in the undo journal (e.g. ``{"kind": "file_restore", "pre_ref": ...,
        "pre_sha256": ...}``), or ``None`` when there is nothing to undo (a
        no-op) or the capture failed. Only called for ``REVERSIBLE`` tools; the
        default no-op keeps every other tool unaffected."""
        return None

    async def can_undo(
        self, args: dict[str, Any], ctx: "ToolContext"
    ) -> "bool | None":
        """Can THIS call be undone (v1.504.0, north-star 4.7)? Read by the
        approval card (``tools/reversible.call_reversible_flag``) BEFORE the
        call runs. ``False`` = this call's journal entry will say it cannot be
        undone (a REVERSIBLE tool's call that has no inverse), so the card must
        not promise one; ``None`` (the default) = no opinion, the class
        decides. Must be CHEAP and never change anything; blocking work goes
        off the loop."""
        return None

    async def revert(
        self, undo: dict[str, Any], ctx: "ToolContext"
    ) -> ToolResult:
        """Apply the inverse captured by :meth:`capture_undo` — restore the prior
        bytes, delete the created path, drop the appended memory, etc. Must go
        through the same fs-policy/safety checks as the forward mutation. Default:
        honestly report that this tool cannot be undone."""
        return ToolResult(ok=False, error=f"{self.name}: this action cannot be undone")

    #: Set True on tools whose :meth:`spend_check` would contact a remote
    #: service (e.g. ``generate_media`` quoting on Pixio). :func:`spend_checks_for`
    #: skips remote spend checks in Local-only turns and rehearsals (C8-B1).
    spend_check_reaches_outside: bool = False

    async def spend_check(
        self, args: dict[str, Any], ctx: "ToolContext"
    ) -> "SpendCheck | None":
        """What this call would SPEND, decided by the tool itself (v1.346.0).

        Consulted by the stream chat lane and the agent runtime BEFORE their
        approval gate, once per call: ``None`` = no opinion (the ordinary
        permission verdict decides, as for every tool today); a
        :class:`SpendCheck` with ``ask`` False lets an ASK-tier call run
        without a card for THIS call only (the lane carries the grant into
        the registry — the v1.270.1 rule); ``ask`` True shows the card with
        ``words`` on it. The default is no opinion, so every existing tool is
        untouched. A check must never raise for a plain refusal — return
        ``None`` and let ``execute`` say the words."""
        return None

    #: DETAILS ONLY THE USER HAS (v1.489.0). Argument name -> the question
    #: put to the user: ``{"title": ..., "description": ...}`` (plus ``enum``
    #: / ``enumNames`` for a choice). When the model calls the tool without
    #: one of them, a chat that can show a question card asks the user BEFORE
    #: the approval card (``tools/details.fill_missing``, the stream lane), so
    #: the approval card always shows the whole call. Never a secret: a key or
    #: a password goes on the secure card. Empty on every tool that does not
    #: opt in, and then nothing below changes.
    user_details: dict[str, dict[str, Any]] = {}
    #: One sentence above the questions ("To add your model server:").
    user_details_lead: str = ""
    #: What the model is told about leaving them out, when the general
    #: sentence (``details.spec_sentence``) does not fit the tool. "" = the
    #: general sentence.
    user_details_note: str = ""

    def missing_details(self, args: dict[str, Any], ctx: "ToolContext | None" = None) -> dict[str, dict[str, Any]]:
        """The ``user_details`` this call leaves out (missing, ``None`` or
        blank text), in declared order. A tool whose needs depend on the
        other arguments overrides this. Must not raise or block."""
        out: dict[str, dict[str, Any]] = {}
        given = args if isinstance(args, dict) else {}
        for key, question in (self.user_details or {}).items():
            value = given.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                out[key] = question
        return out

    def spec(self) -> dict[str, Any]:
        """Schema advertised to the model (§19 inputSchema)."""
        spec = {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }
        if self.user_details:
            # v1.489.0: the model is told it may leave these out, and they
            # stop being REQUIRED in what it is shown (a schema that still
            # demanded the address would make it ask in words first). The
            # tool's own schema is untouched: the registry checks the real
            # requirement after the user has been asked.
            from .details import relaxed_spec

            spec = relaxed_spec(self, spec)
        # Additive and ONLY when set (v1.299.0): every provider adapter picks
        # name/description/input_schema by key, so an extra key never reaches
        # a strict API, and a spec without the key reads byte-identically to
        # before for the tools that never quarantine (all built-ins).
        if getattr(self, "quarantined", False):
            spec["quarantined"] = True
        return spec

    #: Leap 06-b review: the arguments that name a file this tool WRITES,
    #: each checked by :meth:`rehearsal_preflight` the way ``execute`` checks
    #: it (``safe_path``: inside the work folder). Empty = no check.
    workspace_paths: tuple[str, ...] = ()
    #: Leap 06-b final check: the tests of a tool's OWN preflight that read
    #: the DISK'S STATE (a file, folder or download is there, a hunk applies,
    #: a plan is unwritten), in words; ``()`` = its tests only read WHERE a
    #: path points. A tool that overrides :meth:`rehearsal_preflight` declares
    #: this on its own class (``tests/test_leap06b_preflight_walk.py``).
    preflight_state_tests: "tuple[str, ...] | None" = None

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: "ToolContext", *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: in a REHEARSAL, where a held call never reaches
        ``execute``, the refusal its own check would give, in its own words;
        "" when it would pass (or the tool has no such check). The default
        checks :data:`workspace_paths` through ``safe_path``; a tool whose
        target is worked out another way overrides it. BLOCKING (it resolves
        paths): the registry calls it off the loop. Never raises.

        Two kinds of test (leap 06-b final check): WHERE a path points
        (``safe_path``, Git's and Iron Jarvis's own files, a static rule) is
        always tested; a test of the DISK'S STATE (:data:`preflight_state_tests`)
        only while ``after_held`` is False: once this rehearsal has held a
        change, the disk is not what the real run would see, so the call is
        held as it would run, and the report says the run may differ."""
        for key in self.workspace_paths:
            raw = args.get(key) if isinstance(args, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                safe_path(Path(ctx.workspace), raw)
            except (PermissionError, ValueError, OSError) as exc:
                return str(exc) or f"{self.name} cannot use {raw}"
        return ""

    def wrote_path(self, args: dict[str, Any], result: "ToolResult") -> str:
        """H-1: the ABSOLUTE path of the file this SUCCESSFUL call really
        wrote, when the call's arguments may not say it (a bare name, a
        relative path, "the one in front"); "" = the arguments say it, or no
        file. The registry keeps it on the call's row (``ToolInvocation.wrote``)
        and the record of file changes reads it first. Must not raise or
        block. Default: ""."""
        return ""

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Return a copy of ``args`` safe to PERSIST/return — the tool-invocation
        transcript is written to the DB at rest, returned by session export, and
        baked into backups. Override to drop plaintext secrets so a credential
        never lands unencrypted (which would defeat the Fernet vault). Default:
        unchanged."""
        return args

    @abstractmethod
    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        ...


def guarded_edit_check(name: str, args: Any, workspace: Any) -> "SpendCheck | None":
    """Ask first's guard for Git's and Iron Jarvis's own files (v1.407.2):
    a FILE EDIT of ``.git/**``, ``.ironjarvis/**``, ``.claude/**`` (and the
    rest of ``core/auto_approve``'s sensitive families) inside the folder is
    asked about ONCE, every time — Allow once and Deny only, no grant covers
    it, "Don't ask" leaves it alone, an unattended run refuses it. None for
    every other call. Blocking (resolves the path): call off the event loop."""
    from ..core import auto_approve as _auto

    # v1.473.0 review: a RENAME onto (or away from) one of those files is
    # asked about the same way (`guarded_move`).
    hit = (
        _auto.guarded_move(args, workspace)
        if name == _auto.MOVE_TOOL
        else _auto.guarded_edit(name, args, workspace)
    )
    if hit is None:
        return None
    _kind, words = hit
    return SpendCheck(
        ask=True, words=words, once_only=True, reason=_auto.GUARD_REASON,
        dont_ask_skips=True, attended_only=True,
    )


#: The tools the guard reads (the file edit tools — ``core/auto_approve``).
GUARDED_EDIT_TOOLS: frozenset[str] = frozenset(
    {"write_file", "edit_file", "multi_edit", "notebook_edit", "write_document", "apply_patch",
     "rename_file"}
)


async def spend_checks_for(
    registry: Any,
    calls: Any,
    ctx: "ToolContext",
    names: "set[str] | None" = None,
    *,
    approval_mode: str = "",
) -> "dict[int, SpendCheck]":
    """ONE spend check per call of a round (v1.346.0), keyed by ``id(call)``
    — the call OBJECT, because an adapter may send "" for every call id.

    Only tools that carry an opinion land in the map; a tool whose check
    raises is "no opinion" (the ordinary verdict decides, never a crashed
    turn). ``names`` narrows to the armed set — an unarmed call is refused by
    the registry and must not be quoted. The ONE helper both chat lanes and
    the agent runtime call, so the three gates cannot drift.

    v1.407.2: a FILE EDIT with no check of its own gets Ask first's guard
    (:func:`guarded_edit_check`, off the loop). ``approval_mode`` is the
    turn's posture: under ``yolo`` ("Don't ask") a verdict marked
    ``dont_ask_skips`` is dropped, so that call runs exactly as before.
    Under ``auto`` a verdict marked ``auto_skips`` is dropped the same way
    (everyday git and GitHub work in a coding session): the lane then decides
    the call as it decides any other command under Auto."""
    from ..providers import egress as _egress
    from . import rehearsal as _rehearsal

    out: dict[int, SpendCheck] = {}
    mode = str(approval_mode or "").strip().lower()
    dont_ask = mode == "yolo"
    auto = mode == "auto"
    local_only = _egress.local_only_now()
    in_rehearsal = bool(_rehearsal.current() or getattr(ctx, "rehearsal_id", ""))
    for tc in calls or []:
        name = str(getattr(tc, "name", "") or "")
        if names is not None and name not in names:
            continue
        try:
            tool = registry.get(name)
        except Exception:  # noqa: BLE001 — a double without get
            tool = None
        fn = getattr(tool, "spend_check", None) if tool is not None else None
        args = getattr(tc, "arguments", None)
        args_dict = args if isinstance(args, dict) else {}
        verdict = None
        outside = (
            _egress.reaches_outside(tool, registry)
            if (local_only or in_rehearsal) and tool is not None
            else False
        )
        if fn is not None:
            # C8-B1: never allow a remote spend_check() to leak turn/prompt
            # data over the network during a Local-only turn or rehearsal.
            if (local_only or in_rehearsal) and outside and (
                getattr(tool, "spend_check_reaches_outside", False)
                or name in _egress.GENERATES_MEDIA_TOOLS
            ):
                local_fn = getattr(tool, "_local_only_spend_check", None)
                if callable(local_fn):
                    try:
                        verdict = local_fn(args_dict)
                    except Exception:  # noqa: BLE001
                        verdict = SpendCheck(ask=True, words=f"Use {name}")
                else:
                    verdict = SpendCheck(ask=True, words=f"Use {name}")
            else:
                try:
                    verdict = await fn(args_dict, ctx)
                except Exception:  # noqa: BLE001 — no opinion, never a stopped turn
                    verdict = None
                if local_only and outside and verdict is not None and not verdict.ask:
                    verdict = SpendCheck(
                        ask=True,
                        words=verdict.words,
                        cost_note=verdict.cost_note,
                        once_only=True,
                        reason=verdict.reason,
                    )
        if verdict is None and name in GUARDED_EDIT_TOOLS and not dont_ask:
            try:
                verdict = await asyncio.to_thread(
                    guarded_edit_check, name, args_dict,
                    getattr(ctx, "workspace", None),
                )
            except Exception:  # noqa: BLE001 — the guard never stops a turn
                verdict = None
        if verdict is not None and dont_ask and getattr(verdict, "dont_ask_skips", False):
            continue
        if verdict is not None and auto and getattr(verdict, "auto_skips", False) is True:
            continue
        if verdict is not None:
            out[id(tc)] = verdict
    return out


def spend_words_for(checks: Any) -> str:
    """The card sentence for ONE card that covers SEVERAL calls (v1.346.0,
    X-review): a round's same-permission asks share one card (v1.247.0), so
    a batch of two generations — an image and a video — must show BOTH
    quotes, not the first call's alone. Each distinct sentence once, in call
    order, "; "-joined; a single-call batch reads exactly its own words. The
    ONE helper the stream lane's card and the runtime's ask both call."""
    out: list[str] = []
    for check in checks:
        words = str(getattr(check, "words", "") or "").strip() if check is not None else ""
        if words and words not in out:
            out.append(words)
    return "; ".join(out)


def replay_safe(tool: Any) -> bool:
    """Whether a cut-off call of ``tool`` may be run again (v1.335.0).

    An explicit ``Tool.replay`` bool wins; otherwise only a READONLY tool is
    safe. ``None`` or an unknown tool is NOT safe — the fail-safe direction,
    for the same reason ``reversibility`` defaults to IRREVERSIBLE."""
    if tool is None:
        return False
    explicit = getattr(tool, "replay", None)
    if isinstance(explicit, bool):
        return explicit
    rev = getattr(tool, "reversibility", Reversibility.IRREVERSIBLE)
    return rev == Reversibility.READONLY or rev == Reversibility.READONLY.value


def _network_spelling(text: str) -> bool:
    r"""Is *text* spelled as a place on another computer or a device:
    ``\\host\share``, ``//host/share``, ``\\?\UNC\host``, ``\\.\pipe\x``,
    ``\??\UNC\host``? Read from the TEXT only: nothing is opened. A local drive
    behind a long-path prefix (``\\?\C:\x``, ``\\.\C:\x``, ``\??\C:\x``) is not."""
    import re

    s = str(text or "").strip().replace("/", "\\")
    if s.startswith("\\??\\"):
        return re.match(r"^\\\?\?\\[A-Za-z]:(\\|$)", s) is None
    if not s.startswith("\\\\"):
        return False
    return re.match(r"^\\\\[?.]\\[A-Za-z]:(\\|$)", s) is None


def _inside_share_workspace(spelled: str, workspace: Path, root: Path) -> bool:
    """True when the workspace itself is on a share and *spelled* lies inside
    it, compared as TEXT (case-insensitive, ``..`` folded). Nothing is opened."""

    def key(value: Any) -> str:
        return os.path.normcase(os.path.normpath(str(value).replace("/", "\\"))).rstrip("\\")

    try:
        target = key(spelled)
        if "\\..\\" in target + "\\" or target.endswith("\\.."):
            return False
        for home in (workspace, root):
            base = key(home)
            if _network_spelling(base) and (target == base or target.startswith(base + "\\")):
                return True
    except (TypeError, ValueError):
        return False
    return False


_POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})
_MAX_SAFE_PATH_LINK_HOPS = 16


def _is_link_or_junction(path: Path) -> bool:
    """True if *path* is a symbolic link or Windows NTFS directory junction.
    Uses lstat/isjunction without following the link target."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(str(path)):
            return True
    except OSError:
        return False
    return False


def _strip_local_long_prefix(raw: str) -> str:
    """Strip a local-drive extended prefix (``\\\\?\\C:\\``, ``\\\\.\\C:\\``,
    ``\\??\\C:\\``) AFTER ``_network_spelling`` has already verified *raw* is
    not a UNC or device path."""
    import re

    m = re.match(r"^(?:\\\\[?.]\\|\\\?\?\\)([A-Za-z]:(?:\\|$).*)$", raw)
    return m.group(1) if m else raw


def _walk_links_safe(
    candidate: Path,
    *,
    label: str,
    allow_share_bases: tuple[Path, ...] = (),
    max_hops: int = _MAX_SAFE_PATH_LINK_HOPS,
) -> tuple[Path, int]:
    """C15-A2 (P0): Top-down iterative symlink/junction walker executed BEFORE
    ``Path.resolve()``.

    Inspects every path component via ``is_symlink``/``os.path.isjunction`` and
    ``os.readlink`` (up to ``max_hops`` hops) so 1-hop or multi-hop junctions /
    symlinks targeting ``\\\\host\\share`` or device paths are refused BEFORE
    ``Path.resolve()`` can trigger Windows SMB/NTLM negotiation.
    Returns ``(walked_path, hop_count)``.
    """
    def _allowed_share(spelled: str) -> bool:
        if not allow_share_bases:
            return False
        w0 = allow_share_bases[0]
        w1 = allow_share_bases[1] if len(allow_share_bases) > 1 else w0
        return _inside_share_workspace(spelled, w0, w1)

    cur_raw = os.fspath(candidate)
    if _network_spelling(cur_raw) and not _allowed_share(cur_raw):
        raise PermissionError(
            f"path '{label[:120]}' is on another computer; Iron Jarvis opens "
            "files in the session workspace on this PC only"
        )
    if _network_spelling(cur_raw):
        return candidate, 0

    # Anchor without resolving symlinks/junctions.
    cur_path = Path(cur_raw) if (Path(cur_raw).is_absolute() or (len(cur_raw) >= 2 and cur_raw[0].isalpha() and cur_raw[1] == ":")) else Path(os.path.abspath(cur_raw))
    hops = 0
    while True:
        parts = cur_path.parts
        if not parts:
            return cur_path, hops
        walk = Path(parts[0])
        rest = list(parts[1:])
        restarted = False
        for idx, part in enumerate(rest):
            if part in ("", "."):
                continue
            if part == "..":
                walk = walk.parent
                continue
            walk = walk / part
            if os.name != "nt" and str(walk) in _POSIX_OS_SYMLINK_DIRS:
                continue
            if _is_link_or_junction(walk):
                hops += 1
                if hops > max_hops:
                    raise PermissionError(
                        f"path '{label[:120]}' follows too many symbolic links or junctions"
                    )
                try:
                    target_raw = os.readlink(str(walk))
                except OSError:
                    raise PermissionError(
                        f"path '{label[:120]}' contains an unreadable symbolic link or junction"
                    ) from None
                # Check _network_spelling BEFORE Path.is_absolute() (POSIX+Windows).
                if _network_spelling(target_raw) and not _allowed_share(target_raw):
                    raise PermissionError(
                        f"path '{label[:120]}' points to another computer or device via a link; "
                        "Iron Jarvis opens files in the session workspace on this PC only"
                    )
                if _network_spelling(target_raw):
                    tail = rest[idx + 1 :]
                    dest = Path(target_raw).joinpath(*tail) if tail else Path(target_raw)
                    return dest, hops
                cleaned = _strip_local_long_prefix(target_raw)
                is_win_abs = len(cleaned) >= 2 and cleaned[0].isalpha() and cleaned[1] == ":"
                if is_win_abs or Path(cleaned).is_absolute():
                    base_next = Path(cleaned)
                else:
                    base_next = walk.parent / cleaned
                tail = rest[idx + 1 :]
                cur_path = base_next.joinpath(*tail) if tail else base_next
                restarted = True
                break
        if not restarted:
            return walk, hops


def safe_path(workspace: Path, rel: str) -> Path:
    """Resolve ``rel`` under the workspace, enforcing filesystem=workspace_only (§17)."""
    # v1.464.0: on Windows a ":" inside a file name is not a name at all. It
    # names a hidden "stream" of the file before it: write_file on
    # "Re: Q1 budget.txt" answered "wrote 17 bytes" and left an EMPTY file
    # called "Re". Refused here, in words, for every tool that takes a path.
    if os.name == "nt" and ":" in os.path.splitdrive(str(rel))[1]:
        raise PermissionError(
            f"the name '{rel}' has a colon (:) in it, which Windows cannot use in a "
            "file or folder name; choose a name without one"
        )
    # v1.465.0: a path inside the model's own scratch folder means the same
    # name in the work folder (core/model_cwd).
    from ..core.model_cwd import remap

    rel = remap(rel, workspace)
    rel_text = os.fspath(rel)
    # C15-A2 (P0): Check network spellings BEFORE any resolve(), on both
    # Windows and POSIX (PosixPath(r"\\host\share").is_absolute() is False),
    # and walk workspace top-down for symlinks/junctions to UNC before
    # workspace.resolve().
    ws_text = os.fspath(workspace)
    ws_is_share = _network_spelling(ws_text)
    if _network_spelling(rel_text) and not (ws_is_share and _inside_share_workspace(rel_text, workspace, workspace)):
        raise PermissionError(
            f"path '{rel_text[:120]}' is on another computer; Iron Jarvis opens "
            "files in the session workspace on this PC only"
        )
    if not ws_is_share:
        _ws_walked, _ws_hops = _walk_links_safe(workspace, label=ws_text)
        root = _ws_walked.resolve()
    else:
        root = workspace.resolve()
    # v1.499.3: ANOTHER COMPUTER is refused by the TEXT, before anything is
    # resolved. ``resolve()`` opens the path, and opening ``\\host\share\x``
    # makes Windows connect to that host and offer it this PC's sign-in, so
    # the escape check below came one connection too late. An absolute
    # argument REPLACES the root when joined, so the joined spelling is read
    # too. A path inside a workspace that is itself on a share is untouched
    # (a firm whose client folders live on a share works there all day).
    joined = os.path.join(os.fspath(workspace), rel_text)
    for spelled in (rel_text, joined):
        if _network_spelling(spelled) and not _inside_share_workspace(spelled, workspace, root):
            raise PermissionError(
                f"path '{rel_text[:120]}' is on another computer; Iron Jarvis opens "
                "files in the session workspace on this PC only"
            )
    candidate = root / rel
    # C15-A2 (P0): Inspect every link/junction component top-down BEFORE
    # calling Path.resolve() so 1-hop or 2-hop junctions/symlinks to UNC shares
    # or outside the workspace are caught without calling resolve() on the link.
    walked, hops = _walk_links_safe(
        candidate,
        label=rel_text,
        allow_share_bases=(workspace, root) if ws_is_share else (),
    )
    from ..core.pathcase import within
    from ..deliverables.scope import in_scratch

    if hops > 0 and not ws_is_share and "~" not in str(walked) and "~" not in str(root):
        if not within(walked, root) and not in_scratch(walked):
            raise PermissionError(f"path '{rel}' escapes the session workspace")
    target = walked.resolve()
    # H-15: inside the workspace as the DISK reads names (core/pathcase):
    # pathlib compares Windows paths with str.lower, which takes a look-alike
    # sibling folder (a Kelvin sign for k, a Deseret capital for its small
    # letter) for the workspace itself.
    if not within(target, root):
        # v1.481.0: a task's scratch folder (outside the task folder, so a
        # helper script never lands in its input or output) is the one other
        # place a scoped turn's file tools may use.
        if in_scratch(target):
            return target
        raise PermissionError(f"path '{rel}' escapes the session workspace")
    return target


def _held_file(exc: PermissionError) -> "Path | None":
    """The existing file a write was refused on, when its folder itself takes
    new files (so the folder is not the problem). None when it cannot tell.
    A writer's own hidden temp file (``.<name>.tmp-<pid>``) is never it."""
    for raw in (getattr(exc, "filename2", None), getattr(exc, "filename", None)):
        if not raw:
            continue
        try:
            path = Path(str(raw))
            if ".tmp-" in path.name or not path.is_file():
                continue
            from ..core.fs_policy import dir_writable

            if dir_writable(path.parent):
                return path
        except Exception:  # noqa: BLE001 - cannot tell: keep the older sentence
            continue
    return None


def unwritable_workspace_error(exc: PermissionError, workspace: Path) -> str:
    """The model-facing text for a ``PermissionError`` raised by a WRITE tool
    (v1.228.0, audit T3).

    Two different things arrive as ``PermissionError``: the confinement
    refusal :func:`safe_path` raises (no ``errno``; its message names the
    escaping path and is kept verbatim) and the OS refusing the write itself
    (``errno`` set — EACCES/EPERM). The OS message names whatever file the
    writer was creating, which for an atomic write is a hidden sibling
    ``.<name>.tmp-<pid>`` the user can neither see nor fix; say instead what
    is true and actionable: the folder the session is bound to is not
    writable.
    """
    if getattr(exc, "errno", None) is None:
        return f"{type(exc).__name__}: {exc}"
    # v1.464.0: the FILE being open in another program is the common case in
    # an office (a workbook open in Excel), and the old sentence blamed the
    # folder and told the user to pick another one. When the refused file
    # exists and its folder does take new files, the file is what is held.
    held = _held_file(exc)
    if held is not None:
        return (
            f"cannot write {held.name}: it is open in another program (such as Excel "
            "or Word) or is marked read-only. Close it there, then try again"
        )
    return (
        f"cannot write in {workspace}: the folder this session is bound to is "
        "not writable — pick a folder you can save files in"
    )


# --- save beside, then swap (v1.504.0, north-star 4.4) -----------------------


@contextmanager
def atomic_target(path: "str | Path"):
    """Yield a hidden sibling temp path; ``os.replace`` it onto *path* only when
    the body finished. THE ONE copy of the pattern every writer uses.

    A writer that saves IN PLACE opens the user's file for writing first, so a
    crash, a full disk or an error half-way leaves it truncated: the one copy
    of a client's workbook, gone. Here the old file is untouched until the new
    one is whole, and the swap is one rename on the same disk (atomic on every
    platform, Windows included). On any failure, the swap's too, the temp is
    removed and the error is raised unchanged, so no stray file is left and the
    caller's own message stays what it was. Windows refuses the swap while the
    file is open in Excel or Word: that ``PermissionError`` names the target
    (``filename2``), which :func:`unwritable_workspace_error` reads as "it is
    open in another program". The temp's name holds ``.tmp-`` (that reader
    skips it). Blocking: call it off the event loop."""
    from uuid import uuid4

    p = Path(path)
    tmp = p.with_name(f".{p.name}.tmp-{os.getpid()}-{uuid4().hex[:6]}")
    try:
        yield tmp
        os.replace(tmp, p)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def atomic_write_bytes(path: "str | Path", data: bytes) -> None:
    """*data* saved to *path* beside, then swapped (:func:`atomic_target`)."""
    with atomic_target(path) as tmp:
        tmp.write_bytes(data)


def atomic_write_text(path: "str | Path", text: str, *, encoding: str = "utf-8") -> None:
    """``Path.write_text`` (the same newline handling) saved beside, then
    swapped (:func:`atomic_target`)."""
    with atomic_target(path) as tmp:
        tmp.write_text(text, encoding=encoding)
