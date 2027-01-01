"""ONE builder for every chat prompt (the intelligence plan, release 12).

Plain chat had two hand-kept copies of its prompt: the POST lane
(``daemon/chat_turn.run_chat_turn``: the phone, other computers, scripts) and
the stream lane (``daemon/routes/chat.stream_chat_turn``: the chat page, the
Build pane, the browser sidebar). They were kept equal by hundreds of
"MIRROR NOTE (lock-step)" comments, and a change made in one lane only was
a bug that looked fixed. Both lanes now build their prompt with
:class:`ChatPrompt`, part by part, in the order :data:`PARTS` names, and
``tests/test_intel_12_one_builder.py`` drives both real lanes and compares
what the model is sent.

WHAT A LANE STILL DOES ITSELF: when to wait and for what (the stream lane
races every slow step against Stop and announces it with a phase frame), and
which tools the reply holds. Those are real differences, not copies: the
stream lane can show a card and so may hold tools that ask first; the POST
lane can ask nobody. The builder is handed what each lane holds and says
only what is true for it (``can_ask``).

THE PARTS use the names a coding session's parts list already has
(:data:`iron_jarvis.harness.components.COMPONENTS`): each plain chat part is
filed under the component it plays (who it is, its guardrails, what it
remembers, how to use its tools, who can take the work, extensions' own
notes), and under the part of release 6's "what each reply used" record
(``context/breakdown``) it is counted in.

THE SHORT VARIANT (:func:`holds_little`): a model that release 9 MEASURED as
holding little gets shorter wording for three parts that are large and
optional (the drafts fence, the charts fence and the lookup's brief). Every
part marked ``keep`` (who it is, where it runs, who it works for, the
browser's untrusted fence, the grounding, Local only, approvals, low trust,
the app's block markers) is the same bytes in both variants. A model that
was not measured, or was measured as holding more, gets today's prompt, byte
for byte.

Nothing here blocks or raises on a reply's path: :func:`holds_little` reads
one cached profile (a ``stat`` at most) and the lanes call it off the loop.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import Any, Callable

from ..context.prefix import held as _held
from ..context.prefix import own as _own
from ..context.prefix import standing as _standing

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Part:
    """One part of a plain chat prompt.

    ``component``: the coding session's component it plays
    (``harness.components.COMPONENTS``). ``counted``: the part of release 6's
    record it is counted in ("" = Iron Jarvis's own instructions, counted as
    the system part). ``keep``: a safety or trust part, never shortened or
    dropped. ``short``: the short variant words it shorter."""

    name: str
    component: str
    counted: str = ""
    keep: bool = False
    short: bool = False
    where: str = "system"  # "system", "beside" (rides beside the newest message) or "swap"


#: Every part, in the order both lanes build it. A lane that skips one, or
#: builds it in another order, sends another prompt: the equality test sees it.
PARTS: tuple[Part, ...] = (
    Part("persona", "system_prompt", keep=True),
    Part("environment", "system_prompt", keep=True),  # where the model runs; the exits
    Part("profile", "memory", "memory", keep=True),  # who it works for: the identity spine
    Part("drafts", "tool_guidance", short=True),
    Part("charts", "tool_guidance", short=True),
    Part("browser", "guardrails", keep=True),  # the tab's title and address, fenced as untrusted
    Part("grounding", "memory", "memory", keep=True),  # project, folder rules, lessons, client, memory
    Part("ceiling", "guardrails", keep=True),  # the browser sidebar only (stream lane)
    Part("text_only", "guardrails", keep=True, where="swap"),
    Part("coding_exits", "guardrails", keep=True, where="swap"),
    Part("brain_without_tools", "memory", "memory", keep=True, where="swap"),
    Part("attachments", "memory", "attachments", keep=True, where="beside"),
    Part("page", "memory", "attachments", keep=True, where="beside"),
    Part("resources", "plugins", "attachments", keep=True, where="beside"),
    Part("refs", "memory", "attachments", keep=True, where="beside"),
    # Idea 39 (39-c): the report the person's newest message answers, and
    # which record "it" is (``agents/report_shape.answer_lines``).
    Part("report", "memory", "attachments", keep=True, where="beside"),
    Part("skill", "skills", "skills", keep=True, where="beside"),
    Part("roster", "sub_agents", keep=True),
    Part("folder", "memory", "project", keep=True),
    Part("deliverables", "tool_guidance", "project", keep=True),
    Part("coding", "tool_guidance", "rules", keep=True),
    Part("summary", "memory", "summary", keep=True),
    Part("briefs", "tool_guidance", short=True),  # the lookup's brief is shortened; the others are kept
    Part("tools", "tool_guidance", keep=True, where="beside"),  # with the approval lines
    Part("low_trust", "guardrails", keep=True),
    Part("looked_up", "tool_guidance", keep=True, where="beside"),
    Part("app_notes", "plugins", keep=True),
)
PART_NAMES: tuple[str, ...] = tuple(p.name for p in PARTS)
BY_NAME: dict[str, Part] = {p.name: p for p in PARTS}
#: The parts that ALWAYS bring material from outside this PC's own memory
#: into what rides beside a message: the page, an app's resources, a
#: pointed-to chat. A block that holds any of them is never held for a later
#: reply (v1.630.0, ``daemon/chat_notes``; :attr:`ChatPrompt.outside`, which
#: also answers for an attached file's text, the memory profile's block and
#: everything that was found for the question other than this PC's own
#: memory recall).
OUTSIDE_PARTS: frozenset[str] = frozenset({"page", "resources", "refs"})


# --------------------------------------------------------------------------- #
# The short variant
# --------------------------------------------------------------------------- #
#: A model holds little when release 9's HOLD probe BRACKETED it (a larger
#: made-up text really failed: ``holds_more == 0``) at a size under this many
#: characters: exactly the models the Model servers card shows as "Holds
#: about 5 pages at once" or fewer (``envelope/plain``: pages of
#: ``probes.PAGE_CHARS``, 3,000 characters, rounded). WHY THIS NUMBER: the
#: instructions and tool definitions of an ordinary plain chat reply measure
#: about 12,200 characters before one earlier message (``tests/fixtures/
#: intel_12_prompt_goldens.json``: the file readers armed, 2,377 + 2,063 +
#: 7,759; the lookup on, 4,109 + 1,898 + 6,440). Under 16,500 they fill about
#: three quarters or more of what the model was proven to read back, so every
#: character they give up is room for the conversation. "At least N" (the
#: largest size tried passed, ``holds_more == 1``) is not a measurement of
#: holding little, and neither is a model nothing measured: both keep
#: today's prompt.
SHORT_BELOW_CHARS = 16_500


def holds_little_profile(profile: Any) -> bool:
    """Was this capability profile MEASURED as holding little? Never raises."""
    try:
        if profile is None or not profile.field_measured("holds_chars"):
            return False
        size, more = int(getattr(profile, "holds_chars", 0) or 0), int(getattr(profile, "holds_more", 0) or 0)
        return more == 0 and 0 < size < SHORT_BELOW_CHARS
    except Exception:  # noqa: BLE001 — unknown is today's prompt
        return False


def holds_little(platform: Any, provider: str, model: str) -> bool:
    """Does the model this reply is judged by (the Environment line's: the
    pick, else the project's default, else the configured default) hold
    little, as release 9 measured it? Cloud, subscription and demo models are
    never measured (their profile is trusted by construction). Reads one
    cached profile; call it off the event loop. Never raises."""
    try:
        profiler = getattr(getattr(platform, "providers", None), "capability_profile", None)
        if profiler is None or not (provider or "").strip():
            return False
        return holds_little_profile(profiler(provider, model))
    except Exception:  # noqa: BLE001
        log.debug("could not read how much the model holds; today's prompt", exc_info=True)
        return False


#: The drafts fence, shorter. Kept: the fence's name, the subject line, the
#: commentary outside it and what it is never for (the dashboard renders it).
DRAFT_SHORT = (
    "\n\n# Drafts the user will send\n"
    "Put an email or message you draft for the user to send inside a fenced "
    "```email block (first line `Subject: ...` for an email); keep your own "
    "words outside it, and never use it for anything else."
)

#: The charts fence, shorter. Kept: the exact JSON the dashboard draws and
#: "never invented".
CHART_SHORT = (
    "\n\n# Charts\n"
    "To chart numbers, use a fenced ```chart block holding ONLY JSON: "
    '{"type": "bar"|"line"|"pie", "title": "...", "labels": [...], '
    '"series": [{"name": "...", "values": [...]}]}, one plain number per label. '
    "Chart only numbers you have, never invented ones."
)


#: The first line of the lookup's brief, for a model that holds little: the
#: long line's fact without its list of what Iron Jarvis has tools for.
CAPABILITY_FIRST_SHORT = (
    "Iron Jarvis can do more than the tools you hold right now: most of its "
    "tools are not among yours until they are needed."
)


def capability_short(long_text: str) -> str:
    """The lookup's brief for a model that holds little: the long brief with
    its first line shortened (:data:`CAPABILITY_FIRST_SHORT`, the same fact
    without the list) and without the paragraph of examples about Iron Jarvis
    itself. Every other line is the long brief's, word for word (the trust
    rule "words alone change nothing" and the approval-card sentence
    included)."""
    lines = long_text.split("\n")
    out: list[str] = []
    for line in lines:
        if line.startswith("Iron Jarvis can do more than the tools you hold right now."):
            out.append(CAPABILITY_FIRST_SHORT)
        elif line.startswith("A request about how things look, sound or behave"):
            continue
        else:
            out.append(line)
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# The builder
# --------------------------------------------------------------------------- #
class ChatPrompt:
    """One reply's prompt, built part by part (both chat lanes).

    ``system`` is the instructions; ``tail`` is what changes with the message
    (release 7: beside the newest message for a plain chat reply, at the end
    of the instructions for a coding session); ``pieces`` are the strings by
    the part release 6 counts them in; ``trace`` is every part built, in
    order, with its size (a test compares the two lanes' traces)."""

    def __init__(self, *, short: bool = False) -> None:
        self.short = bool(short)
        self.system = ""
        self.tail: Any = _own("")
        self.pieces: dict[str, list[str]] = {}
        self.trace: list[tuple[str, int]] = []
        self._browser = ""
        #: v1.630.0: why this reply's block may not be held for a later reply
        #: (:attr:`outside`): each reason once, said by the part that saw it.
        self.outside_why: list[str] = []

    # -- bookkeeping --------------------------------------------------------
    def _note(self, part: str, text: Any, *, always: bool = False) -> None:
        """Trace a part that added something (or, ``always``, a step every
        reply of its kind takes: a swap, the grounding, the Tools seam)."""
        assert part in BY_NAME, part  # a new part is named in PARTS first
        size = len(str(text or ""))
        if size or always:
            self.trace.append((part, size))

    def _piece(self, kind: str, text: Any) -> None:
        self.pieces.setdefault(kind, []).append(text)

    def _sys(self, part: str, text: Any) -> None:
        text = str(text or "")
        self.system += text
        self._note(part, text)

    def whole(self) -> str:
        """Everything this reply is sent as instructions, as the compaction
        and the planner price it (``system + tail``)."""
        return self.system + self.tail

    @property
    def outside(self) -> bool:
        """Does what rides beside this message hold ANYTHING but the app's
        own lines and this PC's own memory recall? True for the page, an
        app's resources and a pointed-to chat (:data:`OUTSIDE_PARTS`, read
        off the trace, so a part both lanes build is answered the same for
        both), for an attached file's TEXT (a section that only names the
        conversation's files is the app's own line), for a memory profile's
        block (its guide and notes come from a memory base), and for what
        was found for the question when that is more than a recall that
        asked only this PC's own memory: project knowledge (documents'
        text), the project's recent activity, earlier work on record, a
        connected memory's notes, or a recall that asked a memory base that
        is not on this PC; and for the description of a skill the message
        fits (a skill file's own text). Such a block is never held for a
        later reply (``daemon/chat_notes``). What a recall of this PC's own
        memory found IS held: it can quote short snippets of indexed files
        and of other chats."""
        return bool(self.outside_why) or any(size and part in OUTSIDE_PARTS for part, size in self.trace)

    def _outside(self, why: str) -> None:
        if why not in self.outside_why:
            self.outside_why.append(why)

    # -- the head -----------------------------------------------------------
    def head(self, *, persona: str, where_line: str, profile: str, coding: bool, browser: str) -> None:
        """Who it is, where it runs and its exits, who it works for (the
        identity spine, right after the persona), the two fences (never on a
        coding turn) and the browser section."""
        from . import chat_turn as ct

        self.system = persona
        self._note("persona", persona, always=True)
        self._sys("environment", "\n\n# Environment\n" + where_line + ct._ENV_EXIT_LINES)
        self._piece("memory", profile)
        self._sys("profile", profile)
        if not coding:
            self._sys("drafts", DRAFT_SHORT if self.short else ct.DRAFT_BLOCK)
            self._sys("charts", CHART_SHORT if self.short else ct.CHART_BLOCK)
        self._browser = browser
        self._sys("browser", browser)

    def grounding(self, grounding: Any, brain: Any, body: Any, platform: Any) -> None:
        """The brain's rules (its own words, beside the message), the stable
        grounding in the head, what was found for the question and the
        page-step lines in the tail."""
        from . import chat_turn as ct

        self.tail = _own(brain.block)
        stable = grounding.stable()
        self.system += stable
        self.tail += grounding.query()
        self.tail += _own(ct.page_steps_block(body, platform))
        self._note("grounding", stable, always=True)
        # v1.630.0: what a later reply may be sent again (:attr:`outside`).
        # Read here, where the grounding is in hand: ONLY a recall that
        # asked this PC's own memory, and nothing else that was found.
        if str(getattr(brain, "block", "") or "").strip():
            self._outside("memory profile")
        for name in ("project_query", "work", "connector"):
            if str(getattr(grounding, name, "") or "").strip():
                self._outside(name)
        if str(getattr(grounding, "fabric", "") or "").strip() and not getattr(grounding, "fabric_local", False):
            self._outside("recall")

    def ceiling(self, line: str) -> None:
        """The browser sidebar's one line (a turn cut to the browser's tools)."""
        self._sys("ceiling", "\n\n" + line)

    def text_only(self) -> None:
        """A model that cannot use tools: the exit lines and the browser
        section swapped for their tool-free words."""
        from . import chat_turn as ct

        self.system = ct.text_only_system(self.system, self._browser)
        self._note("text_only", self.system, always=True)

    def coding_exits(self, harness: Any) -> None:
        """A coding session hands work to nobody: its exit lines go."""
        from . import chat_turn as ct

        self.system = harness.system_without_exits(self.system, ct._ENV_EXIT_LINES)
        self._note("coding_exits", self.system, always=True)

    def brain_without_tools(self, brain: Any) -> None:
        """A turn that holds no memory tool gets rules that name none."""
        if brain.block:
            self.tail = self.tail.replace(brain.block, brain.without_tools(), 1)
        self._note("brain_without_tools", brain.block)

    # -- what came with the message -----------------------------------------
    def attachments(self, stable: Any, attach_block: Any) -> None:
        if attach_block:
            attached = stable.attached(attach_block)
            self.tail += attached
            self._piece("attachments", str(attached))
            self._note("attachments", attached)
            # v1.630.0: a file's own TEXT is outside material; the lines that
            # only name the conversation's files are the app's own. A block
            # that cannot say which (no halves) counts as text.
            files = getattr(attach_block, "files", None)
            if files is None or str(files).strip():
                self._outside("attachments")

    def page(self, page: str) -> None:
        self.tail += _own(page)  # it carries its own fence
        self._piece("attachments", page)
        self._note("page", page)

    def resources(self, block: str) -> None:
        if block:
            self.tail += "\n\n# Resources from the user's apps (attached this turn)" + block
            self._piece("attachments", block)
            self._note("resources", block)

    def refs(self, block: str) -> None:
        self.tail += _own(block)  # it carries its own fence
        if block:
            self._piece("attachments", block)
        self._note("refs", block)

    def report(self, text: str) -> None:
        """Idea 39 (39-c): the report being answered, said beside the newest
        message (the app's own words: the record's kind and name, and the one
        tool that changes it or where it is changed)."""
        if text:
            self.tail += _own(text)
            self._piece("attachments", text)
        self._note("report", text)

    def skill(self, name: str, playbook: str) -> None:
        """The "/" skill's playbook: the person's own request, held at the end."""
        text = f"\n\n# Skill invoked by the user: {name}\nFOLLOW this playbook for this request.\n" + playbook
        self.tail += _held(text)
        self._piece("skills", text)
        self._note("skill", text)

    # -- the rest of the head -------------------------------------------------
    def roster(self, grounding: Any) -> None:
        """Who can take the work and the saved workflows (the roster rides
        beside the newest message for a plain chat reply)."""
        after = grounding.after_skill()
        self.system += after
        self.tail += _standing(grounding.live_last())  # v1.630.0: it follows no message's words
        self._note("roster", after)

    def folder(self, text: str) -> None:
        self._sys("folder", text)
        self._piece("project", text)

    def deliverables(self, text: str) -> None:
        self._sys("deliverables", text)
        self._piece("project", text)

    def coding(self, rules: str, harness: Any) -> None:
        self._sys("coding", rules + harness.block())

    def split(self, ctx_system: str) -> None:
        """After the compaction: what it added (a stored summary) joins the head."""
        from . import chat_turn as ct

        self.system, self.tail = ct.split_query_tail(ctx_system, self.system, self.tail)

    def summary(self, plan: Any) -> None:
        if plan.recap:
            self._sys("summary", "\n\n" + plan.recap)

    # -- the Tools seam -------------------------------------------------------
    def briefs(self, stable: Any, held: Any, platform: Any, skills_fit: str = "") -> None:
        """The briefs that follow a tool the reply holds: the browser agent's,
        the browsing preferences, the memory brief, the skill brief, the
        lookup's brief (in the head: it follows the setting) and the skills
        this message fits. A brief beside no such tool is never sent."""
        from . import chat_turn as ct

        start = len(self.system)
        # v1.630.0: these four follow a TOOL the reply holds, never this
        # message's words (``StableTurn.tool_briefs``: a chat whose blocks
        # are kept in place sends them once a request, in the instructions).
        follows = getattr(stable, "tool_briefs", None)
        with follows() if callable(follows) else contextlib.nullcontext():
            if ct._is_browser_agent_turn(held):
                self.system += stable.later("\n\n" + ct.browser_agent_block(held))
            prefs = ct.browsing_preferences_block(platform.config, held, event_bus=platform.event_bus)
            if prefs:
                self.system += stable.later("\n\n" + prefs)
            pref = ct.preference_block(held)
            if pref:
                self.system += stable.later("\n\n" + pref)
            skill = ct.skill_block(held)
            if skill:
                self.system += stable.later("\n\n" + skill)
        cap = ct.capability_block(held, platform.config)
        if cap:
            self.system += "\n\n" + (capability_short(cap) if self.short else cap)
        if skills_fit:
            self.system += stable.later("\n\n" + skills_fit)
            # v1.630.0: a skill's own description is text from a skill file,
            # not the app's own words: a block that carries it is never held.
            self._outside("skills")
        self._note("briefs", self.system[start:])

    def tools(self, stable: Any, facts: "Callable[[], ToolFacts]") -> None:
        """The Tools section: BUILT WHEN THE REQUEST IS SENT (release 7), from
        the tool list as it stands then (``facts`` is read at that moment).
        A coding session's tree is its tool guidance: it never gets this."""
        self.system += stable.when_sent(lambda: tools_section(stable, facts()))
        self._note("tools", "", always=True)

    def low_trust(self) -> None:
        """A turn from an unattended door (the phone's poller): one sentence."""
        from ..core.trust import LOW_TRUST_PROMPT

        self._sys("low_trust", "\n\n" + LOW_TRUST_PROMPT)

    def looked_up(self, stable: Any, section: str) -> None:
        if section:
            self.system += stable.later("\n\n" + section)
        self._note("looked_up", section)

    def app_notes(self, notes: str) -> None:
        self._sys("app_notes", notes)


@dataclass
class ToolFacts:
    """What the Tools section says, read when the request is sent."""

    explicit: list            # the tools the user armed for this chat
    auto_armed: list          # chosen from the request
    conn_tools: list          # an extension's tools the user switched on
    armed: Any                # every tool armed without a card
    held: Any                 # every tool the reply holds (armed + asks first)
    ask_armed: Any = ()       # the tools that ask first (the stream lane only)
    can_ask: bool = False     # this lane can show a card
    approval_mode: str = ""
    media_unready: bool = False
    tool_ws: Any = None
    in_project_folder: bool = False
    write_directive: str = ""


def tools_section(stable: Any, f: ToolFacts) -> str:
    """The "# Tools" section, ONE text for both lanes. The approval lines are
    said only by a lane that can show a card: the POST lane can ask nobody,
    and refuses what a card would ask (v1.511.0)."""
    from . import chat_turn as ct
    from ..microapps.arming import MICROAPP_TOOL_NOTE as _MICROAPP_TOOL_NOTE

    ask = list(f.ask_armed or ()) if f.can_ask else []
    return (
        "\n\n# Tools\n"
        + ("The user armed these tools for this chat: " + ", ".join(f.explicit) + ". " if f.explicit else "")
        + ("Auto-selected from this request: " + ", ".join(f.auto_armed) + ". " if f.auto_armed else "")
        + ("Connector tools the user toggled on: " + ", ".join(f.conn_tools) + ". " if f.conn_tools else "")
        + "Use them when they help; answer directly when they don't."
        # RECOVERY (v1.344.0): what to do when a call fails.
        + "\n" + ct.RECOVERY_BLOCK
        # ASKING (v1.402.0): only on a turn that holds a tool that does work.
        + ("\n" + ct.CHAT_ASK_POLICY if ct.arms_work(f.held) else "")
        + (
            "\n" + _MICROAPP_TOOL_NOTE
            if any(t in ("microapp_render", "microapp_update") for t in f.armed)
            else ""
        )
        + (
            "\nSPREADSHEET FIGURES: never compute numbers yourself —"
            " call excel_query (profile the workbook first with"
            " excel_profile) and report its computed results exactly."
            if any(t.startswith("excel_") for t in f.armed)
            else ""
        )
        + (
            "\nREDACTION: scan first (redact_scan), present the"
            " numbered findings, and get the user's confirmation of"
            " exactly which to remove BEFORE calling redact_pii —"
            " pass the confirmed values via terms."
            if any(t.startswith("redact") for t in f.armed)
            else ""
        )
        + (
            "\nPDF PAGES: for page-level PDF work (merge/split/rotate/"
            "reorder) use pdf_arrange/pdf_split — they write NEW files"
            " and never modify the original."
            if any(t in ("pdf_arrange", "pdf_split") for t in f.armed)
            else ""
        )
        # Each workflow sentence gated on ITS OWN arming (v1.170.0).
        + ("\nWORKFLOWS: workflow_list lists the user's saved workflows." if "workflow_list" in f.armed else "")
        + (
            "\nWORKFLOWS: workflow_run runs a saved workflow by name and"
            " returns its run id — prefer running a saved workflow over"
            " redoing its steps by hand."
            if "workflow_run" in f.armed
            else ""
        )
        # NO MEDIA SERVICE (v1.353.0): worded by what this turn can reach.
        + ct.no_media_service_line(f.media_unready, f.held)
        + (
            f"\nYour file tools operate INSIDE the folder {f.tool_ws}; "
            "read, edit, and create files there directly, and use the absolute paths "
            "that file_search returns."
            if f.in_project_folder
            else ""
        )
        # APPROVALS (the stream lane only: it can show a card).
        + (
            "\nAPPROVAL-GATED: "
            + ", ".join(sorted(ask))
            + " are pre-approved for this conversation (the user"
            " chose auto-approve) — they run without pausing. Still"
            " prefer the specialized tools when one fits."
            if ask and f.approval_mode == "yolo"
            else "\nAPPROVAL-GATED: "
            + ", ".join(sorted(ask))
            + " will PAUSE this turn while the user is asked to"
            " approve the call — the user sees the exact command/code"
            " you pass. Use them when the task genuinely needs them;"
            " prefer the specialized tools when one fits, and if the"
            " user declines, do not retry the same call."
            if ask
            else ""
        )
        + (
            "\nSTRICT APPROVAL: the user chose to approve every file"
            " edit and internet call — document/file-writing tools"
            " and web_search/web_fetch also pause for approval."
            " One approval per call unless the user grants the tool"
            " for the conversation; if they decline, do not retry"
            " the same call."
            if f.can_ask and f.approval_mode == "always_ask"
            else ""
        )
        # LAST: this message's own write directive, read last.
        + stable.later(f.write_directive)
    )


__all__ = [
    "BY_NAME", "CAPABILITY_FIRST_SHORT", "CHART_SHORT", "ChatPrompt", "DRAFT_SHORT", "OUTSIDE_PARTS", "PARTS",
    "PART_NAMES", "Part",
    "SHORT_BELOW_CHARS", "ToolFacts", "capability_short", "holds_little", "holds_little_profile",
    "tools_section",
]
