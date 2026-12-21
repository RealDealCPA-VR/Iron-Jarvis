"""START CODING WORK FROM YOUR PHONE (next leaps idea 12, phase 12-a; master
plan R2.5; decisions D-12.1 and D-12.2; the night shift plan's decision 5 of
2026-10-26).

"in the website folder, fix the broken contact form" (or ``/code website: fix
the broken contact form``) gets ONE card on the phone: what will happen, what
it uses ("Uses your Claude plan (42% of this 5-hour window used)"), and Start
or Not now. Start queues a night task that starts NOW (D-12.1: inside the
night shift's own limits — how many at once, one per folder, its time limit,
the pay-per-use limit, Emergency stop), on a new branch of its own, under the
night's rules (full trust inside its branch, everything else asks and is
declined after the wait); it is committed to that branch and never pushed or
merged (D-12.2). The phone hears "Started on branch …" when it starts and ONE
ending, read from the task's record, never the model's words.

This module is the ONE door both ways in — the ``/code`` command and the
phone chat's ``code_start`` tool (``settings/records_build.CodeStartTool``):

* :func:`find_folder` — only folders the user has USED in Iron Jarvis (coding
  sessions' folders and their display names, project roots, earlier night
  tasks), matched on the display name or the folder's own name, ignoring
  case. A full path is taken only when it is one of those folders. None: the
  words name the first eight; more than one: a numbered pick.
* :func:`propose` — every check the night task's add and start would run,
  BEFORE asking (a card is never offered for work that would then be
  refused); registers the ``code_start`` prompt on the ASKING sender's chat.
* :func:`start_from_card` — on Start: the same checks again, then ONE task
  (``night.add_task(start_now=True, asked_from="comm:<channel>",
  report_json=...)``) with exactly the words the card showed.
* :func:`ending_words` / :func:`started_words` — from the record;
  :func:`deliver` sends them to the chat in ``report_json`` (the bus handler
  ``daemon/app`` registers for ``build.phone_code``).

THE ASKING SENDER is set only by the phone door (``comm/inbound``), after its
allowlist, its proof and the private-chat guard (:func:`set_asking`): the
chat tool reads it, so a tool call from anywhere else (the PC's chat, an
agent run) asks nothing and starts nothing. The tool writes no task — only
the person's own Start does — which is why it is not on the low-trust list
while ``night_task_add`` stays there.

FOLLOW IT AND CARRY ON (next leaps 12-b, master plan R4.5):

* :func:`list_mine` — what THIS sender started from the phone today (or is
  still going), one numbered row per piece of work: its first task and every
  carry-on in the same session (:class:`Work`). ``/code`` and the phone
  chat's ``code_list`` say it (:func:`list_words`, read from the records,
  masked as the night summary's phone line) and keep its numbers for the
  sender for :data:`LIST_TTL_S` (:func:`remember`): "stop 1" and
  ``/code 1: …`` mean the row that list showed, never a row that moved.
* :func:`stop_listed` — "stop 1" (the sender's own words, never a model's
  call) stops it through the Tonight list's own Cancel
  (``routes/night.cancel_night_task``).
* :func:`carry_on` — "also add a test for it" (the phone chat's
  ``code_carry_on``) or ``/code 1: add a test for it``: every check the
  carry-on's start would run, BEFORE the card "Carry on in the same
  session?" (Carry on, Not now). Only the sender's Carry on queues it
  (:func:`carry_on_from_card`): a night task that CARRIES ON that session
  (``continue_thread``), started now inside the night shift's limits, its
  turn the phone's (``N.BY_PHONE``) under the night posture and the night
  wait for that turn only, committed to the same branch when it ends.

Everything that reads or writes the database is BLOCKING unless it is
``async``; nothing here raises into a phone message.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

#: Prompt kinds and the card's two answers, in order (Reply 1 / Reply 2; the
#: buttons): the SAME values as ``comm/prompts``' (``CODE_START_KIND``,
#: ``CODE_FOLDER_KIND``, ``CODE_START_OPTIONS``; pinned equal by
#: ``tests/test_leap12a_code_start_card.py``). Not imported from there at
#: load: ``harness`` must not join ``comm``'s import group (docs/DEPENDENCIES.md).
CODE_START_KIND = "code_start"
CODE_FOLDER_KIND = "code_folder"
START_OPTIONS = ["Start", "Not now"]
START, NOT_NOW = START_OPTIONS
#: 12-b: "Carry on in the same session?" (``comm/prompts.CODE_CARRY_ON_KIND``,
#: ``CODE_CARRY_ON_OPTIONS``; pinned equal by ``tests/test_leap12b_carry_on.py``).
CODE_CARRY_ON_KIND = "code_carry_on"
CARRY_ON_OPTIONS = ["Carry on", "Not now"]
CARRY_ON = CARRY_ON_OPTIONS[0]
#: The two cards whose answer starts work: a new one closes an open one of
#: either kind (one card to answer).
ANSWER_KINDS = (CODE_START_KIND, CODE_CARRY_ON_KIND)

WHEN_NOW = "now"
WHEN_TONIGHT = "tonight"

#: ``NightTaskRecord.asked_from`` of a task started from the phone.
ASKED_FROM_PREFIX = "comm:"
#: How many of the user's folders a refusal names.
SHOWN_FOLDERS = 8
#: How long a card (or a folder pick) waits for its answer.
CARD_TTL_S = 3600.0
#: The longest request a phone may start (a night task's own limit is far
#: larger; a page of instructions belongs on the PC).
MAX_PHONE_WORDS = 4000

#: The bus event that carries a phone task's start and ending to the phone:
#: ``{task_id, step: "started" | "ended"}`` — never the words (the handler
#: reads them from the record).
from ..core.events import EventType as _EventType  # noqa: E402

EVENT = _EventType.BUILD_PHONE_CODE
STEP_STARTED = "started"
STEP_ENDED = "ended"

NO_WORDS = "Say what the coding work should do, for example: /code website: fix the broken contact form."
TOO_LONG = (
    f"That request is longer than the phone can start ({MAX_PHONE_WORDS:,} characters). "
    "Queue it on the PC in Coding sessions › Tonight instead."
)
NO_FOLDERS = (
    "I only start coding work in folders you have used in Iron Jarvis, and there are none yet. "
    "Open a folder in Build › Code on the PC first."
)
USAGE = (
    "Send /code <folder>: <what to do>, for example /code website: fix the broken contact form. "
    "Add tonight after the folder to queue it for tonight instead."
)
NOT_ON_PHONE = (
    "Coding work is started this way only from your phone. On this PC, open Build › Code, or queue it "
    "for tonight in Coding sessions › Tonight."
)
LOCAL_ONLY_WORDS = (
    "This chat is Local only, so coding work started from it runs only on a model on this PC or your own "
    "network, and {model} is not one. Pick a local default model in Settings, or ask from a chat that is "
    "not Local only."
)
NOTHING_STARTED = "→ OK, nothing was started."
CARD_GONE = "That question is no longer open, so nothing was started. Ask again to start it."


# --------------------------------------------------------------------------- #
# the asking sender (set only by the phone door)
# --------------------------------------------------------------------------- #


@dataclass
class Asking:
    """Who asked, as the phone door proved it: the destination's name, the
    sender, their phone chat on the PC, where a reply goes, whether that chat
    is Local only, and the prompt store. ``cards`` collects what the chat
    tool asked during the turn; the door sends them after the reply."""

    channel: str
    sender_id: str
    thread_id: str = ""
    reply_to: str = ""
    local_only: bool = False
    store: Any = None
    cards: list[dict[str, Any]] = field(default_factory=list)
    #: H-30: the paired computer whose words the last reply carries (its
    #: refusal, its wait), so the door keeps that line as its; "" for this
    #: computer's own words.
    said_by: str = ""


_ASKING: "contextvars.ContextVar[Asking | None]" = contextvars.ContextVar("ij_phone_code_asking", default=None)


def asking() -> "Asking | None":
    return _ASKING.get()


def set_asking(who: "Asking | None") -> Any:
    return _ASKING.set(who)


def reset_asking(token: Any) -> None:
    try:
        _ASKING.reset(token)
    except Exception:  # noqa: BLE001 — another context's token
        _ASKING.set(None)


def door_open() -> bool:
    """Is this turn the phone's own chat turn (the phone surface AND a sender
    the phone door proved)? What arms ``code_start``. Never raises."""
    try:
        from ..providers.failure_words import SURFACE_PHONE, current_surface

        return current_surface() == SURFACE_PHONE and asking() is not None
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# the folders you have used
# --------------------------------------------------------------------------- #


def _base(path: str) -> str:
    text = str(path or "").replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1] or text


def where_words(path: str) -> str:
    """The last two parts of a folder ("code/website"): enough to tell two
    folders of one name apart, without the whole path."""
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p and not p.endswith(":")]
    return "/".join(parts[-2:]) if parts else str(path or "")


def _ts(value: Any) -> float:
    """UTC epoch seconds for recency sorting (naive datetimes treated as UTC)."""
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    dt = _instant(value)
    return dt.timestamp() if dt is not None else 0.0


def used_folders(engine: Any) -> list[dict[str, str]]:
    """The folders the user has used in Iron Jarvis, newest use first:
    coding sessions' folders — both Chat › Code and Build › Code (the folder
    the user picked, never a branch's worktree) — earlier night tasks' folders,
    and active projects' roots. Each ``{path, name, key}`` with its ONE display
    name (``sessions.folder_names``). BLOCKING; never raises ([])."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import BUILD_SURFACE, ChatThreadRecord, Project
        from . import sessions as S
        from .branches import facts_of
        from .night import NightTaskRecord

        seen: dict[str, str] = {}

        def add(path: Any) -> None:
            text = str(path or "").strip()
            key = S.folder_key(text)
            if key and key not in seen:
                seen[key] = text

        T = ChatThreadRecord
        with session_scope(engine) as db:
            coding_entries: list[tuple[float, str]] = []
            rows = db.exec(
                select(T.setup_json, T.updated_at).where(T.surface == BUILD_SURFACE)
                .order_by(T.updated_at.desc())  # type: ignore[union-attr]
            ).all()
            for raw, updated_at in rows:
                try:
                    setup = json.loads(raw) if raw else {}
                except (TypeError, ValueError):
                    continue
                if not isinstance(setup, dict):
                    continue
                facts = facts_of(setup) or {}
                picked = str(facts.get("checkout") or setup.get("workspace_dir") or "").strip()
                if picked:
                    coding_entries.append((_ts(updated_at), picked))
            try:
                from ..hosted import session_git as SG
                from ..hosted.models import HostedSessionRecord

                H = HostedSessionRecord
                hosted_rows = db.exec(
                    select(H.folder, H.git_json, H.no_folder, H.council_of, H.updated_at)
                    .order_by(H.updated_at.desc())  # type: ignore[union-attr]
                ).all()
                for folder, git_json, no_folder, council_of, updated_at in hosted_rows:
                    if no_folder or str(council_of or "").strip():
                        continue
                    picked = SG.checkout_from(folder, git_json).strip()
                    if picked:
                        coding_entries.append((_ts(updated_at), picked))
            except Exception:  # noqa: BLE001 — minimal DBs may not have the hosted table
                log.debug("Build › Code folders could not be read", exc_info=True)
            coding_entries.sort(key=lambda item: item[0], reverse=True)
            for _stamp, path in coding_entries:
                add(path)
            for folder in db.exec(
                select(NightTaskRecord.folder).order_by(NightTaskRecord.created_at.desc())  # type: ignore[union-attr]
            ).all():
                add(folder)
            for project in db.exec(select(Project)).all():
                if (getattr(project, "status", "active") or "active") != "archived":
                    add(getattr(project, "root", ""))
        names = S.folder_names(engine, list(seen.values()))
        return [{"path": path, "name": str((names.get(key) or {}).get("name") or _base(path)), "key": key}
                for key, path in seen.items()]
    except Exception:  # noqa: BLE001 — no folders known: nothing is started
        log.warning("the folders used in Iron Jarvis could not be read", exc_info=True)
        return []


_LEAD = re.compile(r"^(?:in\s+|on\s+|at\s+)?(?:the|my|our)\s+", re.IGNORECASE)
_TAIL = re.compile(r"\s+(?:folder|repo|repository|project|codebase|directory)$", re.IGNORECASE)


def clean_folder_name(raw: Any) -> str:
    """"the website folder" → "website"; quotes and a trailing dot off."""
    text = " ".join(str(raw or "").split()).strip().strip("\"'“”‘’`").rstrip(".").strip()
    text = _LEAD.sub("", text, count=1)
    text = _TAIL.sub("", text, count=1)
    return text.strip()


def _looks_like_path(text: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", text)) or text.startswith(("/", "\\", "~"))


def find_folder(engine: Any, raw: Any) -> list[dict[str, str]]:
    """The used folders ``raw`` names: by display name or folder name,
    ignoring case; a full path only when it IS one of them. BLOCKING."""
    from . import sessions as S

    text = clean_folder_name(raw)
    if not text:
        return []
    folders = used_folders(engine)
    if _looks_like_path(text):
        if S._network_spelling(text):  # noqa: SLF001 — never resolved, never matched
            return []
        key = S.folder_key(text)
        return [f for f in folders if f["key"] == key]
    low = text.casefold()
    return [f for f in folders if f["name"].casefold() == low or _base(f["path"]).casefold() == low]


def none_words(engine: Any) -> str:
    """The refusal when no used folder matches: the first eight by name."""
    folders = used_folders(engine)
    if not folders:
        return NO_FOLDERS
    names: list[str] = []
    counts: dict[str, int] = {}
    for f in folders:
        counts[f["name"].casefold()] = counts.get(f["name"].casefold(), 0) + 1
    for f in folders[:SHOWN_FOLDERS]:
        names.append(f"{f['name']} ({where_words(f['path'])})" if counts[f["name"].casefold()] > 1 else f["name"])
    more = f", and {len(folders) - SHOWN_FOLDERS} more" if len(folders) > SHOWN_FOLDERS else ""
    return f"I only start coding work in folders you have used in Iron Jarvis. Yours: {', '.join(names)}{more}."


def usage_words(engine: Any) -> str:
    """``/code`` with nothing after it: how to use it, and the user's
    folders by name. BLOCKING."""
    folders = used_folders(engine)
    if not folders:
        return f"{USAGE} {NO_FOLDERS}"
    names = ", ".join(dict.fromkeys(f["name"] for f in folders[:SHOWN_FOLDERS]))
    return f"{USAGE} Folders you have used: {names}."


def pick_options(matches: list[dict[str, str]]) -> list[str]:
    return [f"{m['name']} ({where_words(m['path'])})" for m in matches]


def pick_words(matches: list[dict[str, str]]) -> str:
    listing = "\n".join(f"{i}. {o}" for i, o in enumerate(pick_options(matches), 1))
    return f"More than one folder is called {matches[0]['name']}. Which one?\n{listing}"


# --------------------------------------------------------------------------- #
# what it uses
# --------------------------------------------------------------------------- #

_VENDOR_WORDS = {"claude": "Claude", "codex": "Codex", "grok": "Grok"}


def _instant(value: Any) -> "datetime | None":
    """An ISO instant, aware (a naive one is taken as UTC), else None."""
    try:
        moment = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def limit_wait_words(platform: Any, resets_at: Any, when: str, *, room_wait: bool = False) -> str:
    """What work whose account is at its usage limit then does, by what
    bounds its wait (12-a review 4), as the tail of the card's "at its usage
    limit …" words. A TONIGHT task waits only while the night window is open
    (``routes/night.settle_running`` stops it with ``WAIT_WINDOW_CLOSED``), so
    a reset after the coming window closes means it stops then; a task
    started NOW waits only within its time limit (``night.wait_over``), so a
    reset past that means it stops at the limit. ``room_wait``: the card also
    says it waits for room, so when it starts is not known. Pure (the night
    clock)."""
    from . import night as N
    from .night_window import clock_words, next_start, window_end

    cfg = getattr(platform, "config", None)
    reset = _instant(resets_at) if resets_at else None
    now = N.now_local()
    if when == WHEN_TONIGHT:
        start, end = N.window_of(cfg)
        closes_at = clock_words(end)
        opens = next_start(now, start, end)
        closes = window_end(opens, start, end) if opens is not None else None
        if reset is None or opens is None or closes is None:
            return f"; if it has not reset, it waits until the night window closes at {closes_at}, then stops"
        if reset <= opens:
            return ", which is before it starts"
        if reset <= closes:
            return "; it waits for the reset"
        return f", after the night window closes at {closes_at}, so it stops when the window closes"
    minutes = N.task_minutes(cfg)
    if reset is not None and reset <= now + timedelta(minutes=minutes):
        return "; it waits for the reset"
    if reset is None or room_wait:
        return f"; it waits for the reset only up to its {minutes}-minute limit, then stops"
    return f", past its {minutes}-minute limit, so it stops at the limit"


def uses_words(platform: Any, provider: str, model: str, when: str = WHEN_NOW, *,
               room_wait: bool = False, account: str = "") -> str:
    """What the work will use, in one sentence for the card (the master
    plan's calm note: "Uses your Claude plan (42% of this window used)").
    From Iron-Proxy's CACHED usage only — never a vendor call. ``when`` /
    ``room_wait``: what bounds a wait at the account's limit
    (:func:`limit_wait_words`). ``account`` (12-b): the account a session
    that is carried on is pinned to (its setup's), read instead of the
    vendor's Default a NEW session would get. BLOCKING (this month's
    pay-per-use spend); never raises."""
    from ..agents import model_team as MT

    try:
        name = MT.model_words(platform, provider, model) if provider else "the default model"
        cost = MT.cost_type(platform, provider, model) if provider else ""
        if cost == MT.COST_PLAN:
            from . import build_accounts as BA

            vendor = BA.vendor_of(platform, provider)
            plan = f"your {_VENDOR_WORDS.get(vendor, vendor.title() or name)} plan"
            # 12-a review: the account the work REALLY runs on — the vendor's
            # Default, which a new session is pinned to whatever its status
            # (``routes/build._with_initial_account``) — never the first
            # account that could serve, whose numbers are not this work's.
            svc = MT._svc(platform)  # noqa: SLF001 — the same cached service usage_for reads
            # 12-b: a session carried on runs on the account it is pinned to.
            pinned = BA.find(svc, account) if account else None
            own = pinned if pinned is not None else (BA.default_for(svc, vendor) if vendor in BA.VENDORS else None)
            if own is not None and own.get("status") == BA.LIMIT:
                cfg = getattr(platform, "config", None)
                said = MT._reset_words(own.get("resets_at"))  # noqa: SLF001 — the planner's own clock words
                at_limit = f"at its usage limit {f'until {said}' if said else 'now'}"
                # 12-a review 3: "Carry on by itself after an account's limit"
                # OFF arms neither a wait nor a move within the group
                # (``routes/build.auto_wait``): the task ends at the limit.
                if not bool(getattr(cfg, "build_auto_resume", True)):
                    return (f"Uses {plan} ({at_limit}; it stops at the limit, because "
                            "\"Carry on by itself after an account's limit\" is off).")
                groups = getattr(cfg, "account_groups", None) or {}
                partner = (BA.takeover(svc, groups, str(own.get("id") or ""))
                           if own.get("limit_kind") in BA.MOVE_KINDS else None)
                if partner is not None:
                    return (f"Uses {plan} ({own.get('name') or 'its account'} is at its usage limit now; "
                            f"{partner.get('name') or 'another account'}, in the same group, takes over).")
                # 12-a review 4: the wait has a bound (the night window, or
                # the task's time limit), and the card says what it means.
                tail = limit_wait_words(platform, own.get("resets_at") if said else None, when,
                                        room_wait=room_wait)
                return f"Uses {plan} ({at_limit}{tail})."
            if own is not None and own.get("status") == BA.NEEDS_SIGN_IN:
                return f"Uses {plan} (its account needs to sign in again)."
            usage = MT.usage_for(platform, provider, str(own.get("id") or "")) if own is not None else None
            if not usage:
                return f"Uses {plan} (usage not known yet)."
            pct = usage.get("percent")
            if isinstance(pct, int) and not isinstance(pct, bool):
                adj = MT._window_adjective(usage.get("window_mins"))  # noqa: SLF001 — the planner's own words
                return f"Uses {plan} ({pct}% of this {adj + ' ' if adj else ''}window used)."
            return f"Uses {plan} (usage not known yet)."
        if cost == MT.COST_FREE:
            place = MT.PLACE_WORDS.get(MT.place_of(platform, provider, model), "this PC")
            return f"Uses {name} on {place}, at no cost."
        if cost == MT.COST_PAY:
            from ..daemon.routes.night import pay_room

            room = pay_room(platform, provider, model)
            left = f" (${room:.2f} of this month's pay-per-use limit left)" if room is not None else ""
            return f"Uses {name}, billed per use{left}."
        return f"Uses {name}."
    except Exception:  # noqa: BLE001 — the card still says the model
        log.debug("the card's usage words failed", exc_info=True)
        return f"Uses {provider or 'the default model'}."


# --------------------------------------------------------------------------- #
# the checks, and the card
# --------------------------------------------------------------------------- #


@dataclass
class Card:
    """What :func:`propose` answers: ``ok`` with the card's words and its
    prompt, or a refusal in ``words``."""

    ok: bool
    words: str
    prompt_id: str = ""
    kind: str = CODE_START_KIND
    options: list[str] = field(default_factory=list)
    hint: str = ""
    #: H-30: the paired computer whose words this card or refusal carries;
    #: its phone chat line is kept as that computer's. "" for this one's.
    computer: str = ""


def answer_hint(kind: str, count: int = 2) -> str:
    if kind == CODE_FOLDER_KIND:
        return "Reply with its number."
    if kind == CODE_CARRY_ON_KIND:
        return "Reply 1 to carry on or 2 for not now."
    return "Reply 1 to start or 2 for not now."


def _close_open_cards(who: Asking) -> None:
    """One card to answer (12-a, 12-b): a new card closes this sender's open
    card of EITHER kind that starts work. BLOCKING."""
    for kind in ANSWER_KINDS:
        who.store.expire_kind(kind, who.channel, who.sender_id)


def _pair(platform: Any) -> tuple[str, str]:
    from ..daemon.routes.night import _night_pair

    return _night_pair(platform, {})


def _emergency(platform: Any) -> bool:
    try:
        from ..agents.orchestrator import emergency_stop_on

        return bool(emergency_stop_on(getattr(platform, "config", None)))
    except Exception:  # noqa: BLE001 — unsure: refused (it would start unasked)
        return True


async def problem(platform: Any, folder: str, words: str, *, local_only: bool) -> str:
    """Every check the night task's add and start run, BEFORE anything is
    asked or kept: the words, Emergency stop, the folder (usable, in a
    repository that can have a branch), the pay-per-use limit for the model
    it runs on, and a Local only chat's model. "" when it may start."""
    from ..daemon.routes import night as NR
    from . import night as N

    text = str(words or "").strip()
    if not text:
        return NO_WORDS
    if len(text) > MAX_PHONE_WORDS:
        return TOO_LONG
    if _emergency(platform):
        from ..agents.orchestrator import EMERGENCY_STOP_REFUSAL

        return EMERGENCY_STOP_REFUSAL
    try:
        await NR._check_folder(folder)  # noqa: SLF001 — the night task's own check
    except N.NightRefused as exc:
        return str(exc)
    provider, model = _pair(platform)
    from ..providers import egress

    if egress.peer_gone(provider, getattr(platform, "providers", None)):
        # Next leaps 42-a review round 6: the default is a model a paired
        # computer no longer shares. Said first (it is not a Local only
        # question, and nothing could run on it), by the computer's name.
        from ..providers.failure_words import peer_gone_words

        name = egress.friendly_name(provider, getattr(platform, "providers", None))
        return f"{peer_gone_words(name)} Pick another default model in Settings."
    if local_only:
        # A Local only chat's work stays on this PC or the user's network:
        # said first, whatever the model would cost.
        try:
            stays = egress.stays_on_this_network(
                provider, getattr(platform, "providers", None), getattr(platform, "config", None), model)
        except Exception:  # noqa: BLE001 — unknown: it does not stay
            stays = False
        if not stays:
            return LOCAL_ONLY_WORDS.format(model=f"{provider} · {model}" if model else (provider or "the default model"))
    why = await asyncio.to_thread(NR.pay_problem, platform, provider, model)
    if why:
        return why
    return ""


def _wait_words(platform: Any, folder: str) -> str:
    """Why it would not start at once (one per folder, how many at once), or
    "". BLOCKING."""
    from . import night as N
    from . import sessions as S

    try:
        running = N.rows_in(platform.engine, N.RUNNING)
        key = S.folder_key(folder)
        if any(S.folder_key(t["folder"]) == key for t in running):
            return " It waits for the coding work already running in this folder to end."
        at_once = N.max_at_once(platform.config)
        # 26-d review: an overnight review-comments run takes one of them too.
        from .pr_comments_night import running_ids

        answering = len(running_ids(platform.engine))
        if sum(N.task_weight(t, platform.config) for t in running) + answering >= at_once:
            return f" It waits until one of the {at_once} running now ends."
    except Exception:  # noqa: BLE001 — words only
        pass
    return ""


def card_words(platform: Any, name: str, path: str, words: str, when: str) -> str:
    """The card (BLOCKING: the usage and the queue are read)."""
    from . import night as N

    minutes = N.task_minutes(platform.config)
    where = f"{name} ({where_words(path)})"
    if when == WHEN_TONIGHT:
        start, end = N.window_of(platform.config)
        from .night_window import clock_words

        lead = f"Queue coding work in {where} for tonight (it starts between {clock_words(start)} and {clock_words(end)})?"
        wait = ""
    else:
        lead = f"Start coding work in {where} now?"
        wait = _wait_words(platform, path)
    # 12-a review 4: a wait at the account's limit is bounded by the night
    # window tonight and by the time limit now — the words say which.
    uses = uses_words(platform, *_pair(platform), when, room_wait=bool(wait))
    quoted = " ".join(str(words or "").split())
    return (
        f"{lead} It works on a new branch of its own, edits and runs commands only there, may take up to "
        f"{minutes} minutes, and nothing is merged.{wait} {uses}\nWhat it will do: {quoted}"
    )


def question_words(name: str, when: str) -> str:
    """The short question a reminder repeats."""
    return (f"Queue coding work in {name} for tonight?" if when == WHEN_TONIGHT
            else f"Start coding work in {name} now?")


def _ref(**fields: Any) -> str:
    return json.dumps(fields, ensure_ascii=False)


def read_ref(prompt: Any) -> dict[str, Any]:
    try:
        raw = json.loads(str(getattr(prompt, "ref_id", "") or "{}"))
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


async def propose(platform: Any, who: Asking, *, folder: dict[str, str], words: str,
                  when: str = WHEN_NOW) -> Card:
    """The card for ONE used folder, or the refusal. Every check runs first
    (:func:`problem`); only then is the ``code_start`` prompt registered on
    the asking sender's chat (an older open card of theirs is closed: one
    card to answer)."""
    when = WHEN_TONIGHT if str(when or "").strip().lower() == WHEN_TONIGHT else WHEN_NOW
    text = " ".join(str(words or "").split())
    why = await problem(platform, folder["path"], text, local_only=who.local_only)
    if why:
        return Card(ok=False, words=why)
    if who.store is None:
        return Card(ok=False, words=NOT_ON_PHONE)
    words_out = await asyncio.to_thread(card_words, platform, folder["name"], folder["path"], text, when)
    await asyncio.to_thread(_close_open_cards, who)
    rec = await asyncio.to_thread(
        who.store.register, CODE_START_KIND,
        _ref(path=folder["path"], name=folder["name"], words=text, when=when),
        question_words(folder["name"], when), START_OPTIONS, who.channel, who.sender_id, who.thread_id,
    )
    if rec is None:
        return Card(ok=False, words="The question could not be kept, so nothing will start. Try again.")
    return Card(ok=True, words=words_out, prompt_id=rec.id, kind=CODE_START_KIND,
                options=list(START_OPTIONS), hint=answer_hint(CODE_START_KIND))


async def ask_which(platform: Any, who: Asking, matches: list[dict[str, str]], *, words: str,
                    when: str = WHEN_NOW) -> Card:
    """Two or more folders of one name: a numbered pick (``code_folder``)."""
    if who.store is None:
        return Card(ok=False, words=NOT_ON_PHONE)
    text = " ".join(str(words or "").split())
    if not text:
        return Card(ok=False, words=NO_WORDS)
    if len(text) > MAX_PHONE_WORDS:
        return Card(ok=False, words=TOO_LONG)
    options = pick_options(matches)
    await asyncio.to_thread(who.store.expire_kind, CODE_FOLDER_KIND, who.channel, who.sender_id)
    rec = await asyncio.to_thread(
        who.store.register, CODE_FOLDER_KIND,
        _ref(paths=[m["path"] for m in matches], words=text, when=when),
        f"Which {matches[0]['name']} folder?", options, who.channel, who.sender_id, who.thread_id,
    )
    if rec is None:
        return Card(ok=False, words="The question could not be kept. Try again.")
    return Card(ok=True, words=pick_words(matches), prompt_id=rec.id, kind=CODE_FOLDER_KIND,
                options=options, hint=answer_hint(CODE_FOLDER_KIND))


async def from_words(platform: Any, who: Asking, folder: Any, words: str, when: str = WHEN_NOW,
                     computer: Any = "") -> Card:
    """The one entry both doors use: find the folder, then the card, a
    numbered pick, or the refusal naming the user's folders.

    12-c: ``computer`` (the chat tool's) names a paired computer to run it
    on ("this PC" is this one); without it, a folder that is not one of
    this PC's ("shop on desk") is looked for on the paired computer named
    after its last "on" (``peer_code``: its folders, its card)."""
    from . import peer_code as PCD

    engine = platform.engine
    if str(computer or "").strip() and not await asyncio.to_thread(PCD.is_this_pc, platform, computer):
        return await PCD.propose(platform, who, computer, folder, words, when)
    matches = await asyncio.to_thread(find_folder, engine, folder)
    if not matches:
        split = None if str(computer or "").strip() else await asyncio.to_thread(
            PCD.split_on_computer, platform, folder)
        if split is not None:
            return await PCD.propose(platform, who, split[1].name, split[0], words, when)
        return Card(ok=False, words=await asyncio.to_thread(none_words, engine))
    if len(matches) > 1:
        return await ask_which(platform, who, matches, words=words, when=when)
    return await propose(platform, who, folder=matches[0], words=words, when=when)


async def after_pick(platform: Any, who: Asking, prompt: Any, answer: str) -> Card:
    """The answer to the folder pick: the card for the folder picked (12-c:
    one of another computer's folders, its card read again there)."""
    ref = read_ref(prompt)
    from . import peer_code as PCD

    if PCD.is_remote_ref(ref):
        return await PCD.after_pick(platform, who, prompt, answer)
    paths = [str(p) for p in (ref.get("paths") or []) if str(p or "").strip()]
    try:
        from ..comm.prompts import prompt_options

        idx = prompt_options(prompt).index(answer)
    except ValueError:
        return Card(ok=False, words="Reply with the number of the folder.")
    if not 0 <= idx < len(paths):
        return Card(ok=False, words="Reply with the number of the folder.")
    from . import sessions as S

    key = S.folder_key(paths[idx])
    folder = next((f for f in await asyncio.to_thread(used_folders, platform.engine) if f["key"] == key), None)
    if folder is None:
        return Card(ok=False, words=await asyncio.to_thread(none_words, platform.engine))
    return await propose(platform, who, folder=folder, words=str(ref.get("words") or ""),
                         when=str(ref.get("when") or WHEN_NOW))


# --------------------------------------------------------------------------- #
# Start
# --------------------------------------------------------------------------- #


async def start_from_card(platform: Any, who: Asking, prompt: Any) -> tuple[str, str]:
    """Start: the checks again (things change between the card and the
    press), then ONE task with exactly the card's words, started now (or
    queued for tonight), its ending reported to this chat. Returns ``(the
    reply, "started" | "queued" | "refused")``. Never raises."""
    from . import night as N

    try:
        ref = read_ref(prompt)
        from . import peer_code as PCD

        if PCD.is_remote_ref(ref):
            # 12-c: a card for another computer starts the work THERE.
            return await PCD.start(platform, who, prompt)
        path = str(ref.get("path") or "")
        name = str(ref.get("name") or "") or _base(path)
        words = str(ref.get("words") or "")
        when = WHEN_TONIGHT if ref.get("when") == WHEN_TONIGHT else WHEN_NOW
        if not path:
            return CARD_GONE, "refused"
        why = await problem(platform, path, words, local_only=who.local_only)
        if why:
            return f"Nothing was started: {why}", "refused"
        report = {"channel": who.channel, "sender_id": str(who.sender_id), "thread_id": who.thread_id,
                  "reply_to": str(who.reply_to or who.sender_id), "name": name}
        wait = "" if when == WHEN_TONIGHT else await asyncio.to_thread(_wait_words, platform, path)
        task = await asyncio.to_thread(functools.partial(
            N.add_task, platform.engine, folder=path, words=words,
            start_now=when == WHEN_NOW, asked_from=f"{ASKED_FROM_PREFIX}{who.channel}",
            report_json=json.dumps(report),
            # 12-b (H-1): asked from a Local only phone chat, its session runs
            # Local only, and its words and branch never reach the phone.
            local_only=who.local_only is True,
        ))
        from ..daemon.routes.night import wake_night_loop

        wake_night_loop()
        if when == WHEN_TONIGHT:
            start, end = N.window_of(platform.config)
            from .night_window import clock_words

            return (f"→ Queued for tonight in {name}: it starts between {clock_words(start)} and "
                    f"{clock_words(end)}. I'll tell you how it ends."), "queued"
        if wait:
            return f"→ Queued in {name}.{wait} I'll tell you when it starts.", "queued"
        log.info("phone task %s queued to start now", task.get("id"))
        return f"→ Starting coding work in {name}.", "started"
    except N.NightRefused as exc:
        return f"Nothing was started: {exc}", "refused"
    except Exception:  # noqa: BLE001 — the phone hears it, the log keeps why
        log.warning("a phone task could not be started", exc_info=True)
        return "Nothing was started: Iron Jarvis could not keep the task. Try again.", "refused"


# --------------------------------------------------------------------------- #
# what the phone hears when it starts and ends (from the record)
# --------------------------------------------------------------------------- #


def from_phone(task: Any) -> bool:
    return str((task or {}).get("asked_from") or "").startswith(ASKED_FROM_PREFIX)


def report_of(row_or_task: Any) -> dict[str, str]:
    """``report_json`` as a dict ({} when none or unreadable). Pure."""
    raw = row_or_task.get("report_json") if isinstance(row_or_task, dict) else getattr(row_or_task, "report_json", "")
    try:
        data = json.loads(str(raw or "") or "{}")
    except (TypeError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _name(task: dict[str, Any], report: dict[str, str]) -> str:
    return report.get("name") or _base(str(task.get("folder") or "")) or "your folder"


def _local_only(task: dict[str, Any]) -> bool:
    """Local only work: its session ran Local only (the morning's fact), or
    it was queued inside Local only work (H-1, the task's own mark — 12-b: a
    Local only phone chat's). As ``night_morning.summary_row`` reads it."""
    morning = task.get("morning") if isinstance(task.get("morning"), dict) else {}
    return morning.get("local_only") is True or task.get("local_only") is True


def started_words(task: dict[str, Any], report: dict[str, str], config: Any = None) -> str:
    """"Started on branch ij/… in website." — from the record. A Local only
    task's branch (made from its words) is not named. 12-b: a carry-on of a
    session says it carries on, on the same branch."""
    from . import night as N

    name = _name(task, report)
    minutes = N.task_minutes(config) if config is not None else 90
    branch = str(task.get("branch") or "")
    if str(task.get("continue_thread") or ""):
        head = (f"Carrying on in {name}, on its branch {branch}." if branch and not _local_only(task)
                else f"Carrying on in {name}, on its own branch.")
    elif branch and not _local_only(task):
        head = f"Started on branch {branch} in {name}."
    else:
        head = f"Started in {name}, on a branch of its own."
    return f"{head} It may take up to {minutes} minutes; I'll tell you how it ends. Nothing is merged."


_STATE_HEAD = {"done": "Done", "needs_you": "Needs you", "failed": "Failed", "stopped": "Stopped"}


def ending_words(task: dict[str, Any], report: dict[str, str]) -> str:
    """The ONE ending, read from the task's record and its morning facts
    (``night_morning.summary_row``, masked as the night summary masks what
    reaches a phone; a Local only task's words, branch and notes left out)
    — never the model's words. "Checks failed" when its tests failed,
    "Needs you" with the first reason when it needs the user. Pure."""
    from . import night_morning as M

    name = _name(task, report)
    row = M.shared_row(M.summary_row(task))
    state = str(row.get("state") or "")
    if row.get("local_only"):
        head = _STATE_HEAD.get(state, "Ended")
        return f"{head} in {name}: {M.LOCAL_ONLY_LINE}. Nothing is merged."
    bits: list[str] = []
    if row.get("main_changed"):
        bits.append("Your main folder changed while it ran")
    if state == "failed" and row.get("tests") == "failed":
        head = "Checks failed"
    elif state == "failed":
        head = "Failed"
        if row.get("failure"):
            bits.append(str(row["failure"]).rstrip("."))
    else:
        head = _STATE_HEAD.get(state, "Ended")
    if state in ("needs_you", "stopped") or (state == "failed" and row.get("tests") == "failed"):
        bits.extend(str(n).rstrip(".") for n in (row.get("needs") or [])[:1])
    files = int(row.get("files") or 0)
    if task.get("continue_thread"):
        # 12-b: a carry-on's branch holds the earlier work too; its ending
        # says what THIS step changed (its own commit), never the branch's
        # total as if it were its own.
        morning = task.get("morning") if isinstance(task.get("morning"), dict) else {}
        own = morning.get("commit") if isinstance(morning.get("commit"), dict) else {}
        files = int(own.get("files") or 0)
    if files:
        bits.append(f"{files} file{'s' if files != 1 else ''} changed")
    if row.get("tests") == "passed":
        bits.append("tests passed" + ("" if row.get("tests_trusted", True) else " (not trusted)"))
    elif row.get("tests") == "failed":
        bits.append("tests failed")
    elif state == "done":
        bits.append("no tests were checked")
    detail = "; ".join(b for b in bits if b)
    line = f"{head} in {name}" + (f": {detail}." if detail else ".")
    branch = str(row.get("branch") or "")
    if row.get("commit") and branch:
        line += f" Its work is committed on the branch {branch}; nothing is merged."
    elif branch and files:
        line += f" Its work is on the branch {branch}; nothing is merged."
    else:
        line += " Nothing is merged."
    return line


# --------------------------------------------------------------------------- #
# delivery (the bus handler)
# --------------------------------------------------------------------------- #


def publish(event_bus: Any, task_id: str, step: str) -> None:
    """Ring :data:`EVENT` for one task's start or end. Best effort, on the
    loop as a task or under ``asyncio.run`` off it. Never raises."""
    if event_bus is None or not task_id:
        return
    try:
        from ..agents.chat_delivery import _publish_event

        _publish_event(event_bus, EVENT, {"task_id": str(task_id), "step": step})
    except Exception:  # noqa: BLE001 — the record stands without the message
        log.warning("phone task %s: its %s message could not be rung", task_id, step, exc_info=True)


async def publish_now(event_bus: Any, task_id: str, step: str) -> None:
    """:func:`publish` from the loop, awaited (its handlers have run when it
    returns). Never raises."""
    if event_bus is None or not task_id:
        return
    try:
        await event_bus.publish(EVENT, {"task_id": str(task_id), "step": step})
    except Exception:  # noqa: BLE001 — the record stands without the message
        log.warning("phone task %s: its %s message could not be rung", task_id, step, exc_info=True)


def _stopped_by_you(task: dict[str, Any]) -> bool:
    from . import night as N

    return any(n.get("kind") == "stopped" and n.get("text") in (N.CANCELLED_RUNNING, N.CANCELLED_BEFORE)
               for n in task.get("notes") or [])


def _onto_phone_chat(thread_store: Any, ch: Any, channel: str, sender: str, asked_in: str, words: str,
                     extra: "dict[str, Any] | None" = None) -> str:
    """The line onto the phone chat on the PC (:func:`deliver`): the chat that
    asked (``report_json``'s ``thread_id``) while it still exists; else, only
    while this destination's two-way CHAT is on, the sender's chat as the
    poller resolves it (made on first contact, as a message would make it). A
    command-only destination keeps no chat on the PC (the poller's
    ``_answer_reply`` appends only with chat on), so this makes none.
    ``extra`` (12-c): the line's ``panelWho``/``panelKind`` when its words
    are ANOTHER computer's, so the next turn reads them labelled and fenced
    (``CommThreadStore.history_body``, ``chat_refs.fence_agent_lines``).
    Returns the chat's id, or "" when no chat heard it. Raises what the store
    raises."""
    labelled: dict[str, Any] = {"extra": extra} if extra else {}
    if asked_in:
        try:
            thread_store.append(asked_in, "assistant", words, **labelled)
            return asked_in
        except ValueError:  # that chat was deleted on the PC: as below
            pass
    try:
        chat_on = bool(ch.chat_enabled())
    except Exception:  # noqa: BLE001 — a config quirk keeps no chat
        chat_on = False
    if not chat_on:
        return ""
    tid = thread_store.resolve(channel, sender, "").id
    thread_store.append(tid, "assistant", words, **labelled)
    return tid


def deliver(event: Any, *, notifier: Any, thread_store: Any, engine: Any, config: Any = None) -> dict[str, Any]:
    """The ``build.phone_code`` bus handler (``daemon/app`` registers it): the
    start or the ending of ONE phone task, read from its record, to the chat
    that asked — its destination still set up and two-way, the sender still
    allowed (fail-closed, as the poller) — and onto that phone chat on the PC
    (:func:`_onto_phone_chat`: never a new chat for a command-only
    destination). A task the user stopped themselves says nothing. BLOCKING
    (it sends); never raises."""
    try:
        etype = event.get("type") if isinstance(event, dict) else getattr(event, "type", "")
        if etype != EVENT:
            return {"ok": False, "why": "not mine"}
        payload = (event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)) or {}
        task_id = str(payload.get("task_id") or "")
        step = str(payload.get("step") or "")
        from . import night as N

        task = N.get_task(engine, task_id)
        if task is None or not from_phone(task):
            return {"ok": False, "why": "not a phone task"}
        report = _report_for(engine, task_id)
        channel = report.get("channel", "")
        sender = report.get("sender_id", "")
        if not channel or not sender:
            return {"ok": False, "why": "nowhere to report"}
        if step == STEP_STARTED:
            words = started_words(task, report, config)
        elif step == STEP_ENDED:
            if task.get("state") == N.STOPPED and _stopped_by_you(task):
                return {"ok": False, "why": "stopped by you"}
            words = ending_words(task, report)
        else:
            return {"ok": False, "why": "unknown step"}
        return tell_report(report, words, notifier=notifier, thread_store=thread_store)
    except Exception:  # noqa: BLE001 — the event bus must survive any handler
        log.exception("a phone task's message failed")
        return {"ok": False, "why": "failed"}


def tell_report(report: dict[str, str], words: str, *, notifier: Any, thread_store: Any,
                extra: "dict[str, Any] | None" = None) -> dict[str, Any]:
    """ONE line, "Iron Jarvis: …", to the phone chat ``report`` names (12-a's
    ``{channel, sender_id, thread_id, reply_to}``) — its destination still set
    up and two-way, the sender still allowed (fail-closed, as the poller) —
    and onto that phone chat on the PC (:func:`_onto_phone_chat`). :func:`deliver`
    and, since 12-c, the ending of work on another computer
    (``peer_code.ending_came_home``, with ``extra`` naming that computer, so
    its words are never read as Iron Jarvis's own) both tell through it.
    BLOCKING (it sends); never raises."""
    try:
        channel = report.get("channel", "")
        sender = report.get("sender_id", "")
        if not channel or not sender:
            return {"ok": False, "why": "nowhere to report"}
        ch = notifier.get(channel) if notifier is not None else None
        if ch is None:
            return {"ok": False, "why": "no such destination"}
        try:
            if not (ch.has_credentials() and ch.inbound_enabled() and ch.is_authorized(sender)):
                return {"ok": False, "why": "not allowed"}
        except Exception:  # noqa: BLE001 — a config quirk sends nothing
            return {"ok": False, "why": "not allowed"}
        tid = ""
        if thread_store is not None:
            try:
                tid = _onto_phone_chat(thread_store, ch, channel, sender, report.get("thread_id", ""), words,
                                       extra=extra)
            except Exception:  # noqa: BLE001 — the phone still hears it
                log.warning("a phone line could not land on the phone chat", exc_info=True)
        from ..comm.prompts import _send_chunked_sync

        sent = _send_chunked_sync(ch, f"Iron Jarvis: {words}", chat_id=report.get("reply_to") or sender)
        return {"ok": bool(sent), "words": words, "thread_id": tid}
    except Exception:  # noqa: BLE001
        log.exception("a phone line failed")
        return {"ok": False, "why": "failed"}


def _report_for(engine: Any, task_id: str) -> dict[str, str]:
    from ..core.db import session_scope
    from .night import NightTaskRecord

    with session_scope(engine) as db:
        row = db.get(NightTaskRecord, str(task_id))
        return report_of(row) if row is not None else {}


# --------------------------------------------------------------------------- #
# 12-b: what you started, stop it, carry it on
# --------------------------------------------------------------------------- #

#: How long the numbers a list showed mean the rows it showed ("stop 1").
LIST_TTL_S = CARD_TTL_S
#: At most this many rows in one list (the newest pieces of work).
LIST_KEEP = 10
#: The clock the kept numbers are dated by (a seam: tests move it).
LIST_CLOCK = time.monotonic
#: At most this many senders' numbers are kept at once.
_LISTS_MAX = 200

LIST_HEAD = "Coding work you started from your phone today:"
LIST_HOW = (
    "Send stop and its number to stop it, or /code, its number, a colon and what to do next to carry it on "
    "in the same session (for example /code 1: add a test for it)."
)
LIST_FIRST = "Send /code first to see the numbers of your coding work."
NO_SUCH_NUMBER = "There is no {n} on the list. Send /code to see it again."
STOPPED_QUEUED = "→ Stopped: the coding work in {name} will not start."
STOPPING = "→ Stopping the coding work in {name}. Its branch keeps what it did so far; nothing is merged."
STOP_ENDED = "The coding work in {name} has already ended ({state}), so there is nothing to stop."
NOT_STOPPED = "Nothing was stopped: {why}"
NOTHING_TO_CARRY = (
    "You have not started any coding work from your phone today, so there is nothing to carry on. "
    "Start some with /code <folder>: <what to do>."
)
CARRY_NO_WORDS = "Say what it should do next, for example: /code 1: add a test for it."
NOT_ENDED = (
    "The coding work in {name} is still going. Carry it on once it ends (I'll tell you when), or stop it first."
)
NEVER_STARTED = (
    "The coding work in {name} never started, so there is no session to carry on. Start it again with /code."
)
CARRY_GONE = "The coding session of that work was deleted, so it cannot carry on. Start new work with /code."
CARRY_ARCHIVED = "The coding session of that work is archived, so it cannot carry on. Unarchive it on the PC first."
CARRY_NO_BRANCH = (
    "The coding session of that work no longer has a branch of its own, so it cannot carry on: coding work "
    "from your phone never runs in your folder itself."
)
#: Said too when a carry-on from the phone would start (``routes/night._start_continued``).
CARRY_SEALED = (
    "This folder's coding work runs in a sealed room, and that session is not sealed, so it cannot carry on "
    "from your phone. Turn on Sealed room in the session's ⋯ menu on the PC first."
)
LOCAL_ONLY_SESSION = (
    "That work runs Local only, so it carries on only on a model on this PC or your own network, and {model} "
    "is not one. Carry it on from the PC instead."
)
#: A Local only phone chat, and a session whose own model is not local (the
#: carry-on runs on the SESSION's model, never the default).
LOCAL_ONLY_CHAT_CARRY = (
    "This chat is Local only, so coding work carried on from it runs only on a model on this PC or your own "
    "network, and that session's model ({model}) is not one. Carry it on from the PC instead."
)
#: Another door (the board's drop on Queued, the Tonight list) has work on
#: that session waiting or running: the phone's list does not show it.
SESSION_ON_LIST = (
    "The coding session of the work in {name} already has other work waiting or running in Coding sessions › "
    "Tonight, so it cannot carry on now. Try again once that ends."
)
#: The session is answering on the PC (or summarizing, or being deleted).
SESSION_BUSY = (
    "The coding session of the work in {name} is busy on the PC right now, so it cannot carry on yet. "
    "Try again once it is done."
)
ALREADY_GOING = "That work already has a next step queued or running, so nothing more was started."
#: 12-b review: the card of a session that read something flagged earlier
#: (``night.session_read_flagged``): its carry-on starts at low trust
#: (``routes/night._start_continued``), so it is never marked done.
CARRY_LOW_TRUST = (
    " Earlier in this session it read something that looked like instructions to the AI, so it carries on "
    "carefully (low trust) and is never marked Done."
)

#: A piece of work's state, as a list row says it (``lib/nightShift`` words).
_LIST_STATE = {"queued": "Waiting to start", "running": "Running", "done": "Done", "needs_you": "Needs you",
               "failed": "Failed", "stopped": "Stopped"}


@dataclass
class Work:
    """One piece of coding work a sender started from the phone: its first
    task and every carry-on of its session from the phone, oldest first, and
    where its first task reports (``report_json``)."""

    tasks: list[dict[str, Any]]
    report: dict[str, str]

    @property
    def first(self) -> dict[str, Any]:
        return self.tasks[0]

    @property
    def latest(self) -> dict[str, Any]:
        return self.tasks[-1]

    @property
    def id(self) -> str:
        return str(self.first.get("id") or "")

    @property
    def thread_id(self) -> str:
        return str(self.first.get("thread_id") or "") or str(self.first.get("continue_thread") or "")

    @property
    def name(self) -> str:
        return _name(self.first, self.report)

    @property
    def branch(self) -> str:
        return next((str(t.get("branch")) for t in reversed(self.tasks) if t.get("branch")), "")

    @property
    def local_only(self) -> bool:
        return any(_local_only(t) for t in self.tasks)

    def open_task(self) -> "dict[str, Any] | None":
        from . import night as N

        return next((t for t in reversed(self.tasks) if t.get("state") in (N.QUEUED, N.RUNNING)), None)


def _phone_rows(engine: Any) -> list[tuple[dict[str, Any], dict[str, str]]]:
    """Every task started from a phone, oldest first, with where it reports.
    BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from .night import NightTaskRecord, view

    with session_scope(engine) as db:
        rows = db.exec(
            select(NightTaskRecord)
            .where(NightTaskRecord.asked_from.startswith(ASKED_FROM_PREFIX))  # type: ignore[attr-defined]
            .order_by(NightTaskRecord.created_at)  # type: ignore[arg-type]
        ).all()
        return [(view(r), report_of(r)) for r in rows]


def _mine(report: dict[str, str], who: Asking) -> bool:
    return (report.get("channel") == who.channel and bool(who.sender_id)
            and report.get("sender_id") == str(who.sender_id))


def my_works(engine: Any, who: Asking) -> list[Work]:
    """Every piece of work THIS sender started from the phone (this
    destination, this sender: as ``report_json`` names them), oldest first: a
    carry-on joins the work whose session it carries on. BLOCKING."""
    works: list[Work] = []
    by_thread: dict[str, Work] = {}
    for task, report in _phone_rows(engine):
        if not _mine(report, who):
            continue
        cont = str(task.get("continue_thread") or "")
        if cont and cont in by_thread:
            by_thread[cont].tasks.append(task)
            continue
        work = Work(tasks=[task], report=report)
        works.append(work)
        thread = str(task.get("thread_id") or "") or cont
        if thread:
            by_thread[thread] = work
    return works


def _today(task: dict[str, Any], now: datetime) -> bool:
    raw = str(task.get("created_at") or "")
    try:
        made = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if made.tzinfo is None:
        made = made.replace(tzinfo=timezone.utc)
    return made.astimezone(now.tzinfo).date() == now.date()


def list_mine(engine: Any, who: Asking) -> list[Work]:
    """What THIS sender started from the phone TODAY (the local day, by the
    night shift's clock), or is still waiting or running: at most
    :data:`LIST_KEEP` pieces of work, oldest first. BLOCKING."""
    from . import night as N

    now = N.now_local()
    shown = [w for w in my_works(engine, who)
             if w.open_task() is not None or any(_today(t, now) for t in w.tasks)]
    return shown[-LIST_KEEP:]


_LISTS: dict[tuple[str, str], tuple[float, list[str]]] = {}
_LISTS_LOCK = threading.Lock()


def remember(who: Asking, works: list[Work]) -> None:
    """Keep the numbers a list showed this sender (each row's first task),
    for :data:`LIST_TTL_S`: "stop 1" means the row the list showed."""
    key = (who.channel, str(who.sender_id))
    with _LISTS_LOCK:
        _LISTS.pop(key, None)
        while len(_LISTS) >= _LISTS_MAX:
            _LISTS.pop(next(iter(_LISTS)))
        _LISTS[key] = (LIST_CLOCK(), [_item_id(w) for w in works])


def listed(who: Asking) -> "list[str] | None":
    """The numbers this sender was last shown, while fresh; else None."""
    key = (who.channel, str(who.sender_id))
    with _LISTS_LOCK:
        kept = _LISTS.get(key)
        if kept is None:
            return None
        if LIST_CLOCK() - kept[0] > LIST_TTL_S:
            _LISTS.pop(key, None)
            return None
        return list(kept[1])


def has_list(channel: str, sender_id: Any) -> bool:
    """Was this sender shown a list they may still answer by number?"""
    return listed(Asking(channel=channel, sender_id=str(sender_id))) is not None


def work_of(engine: Any, who: Asking, first_id: str) -> "Work | None":
    """The sender's own work whose first task is ``first_id``, read again
    from the records (None when it is not theirs or is gone). BLOCKING."""
    return next((w for w in my_works(engine, who) if w.id == str(first_id or "")), None)


def _state_words(task: dict[str, Any]) -> str:
    return _LIST_STATE.get(str(task.get("state") or ""), "Ended")


def work_line(work: Work) -> str:
    """One row of the list, read from the records and masked as the night
    summary's phone line masks it; a Local only piece of work's words and
    branch left out. Pure."""
    from . import night as N
    from . import night_morning as M

    task = work.latest
    row = M.shared_row(M.summary_row(task))
    state = str(task.get("state") or "")
    head = _state_words(task)
    if state == N.FAILED and row.get("tests") == "failed":
        head = "Checks failed"
    where = f"{head} in {work.name}"
    if work.local_only or row.get("local_only"):
        return f"{where}: {M.LOCAL_ONLY_LINE}."
    if work.branch:
        where += f" (branch {work.branch})"
    line = f"{where}: {row.get('title') or 'Coding work'}"
    if state in N.ENDED:
        detail = M._row_detail(row)  # noqa: SLF001 — the night summary's own phone detail
        if detail:
            line += f"; {detail}"
    line += "."
    return line if len(line) <= M.PHONE_LINE_CHARS else line[: M.PHONE_LINE_CHARS - 1] + "…"


def _remote(item: Any) -> bool:
    """H-30: a row of the list that is work sent to another computer (a
    ``peer_code.rows_of`` row), not a :class:`Work` of this PC."""
    return isinstance(item, dict)


def _item_id(item: Any) -> str:
    from . import peer_code as PCD

    return f"{PCD.LIST_ID_PREFIX}{item['id']}" if _remote(item) else item.id


def _created(item: Any) -> datetime:
    raw = str((item if _remote(item) else item.first).get("created_at") or "")
    try:
        made = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return made if made.tzinfo is not None else made.replace(tzinfo=timezone.utc)


def list_words(works: list[Any]) -> str:
    """``/code``'s answer: one numbered row per piece of work (H-30: work
    sent to another computer by that computer's name, its folder's, how it
    stands as last heard and how old that reading is), then how to stop or
    carry one on. Pure but for the age's clock."""
    from . import peer_code as PCD

    rows = [f"{i}. {PCD.row_line(w) if _remote(w) else work_line(w)}" for i, w in enumerate(works, 1)]
    how = [LIST_HOW, PCD.REMOTE_HOW] if any(_remote(w) for w in works) else [LIST_HOW]
    return "\n".join([LIST_HEAD, *rows, *how])


def list_all(engine: Any, who: Asking) -> list[Any]:
    """What the sender started from the phone today on THIS PC
    (:func:`list_mine`) and on another of their computers (H-30:
    ``peer_code.rows_of``), oldest first, at most :data:`LIST_KEEP`.
    BLOCKING."""
    from . import peer_code as PCD

    items: list[Any] = [*list_mine(engine, who), *PCD.rows_of(engine, who)]
    items.sort(key=_created)
    return items[-LIST_KEEP:]


def listing(engine: Any, who: Asking) -> "str | None":
    """The sender's list, its numbers kept for them; None when they started
    nothing today, here or on another computer. BLOCKING."""
    works = list_all(engine, who)
    if not works:
        return None
    remember(who, works)
    return list_words(works)


def _d(platform: Any) -> Any:
    return getattr(getattr(platform, "config_writer", None), "d", None)


async def stop_listed(platform: Any, who: Asking, number: int) -> tuple[str, str]:
    """"stop 1": the row the sender's last list showed as 1, stopped through
    the Tonight list's own Cancel (``routes/night.cancel_night_task``): a
    waiting one never starts, a running one's turn and its running step stop
    (its work so far is committed to its branch when it settles). Only the
    sender's own typed words call this — never a model. Returns ``(the reply,
    "stopped" | "refused")``. Never raises."""
    from . import night as N

    try:
        ids = listed(who)
        if ids is None:
            return LIST_FIRST, "refused"
        if not 1 <= int(number) <= len(ids):
            return NO_SUCH_NUMBER.format(n=number), "refused"
        from . import peer_code as PCD

        kept = ids[int(number) - 1]
        if kept.startswith(PCD.LIST_ID_PREFIX):
            # H-30: work sent to another computer stops THERE, through its door.
            row = await asyncio.to_thread(PCD.row_of, platform.engine, who, kept[len(PCD.LIST_ID_PREFIX):])
            if row is None:
                return NO_SUCH_NUMBER.format(n=number), "refused"
            return await PCD.stop_row(platform, who, row)
        work = await asyncio.to_thread(work_of, platform.engine, who, kept)
        if work is None:
            return NO_SUCH_NUMBER.format(n=number), "refused"
        task = work.open_task()
        if task is None:
            return STOP_ENDED.format(name=work.name, state=_state_words(work.latest).lower()), "refused"
        d = _d(platform)
        if d is None:
            return NOT_STOPPED.format(why="Iron Jarvis is not running on the PC."), "refused"
        from ..daemon.routes.night import cancel_night_task

        try:
            out = await asyncio.to_thread(cancel_night_task, d, str(task["id"]))
        except N.NightRefused as exc:
            now = await asyncio.to_thread(work_of, platform.engine, who, work.id)
            if now is not None and now.open_task() is None:
                return STOP_ENDED.format(name=work.name, state=_state_words(now.latest).lower()), "refused"
            return NOT_STOPPED.format(why=exc), "refused"
        after = (out or {}).get("task") or {}
        if after.get("state") == N.STOPPED:
            return STOPPED_QUEUED.format(name=work.name), "stopped"
        return STOPPING.format(name=work.name), "stopped"
    except Exception:  # noqa: BLE001 — the phone hears it, the log keeps why
        log.warning("a phone stop failed", exc_info=True)
        return NOT_STOPPED.format(why="Iron Jarvis could not reach that work. Try again."), "refused"


def pick_work(engine: Any, who: Asking, number: "int | None" = None) -> "tuple[Work | None, str]":
    """Which work a carry-on means: the row ``number`` of the list the sender
    was last shown, or — no number ("also add a test for it") — the work
    they touched last today. ``(work, "")`` or ``(None, why)``. BLOCKING."""
    from . import peer_code as PCD

    if number is not None:
        ids = listed(who)
        if ids is None:
            return None, LIST_FIRST
        if not 1 <= int(number) <= len(ids):
            return None, NO_SUCH_NUMBER.format(n=number)
        kept = ids[int(number) - 1]
        if kept.startswith(PCD.LIST_ID_PREFIX):
            # H-30: steering work on another computer is not built: said so.
            row = PCD.row_of(engine, who, kept[len(PCD.LIST_ID_PREFIX):])
            if row is None:
                return None, NO_SUCH_NUMBER.format(n=number)
            return None, PCD.carry_words(row["computer"], row["folder"])
        work = work_of(engine, who, kept)
        return (work, "") if work is not None else (None, NO_SUCH_NUMBER.format(n=number))
    works = list_mine(engine, who)
    remote = PCD.rows_of(engine, who)
    if remote and (not works or _created(remote[-1]) > max(
            _created_latest(w) for w in works)):
        # H-30: the work touched last today runs on another computer.
        return None, PCD.carry_words(remote[-1]["computer"], remote[-1]["folder"])
    if not works:
        return None, NOTHING_TO_CARRY
    return max(works, key=lambda w: str(w.latest.get("created_at") or "")), ""


def _created_latest(work: Work) -> datetime:
    """When the work's newest step was made (a carry-on is a step)."""
    return _created(Work(tasks=[work.latest], report=work.report))


def _session_busy(platform: Any, thread: str) -> bool:
    """Is the session held on the PC right now — a turn answering or
    starting in it, Compact or Delete holding it? Exactly what
    ``routes/build.start_build_turn`` refuses a turn for (``SessionBusy``,
    ``COMPACTING_SENTENCE``, ``DELETING_SENTENCE``), so a carry-on's start
    would fail on it. Thread-safe reads (``TurnLogs.running`` snapshots).
    False when the daemon is not reachable (the start says it then)."""
    d = _d(platform)
    if d is None:
        return False
    from ..daemon.routes import build as BR

    return (thread in BR._STARTING or thread in BR._COMPACTING  # noqa: SLF001 — the start's own holds
            or thread in BR._DELETING or bool(BR._running_turn(d, thread)))  # noqa: SLF001


def _carry_facts(platform: Any, who: Asking, work: Work) -> tuple[str, dict[str, Any]]:
    """The checks a carry-on's start runs (``routes/night._start_continued``,
    ``routes/build.start_build_turn``) on the session that work ran in,
    BEFORE anything is asked: it is still there, not archived, held by no
    other work (another door's task on Tonight's list, a turn on the PC), on
    its own branch, its folder usable, sealed where the folder's night tasks
    are, its model reachable, Local only kept, the pay-per-use limit. ``("",
    facts)`` when it may carry on, else ``(why, {})``. BLOCKING."""
    from ..daemon.routes import night as NR
    from ..providers import egress
    from ..sandbox import room as R
    from . import branches as B
    from . import night as N
    from . import night_room as NRoom
    from . import sessions as S

    row = S.get_row(platform.engine, work.thread_id)
    if row is None:
        return CARRY_GONE, {}
    if getattr(row, "archived_at", None) is not None:
        return CARRY_ARCHIVED, {}
    # 12-b review: work on this session from ANOTHER door (the board's drop on
    # Queued) is not on the sender's list, and ``add_task`` would refuse the
    # press; a turn on the PC would fail its start.
    if N.session_on_list(platform.engine, work.thread_id):
        return SESSION_ON_LIST.format(name=work.name), {}
    if _session_busy(platform, work.thread_id):
        return SESSION_BUSY.format(name=work.name), {}
    setup = S._setup(row)  # noqa: SLF001 — the session's stored setup
    git = B.facts_of(setup)
    if not git or git.get("removed_at"):
        return CARRY_NO_BRANCH, {}
    problem = S.folder_problem(S.folder_of(row))
    if problem:
        return f"This folder cannot be used: {problem}", {}
    checkout = S.checkout_of(row)
    # Review of 29-c: its copy and repository too (``night_room.session_places``).
    recipe, _why = NRoom.decide(platform.config, platform.engine, {"folder": checkout}, NRoom.session_places(git))
    if recipe is not None and R.spec_of_setup(setup) is None:
        return CARRY_SEALED, {}
    provider, model = NR._night_pair(  # noqa: SLF001 — the carry-on's own pair
        platform, {"provider": setup.get("provider"), "model": setup.get("model")})
    providers = getattr(platform, "providers", None)
    # 42-a's one rule, FIRST: a model a paired computer no longer shares is
    # said as that (by the computer's name), never "billed per use" or "not
    # on this PC or your network".
    gone = egress.peer_gone_name(provider, providers)
    if gone:
        from ..providers.failure_words import peer_gone_words

        return f"{peer_gone_words(gone)} Carry it on from the PC instead.", {}
    local = who.local_only is True or work.local_only or setup.get("local_only") is True
    if local:
        try:
            stays = egress.stays_on_this_network(provider, providers, getattr(platform, "config", None), model)
        except Exception:  # noqa: BLE001 — unknown: it does not stay
            stays = False
        if not stays:
            said = f"{provider} · {model}" if model else (provider or "the default model")
            # 12-b review: a carry-on runs on the SESSION's model, so the
            # chat's refusal never says to pick a default model.
            return (LOCAL_ONLY_CHAT_CARRY if who.local_only is True else LOCAL_ONLY_SESSION).format(model=said), {}
    why = NR.pay_problem(platform, provider, model)
    if why:
        return why, {}
    # 12-b review: what the start will read (``_start_continued``): a session
    # that read something flagged carries on at low trust, and the card says so.
    flagged = N.session_read_flagged(platform.engine, work.thread_id, S._messages(row))  # noqa: SLF001
    return "", {"folder": checkout, "branch": str(git.get("branch") or ""), "provider": provider,
                "model": model, "account": str(setup.get("account") or ""), "local_only": local,
                "low_trust": flagged}


async def carry_problem(platform: Any, who: Asking, work: Work, words: str) -> tuple[str, dict[str, Any]]:
    """Every check a carry-on's start runs, BEFORE its card: the words,
    Emergency stop, the work has ended (one step at a time: its next step
    waits for this one), it started a session, then :func:`_carry_facts`."""
    text = str(words or "").strip()
    if not text:
        return CARRY_NO_WORDS, {}
    if len(text) > MAX_PHONE_WORDS:
        return TOO_LONG, {}
    if _emergency(platform):
        from ..agents.orchestrator import EMERGENCY_STOP_REFUSAL

        return EMERGENCY_STOP_REFUSAL, {}
    if work.open_task() is not None:
        return NOT_ENDED.format(name=work.name), {}
    if not work.thread_id:
        return NEVER_STARTED.format(name=work.name), {}
    return await asyncio.to_thread(_carry_facts, platform, who, work)


def carry_card_words(platform: Any, work: Work, facts: dict[str, Any], words: str) -> str:
    """The card (BLOCKING: the usage and the queue are read). A Local only
    piece of work's branch (made from its words) is not named."""
    from . import night as N

    minutes = N.task_minutes(platform.config)
    where = f"{work.name} ({where_words(facts['folder'])})"
    branch = "" if facts.get("local_only") else str(facts.get("branch") or "")
    on = f"on its branch {branch}" if branch else "on its own branch"
    wait = _wait_words(platform, facts["folder"])
    uses = uses_words(platform, facts["provider"], facts["model"], WHEN_NOW, room_wait=bool(wait),
                      account=str(facts.get("account") or ""))
    quoted = " ".join(str(words or "").split())
    careful = CARRY_LOW_TRUST if facts.get("low_trust") else ""
    return (
        f"Carry on in the same session? It carries on the coding work in {where} {on}, edits and runs commands "
        f"only there, may take up to {minutes} minutes, and nothing is merged.{careful}{wait} {uses}\n"
        f"What it will do: {quoted}"
    )


def carry_question(name: str) -> str:
    """The short question a reminder repeats."""
    return f"Carry on in the same session in {name}?"


async def carry_on(platform: Any, who: Asking, words: str, number: "int | None" = None,
                   held: "Callable[[Work], str] | None" = None) -> Card:
    """"also add a test for it" (the phone chat's ``code_carry_on``) or
    ``/code 1: add a test for it``: the work it means (:func:`pick_work`),
    every check its start would run (:func:`carry_problem`), and only then
    the ``code_carry_on`` card on the asking sender's chat (an open card of
    theirs is closed: one card to answer). Nothing starts here. H-36 part F:
    ``held`` (the chat tool's client wall, BLOCKING) returns the sentence
    that counts a work the turn may not be told about ("" when it may): that
    work is never named and no card is asked."""
    work, why = await asyncio.to_thread(pick_work, platform.engine, who, number)
    if work is None:
        return Card(ok=False, words=why)
    if held is not None:
        kept_back = await asyncio.to_thread(held, work)
        if kept_back:
            return Card(ok=False, words=kept_back)
    text = " ".join(str(words or "").split())
    why, facts = await carry_problem(platform, who, work, text)
    if why:
        return Card(ok=False, words=why)
    if who.store is None:
        return Card(ok=False, words=NOT_ON_PHONE)
    words_out = await asyncio.to_thread(carry_card_words, platform, work, facts, text)
    await asyncio.to_thread(_close_open_cards, who)
    rec = await asyncio.to_thread(
        who.store.register, CODE_CARRY_ON_KIND, _ref(first=work.id, name=work.name, words=text),
        carry_question(work.name), CARRY_ON_OPTIONS, who.channel, who.sender_id, who.thread_id,
    )
    if rec is None:
        return Card(ok=False, words="The question could not be kept, so nothing will start. Try again.")
    return Card(ok=True, words=words_out, prompt_id=rec.id, kind=CODE_CARRY_ON_KIND,
                options=list(CARRY_ON_OPTIONS), hint=answer_hint(CODE_CARRY_ON_KIND))


async def carry_on_from_card(platform: Any, who: Asking, prompt: Any) -> tuple[str, str]:
    """Carry on: the work read again (still the sender's own), the checks
    again, then ONE night task that CARRIES ON its session
    (``continue_thread``) with exactly the card's words, started now inside
    the night shift's limits; its turn is the phone's (``N.BY_PHONE``) under
    the night posture for that turn only, and its work is committed to the
    same branch when it ends. The record lock refuses a second one while one
    is queued or running. Returns ``(the reply, "started" | "queued" |
    "refused")``. Never raises."""
    from . import night as N

    try:
        ref = read_ref(prompt)
        first = str(ref.get("first") or "")
        words = str(ref.get("words") or "")
        if not first:
            return CARD_GONE, "refused"
        work = await asyncio.to_thread(work_of, platform.engine, who, first)
        if work is None:
            return CARD_GONE, "refused"
        why, facts = await carry_problem(platform, who, work, words)
        if why:
            return f"Nothing was started: {why}", "refused"
        report = {"channel": who.channel, "sender_id": str(who.sender_id), "thread_id": who.thread_id,
                  "reply_to": str(who.reply_to or who.sender_id), "name": work.name}
        wait = await asyncio.to_thread(_wait_words, platform, facts["folder"])
        task = await asyncio.to_thread(functools.partial(
            N.add_task, platform.engine, folder=facts["folder"], words=words, start_now=True,
            asked_from=f"{ASKED_FROM_PREFIX}{who.channel}", report_json=json.dumps(report),
            local_only=facts.get("local_only") is True, continue_thread=work.thread_id,
        ))
        from ..daemon.routes.night import wake_night_loop

        wake_night_loop()
        if wait:
            return f"→ Queued in {work.name}.{wait} I'll tell you when it starts.", "queued"
        log.info("phone carry-on %s queued to start now", task.get("id"))
        return f"→ Carrying on in {work.name}.", "started"
    except N.NightRefused as exc:
        if str(exc) == N.CARD_ON_LIST:
            return ALREADY_GOING, "refused"
        return f"Nothing was started: {exc}", "refused"
    except Exception:  # noqa: BLE001 — the phone hears it, the log keeps why
        log.warning("a phone carry-on could not be started", exc_info=True)
        return "Nothing was started: Iron Jarvis could not keep the task. Try again.", "refused"


# --------------------------------------------------------------------------- #
# /code
# --------------------------------------------------------------------------- #

#: "/code website: fix it", "/code C:\\work\\site: fix it", "/code website
#: tonight: fix it". The folder is everything up to the first colon that is
#: followed by a space (a drive's "C:\\" never is); linear.
_CODE = re.compile(r"^(?P<folder>[^\n]{1,400}?)\s*:\s+(?P<words>.+)$", re.DOTALL)


#: 12-b: "stop 1", "stop #1", "cancel 1" (alone on the line; ``/code stop 1``
#: too). Linear.
_STOP = re.compile(r"^(?:stop|cancel)\s{1,3}#?(?P<n>\d{1,3})\s*[.!]?$", re.IGNORECASE)
#: 12-b: "/code 1: add a test for it" — carry row 1 on. Linear.
_CARRY = re.compile(r"^#?(?P<n>\d{1,3})\s*:\s+(?P<words>.+)$", re.DOTALL)


def parse_stop(text: str) -> "int | None":
    """The row number "stop 1" names, or None. Pure."""
    m = _STOP.match(str(text or "").strip())
    return int(m.group("n")) if m is not None else None


def parse_carry(rest: str) -> "tuple[int, str] | None":
    """``(row, words)`` from what follows ``/code`` when it is ``1: what to
    do next``, or None. Pure."""
    m = _CARRY.match(str(rest or "").strip())
    if m is None:
        return None
    words = m.group("words").strip()
    return (int(m.group("n")), words) if words else None


def means_carry(engine: Any, who: Asking, rest: str) -> bool:
    """Does ``/code 404: fix it`` mean row 404 of a list, or the used folder
    named "404"? A row of the sender's FRESH list wins; otherwise a used
    folder of that name is the folder (12-a's start); otherwise it is a
    carry-on (which says to send /code first, or that the number is not on
    the list). BLOCKING."""
    carry = parse_carry(rest)
    if carry is None:
        return False
    ids = listed(who)
    if ids is not None and 1 <= carry[0] <= len(ids):
        return True
    parsed = parse_code(rest)
    return not (parsed is not None and find_folder(engine, parsed[0]))


def parse_code(rest: str) -> "tuple[str, str, str] | None":
    """``(folder, words, when)`` from what follows ``/code``, or None."""
    m = _CODE.match(str(rest or "").strip())
    if m is None:
        return None
    folder = m.group("folder").strip()
    when = WHEN_NOW
    low = folder.lower()
    if low.endswith(" tonight"):
        folder, when = folder[: -len(" tonight")].strip(), WHEN_TONIGHT
    elif low.startswith("tonight "):
        folder, when = folder[len("tonight "):].strip(), WHEN_TONIGHT
    words = m.group("words").strip()
    if not folder or not words:
        return None
    return folder, words, when


def resolve_pc_folder(
    engine: Any,
    folder: str = "",
    *,
    fallback_workspace: str = "",
) -> "tuple[str, str]":
    """Resolve a folder named from PC Chat for a coding session.

    Accepts:
    1. A full local path that exists on disk and passes ``fs_policy.root_problem``;
    2. A short display name or basename matching one of the folders the user
       has used in Iron Jarvis (:func:`used_folders` / :func:`find_folder`);
    3. Otherwise *fallback_workspace* when *folder* is blank.

    Refuses network/UNC paths by text before touching disk. Returns
    ``(resolved_path, "")`` on success or ``("", plain_english_error)``.
    BLOCKING; never raises.
    """
    from pathlib import Path

    from ..core.fs_policy import root_problem
    from ..tools.base import _network_spelling

    raw = str(folder or "").strip()
    if raw:
        if _network_spelling(raw):
            return (
                "",
                "That folder is a network location on another computer; give a folder on this PC, "
                "starting with its drive (for example D:\\code\\shop).",
            )
        p = Path(raw)
        if p.is_absolute():
            prob = root_problem(str(p))
            if prob:
                return "", prob
            return str(p), ""
        # Short name: match against folders the user has used in Iron Jarvis.
        matches = find_folder(engine, raw) if engine is not None else []
        if len(matches) == 1:
            picked = str(matches[0].get("path") or "").strip()
            prob = root_problem(picked)
            return ("", prob) if prob else (picked, "")
        if len(matches) > 1:
            opts = ", ".join(where_words(str(m.get("path") or "")) for m in matches[:SHOWN_FOLDERS])
            return "", f"More than one folder matches '{raw}': {opts}. Give the full path instead."
        return "", f"No folder named '{raw}' was found among your Iron Jarvis folders. Give its full path."
    fb = str(fallback_workspace or "").strip()
    if fb:
        if _network_spelling(fb):
            return "", "This chat's folder is a network location; give a local folder path instead."
        prob = root_problem(fb)
        if not prob:
            return fb, ""
    return "", "Say which folder to open (its full path, or the name of a folder you have used in Iron Jarvis)."


__all__ = [
    "ASKED_FROM_PREFIX", "Asking", "CARD_TTL_S", "CODE_FOLDER_KIND", "CODE_START_KIND", "Card", "EVENT",
    "NOT_NOW", "START", "START_OPTIONS", "STEP_ENDED", "STEP_STARTED", "WHEN_NOW", "WHEN_TONIGHT",
    "after_pick", "ask_which", "asking", "card_words", "clean_folder_name", "deliver", "door_open",
    "ending_words", "find_folder", "from_phone", "from_words", "limit_wait_words", "none_words", "parse_code",
    "problem",
    "propose", "publish", "report_of", "reset_asking", "resolve_pc_folder", "set_asking", "start_from_card",
    "started_words",
    "used_folders", "uses_words", "where_words",
    # 12-b
    "ANSWER_KINDS", "CARRY_LOW_TRUST", "CARRY_ON", "CARRY_ON_OPTIONS", "CODE_CARRY_ON_KIND", "LIST_TTL_S", "Work",
    "carry_on", "carry_on_from_card", "carry_problem", "has_list", "list_mine", "list_words", "listed",
    "list_all", "listing", "means_carry", "my_works", "parse_carry", "parse_stop", "pick_work", "remember",
    "stop_listed",
    "work_line", "work_of",
]
