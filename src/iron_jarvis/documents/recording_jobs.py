"""Turning one recording into a transcript and notes: the tracked job (33-a).

One job per recording handed to a chat (``transcribe_recording``). It:

1. hears the recording with the transcriber the user picked
   (``recording.choose_transcriber``): the offline speech model in its OWN
   process (``ironjarvis.exe audio-worker`` / ``python -m
   iron_jarvis.audio_worker``, op ``transcribe_timed``), started through
   ``core/procs`` in the BACKGROUND LANE (below-normal priority) and killed
   as a tree when it stalls (:data:`STALL_S` with no progress) or passes its
   deadline (its length times :data:`RTF_CAP`); or the speech server chosen
   for voice, sent the recording in one-minute pieces through the SAME
   ``routes/voice.transcribe_clip`` dictation uses (which refuses one off the
   network under Local only), each piece only while the service chosen for
   voice is still the one the job started with;
2. writes ``<name> transcript.md`` in the chat's folder (a new file, never
   over another) and keeps each line as a ``sourcemark`` of kind ``time``
   (``kept``: it stays when the chat is deleted);
3. writes the notes (D-33.1): a model on this PC or your network when there
   is one, with no question; otherwise the chat's OWN model (the turn's
   choice, kept with the job as ``chat_model``; the default when the chat
   follows it), and only after the user's yes on the card, once per chat and
   provider (:func:`consent_given`); never in a Local only chat. Each item is checked
   BY CODE against the record of what was heard (``recording.check_notes``)
   and ``<name> notes.md`` is written;
4. comes home: the tool waits up to :data:`INLINE_WAIT_S` and, when the job
   is done by then, its result is the reply's. Otherwise the reply's card
   shows how far it is (``GET /documents/recording/{id}``, read only while
   the card is on screen) and the job writes ONE report into the chat when
   it ends (``agents/chat_delivery.report_to_chat``, kind ``recording``: a
   second report of the same recording the same day replaces the first).

State is a JSON file per job under ``<home>/recordings/`` (kept
:data:`RECORDING_DAYS` days, swept when a job is saved). A job the daemon was
running when it stopped is started again at the next boot, once
(:data:`MAX_ATTEMPTS`); the transcriber is chosen again then, with the
chat's Local only as it is now.

BLOCKING work (the child, the files, the state) runs in worker threads; the
job itself is a task on the daemon's loop.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..core.logging import get_logger
from ..fleet import speech_model as SM
from . import recording as R

log = get_logger("documents.recording")

#: How long ``transcribe_recording`` waits for the job before it hands the
#: reply the card (the job then comes home to the chat by itself).
INLINE_WAIT_S = 20.0
#: How long the worker may take to start (the frozen exe took 31-35 s on a
#: busy PC, 10-a) on top of its work.
WORKER_START_S = 45.0
#: The worker is stopped when its progress has not moved for this long.
STALL_S = 240.0
#: ...or when it has worked this many times the recording's length (plus
#: the start and :data:`DEADLINE_SLACK_S`).
RTF_CAP = 1.5
DEADLINE_SLACK_S = 60.0
#: How often a running job looks at the worker's progress.
POLL_S = 2.0
#: One notes call may take this long.
NOTES_CALL_TIMEOUT_S = 180.0
#: A job interrupted by a restart is started again this many times at most.
MAX_ATTEMPTS = 1
#: Job state is kept this many days.
RECORDING_DAYS = 30

STATUS_HEARING = "hearing"
STATUS_NOTES = "notes"
STATUS_ASK = "ask"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_UNDONE = "undone"
RUNNING = (STATUS_HEARING, STATUS_NOTES)

#: Why a job was stopped when the reply waiting for it was STOPPED (the
#: user's Stop, or the call's own deadline, whose record says the call was
#: stopped): :func:`reply_stopped`. (``undo``: its Undo; ``shutdown``: Iron
#: Jarvis closing.)
STOP_REPLY = "reply"
#: The card's Stop (or "stop it" in chat) while the NOTES are written (33-b):
#: nothing more is sent, the transcript stays. While the recording is being
#: HEARD the same press only ends the hearing (``Job.cut_short``): the part
#: heard so far is kept and its notes follow.
STOP_USER = "you"

#: The clock and the sleep a job waits with (tests inject both).
_clock: Callable[[], float] = time.monotonic
_sleep = asyncio.sleep

#: The daemon's deps (``_voice_backend``, ``_vosk_model_path``,
#: ``_VOICE_MAX_BYTES``, ``platform``), lent by ``create_app`` like the
#: phone poller's ``voice_deps``: a recording is heard with the same offline
#: model and the same chosen speech service as dictation.
_DEPS: Any = None


def lend_voice_deps(deps: Any) -> None:
    global _DEPS
    _DEPS = deps


def voice_deps() -> Any:
    return _DEPS


class NotesError(Exception):
    """The notes could not be written, in words."""


# --------------------------------------------------------------------------- #
# state on disk
# --------------------------------------------------------------------------- #
def jobs_dir(home: "str | Path") -> Path:
    return Path(home) / "recordings"


def _state_path(home: "str | Path", rid: str) -> Path:
    return jobs_dir(home) / f"{rid}.json"


def lines_path(home: "str | Path", rid: str) -> Path:
    """The record of what was heard (the notes are checked against THIS,
    never the transcript file the user may have edited)."""
    return jobs_dir(home) / f"{rid}.lines.json"


def progress_path(home: "str | Path", rid: str) -> Path:
    return jobs_dir(home) / f"{rid}.progress.json"


def partial_path(home: "str | Path", rid: str) -> Path:
    """The lines heard so far, one JSON line each, written by the worker as it
    hears them (33-b): a recording stopped part way keeps them. Removed when
    the hearing ends."""
    return jobs_dir(home) / f"{rid}.partial.jsonl"


def read_partial(home: "str | Path", rid: str) -> "tuple[list[R.Line], float]":
    """The lines the worker kept before it was stopped, and where the last of
    them ended (seconds). A line the stop cut in half is skipped. BLOCKING."""
    raw: list[dict[str, Any]] = []
    end = 0.0
    try:
        with open(partial_path(home, rid), encoding="ascii", errors="replace") as fh:
            for i, text in enumerate(fh):
                if i > 20000:
                    break
                try:
                    item = json.loads(text)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    raw.append(item)
                    try:
                        end = max(end, float(item.get("end") or item.get("start") or 0.0))
                    except (TypeError, ValueError):
                        pass
    except OSError:
        return [], 0.0
    lines = R.clean_lines(raw)
    return lines, min(end, float(R.MAX_AUDIO_S))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_state(home: "str | Path", state: "dict[str, Any]") -> None:
    """Write the job atomically; remove jobs older than :data:`RECORDING_DAYS`."""
    folder = jobs_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now_iso()
    target = _state_path(home, state["id"])
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)
    cutoff = time.time() - RECORDING_DAYS * 86400
    # (33-b: a part heard that a closed process left is swept with them.)
    for pattern in ("rec_*.json", "rec_*.partial.jsonl"):
        try:
            for i, old in enumerate(folder.glob(pattern)):
                if i > 2000:
                    break
                try:
                    if not old.name.startswith(state["id"]) and old.stat().st_mtime < cutoff:
                        old.unlink()
                except OSError:
                    continue
        except OSError:
            pass


def load_state(home: "str | Path", rid: str) -> "dict[str, Any] | None":
    if not R.valid_recording_id(rid):
        return None
    try:
        state = json.loads(_state_path(home, rid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) and state.get("id") == rid else None


def save_lines(home: "str | Path", rid: str, lines: "list[R.Line]") -> None:
    target = lines_path(home, rid)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps([{"start": ln.start, "text": ln.text} for ln in lines], ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, target)


def load_lines(home: "str | Path", rid: str) -> "list[R.Line]":
    try:
        raw = json.loads(lines_path(home, rid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return R.clean_lines(raw)


def read_progress(home: "str | Path", rid: str) -> "tuple[float, float] | None":
    try:
        raw = json.loads(progress_path(home, rid).read_text(encoding="ascii"))
        return float(raw.get("heard_s") or 0.0), float(raw.get("total_s") or 0.0)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def file_sha256(path: "str | Path") -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_new(target: Path, text: str) -> Path:
    """Write ``text`` into ``target`` as a NEW file (never over another):
    when the name was taken meanwhile, the next free ``(2)`` name. Returns
    where it landed. BLOCKING."""
    stem, suffix = target.stem, target.suffix
    candidate = target
    for n in range(2, 1001):
        try:
            with open(candidate, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            return candidate
        except FileExistsError:
            candidate = target.with_name(f"{stem} ({n}){suffix}")
    raise OSError(f"no free name for {target.name} in {target.parent}")


# --------------------------------------------------------------------------- #
# the card (the tool's result, the reply's card, GET /documents/recording/{id})
# --------------------------------------------------------------------------- #
def _masked(text: str) -> str:
    try:
        from ..detections.redact import mask

        return mask(text) if text else text
    except Exception:  # noqa: BLE001
        return text


def part_words(state: "dict[str, Any]") -> str:
    """How much of the recording was turned into text when it was not all of
    it, from the record: why the hearing ended part way (33-b: the user's
    Stop, a stall, a failure), or the bound. "" when it was heard whole."""
    if state.get("ended_words"):
        return str(state["ended_words"])
    if state.get("cut"):
        heard = float(state.get("heard_s") or 0.0)
        return (f"Only the first {R.length_words(heard)} of "
                f"{R.length_words(float(state.get('duration') or 0.0))} were turned into text.")
    return ""


def card_of(state: "dict[str, Any]") -> "dict[str, Any]":
    """What the card shows, from the job's own record (never the model's
    words). Items are secret-masked."""
    status = str(state.get("status") or STATUS_FAILED)
    tr = state.get("transcriber") if isinstance(state.get("transcriber"), dict) else {}
    on_pc = tr.get("kind") == R.THIS_PC
    heard, total = float(state.get("heard_s") or 0.0), float(state.get("total_s") or 0.0)
    items_raw = state.get("items") if isinstance(state.get("items"), dict) else {}
    items = {
        k: [{"time": str(it.get("time") or ""), "seconds": float(it.get("seconds") or 0.0),
             "note": _masked(str(it.get("note") or ""))[:300]}
            for it in (items_raw.get(k) or [])[: R.MAX_ITEMS] if isinstance(it, dict)]
        for k in R.KINDS
    }
    counts = state.get("counts") if isinstance(state.get("counts"), dict) else {}
    offer = state.get("offer") if isinstance(state.get("offer"), dict) and status == STATUS_ASK else None
    return {
        "kind": "recording",
        "recording_id": str(state.get("id") or ""),
        "source_name": str(state.get("source_name") or ""),
        "source": str(state.get("source") or ""),
        "status": status,
        "heard_s": round(heard, 1),
        "total_s": round(total, 1),
        "progress_words": R.minutes_words(heard, total),
        "who": str(tr.get("who") or ""),
        "on_this_pc": bool(on_pc),
        "made_words": R.here_words(tr.get("who")) if on_pc else (
            f"Turned into text by {tr.get('who') or 'the speech service'}, chosen in Settings."),
        "transcriber_note": str(tr.get("note") or ""),
        "transcript": str(state.get("transcript") or "") if state.get("transcript_written") else "",
        "notes": str(state.get("notes") or "") if state.get("notes_written") else "",
        "words": int(state.get("words") or 0),
        "length_words": R.length_words(float(state.get("duration") or total or heard)),
        "cut_words": part_words(state),
        # 33-b: the card's Stop (while it is heard or its notes are written),
        # and "Stopping" once it was pressed, until the record moves on.
        "stoppable": status in RUNNING and not state.get("stop_asked"),
        "stopping": status in RUNNING and bool(state.get("stop_asked")),
        # 33-b: how the panel beside the chat plays it (a time is pressed).
        "media": R.media_kind(str(state.get("source_name") or "")),
        "notes_by": str(state.get("notes_by") or ""),
        "counts": {k: int(counts.get(k) or 0) for k in (*R.KINDS, "dropped")},
        "counts_words": R.counts_words(counts) if state.get("notes_written") else "",
        "dropped_words": R.dropped_words(int(counts.get("dropped") or 0)) if state.get("notes_written") else "",
        "who_owes_words": R.WHO_OWES_WORDS,
        "items": items,
        "offer": ({"provider": str(offer.get("provider") or ""), "model": offer.get("model") or None,
                   "name": str(offer.get("name") or ""), "words": int(state.get("words") or 0)}
                  if offer else None),
        "notes_why": str(state.get("notes_why") or ""),
        "error": str(state.get("error") or ""),
        # 33-c (D-33.2): the once-only offer of the large speech model, drawn
        # by the card itself (never left to the reply's wording); only on the
        # card it was taken for (a late one rides the report instead).
        "speech_model_offer": (str(state.get("speech_model_offer") or "")
                               if state.get("speech_model_offer_at") == OFFER_ON_CARD else ""),
    }


#: 33-c (D-33.2): where the once-only offer of the large speech model was
#: shown: on the card the call drew, or in the report that brought a job
#: still working at the call's end home.
OFFER_ON_CARD = "card"
OFFER_IN_REPORT = "report"


async def take_speech_offer(env: "Env", state: "dict[str, Any]", *, at: str) -> str:
    """33-c (D-33.2): the once-only offer of the large speech model, for a
    recording longer than ``SM.LONG_SECONDS`` heard by the SMALL model on
    this PC, in a chat a person is in (``speech_offer_ok``: a card is drawn
    there; never a phone's answer or a run nobody watches). The offer's mark
    is taken under the speech model's lock (``SM.take_offer``), so between
    the call's card and the job's report it is shown exactly once; the words
    are kept on the record with where they were shown (``at``). ``""`` every
    other time."""
    if not state.get("speech_offer_ok") or state.get("speech_model_offer") or state.get("status") == STATUS_FAILED:
        return ""
    tr = state.get("transcriber") if isinstance(state.get("transcriber"), dict) else {}
    if tr.get("kind") != R.THIS_PC or tr.get("who") == R.LARGE_WHO:
        return ""
    try:
        seconds = float(state.get("duration") or state.get("total_s") or 0.0)
    except (TypeError, ValueError):
        return ""
    if not await asyncio.to_thread(SM.take_offer, env.home, seconds):
        return ""
    words = SM.offer_words(await asyncio.to_thread(SM.total_ram))
    state["speech_model_offer"] = words
    state["speech_model_offer_at"] = at
    return words


# --------------------------------------------------------------------------- #
# the notes model (D-33.1)
# --------------------------------------------------------------------------- #
def chat_model_of(state: "dict[str, Any]") -> "tuple[str, str | None] | None":
    """The model the chat the recording was handed in uses (``(provider,
    model)``, kept with the job from the turn's own choice), or None."""
    raw = state.get("chat_model")
    if isinstance(raw, (list, tuple)) and len(raw) == 2 and str(raw[0] or "").strip():
        return str(raw[0]).strip(), (str(raw[1] or "").strip() or None)
    return None


def _named_chat_provider(chat: "tuple[str, str | None] | None") -> str:
    """The chat's own provider when the chat NAMES one ("" for the default,
    Auto, or the demo model: those follow the default route)."""
    provider = str((chat or ("", None))[0] or "").strip()
    return "" if provider.lower() in ("", "auto", "mock") else provider


def notes_choice(router: Any, config: Any, *, local_only: bool,
                 chat: "tuple[str, str | None] | None" = None) -> "dict[str, Any] | None":
    """Who writes the notes (D-33.1). A model on this PC or your network first
    (the extracting role's model when it is one, else the chat's own model,
    else the default, else the first connected): ``local: True``, no
    question. None of those: under Local only, None (nobody); otherwise THE
    CHAT'S OWN MODEL, ``local: False``, used only after the user's yes on
    the card. ``chat`` is the ``(provider, model)`` the chat named; a chat on
    the default or on Auto uses the default (or, under Auto, the first
    connected one, by name). A chat whose own model is not available gets
    None, never another cloud model in its place. The demo model never
    writes notes. BLOCKING (availability probes)."""
    from ..providers.egress import friendly_name, stays_on_this_network

    if router is None:
        return None
    manager = getattr(router, "manager", None)
    named = _named_chat_provider(chat)
    named_model = (chat[1] if chat else None) or None
    candidates: list[tuple[str, "str | None"]] = []
    try:
        from ..providers.roles import resolve_role

        llm = resolve_role(config, manager, "extract", fallback_provider=None, fallback_model=None)
        if getattr(llm, "applied", False) and llm.provider:
            candidates.append((str(llm.provider), llm.model or None))
    except Exception:  # noqa: BLE001 — no role: the default route
        pass
    if named and named not in [c[0] for c in candidates]:
        candidates.append((named, named_model))
    try:
        default = str(router.default_provider or "")
    except Exception:  # noqa: BLE001
        default = ""
    try:
        order = [default, *router._candidate_order()]  # noqa: SLF001
    except Exception:  # noqa: BLE001
        order = [default]
    from ..fleet.registry import may_pick_by_itself

    route: list[tuple[str, "str | None"]] = []
    for p in order:
        if p and p not in ("mock", "auto") and p not in [c[0] for c in route]:
            # Next leaps 42-a review round 5: a model a paired computer shares
            # writes the notes only as the chat's OWN model (named, or the
            # default the chat is on), never as a stand-in for another pick.
            if not may_pick_by_itself(p) and (named or p != default):
                continue
            route.append((p, None))
    for p, m in route:
        if p not in [c[0] for c in candidates]:
            candidates.append((p, m))

    def _up(provider: str) -> bool:
        try:
            return bool(router._safe_available(provider))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            return False

    for provider, model in candidates:
        if provider in ("mock", "auto") or not _up(provider):
            continue
        if stays_on_this_network(provider, manager, config, str(model or "")):
            return {"provider": provider, "model": model, "name": friendly_name(provider, manager), "local": True}
    if local_only:
        return None
    # The cloud: the chat's own model, and no other (D-33.1).
    cloud = [(named, named_model)] if named else route
    for provider, model in cloud:
        if provider in ("mock", "auto") or not _up(provider):
            continue
        return {"provider": provider, "model": model, "name": friendly_name(provider, manager), "local": False}
    return None


def _consent_path(home: "str | Path") -> Path:
    return jobs_dir(home) / "consent.json"


def consent_given(home: "str | Path", thread_id: str, provider: str) -> bool:
    """Did the user say yes, in THIS chat, to sending a recording's
    transcript to ``provider`` for its notes? (Once per chat and PROVIDER:
    the yes is for the company the transcript goes to, so a yes for Claude
    is not a yes for ChatGPT, and it holds for every Claude model in that
    chat.) BLOCKING."""
    if not thread_id or not provider:
        return False
    try:
        raw = json.loads(_consent_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    given = raw.get(thread_id) if isinstance(raw, dict) else None
    return isinstance(given, dict) and provider in given


_CONSENT_LOCK = threading.Lock()


def keep_consent(home: "str | Path", thread_id: str, provider: str) -> None:
    if not thread_id or not provider:
        return
    with _CONSENT_LOCK:
        _keep_consent(home, thread_id, provider)


def _keep_consent(home: "str | Path", thread_id: str, provider: str) -> None:
    target = _consent_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    raw.setdefault(thread_id, {})[provider] = _now_iso()
    # Bounded: the newest 500 chats.
    if len(raw) > 500:
        for key in list(raw)[: len(raw) - 500]:
            raw.pop(key, None)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(raw), encoding="utf-8")
    os.replace(tmp, target)


def _safe_recording_exc(exc: BaseException) -> str:
    """Scrub credentials/URL userinfo from exception text before persisting or
    showing it on a recording card or chat message (C19-B13)."""
    from ..detections.redact import mask as redact_mask

    text = redact_mask(str(exc or ""))
    return " ".join(text.split())[:200]


async def _ask_notes_model(router: Any, choice: "dict[str, Any]", prompt: str, *, local_only: bool) -> str:
    """ONE bounded notes call, PINNED to the model the choice named (the
    router raises instead of moving the transcript to another model)."""
    from ..providers.adapters.base import LLMMessage
    from ..providers.egress import friendly_name, local_only_scope, refusal_of

    name = str(choice.get("name") or "") or "the model"
    try:
        with local_only_scope(local_only):
            route = await asyncio.wait_for(
                router.complete(system=R.NOTES_SYSTEM, messages=[LLMMessage(role="user", content=prompt)],
                                tools=[], task_class="extract", provider=choice["provider"],
                                model=choice.get("model"), pin=True),
                timeout=NOTES_CALL_TIMEOUT_S,
            )
    except asyncio.TimeoutError as exc:
        raise NotesError(f"{name} did not answer within {int(NOTES_CALL_TIMEOUT_S)} seconds.") from exc
    except Exception as exc:  # noqa: BLE001 — a model that is down is said, by name
        refused = refusal_of(exc)
        if refused is not None:
            who = friendly_name(refused.provider, getattr(router, "manager", None))
            raise NotesError(f"This chat is Local only, and {who} is not on this PC or your network. "
                             "Nothing was sent.") from exc
        raise NotesError(f"{name} did not answer ({type(exc).__name__}: {_safe_recording_exc(exc)}).") from exc
    if getattr(route, "provider", "") == "mock":
        raise NotesError("Only the demo model answered, and made-up notes of a real recording are worse "
                         "than none.")
    return (getattr(getattr(route, "response", None), "text", "") or "").strip()


# --------------------------------------------------------------------------- #
# the job
# --------------------------------------------------------------------------- #
@dataclass
class Env:
    """What a job reaches: the database, the bus, the config, the router."""

    engine: Any
    event_bus: Any
    config: Any
    router_resolver: "Callable[[], Any] | None" = None

    @property
    def home(self) -> Path:
        return Path(self.config.home)

    def router(self) -> Any:
        try:
            return self.router_resolver() if callable(self.router_resolver) else None
        except Exception:  # noqa: BLE001
            return None


@dataclass
class Job:
    """One job this process is running."""

    state: dict[str, Any]
    env: Env
    transcriber: "R.Transcriber | None" = None
    task: "asyncio.Task | None" = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    #: The tool stopped waiting: the job's end is reported into the chat.
    detached: bool = False
    #: The worker process (for a stop); None between processes.
    proc: Any = None
    stopped: str = ""
    #: Waiting for a free worker (:data:`MAX_WORKERS`): the stall and the
    #: deadline count from when its own worker starts.
    waiting: bool = False
    #: 33-b: the HEARING was ended part way, and why (``R.ENDED_YOU``: the
    #: user's Stop; ``R.ENDED_STALL`` / ``R.ENDED_DEADLINE``: the worker's
    #: own bounds). Unlike ``stopped`` it ends only the hearing: the part
    #: heard so far is kept and its notes follow.
    cut_short: str = ""
    #: Saves of this job's record, one at a time (:func:`_save`), per loop.
    save_lock: "tuple[Any, asyncio.Lock] | None" = None
    #: Its task was cancelled after a Stop and it ended in words as it
    #: unwound (:func:`_end_stopped`); :func:`_stopped` saves and reports it.
    ended_by_stop: bool = False
    #: C6-A8 (P0): Snapshot of the starting turn's Client Wall so transcript
    #: and notes checks hold even if notes run later in a separate task.
    wall_turn: Any = None
    wall_owner_screen: bool = False

    @property
    def id(self) -> str:
        return str(self.state.get("id") or "")


def _serialize_wall_turn(turn: Any, *, owner_screen: bool = False) -> dict[str, Any]:
    """Serialize a ``TurnWall`` + ``owner_screen`` flag into ``state['wall_turn']``
    so detached flows (``notes_after_yes``, ``reconcile_at_boot``) restore the
    exact Client Wall posture."""
    owner_val = getattr(turn, "owner", None)
    return {
        "ok": bool(getattr(turn, "ok", False)),
        "outside": bool(getattr(turn, "outside", False)),
        "owner": (str(owner_val) if owner_val is not None else None),
        "spans": bool(getattr(turn, "spans", False)),
        "folder_key": str(getattr(turn, "folder_key", "") or ""),
        "named": sorted(str(x) for x in (getattr(turn, "named", None) or ()) if x),
        "owner_screen": bool(owner_screen),
    }


def capture_wall_into_state(state: "dict[str, Any]") -> tuple[Any, bool]:
    """Snapshot the active Client Wall into ``state['wall_turn']`` and return
    ``(turn, owner_screen)``."""
    from ..workmap.clients import wall as _wall

    cur_turn = _wall.current()
    cur_owner = bool(_wall.on_owner_screen())
    state["wall_turn"] = _serialize_wall_turn(cur_turn, owner_screen=cur_owner)
    return cur_turn, cur_owner


def _wall_check_recording_text(job: Job, text: str) -> tuple[bool, str]:
    """C6-A8 (P0): Verify transcribed audio or generated notes against the
    Client Wall BEFORE persisting workspace deliverables. Restores the
    persisted ``state['wall_turn']`` snapshot when ``job.wall_turn`` is None
    (``notes_after_yes``, ``reconcile_at_boot``), falling back to
    ``wall.turn_wall(env.engine, state['workspace'], '')`` for legacy on-disk
    states that predate ``wall_turn``. BLOCKING."""
    from types import SimpleNamespace

    from ..workmap.clients import NO_CLIENT as _NO_CLIENT
    from ..workmap.clients import TurnWall as _TurnWall
    from ..workmap.clients import wall as _wall
    from .tools import _wall_check_text

    source = Path(str(job.state.get("source") or job.state.get("transcript") or "recording.m4a"))
    ws_raw = str(job.state.get("workspace") or "").strip()
    ctx = SimpleNamespace(
        engine=getattr(job.env, "engine", None),
        workspace=Path(ws_raw),
    )
    if job.wall_owner_screen:
        return True, ""
    if job.wall_turn is not None:
        if _wall.on_owner_screen():
            return True, ""
        with _wall.turn_scope(job.wall_turn):
            return _wall_check_text(source, text, ctx)

    # Detached / reloaded jobs (notes_after_yes, reconcile_at_boot) have
    # job.wall_turn == None: restore persisted state["wall_turn"] first.
    if "wall_turn" in job.state:
        raw_snap = job.state.get("wall_turn")
        if not isinstance(raw_snap, dict):
            with _wall.turn_scope(_TurnWall(ok=False)):
                return _wall_check_text(source, text, ctx)
        if raw_snap.get("owner_screen") is True:
            return True, ""
        restored = _TurnWall(
            owner=(str(raw_snap["owner"]) if raw_snap.get("owner") is not None else None),
            spans=bool(raw_snap.get("spans", False)),
            named=frozenset(str(x) for x in (raw_snap.get("named") or ()) if x),
            ok=bool(raw_snap.get("ok", False)),
            folder_key=str(raw_snap.get("folder_key") or ""),
            outside=bool(raw_snap.get("outside", False)),
        )
        with _wall.turn_scope(restored):
            return _wall_check_text(source, text, ctx)

    # Legacy on-disk state with no persisted wall_turn: honor any explicit active
    # turn_scope/owner_screen, otherwise derive wall.turn_wall from workspace.
    if (
        not _wall.on_owner_screen()
        and _wall.current() == _NO_CLIENT
        and ws_raw
        and getattr(job.env, "engine", None) is not None
    ):
        fallback = _wall.turn_wall(job.env.engine, ws_raw, "")
        with _wall.turn_scope(fallback):
            return _wall_check_text(source, text, ctx)
    return _wall_check_text(source, text, ctx)


_LIVE: dict[str, Job] = {}
#: Finished jobs are kept in memory only while a new chat's link may still
#: bring their report home (:func:`home_turn`), and at most this many; the
#: rest are read from their state on disk.
KEEP_FINISHED = 50


def _track(job: Job) -> None:
    """Track ``job``, and let go of finished jobs that wait for nothing."""
    waiting: list[str] = []
    for rid, old in list(_LIVE.items()):
        if old.task is None or not old.task.done():
            continue
        st = old.state
        if old.detached and not st.get("homed") and not st.get("thread_id") and not _undone(old):
            waiting.append(rid)
        else:
            _LIVE.pop(rid, None)
    for rid in waiting[: max(0, len(waiting) - KEEP_FINISHED)]:
        _LIVE.pop(rid, None)
    _LIVE[job.id] = job


def live(rid: str) -> "Job | None":
    return _LIVE.get(rid)


def live_ids() -> list[str]:
    return [rid for rid, job in _LIVE.items() if job.task is not None and not job.task.done()]


def _lock_of(job: Job) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    held = job.save_lock
    if held is None or held[0] is not loop:
        held = job.save_lock = (loop, asyncio.Lock())
    return held[1]


async def _save(job: Job) -> None:
    """Write the job's record, ONE save at a time and each from a copy taken
    when its turn comes (33-b): a save started by the card's Stop and one by
    the job itself never land out of order (an older record written last
    would bring back a step the job had left), and the record is never read
    by the writing thread while the loop changes it."""
    async with _lock_of(job):
        snap = copy.deepcopy(job.state)
        await asyncio.to_thread(save_state, job.env.home, snap)
        job.state["updated_at"] = snap.get("updated_at")


def new_state(*, source: Path, sha256: str, workspace: Path, thread_id: str, turn_id: str,
              local_only: bool, transcriber: R.Transcriber, transcript: Path, notes: Path,
              chat_model: "tuple[str, str] | None" = None) -> "dict[str, Any]":
    chat = [str(chat_model[0] or ""), str(chat_model[1] or "")] if chat_model else None
    return {
        "id": R.new_recording_id(),
        "version": 1,
        "created_at": _now_iso(),
        "source": str(source),
        "source_name": source.name,
        "sha256": sha256,
        "workspace": str(workspace),
        "thread_id": str(thread_id or ""),
        "turn_id": str(turn_id or ""),
        # The model the chat uses (the turn's own choice): the one a cloud
        # notes offer names (D-33.1). None = the chat follows the default.
        "chat_model": chat if chat and chat[0] else None,
        "local_only": local_only is True,
        "transcriber": transcriber.as_dict(),
        "status": STATUS_HEARING,
        "heard_s": 0.0,
        "total_s": 0.0,
        "duration": 0.0,
        "transcript": str(transcript),
        "notes": str(notes),
        "transcript_written": False,
        "notes_written": False,
        "hashes": {},
        "attempts": 1,
        "homed": False,
    }


def start(env: Env, state: "dict[str, Any]", transcriber: R.Transcriber) -> Job:
    """Start the job's task on the running loop and track it."""
    cur_turn, cur_owner = capture_wall_into_state(state)
    job = Job(
        state=state,
        env=env,
        transcriber=transcriber,
        wall_turn=cur_turn,
        wall_owner_screen=cur_owner,
    )
    _track(job)
    job.task = asyncio.get_running_loop().create_task(_run(job), name=f"recording:{job.id}")
    return job


async def wait_inline(job: Job, timeout: float) -> bool:
    """Wait up to ``timeout`` for the job; True when it ended. On False the
    job is DETACHED: its end is reported into the chat. Decided with no
    await between the look and the mark, so a job that ends at that moment
    is either in the reply or in the chat, never neither."""
    try:
        await asyncio.wait_for(asyncio.shield(job.done.wait()), timeout=timeout)
    except asyncio.TimeoutError:
        pass
    if job.done.is_set():
        return True
    job.detached = True
    return False


async def _run(job: Job, kept: "tuple[list[R.Line], float, float, bool, str] | None" = None) -> None:
    """The job's steps. ``kept`` (33-b): the part heard before a Stop that
    Iron Jarvis closed on (:func:`_end_asked_stop`): nothing is heard again."""
    try:
        if kept is None:
            await _hear(job)
        else:
            await _keep_heard(job, kept)
        if job.state.get("status") == STATUS_NOTES:
            await _notes(job)
        if _end_stopped(job):
            await _save(job)
    except asyncio.CancelledError:
        # The daemon is stopping: the state stays "hearing" or "notes", and
        # the next boot starts it again (MAX_ATTEMPTS). A job a Stop cancelled
        # ends in words NOW, before anyone waiting on it reads it
        # (``_stopped`` saves and reports it).
        job.ended_by_stop = _end_stopped(job)
        job.done.set()
        raise
    except Exception as exc:  # noqa: BLE001 — a job always ends in words
        log.warning("recording %s failed", job.id, exc_info=True)
        why = f"{type(exc).__name__}: {_safe_recording_exc(exc)}"
        if job.state.get("transcript_written"):
            # The transcript is already a file in the chat's folder: only the
            # notes failed (say, a disk or permission error on the notes file).
            _set_status(job, STATUS_DONE)
            job.state["notes_why"] = f"The notes were not written ({why}). The transcript is saved."
        else:
            _set_status(job, STATUS_FAILED)
            job.state["error"] = job.state.get("error") or (
                f"{job.state.get('source_name')} could not be turned into text ({why}). Nothing was saved.")
        try:
            await _save(job)
        except Exception:  # noqa: BLE001
            pass
    job.done.set()
    if job.detached:
        await _report(job)


def _fail(job: Job, words: str) -> None:
    """The job ends in ``words``; a job its Undo stopped ends UNDONE (no
    report: the user took it back)."""
    job.state["status"] = STATUS_UNDONE if job.stopped == "undo" else STATUS_FAILED
    job.state["error"] = words


def _undone(job: Job) -> bool:
    """Did the user's Undo stop this job? (``stop(rid, "undo")``, which the
    tool's ``revert`` calls once the files written so far are found unchanged,
    before it removes them.)"""
    return job.stopped == "undo" or job.state.get("status") == STATUS_UNDONE


def _set_status(job: Job, status: str) -> None:
    """Every step that ends sets its status HERE: a job its Undo stopped stays
    undone, whichever step was ending when the press came (the notes model
    answering, the notes file being written)."""
    job.state["status"] = STATUS_UNDONE if _undone(job) else status


def _end_stopped(job: Job) -> bool:
    """A job its REPLY's Stop stopped (:data:`STOP_REPLY`) that is still in a
    working step ends HERE, in words, so its record never says it is still
    working and the next boot does not start it again: a transcript already
    written stays ("The transcript is saved"; the notes were not written),
    otherwise nothing was saved. True when it ended here (the caller saves)."""
    st = job.state
    if job.stopped not in (STOP_REPLY, STOP_USER) or _undone(job) or st.get("status") not in RUNNING:
        return False
    if st.get("transcript_written"):
        st["status"] = STATUS_DONE
        st["offer"] = None
        st["stop_asked"] = False
        if not st.get("notes_written"):
            st["notes_why"] = (STOPPED_NOTES_WORDS if job.stopped == STOP_USER else
                               "The notes were not written: the reply was stopped. The transcript is saved.")
    else:
        _fail(job, _stopped_words(job))
    return True


#: 33-b: the notes stopped by the card's Stop (or "stop it" in chat).
STOPPED_NOTES_WORDS = "The notes were not written: you stopped them. The transcript is saved."


# -- hearing ------------------------------------------------------------------
def _worker_argv() -> list[str]:
    from ..comm.voice_note import _worker_argv as argv

    return argv()


#: At most this many recordings are worked on at once: each worker holds the
#: speech model in its own memory. The rest wait their turn (light on the PC)
#: ON THE EVENT LOOP (:func:`_work`): a recording waiting for a place holds no
#: thread of the daemon's shared pool, so saves, reads and every other
#: ``asyncio.to_thread`` never queue behind recordings that wait.
MAX_WORKERS = 2
#: The places, one set per event loop (the daemon runs one; each test its own).
_PLACES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()
#: How often a waiting job looks whether it was stopped meanwhile.
WAIT_POLL_S = 1.0


def _places() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    places = _PLACES.get(loop)
    if places is None:
        places = _PLACES[loop] = asyncio.Semaphore(MAX_WORKERS)
    return places


#: 33-c: the one place for a worker with the large speech model, per loop.
_LARGE_PLACE: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _large_place() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    place = _LARGE_PLACE.get(loop)
    if place is None:
        place = _LARGE_PLACE[loop] = asyncio.Semaphore(1)
    return place


def _let_go(places: asyncio.Semaphore, take: "asyncio.Future") -> None:
    """A place taken (or being handed over) for a job that will not use it
    goes back: a cancelled ``acquire`` gives back one it was being handed."""
    if not take.done():
        take.cancel()
    elif not take.cancelled() and take.exception() is None:
        places.release()


async def _take_place(job: Job, places: "asyncio.Semaphore | None" = None) -> "asyncio.Semaphore | None":
    """Wait, on the loop and in the order the jobs asked, for one of the
    :data:`MAX_WORKERS` places (or of ``places``); None when the job was
    stopped meanwhile (it starts nothing). The caller gives back the place it
    got."""
    if job.stopped or job.cut_short:
        return None
    places = places if places is not None else _places()
    take = asyncio.ensure_future(places.acquire())
    job.waiting = True
    try:
        while not take.done() and not job.stopped and not job.cut_short:
            await asyncio.wait({take}, timeout=WAIT_POLL_S)
    except BaseException:  # the daemon stopping while it waits
        _let_go(places, take)
        raise
    finally:
        job.waiting = False
    if job.stopped or job.cut_short:
        # Stopped while it waited (33-b: the card's Stop too): it starts nothing.
        _let_go(places, take)
        return None
    return places


def _worker_ended(places: asyncio.Semaphore, work: "asyncio.Future") -> None:
    places.release()
    if not work.cancelled():
        work.exception()  # read: an end nobody awaits any more is not logged as lost


async def _work(job: Job, request: dict, timeout: float, *, large: bool = False) -> "dict | None":
    """One request to a fresh worker (:func:`_run_worker`) once one of the
    :data:`MAX_WORKERS` places is free; ``None`` on any failure, and for a
    job stopped while it waits. Only the running worker holds a thread; its
    place is given back when its process has ended, also when the job is
    cancelled meanwhile (never a third worker at once). 33-c: a worker with
    the large speech model first takes the ONE large place (its memory is
    many times the small model's), so two never run at once."""
    one = None
    if large:
        one = await _take_place(job, _large_place())
        if one is None:
            return None
    try:
        places = await _take_place(job)
    except BaseException:
        if one is not None:
            one.release()
        raise
    if places is None:
        if one is not None:
            one.release()
        return None
    work = asyncio.ensure_future(asyncio.to_thread(_run_worker, job, request, timeout))
    work.add_done_callback(lambda f: _worker_ended(places, f))
    if one is not None:
        work.add_done_callback(lambda f: one.release())
    return await asyncio.shield(work)


def _run_worker(job: Job, request: dict, timeout: float) -> "dict | None":
    """One request to a fresh worker, in the background lane; ``None`` on any
    failure (a stall or a stop kills its tree). BLOCKING: the job reaches it
    through :func:`_work`, which holds the place."""
    from ..core import procs

    def _spawned(proc: Any) -> bool:
        job.proc = proc
        return bool(job.stopped or job.cut_short)

    try:
        with procs.background_lane(True):
            result = procs.run(_worker_argv(), timeout=timeout, input=json.dumps(request).encode("ascii"),
                               on_spawn=_spawned)
    except Exception:  # noqa: BLE001 — a missing program, a refused spawn
        log.warning("recording: the audio worker could not start")
        return None
    finally:
        job.proc = None
    if result.timed_out or result.returncode != 0:
        return None
    try:
        out = json.loads(result.stdout.decode("ascii", errors="replace") or "null")
    except Exception:  # noqa: BLE001
        return None
    return out if isinstance(out, dict) else None


def _stop_worker(job: Job, why: str) -> None:
    job.stopped = job.stopped or why
    proc = job.proc
    if proc is not None:
        from ..core import procs

        procs.kill_tree(proc)


def _stop_hearing(job: Job, why: str) -> None:
    """End the HEARING part way (33-b): the worker's tree is killed (or, for
    a speech server, no further piece is sent), and the lines heard so far
    are kept (:func:`_part_heard`). ``why``: ``R.ENDED_YOU`` (the card's
    Stop, or "stop it" in chat), ``R.ENDED_STALL`` or ``R.ENDED_DEADLINE``.
    The first reason stays. Called on the loop, with no await between the
    look and the mark."""
    job.cut_short = job.cut_short or why
    proc = job.proc
    if proc is not None:
        from ..core import procs

        procs.kill_tree(proc)


async def _watch(job: Job, fut: "asyncio.Future", *, start_s: float = WORKER_START_S,
                 rtf_cap: float = RTF_CAP) -> None:
    """While the worker runs: its progress into the state, and a stop when
    it stalls or passes its deadline (33-c: the large speech model's own
    ``start_s`` and ``rtf_cap``)."""
    home = job.env.home
    started = _clock()
    last_heard, last_move = -1.0, started
    while not fut.done():
        try:
            await asyncio.wait_for(asyncio.shield(fut), timeout=POLL_S)
        except asyncio.TimeoutError:
            pass
        except Exception:  # noqa: BLE001 — the worker's own end is read by the caller
            return
        if fut.done():
            return
        now = _clock()
        if job.waiting:
            # Its turn has not come (MAX_WORKERS): the stall and the deadline
            # count from when its own worker starts.
            started = last_move = now
            continue
        got = await asyncio.to_thread(read_progress, home, job.id)
        if got is not None:
            heard, total = got
            if total and not job.state.get("total_s"):
                job.state["total_s"] = total
            if heard > last_heard:
                last_heard, last_move = heard, now
                job.state["heard_s"] = heard
        total = float(job.state.get("total_s") or 0.0)
        limit = start_s + (total or R.MAX_AUDIO_S) * rtf_cap + DEADLINE_SLACK_S
        # 33-b: the worker's own bounds end the HEARING; what it heard before
        # them is kept (``_part_heard``), as for the card's Stop.
        if now - started > limit:
            _stop_hearing(job, R.ENDED_DEADLINE)
        elif now - last_move > STALL_S + (start_s if last_heard < 0 else 0.0):
            _stop_hearing(job, R.ENDED_STALL)


def _stopped_words(job: Job) -> str:
    """A job stopped with NOTHING kept: a take-back (its Undo, its reply's
    Stop), or a hearing ended part way before a line was heard (33-b)."""
    name = job.state.get("source_name")
    at = R.minutes_words(float(job.state.get("heard_s") or 0.0), float(job.state.get("total_s") or 0.0))
    if job.stopped == "undo":
        return f"Stopped: the transcript of {name} was undone."
    if job.stopped == STOP_REPLY:
        return f"Turning {name} into text was stopped with the reply, after {at}. Nothing was saved."
    if job.cut_short == R.ENDED_YOU:
        return f"You stopped turning {name} into text before any words were heard in it. Nothing was saved."
    if job.cut_short == R.ENDED_DEADLINE:
        return (f"The offline speech model took too long on {name} and was stopped after {at}. "
                "Nothing was saved.")
    return (f"The offline speech model stopped making progress on {name} after {at}, and was stopped. "
            "Nothing was saved.")


def _part_heard(job: Job, lines: "list[R.Line]", end: float, why: str, *,
                detail: str = "") -> "tuple[list[R.Line], float, float, bool, str] | None":
    """33-b: hearing ended part way (``why``). The lines heard so far are
    kept, with words saying why it ended and how much was heard: the job goes
    on to the transcript and the notes as for a whole recording. None (the
    job FAILS in words, nothing saved) when no line was heard."""
    st = job.state
    if not lines:
        return None
    heard = max(float(st.get("heard_s") or 0.0), float(end or 0.0), lines[-1].start)
    duration = max(float(st.get("total_s") or 0.0), float(st.get("duration") or 0.0), heard)
    return lines, heard, duration, True, R.ended_words(why, heard, duration, detail=detail)


async def _hear(job: Job) -> None:
    tr = job.transcriber
    if tr is None:
        _fail(job, "No transcriber was chosen. Nothing was sent anywhere.")
        return
    if tr.kind == R.THIS_PC:
        got = await _hear_here(job, tr)
    else:
        got = await _hear_by_service(job, tr)
    await _keep_heard(job, got)


async def _keep_heard(job: Job, got: "tuple[list[R.Line], float, float, bool, str] | None") -> None:
    """What was heard becomes the transcript (the whole recording, or, 33-b,
    the part heard before it ended early), then the job moves to its notes."""
    if got is None:
        await _save(job)
        return
    lines, heard, duration, cut, ended = got
    if job.stopped:
        _fail(job, _stopped_words(job))
        await _save(job)
        return
    job.state.update({"heard_s": heard, "duration": duration, "total_s": duration if duration else heard,
                      "cut": bool(cut), "words": R.word_count(lines), "lines": len(lines),
                      # 33-b: the hearing ended part way, why, and in what words
                      # ("" = it was heard to its end, or to the bound).
                      "ended_early": bool(ended), "ended_words": ended,
                      "ended_by": (job.cut_short or R.ENDED_FAILED) if ended else ""})
    # C6-A8 (P0): Verify produced transcript against the Client Wall BEFORE
    # writing workspace deliverables or saving lines.
    tr_meta = job.state.get("transcriber") or {}
    preview_text = R.transcript_markdown(
        job.state["source_name"], lines,
        who=str(tr_meta.get("who") or ""),
        on_this_pc=tr_meta.get("kind") == R.THIS_PC,
        duration=float(job.state.get("duration") or job.state.get("heard_s") or 0.0),
        heard=float(job.state.get("heard_s") or 0.0),
        cut=bool(job.state.get("cut")),
        ended=str(job.state.get("ended_words") or ""),
    )
    w_ok, w_err = await asyncio.to_thread(_wall_check_recording_text, job, preview_text)
    if not w_ok:
        _fail(job, w_err)
        await _save(job)
        return
    await asyncio.to_thread(_write_transcript, job, lines)
    # 33-b: a Stop of the hearing is answered now (the hearing is over); one
    # pressed while the transcript was written came after the hearing, so the
    # notes go on and the card offers Stop for them. With no await between
    # this and the status, the card never shows "Stopping" over the notes.
    job.state["stop_asked"] = False
    job.cut_short = ""
    # An Undo pressed while the transcript was being written: undone, and no
    # notes are written (``_run`` goes on to the notes only from "notes").
    _set_status(job, STATUS_NOTES)
    await _save(job)


async def _hear_here(job: Job, tr: R.Transcriber) -> "tuple[list[R.Line], float, float, bool, str] | None":
    """The offline model, in its own process. Returns ``(lines, heard,
    duration, cut, ended)``; ``ended`` (33-b) says in words why the hearing
    ended part way ("" when the worker heard it to its end or its bound).
    None when the job failed (its words are set)."""
    home = job.env.home

    def _clear() -> None:
        jobs_dir(home).mkdir(parents=True, exist_ok=True)
        partial_path(home, job.id).unlink(missing_ok=True)  # never an earlier try's lines

    await asyncio.to_thread(_clear)
    request = {
        "op": "transcribe_timed", "path": job.state["source"], "model": tr.model,
        "max_audio_s": R.MAX_AUDIO_S, "piece_s": R.PIECE_S, "progress": str(progress_path(home, job.id)),
        "partial": str(partial_path(home, job.id)),
    }
    # 33-c (D-33.2): the large speech model is held while it hears (Remove
    # waits), with its own longer bounds; one removed since it was chosen is
    # said, never swapped for the small one unasked.
    large = SM.is_this(home, tr.model)
    if large and not await asyncio.to_thread(SM.hold, home):
        _fail(job, f"{SM.LABEL[:1].upper() + SM.LABEL[1:]} was removed before {job.state.get('source_name')} "
                   "was heard. Hand it in again. Nothing was sent anywhere.")
        return None
    start_s, rtf_cap = (SM.START_S, SM.RTF_CAP) if large else (WORKER_START_S, RTF_CAP)
    hard = start_s + R.MAX_AUDIO_S * rtf_cap + 60.0
    try:
        fut = asyncio.ensure_future(_work(job, request, hard, large=True) if large else _work(job, request, hard))
        await _watch(job, fut, start_s=start_s, rtf_cap=rtf_cap)
        out = await fut
    finally:
        if large:
            SM.let_go(home)
    # 33-b: ended part way (the card's Stop, a stall, the deadline, or a
    # worker that failed after hearing some of it): what it heard is kept.
    # Read before the files are tidied (a restart leaves them to the next
    # try, which empties them first).
    ended = not job.stopped and (out is None or bool(out.get("error")))
    heard, end = await asyncio.to_thread(read_partial, home, job.id) if ended else ([], 0.0)

    def _tidy() -> None:
        progress_path(home, job.id).unlink(missing_ok=True)
        partial_path(home, job.id).unlink(missing_ok=True)

    try:
        await asyncio.to_thread(_tidy)
    except OSError:
        pass
    if job.stopped:
        _fail(job, _stopped_words(job))
        return None
    if not ended:
        # Heard to its end (or its bound): a Stop that came as it ended asks
        # nothing more of the hearing.
        lines = R.clean_lines(out.get("lines"))
        return (lines, float(out.get("seconds") or 0.0), float(out.get("duration") or 0.0),
                bool(out.get("cut")), "")
    if job.cut_short:
        got = _part_heard(job, heard, end, job.cut_short)
        if got is None:
            _fail(job, _stopped_words(job))
        return got
    name = job.state.get("source_name")
    if out is None:
        detail = f"The offline speech model's process ended without an answer while reading {name}"
        words = (f"The offline speech model could not read {name}: its process ended without an answer. "
                 "Nothing was saved.")
    else:
        detail = f"{name} could not be read to its end ({str(out['error'])[:160]})"
        words = _worker_error_words(job, str(out["error"]))
    got = _part_heard(job, heard, end, R.ENDED_FAILED, detail=detail)
    if got is None:
        _fail(job, words)
    return got


def _worker_error_words(job: Job, error: str) -> str:
    name = job.state.get("source_name")
    suffix = Path(str(name or "")).suffix.lower() or "this kind of"
    if "PyAV" in error or "decoder" in error:
        return (f"{name} could not be read: the audio decoder is missing from this install. In a source "
                "install, run: uv sync --extra voice. Nothing was sent anywhere.")
    if "no sound" in error:
        return f"{name} has no sound in it, so there was nothing to turn into text."
    return (f"{name} could not be read as a recording ({error[:160]}). If it is a rare {suffix} file, "
            "installing ffmpeg and saving it again as .m4a or .mp3 may help. Nothing was sent anywhere.")


def _service_key(backend: Any) -> str:
    try:
        return f"{backend[0]}|{backend[1]}" if backend else ""
    except Exception:  # noqa: BLE001
        return ""


async def _hear_by_service(job: Job, tr: R.Transcriber) -> "tuple[list[R.Line], float, float, bool, str] | None":
    """The speech service chosen for voice, a piece at a time, through the
    real ``transcribe_clip`` (Local only refuses one off the network there
    too). Each piece goes only while that service is still the one chosen
    for voice: a change in Settings mid-way sends nothing more."""
    from fastapi import HTTPException

    deps = voice_deps()
    if deps is None:
        _fail(job, f"{tr.who[:1].upper() + tr.who[1:]} cannot be reached from here right now. "
                   "Nothing was sent.")
        return None
    from ..daemon.routes import voice as voice_routes
    from ..providers.egress import thread_local_only_or_unread

    home = job.env.home
    folder = await asyncio.to_thread(lambda: Path(tempfile.mkdtemp(prefix=f"{job.id}-", dir=str(_tmp_root(home)))))
    try:
        hard = WORKER_START_S + R.MAX_AUDIO_S * 0.25 + 60.0
        out = await _work(job, {
            "op": "pieces", "path": job.state["source"], "out_dir": str(folder),
            "max_audio_s": R.MAX_AUDIO_S, "piece_s": R.PIECE_S,
        }, hard)
        if job.stopped or (job.cut_short and (out is None or out.get("error"))):
            # (33-b: the card's Stop while the pieces were being cut: nothing
            # was sent yet, and the words say it was the Stop.)
            _fail(job, _stopped_words(job))
            return None
        if out is None or out.get("error"):
            _fail(job, _worker_error_words(job, str((out or {}).get("error") or "the decoder did not answer")))
            return None
        pieces = [p for p in out.get("pieces") or [] if isinstance(p, dict)]
        duration = float(out.get("duration") or 0.0)
        # What will be sent (a recording past the bound is cut there).
        job.state["total_s"] = float(out.get("seconds") or 0.0)
        job.state["duration"] = duration
        await _save(job)
        want = f"{tr.label}|{tr.url}"
        lines: list[dict[str, Any]] = []
        sent_to = 0.0  # where the pieces turned into text so far end
        # 33-b: a speech SERVER is asked for timed segments (kept as lines at
        # their own time); one that refuses the ask is not asked again.
        timed = tr.label == "stt"
        who = tr.who[:1].upper() + tr.who[1:]
        name = job.state.get("source_name")

        def _ended(detail: str, nothing: str) -> "tuple[list[R.Line], float, float, bool, str] | None":
            # 33-b: the pieces turned into text before the failure are kept;
            # with none, the job fails in the words it always had.
            got = _part_heard(job, R.clean_lines(lines), sent_to, R.ENDED_FAILED, detail=detail)
            if got is None:
                _fail(job, nothing)
            return got

        for piece in pieces:
            if job.stopped:
                _fail(job, _stopped_words(job))
                return None
            if job.cut_short:
                # 33-b: the card's Stop: no further piece is sent, and the
                # pieces already turned into text are kept.
                got = _part_heard(job, R.clean_lines(lines), sent_to, job.cut_short)
                if got is None:
                    _fail(job, _stopped_words(job))
                return got
            backend = await asyncio.to_thread(deps._voice_backend)
            if _service_key(backend) != want:
                changed = (f"The speech service chosen for voice changed while {name} was being sent to "
                           f"{tr.who}, so nothing more was sent")
                return _ended(changed, f"{changed}. Nothing was saved.")
            # H-14: read fail closed (a switch that cannot be read sends no piece).
            local_only = bool(job.state.get("local_only")) or await asyncio.to_thread(
                thread_local_only_or_unread, job.env.engine, job.state.get("thread_id") or "")
            data = await asyncio.to_thread(Path(str(piece.get("path"))).read_bytes)
            start = float(piece.get("start") or 0.0)
            try:
                got = await voice_routes.transcribe_clip(deps, data=data, mime="audio/wav", local_only=local_only,
                                                         timed=timed)
            except voice_routes.SpeechKeptHere as exc:
                return _ended(f"{exc} Nothing more was sent", f"{exc} Nothing more was sent. Nothing was saved.")
            except HTTPException as exc:
                failed = f"{who} could not turn the piece at {R.stamp(start)} into text: {exc.detail} Nothing else was tried"
                return _ended(failed, f"{failed}. Nothing was saved.")
            except Exception as exc:  # noqa: BLE001 — never a crash over a recording
                failed = f"{who} did not answer ({type(exc).__name__}). Nothing else was tried"
                return _ended(failed, f"{failed}. Nothing was saved.")
            got = got if isinstance(got, dict) else {}
            seconds = float(piece.get("seconds") or 0.0)
            segments = R.clean_segments(got.get("segments"), start=start, seconds=seconds)
            text = " ".join(str(got.get("text") or "").split())
            if segments:
                lines.extend(segments)
            elif text:
                lines.append({"start": start, "text": text})
            if got.get("timed_refused"):
                timed = False
            sent_to = start + seconds
            job.state["heard_s"] = sent_to
            await asyncio.to_thread(lambda p=piece: Path(str(p.get("path"))).unlink(missing_ok=True))
        return (R.clean_lines(lines), float(out.get("seconds") or 0.0), duration, bool(out.get("cut")), "")
    finally:
        await asyncio.to_thread(shutil.rmtree, folder, True)


def _tmp_root(home: Path) -> Path:
    root = jobs_dir(home) / "pieces"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_transcript(job: Job, lines: "list[R.Line]") -> None:
    """``<name> transcript.md`` (a new file), the record of what was heard,
    and each line kept as a ``time`` mark. BLOCKING."""
    st = job.state
    tr = st.get("transcriber") or {}
    text = R.transcript_markdown(
        st["source_name"], lines, who=str(tr.get("who") or ""), on_this_pc=tr.get("kind") == R.THIS_PC,
        duration=float(st.get("duration") or st.get("heard_s") or 0.0), heard=float(st.get("heard_s") or 0.0),
        cut=bool(st.get("cut")), ended=str(st.get("ended_words") or ""),
    )
    save_lines(job.env.home, job.id, lines)
    target = write_new(Path(st["transcript"]), text)
    # Its hash BEFORE the flag: an Undo checking the written files while this
    # runs (``recording_tools.revert``) never sees a file written with no hash.
    st.setdefault("hashes", {})[str(target)] = file_sha256(target)
    st["transcript"] = str(target)
    st["transcript_written"] = True
    try:
        keep_minutes(job.env.engine, target, lines, thread_id=str(st.get("thread_id") or ""),
                     turn_id=str(st.get("turn_id") or ""), long=float(st.get("duration") or 0) >= 3600)
    except Exception:  # noqa: BLE001 — a kept minute never fails the transcript
        log.warning("recording %s: the minutes could not be kept", job.id, exc_info=True)


#: The most minutes one transcript keeps as marks.
MAX_MARKS = 3000


def keep_minutes(engine: Any, path: Path, lines: "list[R.Line]", *, thread_id: str, turn_id: str,
                 long: bool) -> int:
    """Each transcript line as a kept ``sourcemark`` of kind ``time``: the
    time it was said, its words (200 characters, secret-masked). BLOCKING."""
    from . import source_store
    from .sources import Mark

    marks = [
        Mark(locator={"time": ln.start, "line": i + 1}, shown=f"[{R.stamp(ln.start, long=long)}]",
             key=f"t{int(ln.start)}", context=_masked(ln.text)[:200])
        for i, ln in enumerate(lines[:MAX_MARKS])
    ]
    if not marks or engine is None:
        return 0
    rows = source_store.write_marks(engine, marks, path=str(path), kind="time", thread_id=thread_id,
                                    turn_id=turn_id, file_sha256=file_sha256(path), kept=True)
    return len(rows)


# -- the notes ----------------------------------------------------------------
async def _notes(job: Job) -> None:
    """Who writes the notes, and the notes (D-33.1)."""
    env = job.env
    st = job.state
    # A job stopped (its Undo, its reply's Stop) asks nothing and writes
    # nothing: its end is said by the stop (``_end_stopped``, ``revert``).
    if job.stopped or _undone(job):
        return
    choice, yes, local_only = await notes_outlook(env, st)
    if job.stopped or _undone(job):
        return
    if choice is None:
        _set_status(job, STATUS_DONE)
        st["notes_why"] = nobody_words(env.router(), chat_model_of(st), local_only=local_only)
        await _save(job)
        return
    if not yes:
        # The yes is asked on the recording's card. The PHONE draws no card:
        # the job still waits for the yes with its offer, so the same
        # recording handed to a chat in Iron Jarvis on this PC shows the card
        # (``find_earlier``), and the phone's reply says so
        # (``recording_tools.result_words``).
        _set_status(job, STATUS_ASK)
        if not _undone(job):
            st["offer"] = {"provider": choice["provider"], "model": choice.get("model"), "name": choice["name"]}
        await _save(job)
        return
    await write_notes(job, choice, local_only=local_only)


async def notes_outlook(env: Env, state: "dict[str, Any]") -> "tuple[dict[str, Any] | None, bool, bool]":
    """Who writes the notes of ``state`` as things stand: ``(choice, yes,
    local_only)``. ``yes`` is True when they are written with no press (a
    model on this PC or your network, or the cloud model this chat already
    said yes to). The job's own step (:func:`_notes`) and the phone's reply
    about a recording still being heard (``recording_tools``) read it alike."""
    local_only = await _local_only_of(env, state)
    choice = await asyncio.to_thread(notes_choice, env.router(), env.config, local_only=local_only,
                                     chat=chat_model_of(state))
    if choice is None:
        return None, False, local_only
    if choice.get("local"):
        return choice, True, local_only
    yes = await asyncio.to_thread(consent_given, env.home, str(state.get("thread_id") or ""),
                                  str(choice["provider"]))
    return choice, bool(yes), local_only


def nobody_words(router: Any, chat: "tuple[str, str | None] | None", *, local_only: bool,
                 pending: bool = False) -> str:
    """Why no model writes the notes, in words: Local only with nothing on
    this PC or your network; the chat's own model (named) not answering; or
    no model at all. ``pending``: the recording is still being heard (the
    phone's reply), so the words say what happens when it is done."""
    if local_only:
        if pending:
            return ("Right now no model on this PC or your network can write the notes, and this chat is Local "
                    "only: unless one can when the transcript is done, only the transcript will be saved, and "
                    "nothing is sent anywhere for notes.")
        return ("No model on this PC or your network can write the notes, and this chat is Local only, so the "
                "transcript was not sent anywhere for them.")
    provider = _named_chat_provider(chat)
    if provider:
        try:
            from ..providers.egress import friendly_name

            name = friendly_name(provider, getattr(router, "manager", None)) or provider
        except Exception:  # noqa: BLE001
            name = provider
        if pending:
            return (f"Right now {name}, the model this chat uses, is not available: unless it is when the "
                    "transcript is done, only the transcript will be saved, and nothing is sent anywhere for notes.")
        return (f"{name}, the model this chat uses, is not available right now, so the notes were not written "
                "and the transcript was not sent anywhere. The transcript is saved.")
    if pending:
        return "No model is set up to write the notes, so only the transcript will be saved."
    return "No model is set up to write the notes. The transcript is saved."


def _answers_the_phone() -> bool:
    try:
        from ..providers.failure_words import answers_the_phone

        return answers_the_phone() is True
    except Exception:  # noqa: BLE001
        return True


async def _local_only_now(job: Job) -> bool:
    return await _local_only_of(job.env, job.state)


async def _local_only_of(env: Env, state: "dict[str, Any]") -> bool:
    """The turn's Local only verdict (kept with the job: a new chat's first
    turn has no chat yet) OR the saved chat's, as it is now."""
    if state.get("local_only"):
        return True
    tid = str(state.get("thread_id") or "")
    if not tid:
        return False
    try:
        from ..providers.egress import thread_local_only_or_unread

        # H-14: fail closed (``thread_local_only`` swallowed a failure as "no").
        return bool(await asyncio.to_thread(thread_local_only_or_unread, env.engine, tid))
    except Exception:  # noqa: BLE001 — unsure: Local only
        return True


async def write_notes(job: Job, choice: "dict[str, Any]", *, local_only: bool) -> None:
    """The model in ``choice`` reads the transcript (in parts), code checks
    every item, and ``<name> notes.md`` is written."""
    env = job.env
    st = job.state
    if _undone(job):
        return
    _set_status(job, STATUS_NOTES)
    st["offer"] = None
    st["notes_why"] = ""
    await _save(job)
    lines = await asyncio.to_thread(load_lines, env.home, job.id)
    duration = float(st.get("duration") or st.get("heard_s") or 0.0)
    if not lines:
        _set_status(job, STATUS_DONE)
        st["notes_why"] = "No words were heard in the recording, so there are no notes."
        await _save(job)
        return
    # C6-A8 (P0): Verify loaded transcript lines against the Client Wall before
    # sending them to the notes model or persisting notes.
    raw_lines_text = "\n".join(str(ln.text or "") for ln in lines)
    wl_ok, wl_err = await asyncio.to_thread(_wall_check_recording_text, job, raw_lines_text)
    if not wl_ok:
        _set_status(job, STATUS_DONE if st.get("transcript_written") else STATUS_FAILED)
        if st.get("transcript_written"):
            st["notes_why"] = wl_err
        else:
            st["error"] = wl_err
        await _save(job)
        return
    router = env.router()
    parts = R.notes_parts(lines)
    raw: dict[str, list[dict[str, str]]] = {k: [] for k in R.KINDS}
    try:
        for n, part in enumerate(parts, start=1):
            if job.stopped:
                return  # an Undo: no further part of the transcript is sent
            prompt = R.notes_prompt(st["source_name"], part, long=duration >= 3600, part_no=n, parts=len(parts))
            answer = await _ask_notes_model(router, choice, prompt, local_only=local_only)
            got = R.parse_notes(answer)
            for k in R.KINDS:
                raw[k].extend(got.get(k) or [])
    except NotesError as exc:
        _set_status(job, STATUS_DONE)
        st["notes_why"] = f"The notes were not written: {exc} The transcript is saved."
        await _save(job)
        return
    if job.stopped:
        return
    checked = await asyncio.to_thread(R.check_notes, raw, lines, duration)
    tr = st.get("transcriber") or {}
    made_by = (str(tr.get("who") or "the offline speech model on this PC"))
    text = R.notes_markdown(st["source_name"], checked, writer=str(choice.get("name") or "a model"),
                            made_by=made_by, duration=duration, part=part_words(st))
    # C6-A8 (P0): Verify produced notes against the Client Wall BEFORE writing
    # the notes deliverable into the workspace.
    wn_ok, wn_err = await asyncio.to_thread(_wall_check_recording_text, job, text)
    if not wn_ok:
        _set_status(job, STATUS_DONE if st.get("transcript_written") else STATUS_FAILED)
        if st.get("transcript_written"):
            st["notes_why"] = wn_err
        else:
            st["error"] = wn_err
        await _save(job)
        return

    def _write() -> None:
        target = write_new(Path(st["notes"]), text)
        st.setdefault("hashes", {})[str(target)] = file_sha256(target)  # before the flag (above)
        st["notes"] = str(target)
        st["notes_written"] = True

    await asyncio.to_thread(_write)
    st["notes_by"] = str(choice.get("name") or "")
    st["counts"] = checked.counts()
    st["items"] = {k: [{"time": it["time"], "seconds": it["seconds"], "note": it["note"]}
                       for it in checked.items[k]] for k in R.KINDS}
    _set_status(job, STATUS_DONE)
    await _save(job)
    await _tell_recap(job)


def recap_entry(state: "dict[str, Any]") -> "dict[str, Any] | None":
    """Idea 33-c: what the chat's recap is told of this recording's notes
    (``workmap/recap.notes_kept``): ``{id, name, notes, sha}``, the notes file
    and the bytes it was written with; None while no notes are written."""
    notes = str(state.get("notes") or "")
    hashes = state.get("hashes") if isinstance(state.get("hashes"), dict) else {}
    sha = str(hashes.get(notes) or "")
    if not state.get("notes_written") or not notes or not sha:
        return None
    return {"id": str(state.get("id") or ""), "name": str(state.get("source_name") or ""),
            "notes": notes, "sha": sha}


async def _tell_recap(job: Job) -> None:
    """Idea 33-c: the notes are written: the chat they were handed to gets
    its recap asked at the next pass (one early try, inside the recaps' own
    limits), and that recap counts these notes as on record. Only a job that
    ended ``done`` with its notes, in a chat known by now (a new chat's first
    turn tells it when the page links it, :func:`home_turn`). Never fails
    the notes."""
    st = job.state
    tid = str(st.get("thread_id") or "")
    if not tid or _undone(job) or st.get("status") != STATUS_DONE:
        return
    entry = recap_entry(st)
    if entry is None:
        return
    try:
        from ..workmap import recap as _work_recap

        await asyncio.to_thread(_work_recap.notes_kept, job.env.home, tid, entry)
    except Exception:  # noqa: BLE001 — a recap is extra
        log.debug("recording %s: the chat's recap could not be told", job.id, exc_info=True)


async def notes_after_yes(env: Env, rid: str, *, provider: str, model: Any, thread_id: str,
                          local_only: bool) -> "dict[str, Any]":
    """The card's "Write the notes" press: ``{"ok", "changed", "card",
    "why"}``. Sends the transcript ONLY to the model the card named, only
    while it is still the model the notes would be written with, never under
    Local only to a model off the network. The yes is kept for the chat."""
    state = await asyncio.to_thread(load_state, env.home, rid)
    if state is None:
        return {"ok": False, "why": "That recording is no longer kept."}
    job = _LIVE.get(rid)
    if job is not None and job.task is not None and not job.task.done():
        return {"ok": False, "why": "The recording is still being worked on.", "card": card_of(job.state)}
    offer = state.get("offer") if isinstance(state.get("offer"), dict) else None
    if state.get("status") != STATUS_ASK or offer is None:
        return {"ok": False, "why": "The notes do not wait on a yes any more.", "card": card_of(state)}
    # The job's own chat first: the yes is kept for the chat the recording
    # was handed to (the press's id only names a new chat linked since).
    tid = str(state.get("thread_id") or "") or str(thread_id or "")
    lo = bool(local_only) or bool(state.get("local_only"))
    if not lo and tid:
        try:
            from ..providers.egress import thread_local_only_or_unread

            # H-14: fail closed (``thread_local_only`` swallowed a failure as "no").
            lo = bool(await asyncio.to_thread(thread_local_only_or_unread, env.engine, tid))
        except Exception:  # noqa: BLE001
            lo = True
    router = env.router()
    choice = await asyncio.to_thread(notes_choice, router, env.config, local_only=lo, chat=chat_model_of(state))
    if (choice is None or choice.get("provider") != provider or provider != offer.get("provider")
            or (choice.get("model") or None) != (offer.get("model") or None)
            or (model or None) != (offer.get("model") or None)):
        # The press named a model that is no longer the one the notes go to
        # (another was connected, Local only came on): nothing is sent, and
        # the card asks again in its new words.
        if choice is None:
            state["status"] = STATUS_DONE
            state["offer"] = None
            state["notes_why"] = ("This chat is Local only now, so the transcript was not sent anywhere for "
                                  "the notes." if lo else nobody_words(router, chat_model_of(state),
                                                                        local_only=False))
        elif choice.get("local"):
            state["offer"] = None
        else:
            state["offer"] = {"provider": choice["provider"], "model": choice.get("model"), "name": choice["name"]}
        await asyncio.to_thread(save_state, env.home, state)
        if choice is not None and choice.get("local"):
            job = Job(state=state, env=env)
            _track(job)
            job.detached = True
            job.task = asyncio.get_running_loop().create_task(_notes_task(job, choice, lo), name=f"notes:{rid}")
            return {"ok": True, "changed": True, "card": card_of(state)}
        return {"ok": False, "changed": True, "card": card_of(state)}
    if tid:
        await asyncio.to_thread(keep_consent, env.home, tid, provider)
    if tid and not state.get("thread_id"):
        state["thread_id"] = tid
    job = Job(state=state, env=env)
    job.detached = True
    _track(job)
    state["status"] = STATUS_NOTES
    state["offer"] = None
    await asyncio.to_thread(save_state, env.home, state)
    job.task = asyncio.get_running_loop().create_task(_notes_task(job, choice, lo), name=f"notes:{rid}")
    return {"ok": True, "card": card_of(state)}


async def _notes_task(job: Job, choice: "dict[str, Any]", local_only: bool) -> None:
    try:
        await write_notes(job, choice, local_only=local_only)
        if _end_stopped(job):  # 33-b: the card's Stop, seen between two parts
            await _save(job)
    except asyncio.CancelledError:
        job.ended_by_stop = _end_stopped(job)
        job.done.set()
        raise
    except Exception as exc:  # noqa: BLE001
        _set_status(job, STATUS_DONE)
        job.state["notes_why"] = f"The notes were not written ({type(exc).__name__}). The transcript is saved."
        try:
            await _save(job)
        except Exception:  # noqa: BLE001
            pass
    job.done.set()
    await _report(job)  # nothing comes home for a job its Undo stopped (``_report``)


# -- coming home ---------------------------------------------------------------
def report_words(state: "dict[str, Any]", *, offer: str = "") -> str:
    """The report's body, from the job's record (bounded well under the
    report's own cut). ``offer`` (33-c): the large speech model's once-only
    offer taken for THIS report, said second so the report's cut never
    reaches it."""
    name = state.get("source_name")
    status = state.get("status")
    if status == STATUS_FAILED:
        return str(state.get("error") or f"{name} could not be turned into text.")
    words = int(state.get("words") or 0)
    lines = [f"The transcript is ready ({words} words): {state.get('transcript')}"]
    if offer:
        lines.append(offer)
    if state.get("cut"):
        card = card_of(state)
        lines.append(card["cut_words"])
    if state.get("notes_written"):
        counts = state.get("counts") if isinstance(state.get("counts"), dict) else {}
        lines.append(f"The notes ({R.counts_words(counts)}), written by {state.get('notes_by')} and checked "
                     f"against the transcript: {state.get('notes')}")
        gone = R.dropped_words(int(counts.get("dropped") or 0))
        if gone:
            lines.append(gone)
        items = state.get("items") if isinstance(state.get("items"), dict) else {}
        shown = 0
        for kind in R.KINDS:
            for it in items.get(kind) or []:
                if shown >= 8:
                    break
                lines.append(f"- {R.KIND_WORDS[kind]}: [{it.get('time')}] {_masked(str(it.get('note') or ''))[:160]}")
                shown += 1
    elif status == STATUS_ASK:
        offer = state.get("offer") or {}
        lines.append(f"The notes are not written yet: writing them sends the transcript to {offer.get('name')}, "
                     "and the card above asks you first.")
    elif state.get("notes_why"):
        lines.append(str(state.get("notes_why")))
    return "\n".join(lines)


async def _report(job: Job) -> None:
    """ONE report into the chat (idea 39's one writer); a chat not known yet
    (a new chat's first turn) is reported to when the page links it
    (:func:`home_turn`). A job its Undo stopped reports NOTHING: the user
    took it back, and the files a report would name are being removed. The
    ONE check for every way a job ends (the hearing, the notes after the
    card's yes, the notes of a job started again at boot)."""
    if _undone(job):
        return
    st = job.state
    if job.stopped == STOP_REPLY and not st.get("transcript_written"):
        # The user's Stop, before anything was saved: the Stop is the answer.
        return
    tid = str(st.get("thread_id") or "")
    if not tid or _answers_the_phone():
        st["homed"] = False
        await _save(job)
        return
    from ..agents.chat_delivery import report_to_chat

    stage = "notes" if st.get("notes_written") else str(st.get("status") or "")
    docs = [p for p in (st.get("transcript") if st.get("transcript_written") else "",
                        st.get("notes") if st.get("notes_written") else "") if p]
    # 33-c (D-33.2): a long recording whose length was not known when its
    # call answered (it waited for a worker, or its file states no length)
    # is offered the large speech model here, in the report that brings it
    # home, unless the call's card already showed it (the mark says so).
    offer = await take_speech_offer(job.env, st, at=OFFER_IN_REPORT) if st.get("transcript_written") else ""
    report = {"kind": "recording", "name": st.get("source_name"), "id": job.id,
              "words": report_words(st, offer=offer), "documents": docs, "key": f"recording:{job.id}:{stage}"}
    platform = _PlatformView(job.env.engine, job.env.event_bus)
    out = await asyncio.to_thread(report_to_chat, platform, tid, report)
    st["homed"] = bool(out.get("ok"))
    if offer and not out.get("ok"):
        # Nobody read it (the chat is gone): the next long recording offers it.
        await asyncio.to_thread(SM.give_back_offer, job.env.home)
        st.pop("speech_model_offer", None)
        st.pop("speech_model_offer_at", None)
    await _save(job)


@dataclass
class _PlatformView:
    engine: Any
    event_bus: Any


async def home_turn(env: Env, turn_id: str, thread_id: str) -> int:
    """A new chat's first turn was saved as ``thread_id``: its jobs belong
    to that chat now, and one that already ended (detached) reports there."""
    if not turn_id or not thread_id:
        return 0
    homed = 0
    for job in list(_LIVE.values()):
        st = job.state
        if st.get("turn_id") != turn_id or st.get("thread_id"):
            continue
        st["thread_id"] = thread_id
        homed += 1
        if job.done.is_set() and job.detached and not st.get("homed") and st.get("status") != STATUS_UNDONE:
            await _report(job)
        else:
            await _save(job)
        # 33-c: notes written before the chat had an id reach its recap now.
        await _tell_recap(job)
    return homed


#: How long a stop waits for the job to end by itself before it cancels it
#: (a notes call in flight is bounded only by ``NOTES_CALL_TIMEOUT_S``).
STOP_WAIT_S = 10.0


async def stop(rid: str, why: str = "undo") -> bool:
    """Stop a running job (its Undo): the worker's tree is killed and nothing
    more is sent or written."""
    job = _LIVE.get(rid)
    if job is None or job.task is None or job.task.done():
        return False
    _stop_worker(job, why)
    if why == "undo":
        job.state["status"] = STATUS_UNDONE
    await _stopped(job)
    return True


async def _stopped(job: Job) -> None:
    """Wait (bounded) for a stopped job to end by itself, else cancel it. A
    cancelled job its reply stopped ends in words HERE (its own step did not
    get to: ``_end_stopped``) and comes home as its one report; an undone
    one's end is saved by its ``revert``."""
    try:
        await asyncio.wait_for(asyncio.shield(job.done.wait()), timeout=STOP_WAIT_S)
        return
    except asyncio.TimeoutError:
        job.task.cancel()
    if job.stopped not in (STOP_REPLY, STOP_USER):
        return
    await asyncio.wait({job.task}, timeout=STOP_WAIT_S)
    if job.ended_by_stop or _end_stopped(job):
        await _save(job)
        if job.detached:
            await _report(job)


async def stop_by_user(env: Env, rid: str) -> "dict[str, Any]":
    """The card's Stop, or "stop it" in chat (33-b): ``{"ok", "card",
    "why"}``, at once (it never waits for the job to end).

    While the recording is HEARD, the hearing ends: the worker's tree is
    killed (a speech server is sent no further piece), the lines heard so far
    are kept as the transcript of that part, and its notes follow by the
    usual rules. While the NOTES are written, nothing more is sent and the
    transcript stays. A recording waiting for a free place starts nothing.
    The press is kept in the record, so a restart in that moment does not
    start it again (:func:`reconcile_at_boot`)."""
    job = _LIVE.get(rid)
    if job is None or job.task is None or job.task.done():
        state = await asyncio.to_thread(load_state, env.home, rid)
        if state is None:
            return {"ok": False, "why": "That recording is no longer kept."}
        return {"ok": False, "why": "It is not being worked on now, so there is nothing to stop.",
                "card": card_of(state)}
    st = job.state
    if st.get("status") not in RUNNING or job.stopped:
        return {"ok": False, "why": "It is not being worked on now, so there is nothing to stop.",
                "card": card_of(st)}
    if not st.get("stop_asked"):
        st["stop_asked"] = True
        if st.get("status") == STATUS_HEARING:
            _stop_hearing(job, R.ENDED_YOU)
        else:
            _stop_worker(job, STOP_USER)
            _spawn(_stopped(job))
        await _save(job)
    return {"ok": True, "card": card_of(st)}


def running_for(source: Path, workspace: Path, sha256: str = "") -> "Job | None":
    """The job being worked on now for this recording in this folder (33-b:
    "stop it" in chat names the recording, not its id): the same file, or
    the same bytes."""
    for job in list(_LIVE.values()):
        st = job.state
        if job.task is None or job.task.done() or st.get("status") not in RUNNING:
            continue
        if Path(str(st.get("workspace") or "")) != workspace:
            continue
        if Path(str(st.get("source") or "")) == source or (sha256 and st.get("sha256") == sha256):
            return job
    return None


#: Stops and reports started while a call's cancel unwinds (held so they run
#: to their end).
_BACKGROUND: "set[asyncio.Task]" = set()


def _spawn(coro: Any) -> None:
    task = asyncio.ensure_future(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


def reply_stopped(job: Job, *, pressed: bool) -> None:
    """The call that started ``job`` was cancelled while it waited for it or
    read its end: no reply carries it. Never silent: its end comes home as
    its ONE report (it is DETACHED; one that had already ended reports now).
    ``pressed``: a STOP (the user's Stop of the reply, or the call's own
    deadline, whose record says it was stopped) also stops it, at once: the
    worker's tree is killed and nothing more is sent or written. A transcript
    already written stays, and the report says the notes were not written; a
    recording stopped before that reports nothing (the Stop is the answer).
    Anything else (the page went away, Iron Jarvis closing) lets it carry on.
    NOT a coroutine: it runs while the cancel unwinds, where an await may be
    cut again; the waiting runs in tasks of its own."""
    if job.done.is_set():
        if not job.detached:
            job.detached = True
            st = job.state
            if pressed and st.get("status") == STATUS_ASK and not _answers_the_phone():
                # It ended in that moment waiting for the card's yes, and the
                # stopped reply draws no card: the Stop ends the notes, as for
                # a job still choosing who writes them (``_end_stopped``); the
                # report saves it.
                st["status"] = STATUS_DONE
                st["offer"] = None
                st["notes_why"] = "The notes were not written: the reply was stopped. The transcript is saved."
            _spawn(_report(job))
        return
    job.detached = True
    if pressed and job.task is not None and not job.task.done():
        _stop_worker(job, STOP_REPLY)
        _spawn(_stopped(job))


def undo_refused(home: "str | Path", state: "dict[str, Any] | None") -> None:
    """An Undo that stopped a job and THEN found a file it wrote changed since
    (edited in the moment it was being stopped) removed nothing: the record
    says what is true, never "undone" and never still working (the next boot
    does not start it again): the transcript is saved, and the notes the Undo
    stopped were not written. BLOCKING."""
    if state is None or state.get("status") not in (*RUNNING, STATUS_UNDONE):
        return
    if not state.get("transcript_written"):
        return
    state["status"] = STATUS_DONE
    state["offer"] = None
    if not state.get("notes_written"):
        state["notes_why"] = ("The notes were not written: an Undo stopped them, and then removed nothing because "
                              "a file had been changed since it was written. The transcript is saved.")
    save_state(home, state)


async def reconcile_at_boot(env: Env) -> int:
    """A job the last process was running is started again, once more at
    most (:data:`MAX_ATTEMPTS`), with the transcriber chosen again under the
    chat's Local only as it is now; past that, or when it cannot be chosen,
    it ends in words in its chat. Returns how many were started."""
    states = await asyncio.to_thread(_interrupted, env.home)
    # Nothing is being heard at boot: one-minute pieces a stopped process
    # left for a speech server are removed (they are a copy of the sound).
    await asyncio.to_thread(shutil.rmtree, jobs_dir(env.home) / "pieces", True)
    started = 0
    for st in states:
        attempts = int(st.get("attempts") or 1) + 1
        st["attempts"] = attempts
        job = Job(state=st, env=env)
        job.detached = True
        if st.get("stop_asked"):
            # 33-b: the user pressed Stop and Iron Jarvis closed before it
            # ended: it is never started again.
            started += int(await _end_asked_stop(job))
            continue
        again = attempts <= MAX_ATTEMPTS + 1
        if again and st.get("status") == STATUS_NOTES and st.get("transcript_written"):
            # The notes are written from the transcript (33-b: a recording
            # moved since is no reason to leave them unwritten).
            _track(job)
            job.task = asyncio.get_running_loop().create_task(_notes_again(job), name=f"notes:{job.id}")
            started += 1
            continue
        src_path = str(st.get("source") or "")
        src_is_file = bool(src_path) and await asyncio.to_thread(Path(src_path).is_file)
        if not again or not src_is_file:
            started += int(await _end_not_again(job))
            continue
        try:
            tr = await choose_now(env, local_only=await _local_only_now(job))
        except R.RecordingRefused as exc:
            started += int(await _end_not_again(job, refused=str(exc)))
            continue
        # Heard again from its start (33-b): the lines an earlier try kept
        # are not this try's, and a speech server's try never empties them.
        await asyncio.to_thread(_tidy_hearing, env.home, job.id)
        st["transcriber"] = tr.as_dict()
        st["status"] = STATUS_HEARING
        st["heard_s"] = 0.0
        job.transcriber = tr
        _track(job)
        job.task = asyncio.get_running_loop().create_task(_run(job), name=f"recording:{job.id}")
        started += 1
    return started


def _tidy_hearing(home: "str | Path", rid: str) -> None:
    for path in (progress_path(home, rid), partial_path(home, rid)):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


async def _kept_at_boot(job: Job, why: str, *, detail: str = "") -> "tuple[list[R.Line], float, float, bool, str] | None":
    """33-b: the lines the worker kept while it heard, when the last process
    ended, as the part heard (:func:`_part_heard`: None when it kept none).
    Its progress file says how long the recording is when the record does
    not; the worker's files are removed."""
    home = job.env.home
    st = job.state

    def _read() -> "tuple[list[R.Line], float, tuple[float, float] | None]":
        lines, end = read_partial(home, job.id)
        progress = read_progress(home, job.id)
        _tidy_hearing(home, job.id)
        return lines, end, progress

    lines, end, progress = await asyncio.to_thread(_read)
    if progress is not None:
        heard, total = progress
        st["heard_s"] = max(float(st.get("heard_s") or 0.0), heard)
        if total and not st.get("total_s"):
            st["total_s"] = total
    return _part_heard(job, lines, end, why, detail=detail)


def _start_kept(job: Job, got: "tuple[list[R.Line], float, float, bool, str]") -> None:
    """The part kept at boot becomes the transcript and its notes follow;
    nothing is heard again."""
    _track(job)
    job.task = asyncio.get_running_loop().create_task(_run(job, got), name=f"recording:{job.id}")


async def _end_not_again(job: Job, *, refused: str = "") -> bool:
    """33-b: a job the boot does not start again: stopped by restarts more
    often than :data:`MAX_ATTEMPTS` allows, its recording no longer where it
    was, or ``refused`` (who turns it into text cannot be used now, in
    words). Nothing kept is thrown away: a transcript already written stays
    (its notes end, in words); the lines the worker kept while it heard
    become the transcript of that part, which says so, and its notes follow
    (True: started). With nothing kept it ends in words, nothing saved."""
    st = job.state
    lead = f"Turning {st.get('source_name')} into text stopped when Iron Jarvis restarted, and it was not started again"
    if st.get("transcript_written"):
        await asyncio.to_thread(_tidy_hearing, job.env.home, job.id)
        st["status"] = STATUS_DONE
        st["offer"] = None
        if not st.get("notes_written"):
            st["notes_why"] = ("The notes were not written: Iron Jarvis restarted while they were being written, "
                               "and they were not started again. The transcript is saved.")
    else:
        got = await _kept_at_boot(job, R.ENDED_FAILED, detail=lead)
        if got is not None:
            _start_kept(job, got)
            return True
        _fail(job, refused or f"{lead}. Nothing was saved. Ask again to start over.")
    await _save(job)
    await _report(job)
    return False


async def _end_asked_stop(job: Job) -> bool:
    """33-b: a job whose Stop was pressed before Iron Jarvis closed. Being
    heard: the part heard on this PC (the worker's lines file) becomes its
    transcript and its notes follow (True: started); with nothing kept it
    ends in words. Its notes being written: they end, the transcript stays.
    Nothing is heard or sent again."""
    st = job.state
    if st.get("status") == STATUS_HEARING and not st.get("transcript_written"):
        got = await _kept_at_boot(job, R.ENDED_YOU)
        if got is not None:
            job.cut_short = R.ENDED_YOU
            _start_kept(job, got)
            return True
        _fail(job, (f"You stopped turning {st.get('source_name')} into text, and Iron Jarvis closed before any "
                    "of it was saved. Nothing was saved. Ask again to start over."))
    elif st.get("transcript_written"):
        st["status"] = STATUS_DONE
        st["offer"] = None
        if not st.get("notes_written"):
            st["notes_why"] = STOPPED_NOTES_WORDS
    else:
        _fail(job, f"You stopped turning {st.get('source_name')} into text. Nothing was saved.")
    st["stop_asked"] = False
    await _save(job)
    await _report(job)
    return False


async def _notes_again(job: Job) -> None:
    try:
        await _notes(job)
        if _end_stopped(job):  # 33-b: the card's Stop, seen between two parts
            await _save(job)
    except asyncio.CancelledError:
        job.ended_by_stop = _end_stopped(job)
        job.done.set()
        raise
    except Exception:  # noqa: BLE001
        _set_status(job, STATUS_DONE)
        job.state["notes_why"] = "The notes were not written. The transcript is saved."
        await _save(job)
    job.done.set()
    await _report(job)  # nothing comes home for a job its Undo stopped (``_report``)


def _interrupted(home: Path) -> "list[dict[str, Any]]":
    out: list[dict[str, Any]] = []
    folder = jobs_dir(home)
    if not folder.is_dir():
        return out
    for i, path in enumerate(sorted(folder.glob("rec_*.json"))):
        if i > 2000 or path.name.endswith((".lines.json", ".progress.json")):
            continue
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get("status") in RUNNING and R.valid_recording_id(st.get("id")):
            out.append(st)
    return out


async def choose_now(env: Env, *, local_only: bool) -> R.Transcriber:
    """The transcriber the user's pick names right now (off the loop: the
    model's folder is stat'ed, the vault read for the service)."""
    deps = voice_deps()
    pick = getattr(env.config, "recording_transcriber", R.PICK_SAME_AS_VOICE)

    def _read() -> "tuple[Any, Any]":
        backend = None
        try:
            backend = deps._voice_backend() if deps is not None else None
        except Exception:  # noqa: BLE001 — no service readable: none chosen
            backend = None
        # 33-c (D-33.2): the large speech model, once it is here and checked,
        # hears every recording turned into text on this PC.
        large = SM.installed(env.home)
        if large:
            return backend, large, True
        try:
            from ..voice import vosk_model_path

            here = (deps._vosk_model_path() if deps is not None else vosk_model_path(env.config))
        except Exception:  # noqa: BLE001
            here = None
        return backend, here, False

    backend, here, large = await asyncio.to_thread(_read)
    stt_model = str(getattr(env.config, "voice_transcribe_model", "") or "").strip()
    plat = getattr(deps, "platform", None) if deps is not None else None
    return R.choose_transcriber(
        pick,
        backend,
        here,
        local_only=local_only,
        large=large,
        model=stt_model,
        platform=plat,
    )


def cancel_all() -> None:
    """At shutdown: every job's worker is stopped and its task cancelled (the
    state stays as it was, so the next boot starts it again)."""
    for job in list(_LIVE.values()):
        if job.task is not None and not job.task.done():
            # A job still waiting for a worker starts none (its wait, on the
            # loop, is cancelled with its task and gives its place back).
            job.stopped = job.stopped or "shutdown"
            proc = job.proc
            if proc is not None:
                try:
                    from ..core import procs

                    procs.kill_tree(proc)
                except Exception:  # noqa: BLE001
                    pass
            job.task.cancel()


__all__ = [
    "Env", "INLINE_WAIT_S", "Job", "MAX_ATTEMPTS", "NotesError", "RECORDING_DAYS",
    "STALL_S", "STATUS_ASK", "STATUS_DONE", "STATUS_FAILED", "STATUS_HEARING", "STATUS_NOTES",
    "STATUS_UNDONE", "STOP_REPLY", "cancel_all", "card_of", "chat_model_of", "choose_now", "consent_given",
    "home_turn", "keep_consent", "keep_minutes", "lend_voice_deps", "live", "live_ids", "load_lines", "load_state",
    "new_state", "nobody_words", "notes_after_yes", "notes_choice", "notes_outlook", "reconcile_at_boot",
    "reply_stopped", "report_words", "take_speech_offer",
    "save_state", "start", "stop", "undo_refused", "voice_deps", "wait_inline", "write_new", "write_notes",
    "STOP_USER", "STOPPED_NOTES_WORDS", "part_words", "partial_path", "read_partial", "running_for",
    "stop_by_user",
]
