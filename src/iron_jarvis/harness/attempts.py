"""TRY ONE TASK ON SEVERAL MODELS (v1.397.0).

The long-jobs plan's Phase 5 Part B, the same feature as IJ harness part 3's
Phase 8 (``docs/LONG-JOBS-AND-MODEL-TEAM-PLAN.md``, ``docs/IJ-HARNESS-PLAN-3.md``,
decision 8 — accepted): "Try this with Claude, Codex and the local model."
The session starts up to three ATTEMPTS, each on its own git branch in its
own worktree and on its own model; when they end, ONE card shows them side
by side (tests, files changed, time, usage or cost, why it stopped, the
finish check's verdict); the user presses **Keep** on one and only that
one's work joins the session's branch, while the others' folders go to the
trash with their branches kept. **Stop** ends all of them.

OPT-IN ONLY (decision 8). Attempts start from the USER's words in a message
(:func:`parse_request`: a sentence that starts "try this with A, B and C" or
"try it on two models") or from the box's "Try on…" control
(``BuildTurnBody.try_on``). Nothing a model does can start them: there is no
tool for it, and an attempt itself never arms the helper doors
(:data:`EXCLUDED_TOOLS`), so an attempt cannot start attempts or helpers.

THIS IS THE EXCEPTION to part 2's decision 4 ("always the session's own
model"), and only for a message that asks for it. Every rule that keeps a
model's work honest still holds, per attempt:

* its model is HELD for the attempt (``providers.hold``, armed in the
  attempt's own task context): no default fallback, no sideways failover, no
  capability reroute — a provider that cannot answer is the attempt's
  failure, never another model's work;
* its ACCOUNT follows the model team's rules (``agents/model_team``): the
  session's own account for the same vendor, else an account of the
  session's account group, else the vendor's first usable one — pinned —
  with the 95% floor (:func:`~iron_jarvis.agents.model_team.floor_refusal`)
  and, for a pay-per-use model that is not the session's own, the team's
  monthly pay-per-use limit;
* under LOCAL ONLY only models that stay on this network
  (``egress.stays_on_this_network``) — a cloud model in the list is refused
  in words and nothing starts;
* each attempt is a harness turn of the stream lane (``stream_chat_turn``
  with ``harness="auto"``) in its own worktree, under its own tool session
  ``build:<thread>~try<n>`` (its ledger rows, its programs —
  ``procs.end_session`` ends them when the attempt ends), so the FINISH CHECK
  runs inside each attempt and its record rides the attempt's ``done``;
* a folder that is not in a git repository is refused in words
  (:data:`NEEDS_GIT`). A session's work NOT COMMITTED yet (review: the agent
  asks before every commit, so a session that did anything has some) is
  CARRIED into every attempt (:func:`snapshot_commit`), and Keep then lands
  the kept result in the session's folder as changes not committed
  (:func:`land`) — only while the folder still holds what the attempts
  started from.

WHERE THE ATTEMPTS START (``branches.start`` with a start point): the
session's own branch head; a session that works in its folder directly
starts them from the folder's last commit (its base), and Keep then MOVES
the session onto the kept attempt's branch (``sessions.adopt_branch``) — the
work joins the session on a branch of its own and the user's main checkout
is never touched (a merge into the folder's branch would change it).

KEEP (:func:`keep`, a person's press, never the agent): Iron Jarvis commits
the kept attempt's work on its branch (``branches.commit``, the Commit
button's own call) and merges that branch into the session's branch
(``branches.merge`` — the merge machinery's own safety: a conflict is
checked first and refused in words with NOTHING changed, the session's
worktree must be clean, never a force). Only then do the attempts' folders
move to the trash (``branches.remove_worktree``; their branches stay). Keep
is refused while any attempt still runs.

The card (:func:`saved_card`) is kept on the reply line (``attempts``), so a
rejoin, a reload or a restart shows the same card; a crash mid-run leaves the
attempts the frames saw, marked cut off (``routes/build._ReplyWatch``).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Iterable

log = logging.getLogger(__name__)

#: At most this many attempts start for one message (the user's decision).
MAX_ATTEMPTS = 3
#: The side frame each attempt's row is drawn from.
EVENT = "attempt"
#: The reply line's key (``harness/sessions.LINE_KEYS``) and the done frame's.
LINE_KEY = "attempts"
#: An attempt's id prefix ("try1") and the tool session separator
#: (``build:<thread>~try1``).
ID_PREFIX = "try"
SID_SEP = "~"
#: The states an attempt's row is in.
STATES = ("starting", "running", "waiting", "done", "failed", "stopped", "limit")
FINAL_STATES = frozenset({"done", "failed", "stopped", "limit"})
#: Why an attempt ended (the card's words are :data:`WHY_WORDS`).
WHY = ("finished", "failed", "stopped", "limit", "cut_off")
WHY_WORDS = {
    "finished": "Finished",
    "failed": "Failed",
    "stopped": "Stopped",
    "limit": "Stopped at an account limit",
    "cut_off": "Cut off when Iron Jarvis stopped",
}
#: Second review D11 (v1.513.0): an attempt cut at the step limit (the
#: session page's own words for a reply: "stopped at its step limit").
STEP_LIMIT_WORDS = "Stopped at its step limit"
#: Fourth review CS4 (decision D4 A): the user switched the session to Plan
#: while the attempt ran — from its next step it changed nothing more.
PLAN_NOW_WORDS = "Stopped making changes when you switched on Plan"
#: Next leaps 23-a (CS4 for a coding tool): the user set a stricter level
#: while the tool worked, and its tool has no mode that strict.
LEVEL_STOP_WORDS = "Stopped when you set a stricter permission level than its tool can keep to"
#: Third plan NA7: an attempt that waited its turn (at night, at most "Night
#: tasks at once" run at a time) and was stopped before it began.
STOPPED_BEFORE_START = "Stopped before it started"
#: Never armed in an attempt: an attempt is ONE model's own try — it starts no
#: helpers (they would run on other models and muddy the comparison) and no
#: attempts of its own; the question card and the plan door belong to the
#: session's own turn (an attempt's row draws approval cards only).
EXCLUDED_TOOLS = frozenset({
    "delegate", "spawn_agent", "list_agents", "assign_work", "consult", "delegate_remote",
    "ask_user", "exit_plan_mode", "escalate_to_agent", "workflow_draft",
})
#: Caps on what a frame / the saved card carries.
LABEL_CHARS = 80
REPLY_CHARS = 1200
ERROR_CHARS = 400
TASK_CHARS = 600
MAX_FILES = 50
#: An attempt that streams words but no step still says it is working this
#: often (the reply's stall watch reads frames).
ALIVE_EVERY_S = 15.0
#: How long Stop waits for the attempts to unwind before it moves on (the
#: cancel reaches every tool call at once; this bounds a stuck one).
STOP_WAIT_S = 30.0

# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #

NEEDS_GIT = (
    "Trying on several models needs a git folder: each attempt works on its own branch. "
    "This session's folder is not in a git repository, so nothing started."
)
#: Next leaps 23-d (review 1): typed words in a folder that is NOT a
#: repository. The council works there on plain copies from its chip (and
#: from chat), so the refusal says so instead of "needs a git folder" alone.
NEEDS_GIT_PLAIN = (
    "Trying on several models by typed words needs a git folder, and this folder is not a git repository. "
    "Pick them with Council… instead: there each attempt works on a plain copy of the folder. "
    "Nothing started."
)
#: Review 2 of 23-d: the same typed words on a PC without Git (Git cannot
#: read the folder here, so it is never called "not a git repository").
NEEDS_GIT_NO_GIT = (
    "Trying on several models by typed words needs Git, and Git is not installed on this PC. "
    "Pick them with Council… instead: there each attempt works on a plain copy of the folder. "
    "Nothing started."
)
#: ... and anything else that needs a branch, on a PC without Git.
NO_GIT_HERE = "Trying on several models needs Git, and Git is not installed on this PC, so nothing started."
TOO_MANY = "At most three attempts run at once. Name up to three models; nothing started."
NO_TASK = (
    "Say what to try, for example: “Try this with Claude and Codex: fix the failing test.” "
    "Nothing started."
)
PLAN_MODE = (
    "This session is planning. Approve the plan (or press Plan first again) before you try the work "
    "on several models; nothing started."
)
NOTHING_TO_TRY = (
    "Not enough models are ready to try this on{local}. Name the models, for example: "
    "“Try this with Claude and Codex”; nothing started."
)
ATTEMPT_TAIL = " Name another model to try it on; nothing started."
KEEP_RUNNING = "Keep waits until every attempt has ended. Stop them, or wait for them to finish."
KEEP_NONE = "There are no attempts for that message."
KEEP_UNKNOWN = "That attempt is not one of this message's."
KEEP_GONE = "That attempt's folder is gone, so there is nothing to keep."
KEEP_NO_BRANCH = "That attempt has no branch to keep."
KEEP_SESSION_GONE = (
    "This session's own branch is gone (discarded or removed), so there is nothing to merge the "
    "attempt into."
)
KEEP_OTHER_BRANCH = (
    "These attempts started from the branch {base}, and this session works on {branch} now, so "
    "they cannot be kept here. Merge the attempt's branch yourself if you want it."
)
KEEP_MOVED = (
    "This session moved onto a branch since the attempts started, so the attempt was not kept. "
    "Merge its branch with git, or try again."
)
KEEP_SAVE_FAILED = "The attempt was kept, but the card could not be updated. Reload the session."
#: Review (v1.397.0): a card a session got when it was BRANCHED from another
#: one belongs to that other session — its folders are that session's.
KEEP_COPIED = (
    "These attempts belong to the session this one was branched from, so they are kept or "
    "discarded there."
)
#: Review (v1.397.0): the line of an attempts turn a Stop-less end cut off (a
#: restart or a crash) — never "press Retry": a retry would start every
#: attempt again (new branches, new spend) while a finished one can still be
#: kept, and a retry of the "Try on…" control's message was a plain turn.
CUT_OFF_LINE = (
    "Iron Jarvis stopped while the attempts worked (a restart or a crash), and nothing restarts on "
    "its own. The card shows what each attempt did; a finished one can still be kept."
)
DISCARD_NONE = "There is nothing to discard: every attempt's folder is already in the trash."
DISCARD_KEPT = "You kept one of these attempts; the others' folders are already in the trash."


class AttemptsRefused(Exception):
    """A request for attempts refused in ONE plain sentence, before anything
    started (``status`` is the HTTP status the route answers with)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _short(text: Any, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _now_ms() -> int:
    return int(time.time() * 1000)


# --------------------------------------------------------------------------- #
# the request: the user's words, or the "Try on…" control
# --------------------------------------------------------------------------- #


@dataclass
class Request:
    """What the user asked for: the models by NAME (``names``), or how many
    (``count``), or exact menu rows from the "Try on…" control (``picks``),
    and the work to try (``task``, "" = the session's last question)."""

    names: list[str] = field(default_factory=list)
    count: int = 0
    picks: list[tuple[str, str]] = field(default_factory=list)
    task: str = ""
    #: The user's own words that asked (the sentence), for the question line.
    said: str = ""


#: Words that may come before "try" at the start of a sentence.
_LEAD = r"(?:(?:please|now|ok|okay|so|and|then|also)[,\s]+)*(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
_TRY_RX = re.compile(
    r"^\s*" + _LEAD
    + r"try\s+(?:(?:this|it|that|the\s+task|this\s+task|the\s+same|the\s+same\s+thing)\s+)?(?:out\s+)?"
    r"(?:with|on|using|across|against)\s+(?P<rest>\S.*)$",
    re.I | re.S,
)
#: "two models", "three different models", "several models" — the WHOLE names
#: part (review, v1.397.0): a count followed by more words ("two models first,
#: then roll it out") is someone's code talk, not a request. "both" is not a
#: count here: "both models" names two models the user already has (an ORM's,
#: an ML project's).
_COUNT_RX = re.compile(
    r"^(?:the\s+)?(?P<n>two|three|2|3|a\s+couple\s+of|a\s+few|several)\s+"
    r"(?:different\s+|other\s+|of\s+(?:my|your|the)\s+)?(?:ai\s+|llm\s+)?models?"
    r"(?:\s+(?:at\s+once|in\s+parallel|side\s+by\s+side))?$",
    re.I,
)
_COUNTS = {"two": 2, "2": 2, "a couple of": 2, "three": 3, "3": 3, "a few": 3, "several": 3}
#: Where the names end and the work begins: "…the local model: fix the test".
_SPLIT_TASK_RX = re.compile(r"\s*(?::|;|\s—\s|\s–\s|\s-\s)\s*")
_NAME_SPLIT_RX = re.compile(r"\s*(?:,|\band\b|\bor\b|&|\+|\bplus\b)\s*", re.I)
#: A sentence boundary (a period/question/exclamation mark followed by space,
#: or a line break). A model id like "claude-4.5" has no space after its dot.
_SENTENCE_RX = re.compile(r"(?<=[.!?])\s+(?=\S)|\n+")
#: A fenced block (``` or ~~~) — pasted code or output, never the user asking.
_FENCE_RX = re.compile(r"(^|\n)[ \t]*(```|~~~)[^\n]*\n.*?(?:\n[ \t]*\2[^\n]*(?=\n|$)|$)", re.S)
#: A quoted line ("> …") — someone else's words.
_QUOTE_RX = re.compile(r"(^|\n)[ \t]*>[^\n]*")


#: Words that end a list of names without being one ("…and Codex too",
#: "…Codex, please", "…in parallel").
_FILLER_TAIL_RX = re.compile(
    r"(?:\s+|^)(?:too|as\s+well|also|again|now|please|pls|instead|thanks|thank\s+you|"
    r"at\s+once|in\s+parallel|side\s+by\s+side|for\s+me|for\s+this(?:\s+one)?)$",
    re.I,
)
#: A list that says NOT NOW ("…and Codex later") is no request.
_NOT_NOW_RX = re.compile(r"\b(?:later|tomorrow|next\s+time|some\s*day|eventually|another\s+time)\b", re.I)


def _clean_name(raw: str) -> str:
    name = re.sub(r"[`\"“”‘’]", "", str(raw or "")).strip().strip(".,!?").strip()
    name = " ".join(name.split())
    while True:
        cut = _FILLER_TAIL_RX.sub("", name).strip()
        if cut == name:
            return name
        name = cut


def _without_pasted(body: str) -> str:
    """The message with fenced blocks and quoted lines blanked (each becomes a
    line break), so a pasted README or log that says "Try it with Claude and
    Codex" is never read as the user asking."""
    out = _FENCE_RX.sub(lambda m: m.group(1) + "\n", body)
    return _QUOTE_RX.sub(lambda m: m.group(1) + "\n", out)


def _task_without(body: str, sentence: str, after: str, *, last: bool) -> str:
    """The work to try: the request sentence's own words after its colon, and
    the REST of the message as written — its line breaks and pasted code kept
    (review, v1.397.0: the rest was joined into one line, so code pasted with
    the request reached every attempt flattened)."""
    at = body.rfind(sentence) if last else body.find(sentence)
    if at < 0:
        rest = ""
    else:
        rest = (body[:at] + body[at + len(sentence):]).strip()
    if after and rest:
        return f"{after}\n{rest}" if not last else f"{rest}\n{after}"
    return (after or rest).strip()


def parse_request(text: Any) -> "Request | None":
    """The attempts a MESSAGE asks for, or None for an ordinary message.

    Only the FIRST or the LAST sentence of the message can ask (review,
    v1.397.0: a pasted README line "Try it with Claude and Codex" in the
    middle started attempts), never a fenced block or a quoted line, and only
    a sentence that STARTS with "try" (after "please", "can you" …) and goes
    on "this/it with|on|using|across …": "Try this with Claude, Codex and the
    local model: fix the failing test." / "Fix the test. Try it on two
    models." Whether the names are models is decided later (:func:`resolve`):
    a sentence whose names are not two or more of the user's models ("try it
    with a smaller input", "try it with the User model") is an ordinary
    message. Pure; never raises."""
    try:
        body = str(text or "").strip()
        if not body or "try" not in body.lower():
            return None
        parts = [p.strip() for p in _SENTENCE_RX.split(_without_pasted(body)) if p and p.strip()]
        if not parts:
            return None
        order = [(0, False)] + ([(len(parts) - 1, True)] if len(parts) > 1 else [])
        for idx, last in order:
            sentence = parts[idx]
            m = _TRY_RX.match(sentence)
            if not m:
                continue
            rest = m.group("rest").strip()
            split = _SPLIT_TASK_RX.split(rest, maxsplit=1)
            names_part = split[0].strip().rstrip(".!?").strip()
            after = split[1].strip() if len(split) > 1 else ""
            if _NOT_NOW_RX.search(names_part):
                continue  # "try it with Claude and Codex later": not now
            req = Request(task=_task_without(body, sentence, after, last=last), said=sentence)
            cm = _COUNT_RX.match(_clean_name(names_part))
            if cm:
                req.count = _COUNTS.get(" ".join(cm.group("n").lower().split()), 2)
                return req
            names = [_clean_name(n) for n in _NAME_SPLIT_RX.split(names_part)]
            req.names = [n for n in names if n]
            if len(req.names) < 2:
                # One name is someone's code talk as often as a request ("try
                # it with Ollama", "try it with gpt-5.5"): the words ask for
                # SEVERAL models; one model is the "Try on…" control's.
                continue
            return req
    except Exception:  # noqa: BLE001 — a message that cannot be read is an ordinary one
        log.debug("reading a try-on request failed", exc_info=True)
    return None


# --------------------------------------------------------------------------- #
# the models: resolved against the model menu and the team
# --------------------------------------------------------------------------- #


@dataclass
class Target:
    """One model an attempt runs on."""

    label: str
    provider: str
    model: str
    #: The model team member it is (its name), or "".
    member: str = ""
    record: Any = None
    #: What the user wrote for it ("" for the control).
    said: str = ""
    #: Next leaps 23-a (the council): "model" (Jarvis on this model, as
    #: before) or "tool" — one of the user's coding tools in a Build › Code
    #: session of its own (``tool`` is its ``hosted/words.LABELS`` id).
    kind: str = "model"
    tool: str = ""


#: A word that names a PROVIDER (the model it means is the session's own
#: model when the session runs there, else that provider's default) — in the
#: order the providers are tried (the first one connected wins).
PROVIDER_WORDS: dict[str, tuple[str, ...]] = {
    "claude": ("claude-cli", "anthropic"),
    "claude code": ("claude-cli",),
    "anthropic": ("anthropic", "claude-cli"),
    "codex": ("codex-cli",),
    "chatgpt": ("codex-cli", "openai"),
    "openai": ("openai", "codex-cli"),
    "gpt": ("openai", "codex-cli"),
    "grok": ("grok-cli", "xai"),
    "gemini": ("google",),
    "google": ("google",),
    "ollama": ("ollama",),
    "opencode": ("opencode-cli",),
}
#: Words that mean "the local model".
LOCAL_WORDS = frozenset({
    "local", "local model", "a local model", "my local model", "the local model", "local one",
    "the local one", "this pc", "this computer", "my pc", "local llm", "the local llm",
})
#: A model id that means "the provider's own default".
_PLACEHOLDERS = frozenset({"", "subscription", "default", "auto"})


def _norm(text: Any) -> str:
    out = re.sub(r"[`\"“”‘’]", "", str(text or "")).lower()
    return " ".join(out.split())


def _bare(text: Any) -> str:
    """Without a leading article and a trailing "model" ("the Codex model")."""
    out = re.sub(r"^(?:the|my|your|our|a|an)\s+", "", _norm(text))
    out = re.sub(r"\s+models?$", "", out)
    return out.strip()


def _provider_label(platform: Any, provider: str) -> str:
    try:
        from ..providers.egress import friendly_name

        return friendly_name(provider, getattr(platform, "providers", None)) or provider
    except Exception:  # noqa: BLE001
        return provider


def _row_label(platform: Any, row: dict[str, Any]) -> str:
    """A menu row's name as a person reads it: its own label, a node's name,
    else "<model> (<provider>)" — the provider's own name for its default."""
    provider = str(row.get("provider") or "")
    model = str(row.get("model") or "")
    if model.lower() in _PLACEHOLDERS:
        return _provider_label(platform, provider)
    own = str(row.get("label") or "").strip()
    if own:
        return own
    node = str(row.get("name") or "").strip()
    return f"{model} ({node or _provider_label(platform, provider)})"


def _available(row: dict[str, Any]) -> bool:
    return row.get("available") is not False


def _row_keys(row: dict[str, Any]) -> set[str]:
    provider = _norm(row.get("provider"))
    model = _norm(row.get("model"))
    keys = {model, f"{provider}/{model}", f"{provider}:{model}", f"{provider} {model}"}
    for k in ("label",):
        if row.get(k):
            keys.add(_norm(row[k]))
    for alias in row.get("aliases") or []:
        keys.add(_norm(alias))
    return {k for k in keys if k and k not in _PLACEHOLDERS}


def _session_label(platform: Any, provider: str, model: str) -> str:
    if model and model.lower() not in _PLACEHOLDERS:
        return model
    return _provider_label(platform, provider)


def _local_row(row: dict[str, Any]) -> bool:
    return row.get("on_this_network") is True and str(row.get("provider") or "") != "mock"


@dataclass
class Menu:
    """What the names are resolved against: the model menu's rows
    (``routes.connections.selectable_models``), the team's members, and the
    session's own pair."""

    rows: list[dict[str, Any]]
    members: list[Any]
    session_provider: str
    session_model: str

    def pairs(self, rows: Iterable[dict[str, Any]]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for r in rows:
            pair = (str(r.get("provider") or ""), str(r.get("model") or ""))
            if pair[0] and pair not in out:
                out.append(pair)
        return out


def _provider_default(menu: Menu, platform: Any, provider: str) -> "dict[str, Any] | None":
    """The row a PROVIDER's name means: the session's own model on it, else
    its own default (a placeholder row, or the adapter's default model), else
    its first row. Available rows only."""
    rows = [r for r in menu.rows if str(r.get("provider") or "") == provider and _available(r)]
    if not rows:
        return None
    if provider == menu.session_provider:
        own = next((r for r in rows if str(r.get("model") or "") == menu.session_model), None)
        if own is not None:
            return own
    placeholder = next((r for r in rows if str(r.get("model") or "").lower() in _PLACEHOLDERS), None)
    if placeholder is not None:
        return placeholder
    try:
        from ..providers.egress import default_model_of

        default = default_model_of(provider, getattr(platform, "providers", None))
    except Exception:  # noqa: BLE001
        default = ""
    if default:
        own = next((r for r in rows if str(r.get("model") or "") == default), None)
        if own is not None:
            return own
    return rows[0]


def _target_of(platform: Any, row: dict[str, Any], said: str) -> Target:
    return Target(
        label=_short(_row_label(platform, row), LABEL_CHARS),
        provider=str(row.get("provider") or ""),
        model=str(row.get("model") or ""),
        said=said,
    )


def _member_target(platform: Any, record: Any, said: str) -> Target:
    from ..agents import model_team as MT

    return Target(
        label=_short(str(getattr(record, "name", "") or said), LABEL_CHARS),
        provider=str(getattr(record, "provider", "") or "").strip(),
        model=MT.pinned_model(platform, record),
        member=str(getattr(record, "name", "") or ""),
        record=record,
        said=said,
    )


def _names(pairs: Iterable[str]) -> str:
    items = [p for p in pairs if p]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _resolve_one(platform: Any, menu: Menu, raw: str) -> "Target | str | None":
    """One name: a Target, a refusal sentence (ambiguous / not connected /
    a member with no model of its own), or None (not a model at all)."""
    norm = _norm(raw)
    bare = _bare(raw)
    if not norm:
        return None
    # 1. a model team member, by name
    for record in menu.members:
        name = _norm(getattr(record, "name", ""))
        if name and name in (norm, bare):
            if not str(getattr(record, "provider", "") or "").strip():
                return (
                    f"'{getattr(record, 'name', raw)}' has no model of its own (it runs on whoever hands it "
                    "work), so it cannot be one of the models to try. Name a model, or set its model in "
                    "Settings › Model team."
                )
            return _member_target(platform, record, raw)
    # 2. "the local model" (next leaps 42-a review round 5: never one a paired
    # computer shares; that one is named by its own name)
    if norm in LOCAL_WORDS or bare in LOCAL_WORDS:
        from ..fleet.registry import may_pick_by_itself

        rows = [r for r in menu.rows if _local_row(r) and _available(r)
                and may_pick_by_itself(str(r.get("provider") or ""))]
        pairs = menu.pairs(rows)
        if not pairs:
            return (
                "No model on this PC or your network is connected, so there is no local model to try "
                "it on. Connect one in Settings › Connections; nothing started."
            )
        if (menu.session_provider, menu.session_model) in pairs:
            row = next(r for r in rows if (r.get("provider"), r.get("model")) == (menu.session_provider, menu.session_model))
            return _target_of(platform, row, raw)
        if len(pairs) == 1:
            return _target_of(platform, rows[0], raw)
        named = _names(_row_label(platform, r) for r in rows[:4])
        return f"There is more than one local model ({named}). Say which one; nothing started."
    # 3. a provider's name
    for word in (norm, bare):
        providers = PROVIDER_WORDS.get(word)
        if not providers:
            continue
        for provider in providers:
            row = _provider_default(menu, platform, provider)
            if row is not None:
                return _target_of(platform, row, raw)
        known = [p for p in providers if any(str(r.get("provider") or "") == p for r in menu.rows)]
        label = _provider_label(platform, known[0] if known else providers[0])
        return f"{label} is not connected on this PC. Connect it in Settings › Connections, or name another model; nothing started."
    # 4. a model of the menu, by its id or its name
    matches = [r for r in menu.rows if norm in _row_keys(r) or (bare and bare in _row_keys(r))]
    if not matches:
        return None
    ready = [r for r in matches if _available(r)] or matches
    pairs = menu.pairs(ready)
    if len(pairs) > 1:
        same = [r for r in ready if str(r.get("provider") or "") == menu.session_provider]
        if len(menu.pairs(same)) == 1:
            ready = same
            pairs = menu.pairs(same)
    if len(pairs) > 1:
        named = _names(f"{p}/{m}" for p, m in pairs[:4])
        return f"“{raw}” could be {named}. Name one of them; nothing started."
    row = ready[0]
    if not _available(row):
        label = _provider_label(platform, str(row.get("provider") or ""))
        return f"{label} is not connected on this PC. Connect it in Settings › Connections, or name another model; nothing started."
    return _target_of(platform, row, raw)


def _cost_order(platform: Any, target: Target) -> int:
    from ..agents import model_team as MT

    cost = MT.cost_type(platform, target.provider, target.model)
    return {MT.COST_FREE: 0, MT.COST_PLAN: 1}.get(cost, 2)


def _auto_pick(platform: Any, menu: Menu, count: int, local_only: bool) -> list[Target]:
    """"Try it on two models": the session's own model first, then the team's
    members with a model of their own, then one model of each other connected
    provider — local first, then your plans; never a pay-per-use model (it is
    named, or not tried). Under Local only, only local models."""
    from ..agents import model_team as MT

    out: list[Target] = []
    seen: set[tuple[str, str]] = set()

    def add(t: "Target | None") -> None:
        if t is None or len(out) >= count:
            return
        pair = (t.provider, t.model)
        if not t.provider or pair in seen or t.provider == "mock":
            return
        if local_only and not _stays(platform, t):
            return
        if MT.cost_type(platform, t.provider, t.model) == MT.COST_PAY:
            return
        seen.add(pair)
        out.append(t)

    own = next(
        (r for r in menu.rows
         if (r.get("provider"), r.get("model")) == (menu.session_provider, menu.session_model) and _available(r)),
        None,
    )
    if own is not None:
        add(_target_of(platform, own, ""))
    elif menu.session_provider and menu.session_provider != "auto":
        add(Target(label=_session_label(platform, menu.session_provider, menu.session_model),
                   provider=menu.session_provider, model=menu.session_model))
    members = sorted(
        (r for r in menu.members if str(getattr(r, "provider", "") or "").strip()),
        key=lambda r: _cost_order(platform, _member_target(platform, r, "")),
    )
    for record in members:
        if MT.provider_ready(platform, str(getattr(record, "provider", "") or "")) is False:
            continue
        add(_member_target(platform, record, ""))
    from ..fleet.registry import may_pick_by_itself

    providers: list[str] = []
    for r in menu.rows:
        p = str(r.get("provider") or "")
        # Next leaps 42-a review round 5: never a model a paired computer
        # shares (the session's own model and a member are picks by name).
        if p and p not in providers and _available(r) and may_pick_by_itself(p):
            providers.append(p)
    candidates = [row for row in (_provider_default(menu, platform, p) for p in providers) if row is not None]
    candidates.sort(key=lambda r: _cost_order(platform, _target_of(platform, r, "")))
    for row in candidates:
        add(_target_of(platform, row, ""))
    return out


def _peer_gone_words(platform: Any, provider: str) -> str:
    """"desk no longer shares its models with this computer." when
    *provider* is a model a paired computer no longer shares
    (``egress.peer_gone``), else "". Next leaps 42-a review round 6. Never
    raises."""
    from ..providers import egress
    from ..providers.failure_words import peer_gone_words

    try:
        manager = getattr(platform, "providers", None)
        if not egress.peer_gone(provider, manager):
            return ""
        return peer_gone_words(egress.friendly_name(provider, manager))
    except Exception:  # noqa: BLE001 — wording only: the rules below still apply
        return ""


def _stays(platform: Any, target: Target) -> bool:
    from ..providers.egress import stays_on_this_network

    try:
        return stays_on_this_network(
            target.provider, getattr(platform, "providers", None), getattr(platform, "config", None),
            target.model,
        )
    except Exception:  # noqa: BLE001 — fail closed
        return False


def resolve(platform: Any, req: Request, menu: Menu, *, local_only: bool = False) -> "list[Target] | None":
    """The models a request names — or None when the message is an ordinary
    one after all (none of its names is a model, and it says no "model").
    Raises :class:`AttemptsRefused` in words for: more than
    :data:`MAX_ATTEMPTS`, an unknown name beside known ones, an ambiguous
    name, a provider that is not connected, the same model twice, and
    "two models" when fewer are ready. Never a guess. BLOCKING-free (cached
    reads only)."""
    if req.picks:
        if len(req.picks) > MAX_ATTEMPTS:
            raise AttemptsRefused(TOO_MANY)
        out: list[Target] = []
        for provider, model in req.picks:
            row = next(
                (r for r in menu.rows if str(r.get("provider") or "") == provider and str(r.get("model") or "") == model),
                None,
            )
            if row is None:
                # Round 6: a paired computer's model that went is said so,
                # never by its id.
                gone = _peer_gone_words(platform, provider)
                raise AttemptsRefused(
                    f"{gone} Pick again; nothing started." if gone else
                    f"{provider}/{model} is not in the model menu any more. Pick again; nothing started."
                )
            if not _available(row):
                raise AttemptsRefused(
                    f"{_provider_label(platform, provider)} is not connected on this PC. Connect it in "
                    "Settings › Connections, or pick another model; nothing started."
                )
            out.append(_target_of(platform, row, ""))
        return _no_twins(out)
    if req.count:
        if req.count > MAX_ATTEMPTS:
            raise AttemptsRefused(TOO_MANY)
        picked = _auto_pick(platform, menu, req.count, local_only)
        if len(picked) < req.count:
            raise AttemptsRefused(NOTHING_TO_TRY.format(local=" that stay on this network" if local_only else ""))
        return picked
    resolved: list["Target | str | None"] = [_resolve_one(platform, menu, n) for n in req.names]
    known = [r for r in resolved if isinstance(r, (Target, str))]
    unknown = [n for n, r in zip(req.names, resolved) if r is None]
    # THE OPT-IN (review, v1.397.0): the words ask only when they name at
    # least two models. A name that is not a model ("the User model", "see
    # what happens", "Codex in two terminals") makes it an ordinary message —
    # unless it reads like a model's NAME beside a known one ("Codex and
    # Mistral Large"), which is said in words. When unsure: an ordinary turn.
    if len(known) < 2 and not (known and unknown and all(_looks_like_a_name(n) for n in unknown)):
        return None
    if unknown and not all(_looks_like_a_name(n) for n in unknown):
        return None
    if len(req.names) > MAX_ATTEMPTS:
        raise AttemptsRefused(TOO_MANY)
    for name, got in zip(req.names, resolved):
        if isinstance(got, str):
            raise AttemptsRefused(got)
        if got is None:
            raise AttemptsRefused(
                f"There is no model called “{name}” in your model menu or on your model team. Name a model "
                "from the model menu (or “the local model”); nothing started."
            )
    return _no_twins([t for t in resolved if isinstance(t, Target)])


#: Words a NAME never starts with: an article or a possessive (a thing of the
#: user's — "the User model", "my cache"), or a verb (a clause — "see what
#: happens", "let me know").
_NOT_A_NAME_START = frozenset({
    "the", "a", "an", "my", "your", "our", "this", "that", "these", "those", "its", "their", "his", "her",
    "see", "let", "tell", "check", "show", "make", "run", "compare", "report", "pick", "keep", "give",
    "find", "fix", "write", "add", "then", "also", "and", "or", "if", "when", "so", "use", "do", "try",
    "other", "some", "any", "all", "both", "each", "every", "more", "different", "same", "another",
})


def _looks_like_a_name(raw: str) -> bool:
    """Does an unknown name read like a MODEL's name ("Mistral Large",
    "llama-3.3", "Qwen3 Coder")? One to three words, never an article, a
    possessive or a verb first, never the word "model". Pure."""
    words = _norm(raw).split()
    if not 1 <= len(words) <= 3:
        return False
    if words[0] in _NOT_A_NAME_START or any(w in ("model", "models") for w in words):
        return False
    return not any("'" in w for w in words)


def _no_twins(targets: list[Target]) -> list[Target]:
    seen: dict[tuple[str, str], Target] = {}
    for t in targets:
        pair = (t.provider, t.model)
        if pair in seen:
            first = seen[pair]
            a = first.said or first.label
            b = t.said or t.label
            raise AttemptsRefused(
                f"{a} and {b} are the same model ({t.label}). Name different models; nothing started."
                if _norm(a) != _norm(b) else
                f"{a} is named twice. Name different models; nothing started."
            )
        seen[pair] = t
    if not targets:
        raise AttemptsRefused("Name at least one model to try it on; nothing started.")
    return targets


# --------------------------------------------------------------------------- #
# the rules each attempt follows: Local only, connected, money, the account
# --------------------------------------------------------------------------- #


def _stand_in(target: Target) -> Any:
    """A model from the menu as the model team's account rules read a member
    (``agents/model_team``: a name, a provider, a model, no account of its
    own, a role) — the rules are the team's, not a copy of them."""
    if target.record is not None:
        return target.record
    return SimpleNamespace(
        name=target.label, provider=target.provider, model=target.model, account="",
        roles_json=json.dumps(["code"]), tools_json="[]", base_type="builder",
    )


def _copy_pin(pin: Any) -> Any:
    """A FRESH pin for one attempt (a pin carries facts back — its limit — so
    two attempts on one account, or an attempt on the session's own account,
    never share one object)."""
    if pin is None:
        return None
    from ..iron_proxy.pin import AccountPin

    return AccountPin(profile_id=str(pin.profile_id), ij_provider=str(pin.ij_provider),
                      title=str(getattr(pin, "title", "") or ""))


def _accounts_unread(platform: Any, provider: str) -> bool:
    """Third plan NA4: is ``provider`` a subscription model whose accounts
    Iron-Proxy (turned on) has still not listed after one more read? Then an
    attempt on it would start with no account pinned — whichever login the
    tool finds would answer. An ordinary reply is refused then
    (``routes/build.turn_account``, ``build_accounts.NOT_READ_NOTE``); an
    attempt is too. Iron-Proxy off: no (the tool's own login, as for every
    reply). BLOCKING (at most one read of the accounts); never raises."""
    from . import build_accounts as BA

    try:
        svc = getattr(platform, "iron_proxy", None)
        if svc is None or not getattr(svc, "enabled", False):
            return False
        if not BA.vendor_of(platform, provider):
            return False
        if BA.snapshot(svc) is not None:
            return False
        with contextlib.suppress(Exception):
            if svc.check():
                svc.refresh_accounts()
        return BA.snapshot(svc) is None
    except Exception:  # noqa: BLE001 — unsure: refused (never an unpinned start)
        return True


def check_target(platform: Any, target: Target, *, local_only: bool, session_pair: tuple[str, str],
                 caller_pin: Any, scope: str, every_pick: bool = False) -> Any:
    """Apply the rules to one model; returns its account pin (or None — a
    local model, an API key, Iron-Proxy off) or raises
    :class:`AttemptsRefused` in words. BLOCKING (cached reads, one month's
    spend for a pay-per-use model).

    ``every_pick`` (third plan NA3, decision G11): the pay-per-use limit
    applies to EVERY pick, the session's own model included — a night task's
    session runs on the default model, and the night never spends past the
    limit on any model (``routes/night.pay_problem``'s rule). By day the
    session's own model is the user's own choice for the session, as
    before."""
    from ..agents import model_team as MT

    gone = _peer_gone_words(platform, target.provider)
    if gone:
        # Next leaps 42-a review round 6: before every other rule (Local only
        # included): what really happened, by the computer's name.
        raise AttemptsRefused(f"{gone} Name another model; nothing started.")
    if local_only and not _stays(platform, target):
        raise AttemptsRefused(
            f"This session is Local only, so nothing may leave your network, and {target.label} is not on "
            "this PC or your network. Name models that run locally; nothing started."
        )
    if MT.provider_ready(platform, target.provider) is False:
        raise AttemptsRefused(
            f"{_provider_label(platform, target.provider)} is not connected on this PC. Connect it in "
            "Settings › Connections, or name another model; nothing started."
        )
    record = _stand_in(target)
    if every_pick or (target.provider, target.model) != session_pair:
        cost = MT.cost_type(platform, target.provider, target.model)
        if cost == MT.COST_PAY:
            try:
                cap = max(0.0, float(getattr(getattr(platform, "config", None), "team_paid_cap_usd", 0.0) or 0.0))
            except (TypeError, ValueError):
                cap = 0.0
            if cap <= 0:
                raise AttemptsRefused(
                    f"{target.label} is pay per use, and your pay-per-use limit is $0 a month "
                    f"({MT.PAY_PLACE}), so nothing is tried on it. Raise the limit there, or name another "
                    "model; nothing started."
                )
            spend = MT.paid_spend_this_month(platform)
            if spend >= cap:
                raise AttemptsRefused(
                    f"{target.label} is pay per use, and this month's pay-per-use spend (${spend:.2f}) has "
                    f"reached your ${cap:.2f} limit ({MT.PAY_PLACE}). Name another model; nothing started."
                )
    if not MT.runs_elsewhere(record):
        return None
    led = MT._placements(platform)  # noqa: SLF001 — the team's own ledger: bursts count
    with led.lock:
        group = MT.work_group(platform, caller_pin, scope)
        pin, why = MT.member_account(platform, record, caller_pin, coding=True, group=group,
                                     recent=led.recent)
        if why:
            if target.record is None:
                why = why.replace(_MEMBER_ACCOUNT_TAIL, "")
            raise AttemptsRefused(why.rstrip() + " Nothing started.")
        floor = MT.floor_refusal(platform, record, pin, tail=ATTEMPT_TAIL)
        if floor:
            raise AttemptsRefused(floor)
        if pin is not None:
            led.note(scope, str(getattr(pin, "profile_id", "") or ""))
    if pin is None and _accounts_unread(platform, target.provider):
        # Third plan NA4: the accounts list could not be read, so no account
        # was chosen — the ordinary reply's own refusal, never an unpinned
        # start on whichever login the tool finds.
        from .build_accounts import NOT_READ_NOTE

        raise AttemptsRefused(f"{target.label}: {NOT_READ_NOTE} Nothing started.", 409)
    return _copy_pin(pin)


#: Third plan NA3/NA4: the tails a refusal of the whole request ends with
#: ("nothing started") — a night pick refused ON ITS OWN leaves the others
#: running, so its card row drops them (:func:`pick_refusal_words`).
_NOTHING_STARTED_RX = re.compile(
    r"\s*(?:Name another model to try it on;\s*)?nothing started\.?\s*$|[;,]\s*$", re.I,
)
#: The words an attempt that never started carries on its row.
NOT_STARTED = "Did not start"


def pick_refusal_words(said: str) -> str:
    """One pick's refusal as its card row says it (third plan NA3, NA4): the
    sentence without the whole request's "nothing started" (the other
    attempts did start). Pure."""
    out = str(said or "").strip()
    for _ in range(2):
        out = _NOTHING_STARTED_RX.sub("", out).strip()
    out = re.sub(r"[;,]\s*Name another model\.?$|\.\s*Name another model\.?$", ".", out).strip()
    out = re.sub(r",?\s*or name another model\.?$", ".", out).strip()
    if out and out[-1] not in ".!?":
        out += "."
    return out


# --------------------------------------------------------------------------- #
# git: where the attempts start, their worktrees, what they changed
# --------------------------------------------------------------------------- #


@dataclass
class StartPoint:
    """Where the attempts start: the folder their worktrees are made for, the
    commit, the branch they name as their base (the session's own, or the
    folder's), and whether Keep MOVES the session onto the kept branch (a
    session that worked in its folder directly).

    ``carried`` (review, v1.397.0): the session had work NOT COMMITTED yet
    (the agent asks before every commit, so a session that did anything has
    some) — ``sha`` is then a commit Iron Jarvis made of the session's CURRENT
    files on top of ``head`` (:func:`snapshot_commit`), every attempt starts
    from it, and Keep lands the kept result in the session's folder instead
    of merging (:func:`land`)."""

    checkout: str
    sha: str
    base: str
    adopt: bool
    folder: str
    head: str = ""
    carried: bool = False
    #: Third plan G13 (NA5): the files NOT carried — the night commit's own
    #: screen left them out (``[{path, why}]``, ``why`` in plain words). They
    #: stay in the session's folder as they were; no attempt has them.
    left_out: list[dict[str, str]] = field(default_factory=list)
    #: Next leaps 23-c: the HOST of a Build › Code session that works in its
    #: folder directly (``council_hosts.lands_in_folder``): Keep never moves
    #: it (``adopt`` is False) — the kept result lands in the folder as
    #: changes not committed.
    in_folder: bool = False
    #: Next leaps 23-d: a folder that is not a repository — every attempt
    #: works on a PLAIN COPY (``harness/folder_copies``), and Keep copies the
    #: kept attempt's changed files into the folder (your replaced files to
    #: the trash first). ``copy_id`` names the council's copies.
    plain: bool = False
    copy_id: str = ""


#: The subject of the commit that carries a session's work not committed yet
#: into its attempts (on the ATTEMPTS' branches only — never the session's).
CARRIED_SUBJECT = "Work not committed yet in the session, carried into this attempt"


def _gi(args: list[str], cwd: Path, index: "Path | None" = None, *, timeout: float = 300.0,
        input: "bytes | None" = None) -> Any:
    """One git call through the branch module's own runner (bounded, the tree
    killed on a timeout, no terminal prompt), with a THROWAWAY index file when
    ``index`` is given — the folder's own index is never written. BLOCKING."""
    from ..git.integration import git_env, run_git

    env = git_env({"GIT_INDEX_FILE": str(index)} if index is not None else None)
    return run_git(["-c", "core.quotepath=off", *args], Path(cwd), timeout=timeout, env=env,
                   identity=False, input=input, encoding="utf-8")


def _copy_own_index(cwd: Path, to: Path) -> bool:
    """Copy the folder's own index to ``to`` (READ only: its file stats let
    ``git add -A`` skip every file that did not change instead of hashing the
    whole repository). False when there is none to copy. BLOCKING."""
    import shutil

    got = _gi(["rev-parse", "--git-path", "index"], cwd)
    if not got.ok or not got.out.strip():
        return False
    own = Path(got.out.strip())
    if not own.is_absolute():
        own = Path(cwd) / own
    try:
        shutil.copyfile(own, to)
        return True
    except OSError:
        return False


#: Third plan G13 (NA5): the screen could not be run on what would be carried.
CARRY_UNSCREENED = (
    "Iron Jarvis could not check the session's files for secrets and very large files before carrying "
    "them into the attempts, so nothing started."
)


class _Unscreened(Exception):
    """The night screen could not judge (or leave out) what would be carried."""


def _screen_carried(cwd: Path, head: str, index: Path) -> list[dict[str, str]]:
    """THE NIGHT COMMIT'S OWN SCREEN (``night_commit.judge_changes``: secret-named
    files, secret-shaped text, files over its size limit, new files in a
    dependency folder) on what the THROWAWAY ``index`` would carry over
    ``head``; what fails it is put back to ``head``'s copy in that index (a
    new file: not there at all). ``[{path, why}]`` (``why`` in plain words);
    :class:`_Unscreened` when it cannot be made sure of — unscreened is never
    carried. The folder's own index and files are not touched. BLOCKING."""
    from . import night_commit as N

    diff = ["diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", head]
    got = _gi(diff, cwd, index)
    if not got.ok:
        raise _Unscreened("git could not list what would be carried")
    try:
        left = N.judge_changes(cwd, N.parse_diff_raw(got.out), head)  # the night's one screen
    except Exception as exc:  # noqa: BLE001
        raise _Unscreened(str(exc)) from None
    if not left:
        return []
    paths = sorted(left)
    back = _gi(["--literal-pathspecs", "reset", "-q", "--pathspec-from-file=-", "--pathspec-file-nul", head],
               cwd, index, input="\0".join(paths).encode("utf-8"))
    after = _gi(diff, cwd, index) if back.ok else None
    still = {rel for _s, _m, rel in N.parse_diff_raw(after.out)} if after is not None and after.ok else None
    if still is None or still & set(paths):
        raise _Unscreened("the files to leave out could not be left out")
    return [{"path": rel, "why": N.why_words(left[rel])} for rel in paths]


def screened_tree(cwd: Path, head: str) -> "tuple[str, list[dict[str, str]]]":
    """The tree of the folder's CURRENT files — committed or not, new files
    included, ignored ones left out (``git add -A`` into a THROWAWAY copy of
    its index, else one read from ``head``) — after the night commit's own
    screen (:func:`_screen_carried`), and what that screen left out. The
    folder's own index, files and refs are not touched. ``("", [])`` when the
    files cannot be read; :class:`_Unscreened` when they cannot be screened.
    BLOCKING."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="ij-attempt-index-") as tmp:
        index = Path(tmp) / "index"
        for copied in (True, False):
            if copied:
                if not _copy_own_index(cwd, index):
                    continue
            else:
                with contextlib.suppress(OSError):
                    index.unlink()
                if not _gi(["read-tree", head], cwd, index).ok:
                    return "", []
            if not _gi(["add", "-A", "--", "."], cwd, index).ok:
                continue
            left = _screen_carried(cwd, head, index)
            got = _gi(["write-tree"], cwd, index)
            if got.ok and got.out.strip():
                return got.out.strip(), left
        return "", []


def folder_tree(cwd: Path, head: str) -> str:
    """:func:`screened_tree`'s tree alone ("" when it cannot be read).
    BLOCKING; :class:`_Unscreened` when the files cannot be screened."""
    return screened_tree(cwd, head)[0]


def _tree_of(cwd: Path, commit: str) -> str:
    got = _gi(["rev-parse", "--verify", "-q", f"{commit}^{{tree}}"], cwd)
    return got.out.strip() if got.ok else ""


def snapshot_commit(cwd: Path, head: str) -> "tuple[str, list[dict[str, str]]]":
    """A commit OBJECT of the folder's current files on top of ``head`` (no
    branch, no ref moves: nothing of the user's changes) — "" when the folder
    has nothing that is not committed — and the files the night commit's own
    screen LEFT OUT of it (third plan G13: never carried onto an attempt's
    branch, still in the folder as they were). Raises
    :class:`AttemptsRefused` when the files cannot be read or screened.
    BLOCKING."""
    from ..git.integration import default_identity, git_env, has_identity

    try:
        tree, left_out = screened_tree(cwd, head)
    except _Unscreened:
        raise AttemptsRefused(CARRY_UNSCREENED, 409) from None
    if not tree:
        raise AttemptsRefused(
            "The session's files could not be read to start the attempts from them; nothing started.", 409,
        )
    if tree == _tree_of(cwd, head):
        return "", left_out
    ident = [] if has_identity(cwd, git_env()) else default_identity()
    made = _gi([*ident, "commit-tree", tree, "-p", head, "-F", "-"], cwd,
               input=(CARRIED_SUBJECT + "\n").encode("utf-8"))
    sha = made.out.strip() if made.ok else ""
    if not sha:
        raise AttemptsRefused(
            "The session's work not committed yet could not be carried into the attempts; nothing started.", 409,
        )
    return sha, left_out


def _plain_start(row: Any, folder: str) -> StartPoint:
    """Next leaps 23-d: the start point of a council in a folder that is not
    a repository — every attempt gets a plain copy, and Keep copies files
    into the folder (it never moves the session). BLOCKING (a stat)."""
    import secrets as _secrets

    from . import folder_copies as FC
    from .council_hosts import lands_in_folder

    problem = FC.can_copy(folder)
    if problem:
        raise AttemptsRefused(problem, 409)
    return StartPoint(checkout=folder, sha="", base="", adopt=False, folder=folder,
                      in_folder=lands_in_folder(row), plain=True, copy_id="cc_" + _secrets.token_hex(6))


def start_point(row: Any, *, plain_ok: bool = False) -> StartPoint:
    """The session's start point, or :class:`AttemptsRefused` in words: no
    git, not a repository, a branch that cannot be made. Work not committed
    yet is CARRIED into the attempts (:func:`snapshot_commit`). BLOCKING (a
    few git reads, one ``git add -A`` into a throwaway index).

    Next leaps 23-d: ``plain_ok`` (a COUNCIL only): a session with no branch
    of its own in a folder that is not in a repository (or on a PC without
    git) starts from plain copies (:func:`_plain_start`). Without it (typed
    "Try this with …") that folder is refused with :data:`NEEDS_GIT_PLAIN`
    (:data:`NEEDS_GIT_NO_GIT` on a PC without Git, review 2), which points
    to the council's own chip."""
    from . import branches as B
    from . import sessions as S

    facts = S.git_of(row)
    folder = S.folder_of(row)
    if not B.git_path():
        if facts is None and folder:
            if plain_ok:
                return _plain_start(row, folder)
            raise AttemptsRefused(NEEDS_GIT_NO_GIT, 409)
        raise AttemptsRefused(NO_GIT_HERE, 409)
    if facts is not None:
        wt = Path(facts.get("worktree", ""))
        if facts.get("removed_at") or not wt.is_dir():
            raise AttemptsRefused(B.GONE, 409)
        try:
            B._require_on_branch(facts, wt)  # noqa: SLF001 — the branch module's own check
        except B.GitRefused as exc:
            raise AttemptsRefused(str(exc), 409) from None
        head = B._ref_sha(wt, "HEAD")  # noqa: SLF001
        if not head:
            raise AttemptsRefused(NEEDS_GIT, 409)
        carried, left_out = snapshot_commit(wt, head)
        return StartPoint(checkout=facts.get("checkout") or facts.get("repo", ""), sha=carried or head,
                          base=facts.get("branch", ""), adopt=False, folder=folder, head=head,
                          carried=bool(carried), left_out=left_out)
    if not folder:
        raise AttemptsRefused(NEEDS_GIT, 409)
    info = B.inspect_folder(folder)
    if not info.get("repo"):
        if plain_ok:
            return _plain_start(row, folder)
        raise AttemptsRefused(NEEDS_GIT_PLAIN, 409)
    if not info.get("can_branch"):
        raise AttemptsRefused(f"{info.get('note') or NEEDS_GIT} Nothing started.", 409)
    root = Path(info["root"])
    head = B._ref_sha(root, "HEAD")  # noqa: SLF001
    if not head:
        raise AttemptsRefused(NEEDS_GIT, 409)
    carried, left_out = snapshot_commit(root, head)
    from .council_hosts import lands_in_folder

    in_folder = lands_in_folder(row)
    return StartPoint(checkout=folder, sha=carried or head, base=str(info.get("branch") or ""),
                      adopt=not in_folder, folder=folder, head=head, carried=bool(carried), left_out=left_out,
                      in_folder=in_folder)


KEEP_CHANGED_SINCE = (
    "This session's files changed since the attempts started, so keeping one now would lose those "
    "changes. Nothing was changed. Commit or undo the newer changes, or try the work again."
)
KEEP_SESSION_DIRTY = (
    "This session has changes that are not committed yet, made after the attempts started, and "
    "keeping one would merge over them. Nothing was changed. Commit them first (the Branch pane), "
    "then press Keep again."
)
KEEP_LAND_FAILED = (
    "The kept attempt's files could not be put in this session's folder ({why}). Nothing was changed."
)


def land(session_wt: Path, from_tree: str, to_tree: str) -> None:
    """KEEP for attempts that CARRIED the session's work not committed yet:
    the session's folder goes from ``from_tree`` (what the attempts started
    from — the folder must still hold exactly that, :func:`folder_tree`) to
    ``to_tree`` (the kept attempt's result), as changes NOT COMMITTED — the
    session's own commits stay the user's to make. One two-tree
    ``read-tree -m -u`` through a throwaway index: git refuses before it
    writes anything when a file is not what it should be. The session's own
    index and branch are not touched. Raises :class:`AttemptsRefused`.
    BLOCKING."""
    import tempfile

    head = _gi(["rev-parse", "--verify", "-q", "HEAD"], session_wt)
    if not head.ok:
        raise AttemptsRefused(KEEP_CHANGED_SINCE, 409)
    # Third plan G13: the SAME screen as at the start, so a file it left out
    # then (still in the folder, in neither tree) is left out now too — the
    # two-tree read below never touches it.
    try:
        now = folder_tree(session_wt, head.out.strip())
    except _Unscreened:
        raise AttemptsRefused(KEEP_LAND_FAILED.format(why="its files could not be checked"), 409) from None
    if now != from_tree:
        raise AttemptsRefused(KEEP_CHANGED_SINCE, 409)
    with tempfile.TemporaryDirectory(prefix="ij-attempt-keep-") as tmp:
        index = Path(tmp) / "index"
        # A copy of the session's own index keeps the stats of every file
        # that is unchanged (a single-tree ``read-tree -m`` reuses them).
        if not (_copy_own_index(session_wt, index) and _gi(["read-tree", "-m", from_tree], session_wt, index).ok):
            with contextlib.suppress(OSError):
                index.unlink()
            if not _gi(["read-tree", from_tree], session_wt, index).ok:
                raise AttemptsRefused(KEEP_LAND_FAILED.format(why="git could not read the attempts' start"), 409)
        steps = (
            ["update-index", "-q", "--refresh"],
            ["read-tree", "-m", "-u", from_tree, to_tree],
        )
        for args in steps:
            got = _gi(args, session_wt, index)
            if not got.ok and args[0] != "update-index":
                from .branches import _masked

                said = (got.err or got.out or "").strip()
                why = _masked(said, 300).splitlines()[0] if said else "git refused"
                raise AttemptsRefused(KEEP_LAND_FAILED.format(why=why), 409)


def make_worktrees(start: StartPoint, targets: list[Target], *, home: Any = None) -> list[dict[str, Any]]:
    """One branch + worktree per attempt (``branches.start`` from the start
    point, naming its base). All or nothing: a failure undoes the ones made
    (they hold nothing of the user's yet) and raises in words. BLOCKING.

    Next leaps 23-d: a PLAIN start point gets one plain copy per attempt
    (``folder_copies.make_all`` under ``home``): each made row is
    ``{"folder": <its copy>, "plain": <its copy facts>}``, and what the
    copies left out is the start point's ``left_out``."""
    from . import branches as B

    if start.plain:
        from . import folder_copies as FC

        if not home:
            raise AttemptsRefused(FC.NOT_MADE.format(why="Iron Jarvis's own folder is not known"), 409)
        try:
            copies = FC.make_all(Path(home), start.folder, start.copy_id, len(targets))
        except FC.CopyRefused as exc:
            raise AttemptsRefused(str(exc), exc.status) from None
        if copies:
            start.left_out = _saved_left_out(copies[0].get("left_out"))
        return [{"folder": c["copy"], "plain": {k: c[k] for k in ("copy", "manifest", "manifest_sha", "folder")}}
                for c in copies]
    made: list[dict[str, str]] = []
    try:
        for t in targets:
            made.append(B.start(start.checkout, title=f"try {t.label}", start_point=start.sha, base=start.base))
    except B.GitRefused as exc:
        for got in made:
            with contextlib.suppress(Exception):
                B._undo_start(got.get("repo", ""), Path(got.get("worktree", "")),  # noqa: SLF001
                              got.get("branch", ""), start.sha)
        raise AttemptsRefused(f"{exc} Nothing started.", exc.status) from None
    return made


def attempt_files(a: "Attempt", base_commit: str) -> list[str]:
    """The files an attempt changed: its branch against where it started, or
    (next leaps 23-d) its plain copy against the copy's start, by hash.
    BLOCKING; [] when it cannot be read."""
    if a.copy:
        from . import folder_copies as FC

        try:
            return FC.changed_names(a.copy)[:MAX_FILES]
        except Exception:  # noqa: BLE001
            log.debug("reading a plain copy's changes failed", exc_info=True)
            return []
    return changed_files(a.git, base_commit)


def changed_files(facts: "dict[str, Any] | None", base_commit: str) -> list[str]:
    """The files an attempt changed against where it started — committed and
    not, new files included (the folder's ``.gitignore`` respected), caches
    and build droppings left out. BLOCKING; [] when it cannot be read."""
    from . import branches as B

    try:
        if not facts:
            return []
        wt = Path(str(facts.get("worktree") or ""))
        if not wt.is_dir():
            return []
        names: list[str] = []
        try:
            changed = B._name_status(wt, base_commit or "HEAD")  # noqa: SLF001
        except B.GitRefused:
            changed = []
        for _code, _old, new in changed:
            if new and new not in names:
                names.append(new)
        for rel in B._untracked(wt):  # noqa: SLF001
            if rel and rel not in names:
                names.append(rel)
        out = [rel for rel in names if not left_off(rel)]
        return sorted(out)[:MAX_FILES]
    except Exception:  # noqa: BLE001
        log.debug("reading an attempt's changes failed", exc_info=True)
        return []


def left_off(rel: str) -> bool:
    """Is ``rel`` (``/`` or ``\\`` separated) a file :func:`changed_files`
    never names, so an attempt's card never does: one under a skipped or
    cache folder (``build``, ``dist``, ``.venv``...), or a cache file? The
    nightly test reads a card naming none of a change's files as the
    attempt's whole work only for files it would name. Pure."""
    from .folder_changes import _skip_dirs, cache_dir, cache_file

    bits = str(rel).replace("\\", "/").split("/")
    skip = _skip_dirs()
    return any(b in skip or cache_dir(b) for b in bits[:-1]) or cache_file(bits[-1])


# --------------------------------------------------------------------------- #
# one attempt, running
# --------------------------------------------------------------------------- #


@dataclass
class Attempt:
    """One attempt: its model, account, branch and what happened."""

    id: str
    target: Target
    pin: Any
    git: dict[str, str]
    folder: str
    sid: str
    turn_id: str
    cost: str = ""
    state: str = "starting"
    why: str = ""
    words: str = ""
    steps: int = 0
    since: int = field(default_factory=_now_ms)
    ended: "int | None" = None
    t0: float = 0.0
    ms: "int | None" = None
    ask: "dict[str, Any] | None" = None
    reply: str = ""
    error: str = ""
    finish: "dict[str, Any] | None" = None
    files: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    served_provider: str = ""
    served_model: str = ""
    done: bool = False
    errored: bool = False
    cancelled: bool = False
    last_said: float = 0.0
    quiet_since_said: bool = False
    #: v1.423.0 (lane E): the TRUST its turn ENDED at — the done frame's
    #: ``trust`` ("full" | "low", the stream lane's receipt, always there), or
    #: "low" when its error frame says so (``chat_turn.failed_trust_keys``);
    #: "" = not known (an error frame that says nothing, a Stop, a crash).
    #: Kept on the card row: the fix-request report reads an attempt's calls
    #: only when its row says "full" (``agents/fix_request``).
    trust: str = ""
    #: Review: its metered spend was written for the pay-per-use limit.
    spend_kept: bool = False
    #: Review: the session's cap ended it ({kind, limit}).
    cap_met: "dict[str, Any] | None" = None
    #: Second review D11 (v1.513.0): its turn was cut at the step limit
    #: ({limit} — the end frame's ``step_limit``).
    step_limit: "dict[str, Any] | None" = None
    #: Third plan NA7: when THIS attempt began (``reply_cap.WALL`` seconds,
    #: 0.0 = not yet) — its time limit counts from here, never from the
    #: attempts turn's start (an attempt that waited its turn keeps its
    #: whole limit).
    wall_start: float = 0.0
    #: Fourth review CS2: its turn ended on its done frame WITHOUT finishing
    #: — ``reply_end.LENGTH`` / ``reply_end.CUT_OFF`` ("" = not cut short).
    cut: str = ""
    #: Fourth review CS4: Plan was switched on while it ran (the stream
    #: lane's done frame says ``plan_now``).
    plan_now: bool = False
    #: Next leaps 23-a (the council): a tool attempt's Build › Code session
    #: (its id, so "Open" opens it), how its reply ended there, and the ONE
    #: check Iron Jarvis ran in its copy (``council.check_copy``).
    session: str = ""
    tool_status: str = ""
    proof: "dict[str, Any] | None" = None
    #: Next leaps 23-b: the lines it changed (``council.changed_lines``), read
    #: for a council's attempts only when they have all ended (None = not read).
    lines: "int | None" = None
    #: Next leaps 23-d: the attempt's PLAIN COPY of a folder that is not a
    #: repository (``folder_copies``: ``{copy, manifest, manifest_sha,
    #: folder}``); empty for an attempt on its own branch.
    copy: dict[str, str] = field(default_factory=dict)
    #: Next leaps 23-e: what a tool attempt asked for at night that was
    #: declined after the night's card wait (``council_night.NightCards``):
    #: it then ends "Needs you", never "Finished".
    declined: list[str] = field(default_factory=list)
    #: H-29: why a night tool attempt's session was never made, read again
    #: right before it would have been (``council.run_tool``: the account the
    #: seat ended on reached its limit or the floor since the seat was chosen).
    #: It then ends "Did not start", the same row as a seat refused at the start.
    refused: str = ""

    def metered_usd(self) -> float:
        """The METERED dollars this attempt spent (a subscription's list-price
        equivalent and a local model's nothing are 0)."""
        if self.usage.get("list_price_equivalent") is True:
            return 0.0
        try:
            return max(0.0, float(self.usage.get("cost_usd") or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def account_fields(self) -> dict[str, Any]:
        if self.pin is None:
            return {}
        return {"account": str(self.pin.profile_id), "account_name": str(getattr(self.pin, "title", "") or "")}

    def frame(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "label": self.target.label,
            "provider": self.target.provider,
            "model": self.target.model,
            "cost": self.cost,
            "branch": self.git.get("branch", ""),
            "state": self.state,
            "steps": self.steps,
            "since": self.since,
            "git": dict(self.git),
            "folder": self.folder,
            **self.account_fields(),
        }
        if self.target.member:
            out["member"] = self.target.member
        if self.ended is not None:
            out["ended"] = self.ended
        if self.ms is not None:
            out["ms"] = self.ms
        out["ask"] = self.ask
        if self.why:
            out["why"] = self.why
            out["words"] = self.words
        if self.finish is not None:
            out["finish"] = self.finish
            out["tests"] = self.finish.get("tests", "")
        if self.files:
            out["files"] = list(self.files)
        out["usage"] = dict(self.usage)
        if self.reply:
            out["reply"] = self.reply
        if self.error:
            out["error"] = self.error
        if self.served_provider:
            out["served_provider"] = self.served_provider
        if self.served_model:
            out["served_model"] = self.served_model
        if self.trust:
            out["trust"] = self.trust
        if self.target.kind == "tool":
            # Next leaps 23-a: only a council's tool attempt carries these
            # (a model attempt's frame is as before).
            out["kind"] = "tool"
            out["tool"] = self.target.tool
            if self.session:
                out["session"] = self.session
        if self.proof is not None:
            out["proof"] = dict(self.proof)
        if self.lines is not None:
            # Next leaps 23-b: only a council's attempts carry it.
            out["lines"] = self.lines
        if self.copy:
            # Next leaps 23-d: only an attempt on a plain copy carries it.
            out["copy"] = dict(self.copy)
        return out

    # -- what the attempt's own frames say ------------------------------- #

    def fold(self, event: str, raw: str) -> bool:
        """Fold one frame of the attempt's turn; True when the row changed
        enough to be said again."""
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            return False
        if not isinstance(data, dict):
            return False
        if event in _COUNCIL_EVENTS:
            return self._fold_council(event, data)
        if self.state == "starting" and event not in ("phase",):
            self.state = "running"
        if event == "tool_call":
            if data.get("status") == "finished":
                self.steps += 1
            return True
        if event == "approval":
            self.ask = {
                "id": str(data.get("id") or ""),
                "tool": str(data.get("tool") or ""),
                "args": data.get("args") if isinstance(data.get("args"), dict) else {},
            }
            for key in ("count", "examples", "cost_note", "once_only", "once_reason", "can_always",
                        "reversible", "local_only"):
                if key in data:
                    self.ask[key] = data[key]
            self.state = "waiting"
            return True
        if event == "approval_resolved":
            if self.ask is not None and str(data.get("id") or "") == self.ask.get("id"):
                self.ask = None
                self.state = "running"
                return True
            return False
        if event == "model_call":
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            self._add_usage(usage)
            if data.get("provider"):
                self.served_provider = str(data["provider"])[:120]
            if data.get("model"):
                self.served_model = str(data["model"])[:200]
            return self._alive()
        if event == "meta":
            if data.get("provider"):
                self.served_provider = str(data["provider"])[:120]
            if data.get("model"):
                self.served_model = str(data["model"])[:200]
            return False
        if event in ("token", "thinking", "round"):
            return self._alive()
        if event == "done":
            self.done = True
            # v1.423.0 (lane E): the trust the turn ENDED at (the receipt's
            # ``trust``, settled — a taint is sticky for the rest of a turn).
            said = str(data.get("trust") or "")
            self.trust = said if said in ("full", "low") else ""
            self.reply = _short(data.get("reply"), REPLY_CHARS)
            if isinstance(data.get("cap"), dict):
                self.cap_met = dict(data["cap"])
            # Second review D11 (v1.513.0): the step limit cut it (the lane's
            # end frame says ``step_limit``; a reply LINE says ``stepLimit``).
            sl = data.get("step_limit") if isinstance(data.get("step_limit"), dict) else data.get("stepLimit")
            if isinstance(sl, dict):
                self.step_limit = dict(sl)
            # Fourth review CS2: cut short (the ONE reading of a reply that
            # ended on its done frame without finishing).
            from .reply_end import cut_short

            self.cut = cut_short(data)
            self.plan_now = data.get("plan_now") is True
            from .finish import saved_record

            self.finish = saved_record(data.get("finish"))
            route = data.get("route") if isinstance(data.get("route"), dict) else {}
            if route.get("provider"):
                self.served_provider = str(route["provider"])[:120]
            if route.get("model"):
                self.served_model = str(route["model"])[:200]
            return True
        if event == "error":
            self.errored = True
            # v1.423.0 (lane E): an error frame says "low" when the turn ran
            # at (or went to) low trust; saying nothing is NOT "full" (some
            # error frames carry no trust at all) — the trust stays unknown.
            if str(data.get("trust") or "") == "low":
                self.trust = "low"
            title = str(data.get("title") or "").strip()
            fix = str(data.get("fix") or "").strip()
            if title and fix and title[-1] not in ".!?":
                title += "."
            words = " ".join(p for p in (title, fix) if p) or str(data.get("detail") or "The attempt failed.")
            self.error = _short(words, ERROR_CHARS)
            return True
        return False

    def _fold_council(self, event: str, data: dict[str, Any]) -> bool:
        """Next leaps 23-a: a council lane's own side frames — a tool
        attempt's session, its state while its tool works, how its reply
        ended, and the ONE check of its copy (any attempt of a council)."""
        from .council import EV_DECLINED, EV_DONE, EV_PROOF, EV_SESSION, EV_STATE, slim_proof

        if event == EV_DECLINED:
            what = " ".join(str(data.get("what") or "").split())[:200]
            if what and len(self.declined) < 20:
                self.declined.append(what)
            return True
        if event == EV_PROOF:
            self.proof = slim_proof(data)
            return True
        if event == EV_SESSION:
            self.session = str(data.get("session") or "")[:80]
            self.state = "running"
            return True
        steps = data.get("steps")
        if isinstance(steps, int) and not isinstance(steps, bool) and steps >= 0:
            self.steps = max(self.steps, steps)
        if event == EV_STATE:
            self.state = "waiting" if data.get("state") == "waiting" else "running"
            return True
        if event == EV_DONE:
            self.tool_status = str(data.get("status") or "")[:40]
            self.reply = _short(data.get("reply"), REPLY_CHARS)
            err = str(data.get("error") or "").strip()
            if err:
                self.error = _short(err, ERROR_CHARS)
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            self._add_usage(usage)
            if self.tool_status in ("done", "completed"):
                self.done = True
            return True
        return False

    def _alive(self) -> bool:
        now = time.monotonic()
        if now - self.last_said >= ALIVE_EVERY_S:
            return True
        self.quiet_since_said = True
        return False

    def _add_usage(self, usage: dict[str, Any]) -> None:
        for key in ("input_tokens", "output_tokens"):
            try:
                self.usage[key] = int(self.usage.get(key) or 0) + int(usage.get(key) or 0)
            except (TypeError, ValueError):
                pass
        if isinstance(usage.get("cost_usd"), (int, float)) and not isinstance(usage.get("cost_usd"), bool):
            self.usage["cost_usd"] = round(float(self.usage.get("cost_usd") or 0.0) + float(usage["cost_usd"]), 9)
        if usage.get("list_price_equivalent") is True:
            self.usage["list_price_equivalent"] = True

    def settle(self) -> None:
        """The attempt's turn is over: how it ended, and why, in words."""
        self.ask = None
        self.ended = _now_ms()
        if self.t0:
            self.ms = max(0, int((time.monotonic() - self.t0) * 1000))
        limit = getattr(self.pin, "limit", None) if self.pin is not None else None
        if self.cancelled and not self.done:
            self.state, self.why, self.words = "stopped", "stopped", WHY_WORDS["stopped"]
            if not self.t0:
                # Third plan NA7: Stop reached it while it waited its turn.
                self.words = STOPPED_BEFORE_START
        elif self.refused:
            # H-29: refused right before its session would have been made —
            # the same "Did not start" row as :func:`not_started`.
            why = pick_refusal_words(self.refused)
            label = str(self.target.label or "")
            if label and why.startswith(label + ": "):
                why = why[len(label) + 2:]
            self.state, self.why = "failed", "failed"
            self.words = _short(f"{NOT_STARTED}: {why}" if why else NOT_STARTED, 600)
        elif self.target.kind == "tool" and self.tool_status == "per_use":
            # Next leaps 23-e (D-23.3): at night its tool said it runs on an
            # API key (billed per use): stopped, never "Finished", never
            # suggested (``council_night.PER_USE_STATUS``).
            self.state, self.why = "stopped", "stopped"
            self.words = _short(f"{WHY_WORDS['stopped']}: {self.error}" if self.error else WHY_WORDS["stopped"], 600)
        elif self.target.kind == "tool" and self.declined:
            # Next leaps 23-e: a card it raised at night was declined after
            # the night's wait — it skipped a step, so it needs the user,
            # whatever its own reply said (never "Finished", never suggested).
            from .council_night import NEEDS_YOU_WHY, NEEDS_YOU_WORDS

            self.state, self.why = "stopped", NEEDS_YOU_WHY
            self.words = _short(NEEDS_YOU_WORDS.format(what=self.declined[0]), 600)
        elif self.target.kind == "tool" and not self.done and self.tool_status in _TOOL_ENDINGS:
            # Next leaps 23-a: how the tool's own reply ended in its session.
            self.state, self.why, self.words = _TOOL_ENDINGS[self.tool_status]
        elif self.done and self.cut:
            # Fourth review CS2 (decision D12): cut short is the model's
            # failure, never "Finished" — read BEFORE a limit, the night's
            # order (R13). Keep is still offered for the files it changed.
            from .reply_end import CUT_WORDS

            said = CUT_WORDS.get(self.cut, CUT_WORDS["length"]).rstrip(".")
            self.state, self.why = "failed", "failed"
            self.words = f"{WHY_WORDS['failed']}: {said[:1].lower()}{said[1:]}"
        elif self.done and self.cap_met:
            from .reply_cap import which_limit

            self.state, self.why = "stopped", "stopped"
            # Fourth review CS5: the limit by name — the session's own, or
            # what was left of the month's pay-per-use limit.
            self.words = f"Stopped at {which_limit(self.cap_met)}"
        elif self.done and self.step_limit is not None:
            # Second review D11 (v1.513.0): cut at the step limit is not
            # "Finished" — the card's warning tone, and Keep only for its
            # changed files (never offered as the finished one).
            self.state, self.why = "stopped", "stopped"
            n = self.step_limit.get("limit")
            count = (f" ({n:,} steps)" if isinstance(n, int) and not isinstance(n, bool) and n > 0 else "")
            self.words = f"{STEP_LIMIT_WORDS}{count}"
        elif self.done and self.plan_now:
            # Fourth review CS4 (decision D4 A): Plan switched on while it
            # ran — it changed nothing from then on; never "Finished".
            self.state, self.why, self.words = "stopped", "stopped", PLAN_NOW_WORDS
        elif self.done:
            self.state, self.why, self.words = "done", "finished", WHY_WORDS["finished"]
        elif isinstance(limit, dict) and limit:
            from ..daemon.routes.build import limit_words

            said = _attempt_limit_words(limit_words(limit))
            self.state, self.why = "limit", "limit"
            self.words = f"{WHY_WORDS['limit']}: {said}" if said else WHY_WORDS["limit"]
        else:
            self.state, self.why = "failed", "failed"
            self.words = f"{WHY_WORDS['failed']}: {self.error}" if self.error else WHY_WORDS["failed"]


#: Next leaps 23-a: the side frames of a council's lanes (``council.EV_*``).
_COUNCIL_EVENTS = frozenset({"council_session", "council_state", "council_done", "council_proof",
                             "council_declined"})
#: How a tool attempt's reply ended in its own session, when it did not
#: finish: (state, why, words).
_TOOL_ENDINGS = {
    "interrupted": ("stopped", "stopped", "Stopped in its own session"),
    "max_turns": ("stopped", "stopped", STEP_LIMIT_WORDS),
    "time_limit": ("stopped", "stopped", "Stopped at the session's time limit"),
    # Fourth review CS4 (decision D4 A) for a tool: the level the user set
    # while it worked (``council.level_step``).
    "plan_on": ("stopped", "stopped", PLAN_NOW_WORDS),
    "level_stop": ("stopped", "stopped", LEVEL_STOP_WORDS),
}


def not_started(aid: str, target: Target, said: str, *, thread_id: str, turn_id: str,
                cost: str = "") -> Attempt:
    """Third plan NA3, NA4: a night task's pick that may not run (its
    pay-per-use limit, its accounts not read, its account's floor ...) as an
    attempt that ENDED before it started — "failed", its reason in words on
    its row, no branch, no folder — so the card and the night's ending both
    say what happened to it while the other picks run. Pure."""
    why = pick_refusal_words(said)
    label = str(target.label or "")
    if label and why.startswith(label + ": "):
        why = why[len(label) + 2:]
    a = Attempt(id=aid, target=target, pin=None, git={}, folder="", sid=attempt_sid(thread_id, aid),
                turn_id=f"{turn_id}.{aid}", cost=cost)
    a.error = _short(why, ERROR_CHARS)
    a.state, a.why = "failed", "failed"
    a.words = _short(f"{NOT_STARTED}: {why}" if why else NOT_STARTED, 600)
    a.ended = a.since
    a.ms = 0
    return a


#: The SESSION's way out in an account's own limit sentence
#: (``accounts.pinned_words``) — an attempt is not the session's turn, so its
#: card says only what happened to the account.
_SESSION_CHOICE_RX = re.compile(
    r"(?:,\s*or|\s+—)\s+choose another account for this session\.?$|\s*Wait for it to reset,?\s*$",
)


def _attempt_limit_words(said: str) -> str:
    """The account's own limit sentence for an attempt's card: "The Claude
    account "Work Max" is at its request limit until 1:31 PM." — without the
    session's "or choose another account for this session". Never raises."""
    out = str(said or "").strip()
    out = _SESSION_CHOICE_RX.sub("", out).strip()
    out = re.sub(r"\.\s*Wait for it to reset$", ".", out).strip()
    if out and out[-1] not in ".!?":
        out += "."
    return out


#: The member-only way out in the model team's group refusal: a model from the
#: menu has no "own account" to set.
_MEMBER_ACCOUNT_TAIL = ", or set the member's own account in Settings › Model team"


# --------------------------------------------------------------------------- #
# the plan: everything decided before anything starts
# --------------------------------------------------------------------------- #


@dataclass
class Plan:
    thread_id: str
    turn_id: str
    task: str
    history: list[Any]
    summary: str
    setup: dict[str, Any]
    project_id: str
    start: StartPoint
    attempts: list[Attempt]
    command_rule: Any = None
    ceiling: "frozenset[str] | None" = None
    rounds: "int | None" = None
    local_only: bool = False
    #: When the attempts turn began (epoch seconds) — the session's time cap
    #: counts from here.
    started_at: float = field(default_factory=time.time)
    #: v1.434.0 (Wave 2, F): the app window's device id from the person's
    #: message (``BuildTurnBody.device_id``), so a per-device setting an
    #: attempt changes lands on that screen ("" = none, as before).
    device_id: str = ""
    #: Third plan NA3 (decision G11): a night task's attempts on models
    #: billed per use share what is LEFT of the pay-per-use limit (dollars,
    #: ``routes/night.pay_room``) — ONE remainder for all of them together
    #: (:class:`SharedCap`), never the whole remainder each. None = no such
    #: limit (by day, or no pick billed per use).
    pay_room: "float | None" = None
    #: Third plan NA7 (decision G12, the lead's rebuild): at most this many
    #: attempts RUN at once — at night "Night tasks at once"; the others wait
    #: their turn inside the task (:func:`run_attempts`). None = all at once
    #: (by day, as before).
    max_running: "int | None" = None
    #: Fourth review CS4 (decision D4 A): the session's level watch
    #: (``routes/build.LevelWatch``, built from its STORED level when the
    #: attempts turn started) — armed in every attempt's context, so a
    #: stricter level or Plan the user sets while they run reaches each from
    #: its next step. None = none (as before).
    level_watch: Any = None
    #: Next leaps 23-a: a COUNCIL's own facts (``council.Run``: the one
    #: check, the hand-off for its tool seats, each seat's mode and
    #: account). None = attempts on several models, exactly as before.
    council: Any = None

    def by_id(self, aid: str) -> "Attempt | None":
        return next((a for a in self.attempts if a.id == aid), None)


def attempt_sid(thread_id: str, aid: str) -> str:
    """An attempt's own tool session: ``build:<thread>~try<n>``."""
    from .sessions import session_id_for

    return f"{session_id_for(thread_id)}{SID_SEP}{aid}"


def thread_of_attempt(session_id: Any) -> str:
    """The Build session an attempt's tool session belongs to ("" else)."""
    from .sessions import thread_of

    thread = thread_of(str(session_id or ""))
    return thread.split(SID_SEP, 1)[0] if SID_SEP in thread else ""


def ceiling_for(platform: Any) -> "frozenset[str] | None":
    """What an attempt may arm: every registered tool but
    :data:`EXCLUDED_TOOLS`. An EMPTY ceiling (nothing armed) when the
    registry cannot be read — never a wider set."""
    try:
        names = set(platform.registry.names())
    except Exception:  # noqa: BLE001
        return frozenset()
    return frozenset(n for n in names if n not in EXCLUDED_TOOLS)


# --------------------------------------------------------------------------- #
# the live registry (Stop on archive, delete and shutdown)
# --------------------------------------------------------------------------- #

_LIVE: dict[str, set[str]] = {}
_LIVE_LOCK = threading.Lock()


def running_for(thread_id: str) -> list[str]:
    """The attempts turns running for a session (their turn ids)."""
    with _LIVE_LOCK:
        return sorted(_LIVE.get(str(thread_id or ""), set()))


def _note_live(thread_id: str, turn_id: str, on: bool) -> None:
    with _LIVE_LOCK:
        live = _LIVE.setdefault(thread_id, set())
        if on:
            live.add(turn_id)
        else:
            live.discard(turn_id)
            if not live:
                _LIVE.pop(thread_id, None)


def _end_hook(session_id: "str | None") -> list[int]:
    """``procs.end_session`` / ``end_all``: a session archived, deleted or
    shut down leaves no attempt running (its turn's Stop ends them all, each
    attempt's own programs included)."""
    from ..core.turns import TURNS
    from .sessions import thread_of

    with _LIVE_LOCK:
        if session_id is None:
            turns = [t for live in _LIVE.values() for t in live]
        else:
            thread = thread_of(str(session_id or ""))
            turns = list(_LIVE.get(thread, set())) if thread and SID_SEP not in thread else []
    for turn in turns:
        with contextlib.suppress(Exception):
            # Fourth plan G27 (CS6): who asked is not known here (an archive,
            # a delete or a shutdown all end here) — recorded as such.
            TURNS.stop(turn, by="")
    return []


def _register_end_hook() -> None:
    try:
        from ..core import procs

        procs.add_end_hook(_end_hook)
    except Exception:  # noqa: BLE001
        pass


_register_end_hook()


# --------------------------------------------------------------------------- #
# the driver: every attempt at once, their rows, the card
# --------------------------------------------------------------------------- #


def _sse(event: str, data: Any) -> str:
    from ..daemon.durable_turns import sse

    return sse(event, data)


def _arm(plan: Plan, a: Attempt) -> contextvars.Context:
    """The context ONE attempt's task is created in: its own account pin
    (None too — it never inherits another's), its model HELD (no fallback,
    no failover), its own branch, a Build session's failure words, the
    session's command rule and standing summary, and (fourth review CS4) the
    session's level watch."""
    from ..iron_proxy.pin import set_pin
    from ..providers import failure_words as _fw
    from ..providers.hold import set_hold
    from . import branches as B
    from . import command_shell as _cmd
    from . import compact as _compact
    from . import team as _team

    ctx = contextvars.copy_context()

    def arm() -> None:
        set_pin(a.pin)
        set_hold(a.target.provider, a.target.model)
        B.set_turn_branch(a.git, a.folder)
        _fw.set_build_surface()
        _cmd.set_turn_rule(plan.command_rule)
        _compact.set_summary(plan.summary)
        # v1.403.0: each attempt does the WHOLE task alone — never as the
        # session's team lead (Try on several models stays separate).
        _team.set_team(None)
        watch = getattr(plan, "level_watch", None)  # a plan built before CS4 has none
        if watch is not None:
            # Fourth review CS4 (decision D4 A, G14): the level and Plan the
            # user sets while the attempts run reach this one from its next
            # step (the lane matches it by the session's thread id).
            from ..daemon.routes.build import arm_level_watch

            arm_level_watch(watch)

    ctx.run(arm)
    return ctx


def _body(plan: Plan, a: Attempt) -> Any:
    from ..daemon.schemas import ChatBody, ChatMessageBody

    setup = plan.setup
    same = a.target.provider == str(setup.get("provider") or "")
    return ChatBody(
        messages=[*plan.history, ChatMessageBody(role="user", content=plan.task)],
        provider=a.target.provider,
        model=a.target.model,
        # The session's reasoning level belongs to its own provider.
        reasoning=str(setup.get("reasoning") or "") if same else "",
        approval_mode=str(setup.get("approval_mode") or ""),
        granted_tools=list(setup.get("granted_tools") or []),
        workspace_dir=a.folder,
        project_id=plan.project_id,
        thread_id=plan.thread_id,
        turn_id=a.turn_id,
        mcp_cards=False,
        local_only=plan.local_only,
        device_id=plan.device_id or None,
    )


class SharedCap:
    """THE SESSION'S CAP for one attempt (review, v1.397.0): the optional
    per-session cap (``harness/reply_cap``, decision 8 — off unless the user
    set one) bounds the attempts TOGETHER, as one reply: its time since the
    attempts turn began, and its list-price cost — this attempt's own so far
    plus what the OTHER attempts have spent (their ``model_call`` frames).
    The attempts ignored the cap entirely before: three attempts of a capped
    session ran unbounded."""

    def __init__(self, plan: "Plan", me: "Attempt", minutes: "int | None", usd: "float | None",
                 pay_usd: "float | None" = None) -> None:
        self.plan = plan
        self.me = me
        self.minutes = minutes
        self.usd = usd
        #: Third plan NA3: what is left of the night's pay-per-use limit —
        #: shared by every attempt billed per use (this one's own spend so
        #: far plus the METERED spend of the OTHER pay-per-use attempts), so
        #: together they can never be handed more than the remainder.
        self.pay_usd = pay_usd

    def met(self, cost_so_far: float) -> "dict[str, Any] | None":
        from .reply_cap import PAY_LEFT, ReplyCap

        others = 0.0
        for a in self.plan.attempts:
            if a is self.me:
                continue
            with contextlib.suppress(TypeError, ValueError):
                others += max(0.0, float(a.usage.get("cost_usd") or 0.0))
        if self.minutes or self.usd is not None:
            # Third plan NA7: the time counts from when THIS attempt began
            # (an attempt that waited its turn keeps its whole limit); by day
            # every attempt begins with the turn, as before.
            began = self.me.wall_start or self.plan.started_at
            cap = ReplyCap(minutes=self.minutes, usd=self.usd, started_at=began, spent_usd=others)
            got = cap.met(cost_so_far)
            if got is not None:
                return got
        if self.pay_usd is not None:
            from . import night_pay as _np

            paid = sum(a.metered_usd() for a in self.plan.attempts if a is not self.me and a.cost == "pay")
            total = paid + max(0.0, float(cost_so_far or 0.0))
            # 26-d review round 3: the attempts are ONE entry of the shared
            # pay-per-use room (listed under the attempts turn's id): met too
            # once what the other turns Iron Jarvis runs by itself spent since
            # leaves no room (an overnight answer going at the same time).
            if total >= float(self.pay_usd) or _np.met_together(self.plan.turn_id, total):
                # Fourth review CS5: whose limit — never "this session's".
                return {"kind": "cost", "limit": float(self.pay_usd), "of": PAY_LEFT}
        return None


def attempt_cap(plan: "Plan", a: "Attempt") -> "SharedCap | None":
    """The session's cap for one attempt (None = the session has none) —
    and (third plan NA3) for an attempt billed per use in a night task, the
    night's pay-per-use remainder, shared (:attr:`Plan.pay_room`)."""
    from .reply_cap import SETUP_KEY, clean

    rec = clean(plan.setup.get(SETUP_KEY)) if isinstance(plan.setup, dict) else None
    pay = plan.pay_room if (plan.pay_room is not None and a.cost == "pay") else None
    if rec is None and pay is None:
        return None
    rec = rec or {}
    return SharedCap(plan, a, rec.get("minutes"), rec.get("usd"), pay_usd=pay)


async def _end_programs(sid: str) -> None:
    """An attempt is over: its programs end (``procs.end_session`` — its
    process tools' end hook too) and its agent browser closes. Off the loop;
    never raises."""
    from ..core import procs

    with contextlib.suppress(Exception):
        await asyncio.to_thread(procs.end_session, sid)
    with contextlib.suppress(Exception):
        from . import page_browser as _pb

        if _pb.BROWSERS.is_open(sid):
            await asyncio.to_thread(_pb.close_for_stop, sid)


async def _run_one(platform: Any, personas: dict, plan: Plan, a: Attempt, queue: "asyncio.Queue",
                   stopped: Any) -> None:
    """ONE attempt's turn (a harness turn of the stream lane, in its own
    worktree, under its own tool session); every frame goes to ``queue``."""
    from ..core.failures import plain_failure
    from ..daemon.chat_stream import stream_chat_turn
    from ..daemon.durable_turns import parse_chunk

    from . import reply_cap as _rc

    a.t0 = time.monotonic()
    a.wall_start = _rc.WALL()
    council = getattr(plan, "council", None)
    if a.target.kind == "tool":
        # Next leaps 23-a: a coding tool in its own Build › Code session.
        from . import council as _council

        try:
            await _council.run_tool(platform, plan, a, queue)
            # H-29 review: an attempt whose session was never made (refused
            # right before it, ``a.refused``, or one that could not be made)
            # left its copy untouched: no check runs in it, no record rides it.
            if council is not None and not a.cancelled and not stopped() and a.session:
                await _council.check_copy(platform, plan, a, queue)
        except asyncio.CancelledError:
            a.cancelled = True
            raise
        finally:
            queue.put_nowait(("end", a.id, "", ""))
        return
    try:
        try:
            gen = await stream_chat_turn(
                platform, personas, _body(plan, a),
                should_stop=stopped,
                suggest_preferences=False,
                harness="auto",
                round_budget=plan.rounds,
                stay_in_chat=True,
                session_id=a.sid,
                tool_ceiling=plan.ceiling,
                **({"reply_cap": cap} if (cap := attempt_cap(plan, a)) is not None else {}),
            )
        except Exception as exc:  # noqa: BLE001 — the lane's eager refusal is this attempt's failure
            # v1.516.0 (D10): the lane's own refusal (an HTTPException's
            # detail) is kept; anything else is a plain sentence, raw text logged.
            said = plain_failure("The attempt could not start because of an internal error.", exc)
            queue.put_nowait(("frame", a.id, "error", json.dumps({"detail": said})))
            return
        async with contextlib.aclosing(gen) as frames:
            async for chunk in frames:
                for event, data in parse_chunk(chunk):
                    queue.put_nowait(("frame", a.id, event, data))
        if council is not None and not stopped():
            # Next leaps 23-a: the council judges every attempt by the same
            # check, in its own copy (a model seat's finish check is its own).
            from . import council as _council

            await _council.check_copy(platform, plan, a, queue)
    except asyncio.CancelledError:
        a.cancelled = True
        raise
    except Exception as exc:  # noqa: BLE001 — said on the row
        log.warning("an attempt (%s) broke outside its stream", a.id, exc_info=True)
        # v1.516.0 (D10): never the exception's name on the card (logged above).
        said = plain_failure("The attempt stopped on an internal error.", exc)
        queue.put_nowait(("frame", a.id, "error", json.dumps({"detail": said})))
    finally:
        with contextlib.suppress(BaseException):
            await asyncio.shield(_end_programs(a.sid))
        queue.put_nowait(("end", a.id, "", ""))


def _note_paid(plan: Plan) -> None:
    """26-d review round 3: the attempts' METERED pay-per-use spend so far,
    noted on their entry of the shared room (``harness/night_pay``; a no-op
    when they are not listed — by day, or on no model billed per use). Never
    raises."""
    from . import night_pay as _np

    with contextlib.suppress(Exception):
        _np.note(plan.turn_id, sum(a.metered_usd() for a in plan.attempts if a.cost == "pay"))


async def _keep_spend(platform: Any, plan: Plan) -> None:
    """Write each ended attempt's METERED spend once (``harness/attempt_spend``)
    — the model team's pay-per-use limit counts it. Off the loop; never
    raises."""
    from . import attempt_spend

    engine = getattr(platform, "engine", None)
    for a in plan.attempts:
        if a.spend_kept:
            continue
        a.spend_kept = True
        cost = a.metered_usd()
        if cost <= 0:
            continue
        with contextlib.suppress(Exception):
            await asyncio.to_thread(
                attempt_spend.record, engine, thread_id=plan.thread_id, turn_id=plan.turn_id, attempt=a.id,
                provider=a.served_provider or a.target.provider, model=a.served_model or a.target.model,
                cost_usd=cost,
            )


def summary_words(card: dict[str, Any]) -> str:
    """The reply line's words for the card (the next turn's model reads them
    in its history; the screen shows the card above them)."""
    items = card.get("items") or []
    council = card.get("council") is True
    if council:
        # Next leaps 23-a: the council's card (tools and models).
        n = len(items)
        lines = [f"The council did this task {n} time{'s' if n != 1 else ''}, each attempt in its own copy "
                 "of the folder:"]
    else:
        lines = [f"Tried this on {len(items)} model{'s' if len(items) != 1 else ''}, each on its own branch:"]
    for it in items:
        bits = [str(it.get("words") or WHY_WORDS.get(str(it.get("why") or ""), "Ended"))]
        tests = str(it.get("tests") or "")
        if council and isinstance(it.get("proof"), dict):
            from .council import proof_words

            bits.append(proof_words(it["proof"]))
        elif tests in ("passed", "failed"):
            bits.append(f"tests {tests}")
        files = it.get("files") or []
        if files:
            bits.append(f"{len(files)} file{'s' if len(files) != 1 else ''} changed")
        lines.append(f"- {it.get('label')}: " + "; ".join(bits) + ".")
    left = left_out_line(card)
    if left:
        lines.append(left)
    if council:
        # Next leaps 23-b: the suggestion (Iron Jarvis's own words from the
        # record) and a review that did not count — never the reviewer's words.
        from .council import review_words

        sug = card.get("suggestion")
        if isinstance(sug, dict) and isinstance(sug.get("words"), str) and sug["words"]:
            lines.append(sug["words"])
        said = review_words(card.get("review"))
        if said:
            lines.append(said)
    if any(str(it.get("why")) == "finished" for it in items):
        lines.append(PLAIN_KEEP_LINE if card.get("plain") else (
            "Press Keep on the one you want: only its work joins this session's branch, and the other "
            "attempts' folders go to the trash with their branches kept."
        ))
    return "\n".join(lines)


#: Next leaps 23-d: the reply line's last sentence for a council on plain copies.
PLAIN_KEEP_LINE = (
    "Press Keep on the one you want: its changed files are copied into your folder, your replaced files go "
    "to the trash first, and every attempt's copy goes to the trash."
)


def card_head(plan: Plan) -> dict[str, Any]:
    """The card's OWN facts (not one attempt's): the work, where the attempts
    started, whether Keep moves the session (``adopt``) or lands the result
    in its folder (``carried``). Review (v1.397.0): the first ``attempt``
    frame of each attempt carries them too (``card``), so a card rebuilt from
    the frames after a Stop or a crash can still be kept the right way — it
    had none, read as "merge into the session's branch", and a session with
    no branch of its own was told its branch was gone."""
    out: dict[str, Any] = {
        "task": _short(plan.task, TASK_CHARS),
        "base": plan.start.base,
        "base_commit": plan.start.sha[:40],
        "adopt": plan.start.adopt,
    }
    if plan.start.carried:
        # Review: they started from the session's work not committed yet.
        out["carried"] = True
    if plan.start.in_folder:
        # Next leaps 23-c: Keep lands in a Build › Code session's folder.
        out["in_folder"] = True
    if plan.start.plain:
        # Next leaps 23-d: each attempt worked on a plain copy; Keep copies
        # files into the folder.
        out["plain"] = True
    left = _saved_left_out(plan.start.left_out)
    if left:
        # Third plan G13: what the night commit's screen kept out of them.
        out["left_out"] = left
    council = getattr(plan, "council", None)
    if council is not None:
        # Next leaps 23-a: a council's card, and the ONE check it ran.
        out["council"] = True
        if council.command:
            out["check"] = _short(council.command, 500)
    return out


#: The card names at most this many files not carried (the count is kept).
LEFT_OUT_KEPT = 20


def _saved_left_out(raw: Any) -> list[dict[str, str]]:
    """The card's ``left_out``: ``[{path, why}]`` (both plain strings)."""
    out: list[dict[str, str]] = []
    for x in raw if isinstance(raw, list) else []:
        if not isinstance(x, dict):
            continue
        path, why = x.get("path"), x.get("why")
        if isinstance(path, str) and path and isinstance(why, str) and why:
            out.append({"path": path[:500], "why": why[:80]})
        if len(out) >= LEFT_OUT_KEPT:
            break
    return out


def left_out_line(card: dict[str, Any]) -> str:
    """The one line about the files not carried into the attempts ("" when
    none): "Not carried into the attempts: .env (looks like a secret). …"."""
    left = _saved_left_out(card.get("left_out"))
    if not left:
        return ""
    names = ", ".join(f"{x['path']} ({x['why']})" for x in left)
    one = len(left) == 1
    return (
        f"Not carried into the attempts: {names}. "
        + ("It stays where it was, unchanged; no attempt has it." if one
           else "They stay where they were, unchanged; no attempt has them.")
    )


def card_of(plan: Plan) -> dict[str, Any]:
    """The card as the done frame and the reply line carry it."""
    out = {**card_head(plan), "items": [_saved_item(a.frame()) for a in plan.attempts]}
    council = getattr(plan, "council", None)
    if council is not None:
        # Next leaps 23-b: the reviewer's view (when one read, or why not)
        # and the suggestion, worked out from the card's own record.
        from .council import suggest

        if council.review is not None:
            out["review"] = council.review
        out["suggestion"] = suggest([i for i in out["items"] if i], council.review)
    return out


async def _council_review(platform: Any, plan: Plan, handle: Any, stopped: Any) -> AsyncIterator[str]:
    """Next leaps 23-b: when every attempt of a council has ended — the lines
    each changed (``council.changed_lines``), then THE REVIEWER the start
    card showed reads the attempts that passed the same check
    (``council.review``), raced against Stop: a Stop cancels its run. While
    it reads, one ``council_review`` frame says so ("reading"), and one says
    it ended. The record lands on ``plan.council.review``; the card's
    suggestion is worked out from it (:func:`card_of`)."""
    from . import council as _council

    council = plan.council
    for a in plan.attempts:
        if a.lines is None:
            if not a.files:
                a.lines = 0
            elif a.copy:
                # Next leaps 23-d: a plain copy's lines, against the folder's
                # files as they were at the start.
                from . import folder_copies as FC

                a.lines = await asyncio.to_thread(FC.changed_lines, a.copy)
            else:
                a.lines = await asyncio.to_thread(_council.changed_lines, a.git, plan.start.sha, a.files)
    seat = getattr(council, "reviewer", None)
    if seat is None or handle.stopped:
        return
    items = [i for i in (_saved_item(a.frame()) for a in plan.attempts) if i]
    count = min(len([i for i in items if _council.eligible(i)]), len(_council.LETTERS))
    if not count:
        return
    # Read again before anything is said: Local only now (or billed per use
    # now) never reaches the reviewer, and the card says why.
    no, _local = await _council.review_gate(platform, plan)
    if no:
        council.review = {**_council.review_head(seat), "state": _council.REVIEW_NOT_RUN, "why": no}
        return
    yield _sse(_council.EV_REVIEW, {"state": "reading", "reviewer": seat.label, "count": count})
    task = asyncio.ensure_future(_council.review(platform, plan, items, stopped))
    stop_wait = asyncio.ensure_future(handle.wait_stopped())
    try:
        done, _pending = await asyncio.wait({task, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            try:
                council.review = task.result()
            except Exception as exc:  # noqa: BLE001 — a failed review is a result
                log.warning("the council's review broke", exc_info=True)
                council.review = {**_council.review_head(seat), "state": _council.REVIEW_FAILED,
                                  "why": _failure_words(exc)}
        else:
            task.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(asyncio.shield(task), timeout=STOP_WAIT_S)
            council.review = {**_council.review_head(seat), "state": _council.REVIEW_STOPPED,
                              "why": _council.WHY_STOPPED}
    finally:
        stop_wait.cancel()
        if not task.done():
            # Cut off (a shutdown closes this turn): the reviewer's run ends too.
            task.cancel()
    yield _sse(_council.EV_REVIEW, {"state": "done", "reviewer": seat.label})


def _failure_words(exc: BaseException) -> str:
    from ..core.failures import plain_failure

    return plain_failure("it failed", exc).rstrip(".")


async def run_attempts(platform: Any, personas: dict, plan: Plan) -> AsyncIterator[str]:
    """THE ATTEMPTS TURN: every attempt at once, each in its own task (its
    context armed by :func:`_arm`); their rows as ``attempt`` frames; Stop on
    this turn (``POST /chat/turns/{id}/stop``, archive, delete, shutdown)
    ends every attempt — the cancel reaches each tool call (a command's
    process tree is killed) and each attempt's programs end; then ONE ``done``
    frame carrying the card. The caller wraps it in ``routes/build.
    recorded_turn``, which writes the reply line (``attempts``)."""
    from ..core.turns import TURNS

    handle = TURNS.register(plan.turn_id)
    # An attempts turn takes no notes while it works: each attempt is its
    # model's own try at the SAME words, and a note one of them read would
    # make the side-by-side unfair. Closed at once, so the steer route says
    # 404 and the page keeps the words in the box.
    handle.close_steers()
    _note_live(plan.thread_id, plan.turn_id, True)
    queue: asyncio.Queue = asyncio.Queue()
    tasks: dict[str, asyncio.Task] = {}
    loop = asyncio.get_running_loop()

    def stopped() -> bool:
        return handle.stopped

    async def stop_all() -> None:
        for a in plan.attempts:
            with contextlib.suppress(Exception):
                # Fourth plan G27 (CS6): each attempt is stopped by whoever
                # stopped its parent turn ("" when it was not stopped: a
                # shutdown cuts it off).
                TURNS.stop(a.turn_id, by=handle.stop_author)
        for t in tasks.values():
            if not t.done():
                t.cancel()
        live = [t for t in tasks.values() if not t.done()]
        if live:
            with contextlib.suppress(BaseException):
                await asyncio.wait(live, timeout=STOP_WAIT_S)
        for a in plan.attempts:
            with contextlib.suppress(BaseException):
                await asyncio.shield(_end_programs(a.sid))

    try:
        head = card_head(plan)
        for a in plan.attempts:
            a.last_said = time.monotonic()
            yield _sse(EVENT, {**a.frame(), "card": head})
        # Third plan NA7: at night at most ``plan.max_running`` attempts run
        # at once; the others wait their turn HERE (their row says "starting"
        # until then). Stop cancels a waiting one too: it never starts, and
        # its row says it was stopped before it started.
        gate = (asyncio.Semaphore(plan.max_running)
                if plan.max_running and plan.max_running > 0 else None)

        async def lane(a: Attempt) -> None:
            if gate is None:
                await _run_one(platform, personas, plan, a, queue, stopped)
                return
            async with gate:
                if stopped():
                    a.cancelled = True
                    queue.put_nowait(("end", a.id, "", ""))
                    return
                await _run_one(platform, personas, plan, a, queue, stopped)

        for a in plan.attempts:
            if a.ended is not None:
                continue  # third plan NA3/NA4: a pick that did not start
            tasks[a.id] = loop.create_task(lane(a), context=_arm(plan, a))
        open_ids = set(tasks)
        stop_wait = asyncio.ensure_future(handle.wait_stopped())
        try:
            while open_ids:
                getter = asyncio.ensure_future(queue.get())
                done, _pending = await asyncio.wait({getter, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    with contextlib.suppress(BaseException):
                        await getter
                    await stop_all()
                    # Every attempt is over now: what each one said last.
                    while not queue.empty():
                        kind, aid, event, data = queue.get_nowait()
                        a = plan.by_id(aid)
                        if a is None:
                            continue
                        if kind == "frame":
                            a.fold(event, data)
                        else:
                            open_ids.discard(aid)
                    for a in plan.attempts:
                        if a.id in open_ids:
                            a.cancelled = True
                            open_ids.discard(a.id)
                        if a.ended is None:
                            a.settle()
                    break
                kind, aid, event, data = getter.result()
                a = plan.by_id(aid)
                if a is None:
                    continue
                if kind == "end":
                    open_ids.discard(aid)
                    a.settle()
                    a.files = await asyncio.to_thread(attempt_files, a, plan.start.sha)
                    a.last_said = time.monotonic()
                    yield _sse(EVENT, a.frame())
                    continue
                said = a.fold(event, data)
                # 26-d review round 3: other turns going at once see it live.
                _note_paid(plan)
                if said:
                    a.last_said = time.monotonic()
                    yield _sse(EVENT, a.frame())
        finally:
            stop_wait.cancel()
        for a in plan.attempts:
            if not a.files:
                a.files = await asyncio.to_thread(attempt_files, a, plan.start.sha)
        if getattr(plan, "council", None) is not None:
            # Next leaps 23-b: the lines each changed, then the reviewer reads
            # the attempts that passed (one more seat on the start card).
            async for frame in _council_review(platform, plan, handle, stopped):
                yield frame
        # Review: what each attempt spent counts toward the pay-per-use limit.
        await _keep_spend(platform, plan)
        card = card_of(plan)
        end: dict[str, Any] = {"reply": summary_words(card), LINE_KEY: card}
        if handle.stopped:
            # Fourth review CS3: the turn was STOPPED (Stop, archive, delete,
            # shutdown): ``routes/build.recorded_turn`` then records it as
            # stopped and sends no "finished" notice.
            end["stopped"] = True
            # Fourth plan G27 (CS6): and who stopped it ("you", "time_limit",
            # "emergency", "" = not recorded) — the reply line keeps it.
            end["stoppedBy"] = handle.stop_author
        yield _sse("done", end)
    finally:
        # Cut off (a shutdown cancels this turn) or closed early: nothing an
        # attempt started may outlive it.
        if any(not t.done() for t in tasks.values()):
            with contextlib.suppress(BaseException):
                await asyncio.shield(stop_all())
        # Review: money spent before a cut-off still counts — the calls the
        # driver had not read yet are folded first.
        with contextlib.suppress(Exception):
            while not queue.empty():
                kind, aid, event, data = queue.get_nowait()
                left = plan.by_id(aid)
                if left is not None and kind == "frame":
                    left.fold(event, data)
        with contextlib.suppress(BaseException):
            await asyncio.shield(_keep_spend(platform, plan))
        # 26-d review round 3: their entry of the shared pay-per-use room
        # leaves it only now, AFTER their spend is written where the month's
        # figure reads it (a turn listed before them counts what they spent).
        _note_paid(plan)
        from . import night_pay as _np

        with contextlib.suppress(Exception):
            _np.end(plan.turn_id)
        TURNS.release(plan.turn_id, handle)
        _note_live(plan.thread_id, plan.turn_id, False)


# --------------------------------------------------------------------------- #
# the card on the reply line
# --------------------------------------------------------------------------- #

_ITEM_STRINGS = {
    "id": 20, "label": LABEL_CHARS, "provider": 120, "model": 200, "member": 80, "cost": 10,
    "branch": 200, "state": 20, "why": 20, "words": 600, "tests": 20, "reply": REPLY_CHARS,
    "error": ERROR_CHARS, "account": 120, "account_name": 80, "folder": 1000,
    "served_provider": 120, "served_model": 200, "trash": 1000, "note": 400,
    # Next leaps 23-a: a council's tool attempt.
    "kind": 10, "tool": 40, "session": 80,
}


def _saved_item(raw: Any) -> "dict[str, Any] | None":
    """One attempt as the line keeps it: the known keys with the right types
    (its live ``ask`` never — a saved card waits on nobody)."""
    if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
        return None
    from . import branches as B
    from .finish import saved_record

    out: dict[str, Any] = {}
    for key, cap in _ITEM_STRINGS.items():
        v = raw.get(key)
        if isinstance(v, str) and v:
            out[key] = v[:cap]
    # Next leaps 23-b: "lines" (a council's attempts only).
    for key in ("steps", "since", "ended", "ms", "lines"):
        v = raw.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[key] = v
    files = raw.get("files")
    if isinstance(files, list):
        out["files"] = [str(f)[:500] for f in files if isinstance(f, str) and f][:MAX_FILES]
    usage = raw.get("usage")
    if isinstance(usage, dict):
        u: dict[str, Any] = {}
        for key in ("input_tokens", "output_tokens"):
            v = usage.get(key)
            u[key] = int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0
        cost = usage.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
            u["cost_usd"] = round(float(cost), 9)
        if usage.get("list_price_equivalent") is True:
            u["list_price_equivalent"] = True
        out["usage"] = u
    fin = saved_record(raw.get("finish"))
    if fin is not None:
        out["finish"] = fin
        out["tests"] = fin["tests"]
    git = B.clean_git_record(raw.get("git"))
    if git is not None:
        out["git"] = git
    for key in ("trashed", "kept"):
        if raw.get(key) is True:
            out[key] = True
    from . import folder_copies as FC

    copy = FC.clean(raw.get("copy"))
    if copy is not None:
        # Next leaps 23-d: the attempt's plain copy.
        out["copy"] = copy
    # v1.423.0 (lane E): the trust the attempt's turn ended at — only the two
    # words (anything else reads as not known: the fix-request report then
    # leaves its calls out).
    if raw.get("trust") in ("full", "low"):
        out["trust"] = raw["trust"]
    if out.get("kind") not in (None, "tool"):
        out.pop("kind", None)
    if isinstance(raw.get("proof"), dict):
        # Next leaps 23-a: the council's ONE check of this attempt's copy.
        from .council import slim_proof

        proof = slim_proof(raw["proof"])
        if proof is not None:
            out["proof"] = proof
    if out.get("state") not in STATES:
        out["state"] = "stopped"
    return out


def saved_card(raw: Any, *, cut_off: bool = False) -> "dict[str, Any] | None":
    """The card as the reply line keeps it (``attempts``), or None. An attempt
    still running when the line is written (a crash's rebuild: ``cut_off``)
    reads as cut off, never as running."""
    if not isinstance(raw, dict):
        return None
    items = [i for i in (_saved_item(x) for x in (raw.get("items") or [])[:MAX_ATTEMPTS]) if i]
    if not items:
        return None
    for it in items:
        if it.get("state") not in FINAL_STATES:
            it["state"] = "stopped"
            it["why"] = "cut_off" if cut_off else "stopped"
            it["words"] = WHY_WORDS[it["why"]]
    out: dict[str, Any] = {"items": items}
    for key, cap in (("task", TASK_CHARS), ("base", 200), ("base_commit", 40), ("kept", 20),
                     ("kept_at", 40), ("merged_into", 200), ("merge_commit", 40), ("keep_note", 600)):
        v = raw.get(key)
        if isinstance(v, str) and v:
            out[key] = v[:cap]
    out["adopt"] = raw.get("adopt") is True
    for key in ("carried", "landed", "council", "in_folder", "plain"):
        if raw.get(key) is True:
            out[key] = True
    if out.get("plain"):
        # Next leaps 23-d: what Keep copied into the folder (Undo's record),
        # and when Keep was undone.
        from . import folder_copies as FC

        kept_plain = FC.clean_keep(raw.get("plain_keep"))
        if kept_plain is not None:
            out["plain_keep"] = kept_plain
        if isinstance(raw.get("undone_at"), str) and raw["undone_at"]:
            out["undone_at"] = raw["undone_at"][:40]
    if isinstance(raw.get("check"), str) and raw["check"]:
        out["check"] = raw["check"][:500]
    if out.get("council"):
        # Next leaps 23-b: the council's suggestion and its reviewer's view.
        from .council import saved_review, saved_suggestion

        review = saved_review(raw.get("review"))
        if review is not None:
            out["review"] = review
        suggestion = saved_suggestion(raw.get("suggestion"))
        if suggestion is not None:
            out["suggestion"] = suggestion
    left = _saved_left_out(raw.get("left_out"))
    if left:
        out["left_out"] = left
    for key, cap in (("from_session", 80), ("discarded_at", 40)):
        v = raw.get(key)
        if isinstance(v, str) and v:
            out[key] = v[:cap]
    return out


def card_from_frames(frames: dict[str, dict[str, Any]], *, cut_off: bool) -> "dict[str, Any] | None":
    """The card from the ``attempt`` frames a turn sent (it never reached its
    ``done``: Stop before the card, or a crash) — what each row last said,
    and the card's own facts its first frames carried (``card``)."""
    items = list(frames.values())
    if not items:
        return None
    head = next((i["card"] for i in items if isinstance(i.get("card"), dict)), {})
    return saved_card({**head, "items": items}, cut_off=cut_off)


# --------------------------------------------------------------------------- #
# ONE reading of a card: how each attempt ended, what the task is, what it used
# --------------------------------------------------------------------------- #

#: The task as a whole (third plan NA1, decision G10): at least one attempt
#: finished — the user chooses one; none did — the task failed. Never "done":
#: nobody picks a winner but the user.
READ_NEEDS_YOU = "needs_you"
READ_FAILED = "failed"


def _item_ended(it: dict[str, Any]) -> str:
    """One attempt's ending in the card's own words ("Finished", "Failed:
    ...", "Stopped at its step limit (40 steps)", "Did not start: ...")."""
    words = str(it.get("words") or "").strip()
    if words:
        return words
    return WHY_WORDS.get(str(it.get("why") or ""), WHY_WORDS["stopped"])


def card_reading(raw: Any) -> "dict[str, Any] | None":
    """THE reading of an attempts card (third plan NA1, NA2) — the night's
    ending (``night.outcome_of``), the Last night row's usage
    (``night_morning.usage_by_account``) and the morning's words all read
    it; None when ``raw`` is no card. Pure.

    ``{"state", "words", "finished", "ended", "items": [{id, label,
    finished, ended, usage, account, provider, model}]}``:

    * an attempt FINISHED its work when its state is "done" (it ended on its
      own words — never a stop, a limit, a step limit, a failure, a cut-off);
    * ``state`` :data:`READ_NEEDS_YOU` when at least one finished — "Needs
      you: choose one" with how many finished and how many did not;
      :data:`READ_FAILED` when none did, with what happened to each;
    * each item's ``usage`` is the attempt's own receipt (tokens, the cost
      when known, a subscription's list-price flag), on the model and
      account that SERVED it."""
    card = saved_card(raw)
    if card is None:
        return None
    items: list[dict[str, Any]] = []
    for it in card["items"]:
        usage = it.get("usage") if isinstance(it.get("usage"), dict) else {}
        items.append({
            "id": str(it.get("id") or ""),
            "label": str(it.get("label") or it.get("model") or it.get("provider") or "a model"),
            "finished": it.get("state") == "done",
            # Next leaps 23-e: a tool attempt whose card was declined at night.
            "needs_you": it.get("why") == "needs_you",
            "ended": _item_ended(it),
            "usage": dict(usage),
            "account": str(it.get("account_name") or ""),
            "provider": str(it.get("served_provider") or it.get("provider") or ""),
            "model": str(it.get("served_model") or it.get("model") or ""),
        })
    done = sum(1 for i in items if i["finished"])
    needs = sum(1 for i in items if i["needs_you"])
    total = len(items)
    rest = total - done
    tried = f"It was tried on {total} model{'s' if total != 1 else ''}"
    if card.get("council") is True:
        # Next leaps 23-e (D-23.1): a council's attempts are tools and models.
        tried = f"The council made {total} attempt{'s' if total != 1 else ''}"
    if needs:
        # Next leaps 23-e: a tool's card declined at night — the task needs
        # the user (choose one, or finish what it skipped), never "failed"
        # and never "done".
        did_not = rest - needs
        parts = ([f"{done} finished"] if done else []) + [f"{needs} {'needs' if needs == 1 else 'need'} you"] + \
            ([f"{did_not} did not finish"] if did_not else [])
        said = (f"{tried}: " + ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1] +
                ". Open the session to see what each asked for and keep the one you want.")
        state = READ_NEEDS_YOU
    elif done:
        if rest:
            said = (f"{tried}: {done} finished and {rest} did not. Choose one: open the session "
                    "and keep the one you want.")
        else:
            said = (f"{tried} and {'it' if total == 1 else 'all ' + str(total)} finished. Choose one: "
                    "open the session and keep the one you want.")
        state = READ_NEEDS_YOU
    else:
        each = "; ".join(f"{i['label']}: {i['ended'].rstrip('.')}" for i in items)
        said = f"{tried} and none finished ({each})."
        state = READ_FAILED
    suggestion = card.get("suggestion") if isinstance(card.get("suggestion"), dict) else None
    if state == READ_NEEDS_YOU and suggestion is not None and str(suggestion.get("words") or "").strip():
        # Next leaps 23-e: the council's own suggestion (Iron Jarvis's words,
        # from the card's record) reaches the morning's row and its notice.
        said = f"{said} {str(suggestion['words']).strip()}"
    return {"state": state, "words": said, "finished": done, "ended": rest, "items": items}


# --------------------------------------------------------------------------- #
# Keep
# --------------------------------------------------------------------------- #


def _keep_message(card: dict[str, Any], item: dict[str, Any]) -> str:
    title = _short(str(card.get("task") or "Work from an attempt").split("\n", 1)[0], 72) or "Work from an attempt"
    pair = "/".join(p for p in (item.get("provider"), item.get("model")) if p)
    return (
        f"{title}\n\nKept from the attempt on {item.get('label')} ({pair}), one of "
        f"{len(card.get('items') or [])} tried in Iron Jarvis."
    )


def keep(platform: Any, thread_id: str, turn_id: str, attempt_id: str, *,
         before_trash: Any = None, hosted_held: bool = False, folder_lock: Any = None) -> dict[str, Any]:
    """KEEP ONE ATTEMPT (a person's press). BLOCKING (git); the route runs it
    off the loop under the session's git lock, refused while the session runs.

    1. The attempt's work is committed on ITS branch (``branches.commit``,
       the Commit button's own call) when anything is not committed yet.
    2. A session on its own branch: that branch is MERGED into the session's
       branch (``branches.merge`` — a conflict, a session worktree with
       changes not committed, nothing to merge: refused in words, NOTHING
       moved). A session that worked in its folder directly MOVES onto the
       kept branch (``sessions.adopt_branch``); the main checkout is never
       touched either way.
    3. Only then the attempts' folders move to the trash (the kept one's too
       once it is merged — its work is on the session's branch now); every
       branch stays. A folder in use is left where it is and said.
    4. The card on the reply line says what was kept."""
    from . import branches as B
    from . import sessions as S

    row = S.get_row(platform.engine, thread_id)
    if row is None:
        raise AttemptsRefused("no such coding session", 404)
    if getattr(row, "archived_at", None) is not None:
        raise AttemptsRefused("This session is archived. Bring it back before you keep an attempt.", 409)
    line = next(
        (m for m in reversed(S._messages(row))  # noqa: SLF001
         if m.get("role") == "assistant" and m.get("turnId") == turn_id),
        None,
    )
    card = saved_card(line.get(LINE_KEY)) if isinstance(line, dict) else None
    if card is None:
        raise AttemptsRefused(KEEP_NONE, 404)
    item = next((i for i in card["items"] if i.get("id") == attempt_id), None)
    if item is None:
        raise AttemptsRefused(KEEP_UNKNOWN, 404)
    if card.get("from_session"):
        raise AttemptsRefused(KEEP_COPIED, 409)
    if card.get("kept"):
        kept = next((i for i in card["items"] if i.get("id") == card["kept"]), {})
        raise AttemptsRefused(f"You already kept the attempt on {kept.get('label') or card['kept']}.", 409)
    if any(i.get("state") not in FINAL_STATES for i in card["items"]):
        raise AttemptsRefused(KEEP_RUNNING, 409)
    # Next leaps 23-c: a council asked from a Build › Code session lands in
    # THAT session's folder — never while its tool's reply works there.
    from .council_hosts import keep_refusal, lands_in_folder

    busy = keep_refusal(platform, row, held=hosted_held)
    if busy:
        raise AttemptsRefused(busy, 409)
    if card.get("plain"):
        # Next leaps 23-d: the attempts worked on plain copies of a folder
        # that is not a repository.
        return _keep_plain(platform, row, thread_id, turn_id, line, card, item, before_trash=before_trash,
                           folder_lock=folder_lock)
    facts = B.clean_git_record(item.get("git"))
    if facts is None:
        raise AttemptsRefused(KEEP_NO_BRANCH, 409)
    wt = Path(facts["worktree"])
    if not wt.is_dir() or not B.looks_like_worktree(facts):
        raise AttemptsRefused(KEEP_GONE, 409)
    label = str(item.get("label") or attempt_id)
    adopt = card.get("adopt") is True
    # Next leaps 23-c: the host of a Build › Code session that works in its
    # folder directly never MOVES onto the kept branch (the Build › Code
    # session would not follow it): the result lands in the folder as
    # changes not committed instead (``start_point``'s ``in_folder``).
    in_folder = card.get("in_folder") is True
    session_facts = S.git_of(row)
    if (adopt or in_folder) and session_facts is not None:
        raise AttemptsRefused(KEEP_MOVED, 409)
    if in_folder and not lands_in_folder(row):
        raise AttemptsRefused(KEEP_SESSION_GONE, 409)
    if not adopt and not in_folder and (session_facts is None or session_facts.get("removed_at")):
        raise AttemptsRefused(KEEP_SESSION_GONE, 409)
    if not adopt and session_facts is not None and session_facts.get("branch") != facts.get("base"):
        # A session BRANCHED from this one carries the card in its transcript.
        raise AttemptsRefused(KEEP_OTHER_BRANCH.format(
            base=facts.get("base") or "another branch", branch=session_facts.get("branch") or "its own branch",
        ), 409)
    out: dict[str, Any] = {"kept": attempt_id}
    before = B._ref_sha(wt, "HEAD")  # noqa: SLF001
    made = ""
    carried = card.get("carried") is True
    try:
        if B._porcelain(wt):  # noqa: SLF001
            got = B.commit(facts, _keep_message(card, item))
            made = B._ref_sha(wt, "HEAD")  # noqa: SLF001
            out["commit"] = str(got.get("sha", ""))
        if in_folder:
            # Next leaps 23-c: into the Build › Code session's folder (its
            # repository's root), as changes NOT COMMITTED, only while it
            # still holds exactly what the attempts started from.
            start_tree = _tree_of(wt, str(card.get("base_commit") or ""))
            kept_tree = _tree_of(wt, "HEAD")
            if not start_tree or not kept_tree:
                raise AttemptsRefused(KEEP_NO_BRANCH, 409)
            if start_tree == kept_tree:
                raise AttemptsRefused(f"Nothing to keep: the attempt on {label} made no changes.", 409)
            info = B.inspect_folder(S.folder_of(row)) if S.folder_of(row) else {}
            root = Path(str(info.get("root") or ""))
            if not info.get("repo") or not root.is_dir():
                raise AttemptsRefused(KEEP_SESSION_GONE, 409)
            land(root, start_tree, kept_tree)
            out["landed"] = True
        elif carried and not adopt:
            # Review (v1.397.0): the attempts started from the session's work
            # NOT COMMITTED yet. Its branch cannot take a merge over that
            # work, and committing the session's own work is the user's call:
            # the kept result goes into the session's folder as changes not
            # committed yet — only while the folder still holds exactly what
            # the attempts started from (nothing of later work is lost).
            start_tree = _tree_of(wt, str(card.get("base_commit") or ""))
            kept_tree = _tree_of(wt, "HEAD")
            if not start_tree or not kept_tree:
                raise AttemptsRefused(KEEP_NO_BRANCH, 409)
            if start_tree == kept_tree:
                raise AttemptsRefused(f"Nothing to keep: the attempt on {label} made no changes.", 409)
            session_wt = Path(str((session_facts or {}).get("worktree") or ""))
            if not session_wt.is_dir():
                raise AttemptsRefused(KEEP_SESSION_GONE, 409)
            land(session_wt, start_tree, kept_tree)
            out["landed"] = True
        elif adopt:
            was = S.folder_of(row)
            if not S.adopt_branch(platform.engine, thread_id, facts, str(item.get("folder") or facts["worktree"]),
                                  was_folder=was):
                raise AttemptsRefused(KEEP_MOVED, 409)
            out["adopted"] = facts.get("branch", "")
        else:
            # Review (v1.397.0): the attempts started from a CLEAN session,
            # and the session has changes not committed since — a merge over
            # them is refused; said in the session's words (branches.merge
            # names "your checkout of <branch>", the session's own worktree).
            session_wt = Path(str((session_facts or {}).get("worktree") or ""))
            if session_wt.is_dir() and B._porcelain(session_wt, untracked=False):  # noqa: SLF001
                raise AttemptsRefused(KEEP_SESSION_DIRTY, 409)
            try:
                merged = B.merge(facts)
            except B.GitRefused as exc:
                if str(exc) == B.NOTHING_TO_MERGE.format(base=facts.get("base", "")):
                    raise AttemptsRefused(
                        f"Nothing to keep: the attempt on {label} made no changes.", 409,
                    ) from None
                raise
            out["merged_into"] = merged.get("into", "")
            out["merge_commit"] = merged.get("commit", "")
    except (B.GitRefused, AttemptsRefused) as exc:
        # NOTHING MOVES on a refusal: the commit Iron Jarvis made a moment ago
        # on the attempt's OWN branch is taken back (its work is uncommitted
        # in its folder again, exactly as before the press) — only while the
        # branch still points at that commit.
        if made and before and B._ref_sha(wt, "HEAD") == made:  # noqa: SLF001
            with contextlib.suppress(Exception):
                B._g(["reset", "-q", "--mixed", before], wt)  # noqa: SLF001
        if isinstance(exc, AttemptsRefused):
            raise
        raise AttemptsRefused(str(exc), exc.status) from None
    # The folders to the trash — the kept one's too once its work is merged
    # (a session that MOVED onto the kept branch works in that folder now).
    home = getattr(getattr(platform, "config", None), "home", None)
    notes: list[str] = []
    if before_trash is not None:
        # Next leaps 23-a: a council's tool sessions in those folders are
        # archived first (their tool's process stops, so the folder can move).
        from .council import not_archived_notes

        with contextlib.suppress(Exception):
            left = before_trash([str(it.get("session")) for it in card["items"] if it.get("session")
                                 and not (it.get("id") == attempt_id and adopt)])
            notes.extend(not_archived_notes(card["items"], left))
    for it in card["items"]:
        if it.get("id") == attempt_id and adopt:
            continue
        f = B.clean_git_record(it.get("git"))
        if f is None or not Path(f["worktree"]).exists():
            continue
        try:
            moved = B.remove_worktree(home, f)
            it["trashed"] = True
            if moved.get("trash"):
                it["trash"] = str(moved["trash"])
        except B.GitRefused as exc:
            notes.append(f"The folder of the attempt on {it.get('label')} stayed at {f['worktree']}: {exc}")
    for it in card["items"]:
        if it.get("id") == attempt_id:
            it["kept"] = True
    card["kept"] = attempt_id
    from ..core.ids import utcnow

    card["kept_at"] = utcnow().isoformat()
    if out.get("merged_into"):
        card["merged_into"] = out["merged_into"]
        card["merge_commit"] = str(out.get("merge_commit") or "")
    if out.get("landed"):
        card["landed"] = True
    left_out = _saved_left_out(card.get("left_out"))
    if adopt and carried:
        # The folder's own changes not committed stay in the folder (it is
        # never touched); the session's branch has them too now.
        notes.append(
            f"The changes not committed in {S.folder_of(row) or 'your folder'} are still there as well; "
            + ("this session's branch has them too, except the files not carried into the attempts."
               if left_out else "this session's branch has them too.")
        )
    if adopt and left_out:
        # Third plan G13: the session works in the kept attempt's folder now,
        # and the files the screen kept out are not there (only in the
        # folder it left, untouched).
        names = ", ".join(x["path"] for x in left_out)
        notes.append(
            f"Not in this session's new folder: {names}. "
            f"{'It is' if len(left_out) == 1 else 'They are'} still in {S.folder_of(row) or 'your folder'}."
        )
    if notes:
        card["keep_note"] = " ".join(notes)[:600]
    if in_folder:
        said = (f"Kept the attempt on {label}: its result is in {S.folder_of(row) or 'your folder'}, not "
                "committed yet.")
    elif adopt:
        said = (f"Kept the attempt on {label}: this session now works on its branch "
                f"{facts.get('branch')}.")
    elif out.get("landed"):
        said = (f"Kept the attempt on {label}: its result is in this session's folder, not committed "
                "yet (the attempts started from this session's work that was not committed).")
    else:
        said = f"Kept the attempt on {label}: merged into {out.get('merged_into') or facts.get('base')}."
    content = str(line.get("content") or "").rstrip()
    saved = S.amend_reply(
        platform.engine, thread_id, turn_id,
        {LINE_KEY: card, "content": (content + "\n\n" + said).strip()},
        expect=lambda cur: not (isinstance(cur.get(LINE_KEY), dict) and cur[LINE_KEY].get("kept")),
    )
    out.update({"attempts": card, "words": said})
    if notes:
        out["note"] = " ".join(notes)
    if not saved:
        out["note"] = (out.get("note", "") + " " + KEEP_SAVE_FAILED).strip()
    # Next leaps 28-a: the kept attempt is kept in the folder's coding record,
    # every other one that changed files is thrown (never fails Keep).
    from . import scoreboard as _SB

    _SB.note_attempts(platform.engine, thread_id, turn_id, card, kept_id=attempt_id,
                      manager=getattr(platform, "providers", None))
    return out


# --------------------------------------------------------------------------- #
# next leaps 23-d: Keep and Undo Keep of attempts on plain copies
# --------------------------------------------------------------------------- #

KEEP_PLAIN_MOVED = (
    "This session works somewhere else now (another folder, or a branch of its own), so the attempt was "
    "not copied into it. Nothing was changed."
)
KEEP_PLAIN_SAID = (
    "Kept the attempt on {label}: {what} in {folder}. Your replaced files are in the trash, and Undo Keep "
    "puts them back."
)
KEEP_PLAIN_LEFT = "Not copied into your folder: {names}. The attempt's copy is in the trash."
UNDO_FROM_ITS_SESSION = (
    "This council was asked from a Build › Code session: undo its Keep there. Nothing was changed."
)
UNDO_SAID = "Undid Keep of the attempt on {label}: every file it wrote or removed is back as it was."
UNDO_NOT_KEPT = "Nothing was kept from these attempts, so there is nothing to undo."
#: Review 2 of 23-d: Undo Keep while the council's own message still runs.
UNDO_RUNNING = "Undo Keep waits until every attempt has ended. Nothing was changed."
#: H-21 (23-d): Chat › Code's Undo Keep while the session answers another
#: message, or while another change of this session is under way. True in a
#: plain folder and on a PC without Git: no branch, no git action named.
UNDO_ANSWERING = (
    "This session is still answering. Wait for the reply, or stop it, before you undo Keep. Nothing was "
    "changed."
)
UNDO_BUSY = "This session is busy with another change right now. Try Undo Keep again in a moment. Nothing was changed."


def _plain_what(written: int, removed: int) -> str:
    bits = []
    if written:
        bits.append(f"{written} file{'s' if written != 1 else ''} written")
    if removed:
        bits.append(f"{removed} file{'s' if removed != 1 else ''} removed")
    return " and ".join(bits) or "no files changed"


def _locked_by(folder_lock: Any, folder: str, fn: Any) -> Any:
    """``fn()`` under ``folder_lock(folder, fn)`` (the folder's own lock,
    ``hosted/checkpoints.folder_locked``), or as it is when the caller holds
    that lock already (None)."""
    return folder_lock(folder, fn) if folder_lock is not None else fn()


def _keep_plain(platform: Any, row: Any, thread_id: str, turn_id: str, line: dict[str, Any],
                card: dict[str, Any], item: dict[str, Any], *, before_trash: Any = None,
                folder_lock: Any = None) -> dict[str, Any]:
    """KEEP of an attempt on a plain copy (next leaps 23-d): its changed, new
    and removed files go into the folder (``folder_copies.keep``: refused
    with nothing written when any of them changed in the folder since the
    copy was made; each replaced or removed file to the trash FIRST) — under
    ``folder_lock`` (the folder's lock; the Build › Code route holds it
    already). Then every attempt's copy moves to the trash. BLOCKING."""
    from . import folder_copies as FC
    from . import sessions as S
    from .council_hosts import lands_in_folder

    attempt_id = str(item.get("id") or "")
    label = str(item.get("label") or attempt_id)
    plain = FC.clean(item.get("copy"))
    if plain is None or item.get("trashed"):
        raise AttemptsRefused(KEEP_GONE, 409)
    if card.get("in_folder") and not lands_in_folder(row):
        raise AttemptsRefused(KEEP_SESSION_GONE, 409)
    if S.git_of(row) is not None or _norm_path(S.folder_of(row)) != _norm_path(plain["folder"]):
        raise AttemptsRefused(KEEP_PLAIN_MOVED, 409)
    home = getattr(getattr(platform, "config", None), "home", None)
    if not home:
        raise AttemptsRefused(FC.GONE, 409)
    try:
        got = _locked_by(folder_lock, plain["folder"], lambda: FC.keep(Path(home), plain, label))
    except FC.CopyRefused as exc:
        raise AttemptsRefused(str(exc), exc.status) from None
    notes: list[str] = []
    if before_trash is not None:
        # The council's tool sessions in the copies are archived first (their
        # tool's process stops, so the copies can move).
        from .council import not_archived_notes

        with contextlib.suppress(Exception):
            left = before_trash([str(it.get("session")) for it in card["items"] if it.get("session")])
            notes.extend(not_archived_notes(card["items"], left))
    notes.extend(_trash_items(home, [it for it in card["items"] if FC.clean(it.get("copy")) is not None
                                     and not it.get("trashed")]))
    left_out = _saved_left_out(got.get("left_out"))
    if left_out:
        notes.append(KEEP_PLAIN_LEFT.format(names=", ".join(f"{x['path']} ({x['why']})" for x in left_out)))
    for it in card["items"]:
        if it.get("id") == attempt_id:
            it["kept"] = True
    card["kept"] = attempt_id
    from ..core.ids import utcnow

    card["kept_at"] = utcnow().isoformat()
    card["plain_keep"] = {"record": got["record"], "record_sha": got["record_sha"], "trash": got["trash"]}
    if notes:
        card["keep_note"] = " ".join(notes)[:600]
    said = KEEP_PLAIN_SAID.format(label=label, what=_plain_what(len(got["written"]), len(got["removed"])),
                                  folder=plain["folder"])
    content = str(line.get("content") or "").rstrip()
    saved = S.amend_reply(
        platform.engine, thread_id, turn_id,
        {LINE_KEY: card, "content": (content + "\n\n" + said).strip()},
        expect=lambda cur: not (isinstance(cur.get(LINE_KEY), dict) and cur[LINE_KEY].get("kept")),
    )
    out: dict[str, Any] = {"kept": attempt_id, "attempts": card, "words": said,
                           "written": got["written"], "removed": got["removed"]}
    if notes:
        out["note"] = " ".join(notes)
    if not saved:
        out["note"] = (out.get("note", "") + " " + KEEP_SAVE_FAILED).strip()
    from . import scoreboard as _SB

    _SB.note_attempts(platform.engine, thread_id, turn_id, card, kept_id=attempt_id,
                      manager=getattr(platform, "providers", None))
    return out


def undo_keep(platform: Any, thread_id: str, turn_id: str, *, folder_lock: Any = None,
              hosted_held: bool = False) -> dict[str, Any]:
    """UNDO KEEP (next leaps 23-d, a person's press) of a council on plain
    copies: every file Keep wrote or removed goes back from the copies Keep
    put in the trash, only while each is still exactly as Keep left it
    (``folder_copies.undo``; else refused, nothing changed), under
    ``folder_lock``. A council HOST's card is undone only through its Build ›
    Code session's own route (``hosted_held``). BLOCKING; the routes run it
    off the loop under the session's git lock."""
    from . import folder_copies as FC
    from . import sessions as S
    from .council_hosts import host_of, keep_refusal

    row = S.get_row(platform.engine, thread_id)
    if row is None:
        raise AttemptsRefused("no such coding session", 404)
    if host_of(row) is not None and not hosted_held:
        raise AttemptsRefused(UNDO_FROM_ITS_SESSION, 409)
    line = next(
        (m for m in reversed(S._messages(row))  # noqa: SLF001
         if m.get("role") == "assistant" and m.get("turnId") == turn_id),
        None,
    )
    card = saved_card(line.get(LINE_KEY)) if isinstance(line, dict) else None
    if card is None:
        raise AttemptsRefused(KEEP_NONE, 404)
    if card.get("from_session"):
        raise AttemptsRefused(KEEP_COPIED, 409)
    if card.get("undone_at"):
        raise AttemptsRefused(FC.UNDO_DONE_ALREADY, 409)
    kept_id = str(card.get("kept") or "")
    item = next((i for i in card["items"] if i.get("id") == kept_id), None)
    if not kept_id or item is None:
        raise AttemptsRefused(UNDO_NOT_KEPT, 409)
    kept = FC.clean_keep(card.get("plain_keep")) if card.get("plain") else None
    plain = FC.clean(item.get("copy"))
    if kept is None or plain is None:
        raise AttemptsRefused(FC.UNDO_NONE, 409)
    busy = keep_refusal(platform, row, held=hosted_held)
    if busy:
        raise AttemptsRefused(busy, 409)
    home = getattr(getattr(platform, "config", None), "home", None)
    if not home:
        raise AttemptsRefused(FC.UNDO_NONE, 409)
    try:
        got = _locked_by(folder_lock, plain["folder"], lambda: FC.undo(Path(home), kept, plain["folder"]))
    except FC.CopyRefused as exc:
        raise AttemptsRefused(str(exc), exc.status) from None
    from ..core.ids import utcnow

    card["undone_at"] = utcnow().isoformat()
    label = str(item.get("label") or kept_id)
    said = UNDO_SAID.format(label=label)
    content = str(line.get("content") or "").rstrip()
    saved = S.amend_reply(
        platform.engine, thread_id, turn_id,
        {LINE_KEY: card, "content": (content + "\n\n" + said).strip()},
        expect=lambda cur: not (isinstance(cur.get(LINE_KEY), dict) and cur[LINE_KEY].get("undone_at")),
    )
    out: dict[str, Any] = {"undone": kept_id, "attempts": card, "words": said, "restored": got["restored"]}
    if not saved:
        out["note"] = KEEP_SAVE_FAILED.replace("The attempt was kept", "Keep was undone")
    return out


# --------------------------------------------------------------------------- #
# the attempts' folders: a branched copy, Discard all, a deleted session, a
# rewind (review, v1.397.0)
# --------------------------------------------------------------------------- #


def copied_lines(lines: list[dict[str, Any]], origin: str) -> list[dict[str, Any]]:
    """A session BRANCHED from ``origin`` gets its conversation — and the
    attempts cards in it point at ``origin``'s folders. Each copied card
    names where it came from (``from_session``) and keeps no attempt's git
    facts, so the copy can never Keep, discard or delete them (a branched
    session that works in its folder directly ADOPTED the origin's attempt
    branch: two sessions in one worktree). Pure."""
    out: list[dict[str, Any]] = []
    for m in lines or []:
        card = m.get(LINE_KEY) if isinstance(m, dict) else None
        if not isinstance(card, dict):
            out.append(m)
            continue
        copy = saved_card(card)
        if copy is None:
            out.append({k: v for k, v in m.items() if k != LINE_KEY})
            continue
        copy["from_session"] = copy.get("from_session") or str(origin or "")[:80]
        for it in copy["items"]:
            it.pop("git", None)
            it.pop("folder", None)
            # Next leaps 23-d: nor an attempt's plain copy.
            it.pop("copy", None)
        # Next leaps 23-d: nor what Keep copied into the folder (Undo is the
        # origin session's).
        copy.pop("plain_keep", None)
        out.append({**m, LINE_KEY: copy})
    return out


def _session_worktree(row: Any) -> str:
    from . import sessions as S

    facts = S.git_of(row)
    return str((facts or {}).get("worktree") or "")


def live_items(card: dict[str, Any], row: Any) -> list[dict[str, Any]]:
    """The items of ``card`` whose folder is still beside the repository —
    not in the trash, not the folder the session itself works in now (a
    session that ADOPTED a kept attempt), never a copied card's. BLOCKING
    (a stat per folder)."""
    from . import branches as B

    if card.get("from_session"):
        return []
    own = _norm_path(_session_worktree(row))
    out = []
    from . import folder_copies as FC

    for it in card.get("items") or []:
        plain = FC.clean(it.get("copy"))
        if plain is not None:
            # Next leaps 23-d: an attempt's plain copy, still beside the work.
            if not it.get("trashed") and FC.is_live(plain):
                out.append(it)
            continue
        facts = B.clean_git_record(it.get("git"))
        if facts is None or it.get("trashed"):
            continue
        wt = Path(facts["worktree"])
        if own and _norm_path(str(wt)) == own:
            continue
        if wt.exists():
            out.append(it)
    return out


def _norm_path(path: str) -> str:
    import os

    try:
        return os.path.normcase(os.path.normpath(path)) if path else ""
    except (TypeError, ValueError):
        return str(path or "")


def _trash_items(home: Any, items: list[dict[str, Any]]) -> list[str]:
    """Move each item's folder to the trash (``branches.remove_worktree``:
    the branch stays); mark the moved ones; return a sentence per folder
    that stayed. BLOCKING."""
    from . import branches as B

    from . import folder_copies as FC

    notes: list[str] = []
    for it in items:
        plain = FC.clean(it.get("copy"))
        if plain is not None:
            # Next leaps 23-d: a plain copy moves to the trash too.
            try:
                if not home:
                    raise FC.CopyRefused("Iron Jarvis's own folder is not known")
                where = FC.trash_copy(Path(home), plain)
                it["trashed"] = True
                if where:
                    it["trash"] = where
            except FC.CopyRefused as exc:
                notes.append(f"The copy of the attempt on {it.get('label')} stayed at {plain['copy']}: {exc}")
            continue
        f = B.clean_git_record(it.get("git"))
        if f is None:
            continue
        try:
            moved = B.remove_worktree(home, f)
            it["trashed"] = True
            if moved.get("trash"):
                it["trash"] = str(moved["trash"])
        except B.GitRefused as exc:
            notes.append(f"The folder of the attempt on {it.get('label')} stayed at {f['worktree']}: {exc}")
    return notes


def discard(platform: Any, thread_id: str, turn_id: str, *, before_trash: Any = None,
            hosted_held: bool = False) -> dict[str, Any]:
    """DISCARD ALL (a person's press): every attempt's folder of that message
    goes to the trash; every BRANCH stays (its commits kept until the user
    deletes it). The card says so. Refused for a copied card, and when
    nothing is left to discard. BLOCKING (git); the route runs it off the
    loop under the session's git lock, refused while the session runs.

    Next leaps 23-c (review 7): a council HOST's card is discarded ONLY
    through its Build › Code session's own route (``hosted_held``), which
    waits while that session is being rewound; Chat › Code's door on the
    host is refused (``council_hosts.DISCARD_FROM_ITS_SESSION``), as its
    Keep is."""
    from . import sessions as S
    from .council_hosts import DISCARD_FROM_ITS_SESSION, host_of

    row = S.get_row(platform.engine, thread_id)
    if row is None:
        raise AttemptsRefused("no such coding session", 404)
    if host_of(row) is not None and not hosted_held:
        raise AttemptsRefused(DISCARD_FROM_ITS_SESSION, 409)
    line = next(
        (m for m in reversed(S._messages(row))  # noqa: SLF001
         if m.get("role") == "assistant" and m.get("turnId") == turn_id),
        None,
    )
    card = saved_card(line.get(LINE_KEY)) if isinstance(line, dict) else None
    if card is None:
        raise AttemptsRefused(KEEP_NONE, 404)
    if card.get("from_session"):
        raise AttemptsRefused(KEEP_COPIED, 409)
    items = live_items(card, row)
    if not items:
        raise AttemptsRefused(DISCARD_KEPT if card.get("kept") else DISCARD_NONE, 409)
    home = getattr(getattr(platform, "config", None), "home", None)
    open_notes: list[str] = []
    if before_trash is not None:
        # Next leaps 23-a: Discard all also archives a council's tool
        # sessions (first: their tool's process stops, so the folder moves).
        # One that could not be closed stays open, said on the answer.
        from .council import not_archived_notes

        with contextlib.suppress(Exception):
            left = before_trash([str(it.get("session")) for it in items if it.get("session")])
            open_notes = not_archived_notes(items, left)
    notes = open_notes + _trash_items(home, items)
    from ..core.ids import utcnow

    moved = [it for it in items if it.get("trashed")]
    if moved:
        card["discarded_at"] = utcnow().isoformat()
    if notes:
        card["keep_note"] = " ".join(notes)[:600]
    names = _names(str(it.get("label") or it.get("id")) for it in moved)
    if card.get("plain"):
        # Next leaps 23-d: plain copies have no branches.
        said = f"Discarded the attempts on {names}: their copies are in the trash." if moved else ""
    else:
        said = (f"Discarded the attempts on {names}: their folders are in the trash, and their branches stay."
                if moved else "")
    content = str(line.get("content") or "").rstrip()
    saved = S.amend_reply(
        platform.engine, thread_id, turn_id,
        {LINE_KEY: card, **({"content": (content + "\n\n" + said).strip()} if said else {})},
    )
    out: dict[str, Any] = {"discarded": [it.get("id") for it in moved], "attempts": card, "words": said}
    if notes:
        out["note"] = " ".join(notes)
    if not saved:
        out["note"] = (out.get("note", "") + " The card could not be updated. Reload the session.").strip()
    if moved and not card.get("kept"):
        # Next leaps 28-a: the attempts let go are thrown in the folder's
        # coding record (never fails Discard all).
        from . import scoreboard as _SB

        _SB.note_attempts(platform.engine, thread_id, turn_id, card,
                          dropped=[str(it.get("id")) for it in moved],
                          manager=getattr(platform, "providers", None))
    return out


def discard_for_delete(platform: Any, row: Any) -> str:
    """DELETING a session takes its attempts' folders with it to the trash
    (their branches stay — the session's own worktree's rule, v1.375.0). ""
    when every one moved (or there were none); else the sentence naming the
    folder that stayed (the delete is then refused, nothing deleted; what
    moved is said on its card). BLOCKING (git)."""
    from . import sessions as S

    home = getattr(getattr(platform, "config", None), "home", None)
    notes: list[str] = []
    for m in S._messages(row):  # noqa: SLF001
        if m.get("role") != "assistant" or not isinstance(m.get(LINE_KEY), dict):
            continue
        card = saved_card(m.get(LINE_KEY))
        if card is None:
            continue
        items = live_items(card, row)
        if not items:
            continue
        left = _trash_items(home, items)
        notes.extend(left)
        if any(it.get("trashed") for it in items):
            S.amend_reply(platform.engine, row.id, str(m.get("turnId") or ""), {LINE_KEY: card})
    return " ".join(notes)


def rewind_facts(messages: list[dict[str, Any]], turns: list[str], row: Any) -> "tuple[list[dict[str, Any]], str]":
    """What a rewind over ``turns`` means for their attempts: a PROBLEM (the
    rewind is refused, nothing touched) for attempts whose folders are still
    beside the repository — the card that holds Keep and Discard all would be
    cut away and the folders left with nothing that knows them — and a NOTE
    for a kept attempt (its work stays in the session: a rewind does not take
    back what Keep brought in). BLOCKING (a stat per folder); never raises."""
    problems: list[dict[str, Any]] = []
    notes: list[str] = []
    try:
        cut = set(turns or [])
        for m in messages or []:
            if m.get("role") != "assistant" or m.get("turnId") not in cut:
                continue
            card = saved_card(m.get(LINE_KEY))
            if card is None or card.get("from_session"):
                continue
            live = live_items(card, row)
            if live:
                names = _names(str(it.get("label") or it.get("id")) for it in live)
                problems.append({"reason": (
                    f"the attempts on {names} are still in their folders: keep one or press Discard all on "
                    "their card first"
                )})
            if card.get("kept"):
                kept = next((i for i in card["items"] if i.get("id") == card["kept"]), {})
                notes.append(
                    f"The attempt you kept on {kept.get('label') or card['kept']} stays in this session: a "
                    "rewind does not take back what Keep brought in."
                )
    except Exception:  # noqa: BLE001 — the rewind's own checks still run
        log.debug("reading a rewind's attempts failed", exc_info=True)
    return problems, " ".join(notes)


__all__ = [
    "Attempt", "AttemptsRefused", "EVENT", "EXCLUDED_TOOLS", "FINAL_STATES", "LINE_KEY",
    "MAX_ATTEMPTS", "Menu", "NEEDS_GIT", "NEEDS_GIT_NO_GIT", "NO_GIT_HERE", "NEEDS_GIT_PLAIN", "Plan", "Request", "StartPoint", "Target", "TOO_MANY",
    "attempt_sid", "card_from_frames", "card_of", "ceiling_for", "changed_files", "check_target", "keep",
    "make_worktrees", "parse_request", "resolve", "run_attempts", "running_for", "saved_card",
    "start_point", "summary_words", "thread_of_attempt",
    "NOT_STARTED", "READ_FAILED", "READ_NEEDS_YOU", "card_reading", "not_started", "pick_refusal_words",
]
