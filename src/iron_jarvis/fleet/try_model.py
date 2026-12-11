"""Try a model on your last five questions (next leaps 43-d, R4.16).

"Try it" on an installed model (Model servers › Models), or "try qwen on my
last five questions" in chat (``settings/records_library.ModelTryTool``):
the chat's last five questions are asked of that model, one at a time, each
with the conversation up to it, and a card shows each question with the
answer the chat got then beside the new model's answer, with time and tokens.

* **The conversation up to each question** is planned for THE TRIED model's
  window by ``context.budget.plan_history`` (through chat's own window,
  ratio and reserve readers), never sliced. Another agent's line, a report
  and a line handed over from another computer are outside words and are
  left out; what is left goes through the same two filters chat's planner
  uses (``fence_agent_lines``, ``history_without_figure_links``).
* **The identity spine, as in any chat**: the chat's persona (the default
  persona when it has none, ``personas``: the voice), where the model runs,
  and the profile (``profile/``). **No tools**: answers only, and the card
  says so (:data:`TOOLS_OFF_WORDS`).
* **The model is held**: ``router.complete(pin=True)``, never a fallback; a
  model that does not answer stops the try and is named.
* **The answers the chat got are READ from the chat**, byte for byte, never
  asked again: nothing reaches the chat's own model and nothing is spent
  there. Trying the model the chat already uses is refused.
* **Only a model of your own** (it costs nothing): a model server (Ollama, a
  saved model server) on this PC or your network
  (``egress.stays_on_this_network``, the Local only lock's own predicate),
  never a cloud API or a plan, an Ollama cloud model, or a name a model
  proxy sends on to the cloud. A Local only chat's try also runs under the
  Local only scope, so the router holds the same line.
* **Nothing is changed**: no message, no setting, not the chat's model.
  "Use this model" is the chat page's own model menu (the card hands it the
  choice); what a try asked and got is kept here, in memory, for its card.
* **One try at a time**, as a background task. Progress is
  ``model.try.progress`` (one per answer, for the card only: Activity leaves
  it out) and ``model.try.ended`` (its one Activity line). The model calls
  are counted once, on one usage row (``eval.call_ledger.tool_scope``,
  "A model was tried on your questions"), as the tried model's: free.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("ironjarvis.fleet.try_model")

#: How many of the chat's newest questions are asked.
ASK_LAST = 5
#: How many tries are kept for their cards (the newest).
KEEP_RUNS = 20
#: How many of the chat's newest older messages are read beside its live
#: window (the planner considers at most ``context.budget.MAX_MESSAGES``).
OLDER_READ = 60
#: One answer's longest wait (a large local model on a slow PC is slow).
CALL_TIMEOUT_S = 600.0
#: The most of a new answer kept for the card.
ANSWER_CHARS = 20_000
#: The clock the answers are timed with (a test hands in its own).
_clock = time.monotonic

ASKING = "asking"
DONE = "done"
STOPPED = "stopped"
FAILED = "failed"

#: The usage row's tool name (``eval.call_ledger.TOOL_WORDS``).
USAGE_TOOL = "model_try"

TOOLS_OFF_WORDS = (
    "Answers only: {name} was asked without tools, so where an answer you got used a tool, this one could not."
)
#: What the TRY did, said in the past: true whatever happens after it (the
#: chat picks the model, another model, a setting changes). Words about how
#: things are NOW ("are as they were") went false the moment the chat picked
#: the model, on every card that mounted again (review, 43-d round 4).
NOTHING_CHANGED_WORDS = "Trying it changed nothing: not this chat, not its model, not your settings."
NO_CHAT_WORDS = "There is no such chat."
NO_QUESTIONS_WORDS = "This chat has no answered questions yet to try a model on."
NOT_YOURS_WORDS = (
    "{who} is not a model of your own, so it cannot be tried on your questions. Only a model on a model "
    "server you run (Ollama, or one under Model servers) can be tried this way: it costs nothing."
)
CLOUD_NAME_WORDS = (
    "{model} is an Ollama cloud model: it runs on Ollama's servers, not yours, so it cannot be tried on your "
    "questions."
)
PROXY_CLOUD_WORDS = "{server} sends {model} on to a cloud service, so it cannot be tried on your questions."
#: 42-a's one rule: a model a paired computer no longer shares, said as that
#: (``failure_words.peer_gone_words``: "desk no longer shares its models
#: with this computer."), never "not on this PC or your network".
PEER_GONE_TRY_WORDS = "{gone} Nothing was asked. Pick another model to try."
OFF_NETWORK_WORDS = (
    "{server} is not on this PC or your network, so {model} cannot be tried on your questions: only a model "
    "that runs here or on your own network can."
)
LOCAL_ONLY_WORDS = (
    "This chat is Local only and {server} is not on this network, so {model} cannot be tried on its questions."
)
SAME_MODEL_WORDS = "This chat already answers with {name}. Pick another model to try."
NO_MODEL_WORDS = "Name the model to try."
BUSY_WORDS = "A try is running already ({name} on “{title}”). Wait for it to finish, or stop it."
NOT_KEPT_WORDS = "That try is no longer kept (Iron Jarvis keeps the newest {n}, until it restarts). Try it again."
DID_NOT_ANSWER = "{name} did not answer, so the rest were not asked."


class TryRefused(Exception):
    """A try refused in words before it starts (``status`` for the route)."""

    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


# --------------------------------------------------------------------------- #
# the chat
# --------------------------------------------------------------------------- #
def read_chat(engine: Any, thread_id: str) -> "dict[str, Any] | None":
    """The saved chat *thread_id*: ``{id, title, persona, setup, messages}``
    (its live window, after the newest :data:`OLDER_READ` of its older
    messages), or ``None`` when there is no such chat (or it is a coding
    session). BLOCKING."""
    from ..context.older_messages import older_count, read_older
    from ..core.db import session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord

    tid = str(thread_id or "").strip()[:80]
    if not tid or engine is None:
        return None
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, tid)
        if r is None or getattr(r, "surface", None) == BUILD_SURFACE:
            return None
        row = {
            "id": r.id, "title": r.title or "", "persona": r.persona or "",
            "setup_json": r.setup_json or "", "messages_json": r.messages_json or "[]",
        }
    try:
        live = json.loads(row["messages_json"])
    except ValueError:
        live = []
    try:
        setup = json.loads(row["setup_json"] or "{}")
    except ValueError:
        setup = {}
    older: list[Any] = []
    try:
        total = older_count(engine, tid)
        if total > 0:
            older = read_older(engine, tid, before=total, limit=OLDER_READ)
    except Exception:  # noqa: BLE001 — the live window still holds the questions
        older = []
    return {
        "id": row["id"],
        "title": row["title"],
        "persona": row["persona"],
        "setup": setup if isinstance(setup, dict) else {},
        # H-17: as saved, so Local only is read FAIL CLOSED (``start``).
        "setup_json": row["setup_json"],
        "messages": [m for m in [*older, *(live if isinstance(live, list) else [])] if isinstance(m, dict)],
    }


def _text(m: dict[str, Any]) -> str:
    c = m.get("content")
    return c if isinstance(c, str) else ""


#: An assistant line that is not the chat's own answer: another agent's
#: (``panelWho``), a report (``reportFrom``), a line handed over from another
#: computer (``handedFrom``). Outside words: never an "answer you got", never
#: part of what the tried model is sent.
_OUTSIDE_KEYS = ("panelWho", "reportFrom", "handedFrom")


def _labelled_outside(m: dict[str, Any]) -> bool:
    """A line whose words open with an outside label ("[Reply from the agent
    …", "[Report from …", "[Handed over from …")."""
    from ..agents.chat_delivery import FENCED_LINE_PREFIXES

    return _text(m).startswith(FENCED_LINE_PREFIXES)


def _is_question(m: dict[str, Any]) -> bool:
    return (
        m.get("role") == "user"
        and bool(_text(m).strip())
        and not m.get("steer")
        and not m.get("continuation")
        and not any(m.get(k) for k in _OUTSIDE_KEYS)
        and not _labelled_outside(m)
    )


def _is_own_answer(m: dict[str, Any]) -> bool:
    return (
        m.get("role") == "assistant"
        and not m.get("continuation")
        and not any(m.get(k) for k in _OUTSIDE_KEYS)
        and not _labelled_outside(m)
    )


def _num(v: Any) -> "float | None":
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


#: What a saved question carries when files were attached to it (the chat
#: page's ``attachmentNames`` / ``attachmentPaths``, an "@" resource, a
#: picture). The tried model gets the question's words only, so the card
#: says so beside that question.
_ATTACHED_KEYS = ("attachmentNames", "attachmentPaths", "appResources", "images")


def _had_files(m: dict[str, Any]) -> bool:
    return any(isinstance(m.get(k), list) and bool(m.get(k)) for k in _ATTACHED_KEYS)


def _was_a_try(m: dict[str, Any]) -> bool:
    """An answer that started a try (its card is a "try" card): the question
    before it asked for a try, so it is not one to try a model on."""
    cards = m.get("configCards")
    return isinstance(cards, list) and any(isinstance(c, dict) and c.get("kind") == "try" for c in cards)


def _old_facts(m: dict[str, Any]) -> dict[str, Any]:
    """The answer the chat got, READ from it: its text byte for byte, which
    model gave it, how long it took and the tokens it wrote (``None`` = not
    known; tokens are never zero, and a time measured under 0.05 s is 0.0,
    which the card says as "under 0.1 s")."""
    route = m.get("route") if isinstance(m.get("route"), dict) else {}
    by = str(route.get("label") or route.get("model") or route.get("provider") or "")
    timing = m.get("timing") if isinstance(m.get("timing"), dict) else {}
    start, end = _num(timing.get("startedAt")), _num(timing.get("endedAt"))
    seconds = round((end - start) / 1000.0, 1) if start is not None and end is not None and end >= start else None
    usage = m.get("usage") if isinstance(m.get("usage"), dict) else {}
    out = usage.get("output_tokens")
    tokens = int(out) if isinstance(out, int) and not isinstance(out, bool) and out > 0 else None
    return {"text": _text(m), "by": by[:120], "seconds": seconds, "tokens": tokens}


def questions_of(messages: list[dict[str, Any]], last: int = ASK_LAST) -> list[dict[str, Any]]:
    """The chat's newest *last* ANSWERED questions, oldest first: each
    ``{at, text, attached, old}`` where ``at`` is the question's place in
    *messages*, ``attached`` whether files were attached to it (they are not
    sent) and ``old`` the answer the chat got right after it
    (:func:`_old_facts`).
    A question with no answer yet (the one being answered now, a reply that
    failed) is not one of them: there is nothing to set beside the new
    answer; nor one that asked for a try. Pure."""
    found: list[dict[str, Any]] = []
    for i in range(len(messages) - 1, -1, -1):
        if len(found) >= last:
            break
        m = messages[i]
        if not _is_question(m):
            continue
        answer = None
        for j in range(i + 1, len(messages)):
            nxt = messages[j]
            if _is_question(nxt):
                break
            if _is_own_answer(nxt):
                answer = nxt
                break
        if answer is None or not _text(answer).strip() or _was_a_try(answer):
            continue
        found.append({"at": i, "text": _text(m), "attached": _had_files(m), "old": _old_facts(answer)})
    found.reverse()
    return found


def history_up_to(messages: list[dict[str, Any]], at: int) -> list[dict[str, str]]:
    """The conversation the tried model is given for the question at *at*:
    every question and own answer up to and including it, ``{role,
    content}`` only; outside words left out. Pure."""
    out: list[dict[str, str]] = []
    for m in messages[: at + 1]:
        if m.get("role") == "user" and bool(_text(m).strip()) and not m.get("continuation") and not any(
            m.get(k) for k in _OUTSIDE_KEYS
        ):
            out.append({"role": "user", "content": _text(m)})
        elif _is_own_answer(m) and _text(m).strip():
            out.append({"role": "assistant", "content": _text(m)})
    return out


# --------------------------------------------------------------------------- #
# the model: only your own, held
# --------------------------------------------------------------------------- #
def model_words(model: str) -> str:
    """A model's name as the library says it ("Qwen3 8B"), else its own."""
    try:
        from .library import entry_for

        e = entry_for(model)
        return e.name if e is not None else model
    except Exception:  # noqa: BLE001
        return model


def server_words(platform: Any, provider: str) -> str:
    """The model server's name as the user gave it. Never raises."""
    try:
        from ..providers.egress import friendly_name

        return friendly_name(provider, getattr(platform, "providers", None)) or provider
    except Exception:  # noqa: BLE001
        return provider


def provider_for_node(node_id: str) -> str:
    """The provider the model menu lists a model server's models under (the
    settings slot for ``ollama`` / ``custom``, else ``fleet-<id>``)."""
    from .library import pin_providers

    names = pin_providers(node_id)
    return names[0] if names else ""


AMBIGUOUS_WORDS = "{server} has more than one model that could be “{want}”: {names}. Say which one."
NOT_IN_MENU_WORDS = "{server} is not in the model menu yet, so its models cannot be asked from a chat. {step}"


def installed_pick(d: Any, target: Any, want: str) -> str:
    """The installed model on *target* that *want* names: its exact name, a
    library name ("Qwen3 8B"), or the start of one name ("qwen" when only one
    installed model starts so). :class:`TryRefused` in words otherwise.
    BLOCKING (one bounded read of what the server has)."""
    from . import library as L

    try:
        name, _size = L._installed_name(d, target, want)  # noqa: SLF001 — the library's own matcher
        return name
    except L.LibraryProblem as exc:
        if exc.status != 404:
            raise TryRefused(exc.words, status=exc.status) from None
        miss = exc.words
    raw = " ".join(str(want or "").split()).lower()
    rows, _why = L.installed_on(target, L.auth_headers(d, target))
    hits = [str(r["id"]) for r in rows if raw and str(r["id"]).lower().startswith(raw)]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise TryRefused(AMBIGUOUS_WORDS.format(server=target.label, want=want, names=", ".join(hits[:8])))
    raise TryRefused(miss, status=404)


def _own_kind(provider: str) -> bool:
    p = (provider or "").strip().lower()
    return p in ("ollama", "custom") or p.startswith("fleet-")


def model_problem(platform: Any, provider: str, model: str, *, local_only: bool) -> str:
    """Why *model* on *provider* cannot be tried, in words, or ``""``. Pure
    reads (the provider manager's cached tables), never a request."""
    from ..providers.egress import peer_gone_name, proxy_routes_to_cloud, stays_on_this_network
    from ..providers.failure_words import peer_gone_words
    from .library import is_cloud_name

    p = (provider or "").strip().lower()
    name = model_words(model)
    if not str(model or "").strip():
        return NO_MODEL_WORDS
    manager = getattr(platform, "providers", None)
    # 42-a's one rule, asked FIRST (tests/test_next_leaps_42a_peer_models.py
    # lists this place): a model a paired computer no longer shares reads
    # "not on this PC or your network" to the readers below, which is
    # untrue. What really happened, by the computer's name; nothing is asked.
    gone = peer_gone_name((provider or "").strip(), manager)
    if gone:
        return PEER_GONE_TRY_WORDS.format(gone=peer_gone_words(gone))
    if not _own_kind(p):
        return NOT_YOURS_WORDS.format(who=f"{name} ({server_words(platform, p) or p})")
    if is_cloud_name(model):
        return CLOUD_NAME_WORDS.format(model=name)
    if proxy_routes_to_cloud(p, model, manager):
        return PROXY_CLOUD_WORDS.format(server=server_words(platform, p), model=name)
    # A model of your own runs on this PC or your network: the one predicate
    # the Local only lock and the Environment line read. A server slot
    # pointed at an address on the internet may be a paid cloud API.
    if not stays_on_this_network(p, manager, getattr(platform, "config", None), model):
        words = LOCAL_ONLY_WORDS if local_only else OFF_NETWORK_WORDS
        return words.format(server=server_words(platform, p), model=name)
    return ""


def chat_model(platform: Any, setup: dict[str, Any]) -> tuple[str, str]:
    """``(provider, model)`` the chat answers with: its own pick, else the
    default."""
    prov = str(setup.get("provider") or "").strip()
    mod = str(setup.get("model") or "").strip()
    if prov and mod:
        return prov, mod
    cfg = getattr(platform, "config", None)
    return str(getattr(cfg, "default_provider", "") or ""), str(getattr(cfg, "default_model", "") or "")


def _same(a: str, b: str) -> bool:
    from .library import same_model

    try:
        return same_model(a, b)
    except Exception:  # noqa: BLE001
        return a == b


# --------------------------------------------------------------------------- #
# the prompt: the identity spine, as in any chat; no tools
# --------------------------------------------------------------------------- #
def system_for(d: Any, persona: str, provider: str, model: str) -> str:
    """The system prompt each question is asked under: the chat's persona
    (resolved as chat resolves it: the chat's own, else the default persona),
    where the model runs, the text-only lines (no tools) and the profile.
    Never raises (a part that cannot be read is left out, as chat does)."""
    from ..daemon import chat_turn as ct

    platform = d.platform
    try:
        from ..personas import PersonaStore
        from ..personas.builtins import BUILTIN_PERSONAS

        builtins = getattr(d, "_PERSONAS", None) or BUILTIN_PERSONAS
        head = ct._resolve_persona(
            PersonaStore(platform.engine), builtins, persona, getattr(platform.config, "default_persona", "")
        )
    except Exception:  # noqa: BLE001 — the rest of the prompt still stands
        head = ""
    try:
        where = ct.model_where_line(platform, provider, model)
    except Exception:  # noqa: BLE001
        where = ""
    # The Environment section as chat builds it (``chat_prompt.ChatPrompt.
    # head``), the text-only lines in place of the exit lines (no tools).
    env = "\n\n# Environment\n" + where + ct.TEXT_ONLY_LINES
    return (head or "") + env + ct._profile_section(platform)


def plan_for(d: Any, provider: str, model: str, system: str, history: list[dict[str, str]]) -> tuple[list[Any], str]:
    """``(messages, system)`` for one question: the history planned for the
    tried model's window (``plan_history``, chat's readers), the recap of
    what was left out added to the system prompt as chat adds it. BLOCKING
    (a window read can touch the settings)."""
    from ..context import plan_history
    from ..daemon import chat_turn as ct
    from ..daemon.chat_refs import fence_agent_lines
    from ..documents.sources import history_without_figure_links
    from ..providers.adapters.base import LLMMessage

    items = history_without_figure_links(fence_agent_lines(list(history)))
    window = ct._context_window(d, provider, model)
    plan = plan_history(
        items,
        window=window,
        system_text=system,
        chars_per_token=ct._history_ratio(d, provider, model),
        **ct._reserve_kw(d, provider, model, window),
    )
    msgs = [LLMMessage(role=str(m.get("role") or "user"), content=str(m.get("content") or "")) for m in plan.messages]
    return msgs, system + ("\n\n" + plan.recap if plan.recap else "")


# --------------------------------------------------------------------------- #
# one try
# --------------------------------------------------------------------------- #
@dataclass
class TryRun:
    id: str
    thread_id: str
    title: str
    provider: str
    model: str
    name: str
    server: str
    by: str
    local_only: bool
    items: list[dict[str, Any]] = field(default_factory=list)
    state: str = ASKING
    words: str = ""
    started_at: float = 0.0
    ended_at: "float | None" = None
    #: The background job asking the questions (an asyncio task handle;
    #: never shown, and never a run's task words).
    job: "asyncio.Task[Any] | None" = None

    def view(self) -> dict[str, Any]:
        done = sum(1 for it in self.items if it.get("new") is not None)
        return {
            "id": self.id,
            "thread_id": self.thread_id,
            "chat_title": self.title,
            "provider": self.provider,
            "model": self.model,
            "name": self.name,
            "server": self.server,
            "choice": f"{self.provider}::{self.model}",
            "by": self.by,
            "local_only": self.local_only,
            "state": self.state,
            "done": done,
            "total": len(self.items),
            "words": self.words,
            "tools_off_words": TOOLS_OFF_WORDS.format(name=self.name),
            "nothing_changed_words": NOTHING_CHANGED_WORDS,
            "items": [
                {
                    "question": it["question"],
                    "attached": bool(it.get("attached")),
                    # Sent to the model (an answer may not have come: a Stop
                    # while it was with the model).
                    "asked": bool(it.get("asked")),
                    "old": dict(it["old"]),
                    "new": dict(it["new"]) if it.get("new") else None,
                }
                for it in self.items
            ],
        }


class TryManager:
    """The daemon's tries: one at a time, the newest :data:`KEEP_RUNS` kept
    for their cards."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, TryRun] = {}
        self._order: list[str] = []
        #: End events sent from a job's done callback, held until sent.
        self._tails: set[asyncio.Task[Any]] = set()

    # -- reads ----------------------------------------------------------------
    def get(self, run_id: str) -> "TryRun | None":
        with self._lock:
            return self._runs.get(str(run_id or ""))

    def running(self) -> "TryRun | None":
        with self._lock:
            return next((r for r in self._runs.values() if r.state == ASKING), None)

    # -- start ----------------------------------------------------------------
    async def start(self, d: Any, thread_id: str, provider: str, model: str, *, by: str) -> TryRun:
        """Check everything, then start the try in the background. Raises
        :class:`TryRefused` in words before anything is asked."""
        from ..core.ids import new_id
        from ..providers.egress import LOCAL_ONLY_UNREAD_START_WORDS, setup_local_only_read

        platform = d.platform
        chat = await asyncio.to_thread(read_chat, platform.engine, thread_id)
        if chat is None:
            raise TryRefused(NO_CHAT_WORDS, status=404)
        provider = str(provider or "").strip()
        model = str(model or "").strip()
        # H-17 (H-14's rule for a door that starts work from a chat): a saved
        # setup that cannot be parsed starts nothing, before anything is asked.
        read = setup_local_only_read(chat.get("setup_json", ""))
        if read is None:
            raise TryRefused(LOCAL_ONLY_UNREAD_START_WORDS, status=503)
        local_only = read
        problem = model_problem(platform, provider, model, local_only=local_only)
        if problem:
            raise TryRefused(problem)
        own_p, own_m = chat_model(platform, chat["setup"])
        name = model_words(model)
        if own_p.strip().lower() == provider.lower() and _same(own_m, model):
            raise TryRefused(SAME_MODEL_WORDS.format(name=name))
        asked = questions_of(chat["messages"])
        if not asked:
            raise TryRefused(NO_QUESTIONS_WORDS)
        run = TryRun(
            id=new_id("try"),
            thread_id=chat["id"],
            title=chat["title"] or "this chat",
            provider=provider,
            model=model,
            name=name,
            server=server_words(platform, provider),
            by=by,
            local_only=local_only,
            items=[
                {"question": q["text"], "attached": q["attached"], "old": q["old"], "new": None, "_at": q["at"]}
                for q in asked
            ],
            started_at=time.time(),
        )
        # One check and one write, under one lock: a second try never starts
        # beside a running one.
        with self._lock:
            busy = next((r for r in self._runs.values() if r.state == ASKING), None)
            if busy is not None:
                raise TryRefused(BUSY_WORDS.format(name=busy.name, title=busy.title))
            self._runs[run.id] = run
            self._order.append(run.id)
            while len(self._order) > KEEP_RUNS:
                old = self._order.pop(0)
                if self._runs.get(old) is not None and self._runs[old].state != ASKING:
                    self._runs.pop(old, None)
                else:
                    self._order.insert(0, old)
                    break
        job = asyncio.create_task(self._run(d, run, chat))
        # A job stopped before its first step never runs ``_run`` (nor its
        # ``finally``): the try is ended when the job is over, whatever way.
        job.add_done_callback(lambda _job: self._never_left_asking(d, run))
        run.job = job
        return run

    def _never_left_asking(self, d: Any, run: TryRun) -> None:
        """The try's job is over: a try it did not end (it was stopped before
        it began) is ended here as stopped, checked and written under the
        lock, and its end event is sent. Never raises."""
        with self._lock:
            if run.state != ASKING:
                return
            run.state = STOPPED
            run.words = self._stopped_words(run)
            run.ended_at = time.time()
        try:
            tail = asyncio.get_running_loop().create_task(self._publish(d.platform, run, ended=True))
            self._tails.add(tail)
            tail.add_done_callback(self._tails.discard)
        except Exception:  # noqa: BLE001 — the card reads the try again
            pass

    def stop(self, run_id: str) -> "TryRun | None":
        """Stop a running try (its state is read and the stop asked under the
        one lock its end is written under)."""
        with self._lock:
            run = self._runs.get(str(run_id or ""))
            if run is not None and run.state == ASKING and run.job is not None:
                run.job.cancel()
        return run

    # -- the questions --------------------------------------------------------
    async def _run(self, d: Any, run: TryRun, chat: dict[str, Any]) -> None:
        """Ask, then END the try, whichever way out: a Stop at any await (the
        prompt being built included), a model that did not answer, a break.
        A try is never left "asking" with nothing asking."""
        from ..core.failures import plain_failure

        platform = d.platform
        ended: tuple[str, str] = (FAILED, "The try could not finish.")
        try:
            ended = await self._ask_all(d, run, chat)
        except asyncio.CancelledError:
            ended = (STOPPED, self._stopped_words(run))
        except Exception as exc:  # noqa: BLE001 — a try that breaks says so
            log.warning("a model try failed", exc_info=True)
            ended = (FAILED, plain_failure("The try could not finish.", exc))
        finally:
            self._end(run, *ended)
        await self._publish(platform, run, ended=True)

    async def _ask_all(self, d: Any, run: TryRun, chat: dict[str, Any]) -> tuple[str, str]:
        """Ask each question in turn; ``(state, words)`` the try ends with."""
        from ..core.failures import plain_failure
        from ..eval.call_ledger import tool_scope
        from ..providers import egress

        platform = d.platform
        system = await asyncio.to_thread(system_for, d, chat["persona"], run.provider, run.model)
        ctx = _UsageCtx(engine=platform.engine, thread_id=run.thread_id)
        with egress.local_only_scope(run.local_only), tool_scope(USAGE_TOOL, ctx):
            for it in run.items:
                history = history_up_to(chat["messages"], it["_at"])
                msgs, sys_text = await asyncio.to_thread(plan_for, d, run.provider, run.model, system, history)
                began = _clock()
                # From here the question is with the model: a Stop now leaves
                # it asked and not answered, and the card says so.
                it["asked"] = True
                try:
                    route = await asyncio.wait_for(
                        platform.router.complete(
                            provider=run.provider, model=run.model, system=sys_text,
                            messages=msgs, tools=[], pin=True,
                        ),
                        timeout=CALL_TIMEOUT_S,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — said, by name, and the try ends
                    it["new"] = {"text": "", "seconds": None, "tokens": None,
                                 "error": plain_failure(f"{run.name} did not answer.", exc)}
                    return FAILED, DID_NOT_ANSWER.format(name=run.name)
                resp = getattr(route, "response", None)
                usage = getattr(resp, "usage", None) or {}
                out = usage.get("output_tokens") if isinstance(usage, dict) else None
                it["new"] = {
                    "text": str(getattr(resp, "text", "") or "")[:ANSWER_CHARS],
                    "seconds": round(max(0.0, _clock() - began), 1),
                    "tokens": int(out) if isinstance(out, int) and not isinstance(out, bool) and out > 0 else None,
                    "error": "",
                }
                await self._publish(platform, run, ended=False)
        # The count only: the card's own line says the try changed nothing
        # (``NOTHING_CHANGED_WORDS``), and the chat page leaves it out while
        # the chat answers with this model.
        return DONE, f"Asked {len(run.items)} of your questions."

    @staticmethod
    def _count(run: TryRun) -> int:
        return sum(1 for it in run.items if it.get("new") is not None)

    @classmethod
    def _stopped_words(cls, run: TryRun) -> str:
        """A Stop's words, the same from either way a stop ends a try: they
        count ANSWERS (a question with the model when Stop came was asked,
        and the card says so beside it)."""
        return f"Stopped. {cls._count(run)} of {len(run.items)} were answered."

    def _end(self, run: TryRun, state: str, words: str) -> None:
        with self._lock:
            run.state = state
            run.words = words
            run.ended_at = time.time()

    @staticmethod
    async def _publish(platform: Any, run: TryRun, *, ended: bool) -> None:
        from ..core.events import EventType

        bus = getattr(platform, "event_bus", None)
        if bus is None:
            return
        payload = {
            "id": run.id, "thread_id": run.thread_id, "model": run.model, "name": run.name,
            "server": run.server, "done": TryManager._count(run), "total": len(run.items), "state": run.state,
            "by": run.by,
        }
        try:
            await bus.publish(EventType.MODEL_TRY_ENDED if ended else EventType.MODEL_TRY_PROGRESS, payload)
        except Exception:  # noqa: BLE001 — the card reads the try again
            pass


@dataclass
class _UsageCtx:
    """What ``eval.call_ledger.tool_scope`` reads: the try's model calls go on
    ONE usage row in the chat they were asked for."""

    engine: Any
    thread_id: str
    session_id: str = "chat"


_MANAGER_LOCK = threading.Lock()


def manager_for(d: Any) -> TryManager:
    """The daemon's one :class:`TryManager` (kept on the platform)."""
    if not hasattr(d, "platform"):
        d = getattr(getattr(d, "config_writer", None), "d", None) or d
    platform = getattr(d, "platform", d)
    with _MANAGER_LOCK:
        mgr = getattr(platform, "_model_tries", None)
        if not isinstance(mgr, TryManager):
            mgr = TryManager()
            platform._model_tries = mgr
        return mgr


__all__ = [
    "ASK_LAST",
    "TryManager",
    "TryRefused",
    "TryRun",
    "history_up_to",
    "manager_for",
    "model_problem",
    "provider_for_node",
    "questions_of",
    "read_chat",
    "system_for",
]
