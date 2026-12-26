"""Plain words for a failed model call (v1.354.0, G28).

Every chat error used to be ONE string — the adapter's own
``"openrouter API error 401: No auth credentials found"``, a router refusal
that named raw ids ("anthropic runs through claude-cli…") and config keys
("local_primary_policy=refuse"), or an agent run's
``"Session failed: ProviderError: …"``. A new user cannot act on any of them.

This module turns a failure into three fields, deterministically, from what
the failure already CARRIES (no model call ever explains an error — the
audit's "do not build" list):

* ``title`` — the headline in plain words, never the server's text
  ("OpenRouter refused your key", "Claude Code isn't signed in");
* ``fix`` — what the user can do next, naming the real place in the app;
* ``technical`` — the original detail, secret-shaped values masked
  (``detections.redact.mask``), for whoever wants it.

What it reads, in order (the typed fields, never string guesses where a type
exists):

1. ``kind`` — stamped by ``ModelRouter._unavailable_error`` on its own
   refusals (``signed_out`` / ``answered_error`` / ``unreachable`` /
   ``timeout`` / ``interrupted`` / ``cooldown``), with ``failed_provider``,
   ``cli``, ``partial`` and ``retry_in`` beside it;
2. ``status_code`` — a typed :class:`~.adapters.base.ProviderError`
   (401/403 → the key, 429/5xx → busy);
3. ``failed_provider`` — stamped by the router on the primary's failure, so
   the headline names the provider that actually failed (an Auto turn's
   pick, a default's), else the adapter's own ``"<provider> API error"``
   prefix, else the caller's hint;
4. :func:`~.router.local_failure_kind` — a transport shape with no status.

The walk follows ``__cause__`` / ``__context__`` (bounded), because the
router wraps "every connected model is busy" around the primary's error.

Never raises: a failure to find words is the generic headline, and the
technical text is always there.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from . import subscription_clis as _SUBS

#: WHERE the words are read (v1.359.0, wave 9). A chat's fix says what to do
#: in the chat ("Press Retry, or pick another model for this chat."); a RUN —
#: a schedule's fire, a background job, a helper agent — is read on its
#: Schedules row, its run page, the bell and the phone, where there is no
#: Retry button and no "this chat", so its fix says what to do there ("Run it
#: again, or choose another model in Settings."). ``Orchestrator.run_session``
#: sets "run" for the length of every run (:func:`run_surface`), so a failure
#: worded inside one — the run's summary, the background-job banner the
#: router publishes, an alert — reads the run's words; a chat turn never sets
#: it and keeps the chat's sentence byte for byte.
SURFACE_CHAT = "chat"
SURFACE_RUN = "run"
#: v1.378.0: a Build session's turn (the IJ harness). Every sentence reads as
#: the chat's except the ONE whose way out differs: a safety refusal is undone
#: in a session with Rewind, in a chat by editing an earlier message.
SURFACE_BUILD = "build"
#: v1.378.0 review: the PHONE (a messaging channel's chat lane, and a desktop
#: reply delivered into a phone thread) and a Build PANE's chat (one
#: conversation per terminal). Each reads as the chat's except a safety
#: refusal's way out, which must be one that surface can take: the phone has
#: "/new" and no Edit; a pane has neither a new-chat press nor Edit, and a
#: new terminal IS a new conversation.
SURFACE_PHONE = "phone"
SURFACE_PANE = "pane"
#: v1.433.0 review: the browser add-on's SIDEBAR (``browser/panel.py`` arms it
#: around its turn, :func:`set_sidebar_surface`). Since the sidebar shows the
#: chat lane's own end-of-turn words and its failure line, every sentence
#: reads as the chat's except where the chat names a press the sidebar does
#: not have: no Retry button (the user sends the message again,
#: :func:`press_retry`) and no Edit or New chat on its messages (the header's
#: New conversation button starts again).
SURFACE_SIDEBAR = "sidebar"
_SURFACE: ContextVar[str] = ContextVar("ij_failure_surface", default=SURFACE_CHAT)
#: Where a run's model is chosen (the default model lives in Settings).
RUN_MODEL_PLACE = "Settings"


@contextmanager
def run_surface() -> Iterator[None]:
    """Word every failure inside this block for a RUN (see :data:`_SURFACE`).
    The context rides every task and worker thread the run makes."""
    token = _SURFACE.set(SURFACE_RUN)
    try:
        yield
    finally:
        _SURFACE.reset(token)


#: v1.547.0 (next leaps 13-a, decision D-13.2): True while the work in flight
#: ANSWERS THE PHONE. Unlike :data:`_SURFACE` it is never set back by
#: :func:`run_surface`: a helper run a phone turn starts, and a run the phone
#: started (origin ``comm:<channel>``, marked by ``agents/runtime``), still
#: answer the phone through the messaging service. Read by what may tell
#: less there (``workmap/tools.py``: titles, dates and status only).
_TO_PHONE: ContextVar[bool] = ContextVar("ij_answers_the_phone", default=False)


def answers_the_phone() -> bool:
    """Does the work in flight answer the phone (:data:`_TO_PHONE`, or the
    phone's own surface)? Never raises (unsure reads as the phone: a reader
    that asks then tells less)."""
    try:
        return _TO_PHONE.get() is True or current_surface() == SURFACE_PHONE
    except Exception:  # noqa: BLE001
        return True


def mark_answers_the_phone(on: bool) -> Any:
    """Set :data:`_TO_PHONE` for what follows when ``on`` (never turned OFF
    inside work that already answers the phone); returns the token for
    :func:`reset_answers_the_phone`."""
    return _TO_PHONE.set(bool(on) or _TO_PHONE.get() is True)


def reset_answers_the_phone(token: Any) -> None:
    """Undo :func:`mark_answers_the_phone`. Never raises."""
    try:
        _TO_PHONE.reset(token)
    except Exception:  # noqa: BLE001 — another context's token
        _TO_PHONE.set(False)


@contextmanager
def phone_surface() -> Iterator[None]:
    """Word every failure inside this block for the PHONE (v1.378.0 review):
    ``comm.inbound`` arms it around the phone's chat turn, and the desktop's
    reply into a phone thread around its own. v1.547.0: the work inside it
    answers the phone (:func:`answers_the_phone`)."""
    token = _SURFACE.set(SURFACE_PHONE)
    phone = _TO_PHONE.set(True)
    try:
        yield
    finally:
        _TO_PHONE.reset(phone)
        _SURFACE.reset(token)


def set_build_surface() -> Any:
    """Word failures as a Build session's from here (v1.378.0); returns the
    token for :func:`reset_surface`. ``routes/build.start_build_turn`` arms it
    while the turn's driver task is created (the task copies the context,
    like the account pin)."""
    return _SURFACE.set(SURFACE_BUILD)


def set_sidebar_surface() -> Any:
    """Word failures as the browser sidebar's from here (v1.433.0 review);
    returns the token for :func:`reset_surface`. ``browser/panel.PanelTurns``
    arms it for the length of its turn (the turn is its own task, and every
    task the chat lane starts inside it copies the context)."""
    return _SURFACE.set(SURFACE_SIDEBAR)


def reset_surface(token: Any) -> None:
    """Undo :func:`set_build_surface` / :func:`set_sidebar_surface`. Never raises."""
    try:
        _SURFACE.reset(token)
    except Exception:  # noqa: BLE001
        pass


def current_surface() -> str:
    """"run" inside :func:`run_surface`, "build" inside a Build turn
    (:func:`set_build_surface`), "phone" inside :func:`phone_surface`,
    "sidebar" inside the browser sidebar's turn (:func:`set_sidebar_surface`),
    else "chat". Never raises."""
    try:
        value = _SURFACE.get()
        return value if value in (
            SURFACE_RUN, SURFACE_BUILD, SURFACE_PHONE, SURFACE_SIDEBAR,
        ) else SURFACE_CHAT
    except Exception:  # noqa: BLE001
        return SURFACE_CHAT

#: Where accounts, sign-ins and API keys live in the app: Settings' own
#: Connections group, whose first row holds the Accounts page (its Sign in
#: buttons, v1.353.0 G33, and every key). Named only to the GROUP on
#: purpose: the rows inside it are named like their pages (v1.354.0, G67),
#: so a deeper path would go stale with the next rename.
ACCOUNTS_PLACE = "Settings › Connections"

#: The name a person knows each provider by. The twin of the dashboard's
#: ``lib/onboarding`` FRIENDLY table (``providerDisplay``), so a headline and
#: the model menu say the same word ("claude-cli" → "Claude Code").
PLAIN_NAMES: dict[str, str] = {
    # v1.426.0 (E5): the subscription CLIs' names come from THE table
    # (``providers/subscription_clis``); the rest are the API providers'.
    **_SUBS.NAMES,
    "opencode-cli": "OpenCode",
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google": "Google Gemini",
    "xai": "xAI",
    "openrouter": "OpenRouter",
    "ollama": "Ollama",
    "custom": "your model server",
    # v1.358.0 + v1.807.0: the four local model servers the dashboard names
    # (lib/onboarding.ts FRIENDLY rows) — kept equal by tests/test_integrate_wave4_v13540.
    "lmstudio": "LM Studio",
    "llamacpp": "llama.cpp",
    "vllm": "vLLM",
    "omlx": "MLX / oMLX",
    "mock": "the demo model",
    "auto": "Auto",
}

#: v1.455.0 (a USER BUG: the phone said "Fleet-custom couldn't answer"): the
#: words for the user's OWN model server when it has no name of its own —
#: the ``custom`` slot, a bare ``fleet-<id>``, or a node still wearing the
#: label the registry SEEDED for a config slot (below). A node the user
#: labelled keeps its label.
MODEL_SERVER_WORDS = PLAIN_NAMES["custom"]

#: The labels ``fleet.registry.FleetRegistry.seeded`` gives the two config
#: endpoint slots until the user names the machine (v1.360.0, lane 10B; pinned
#: equal to the registry and to the dashboard's ``lib/onboarding.
#: SEED_ENDPOINT_LABELS``; ``daemon/chat_turn`` re-exports it). Not a name.
SEED_ENDPOINT_LABELS: dict[str, str] = {"custom": "Custom endpoint", "ollama": "Ollama endpoint"}


#: The config slots' provider ids (the slot itself and its fleet twin).
_SLOT_IDS: frozenset[str] = frozenset(
    {"custom", *(f"fleet-{slot}" for slot in SEED_ENDPOINT_LABELS)}
)


def own_server_name(name: str, provider: str = "") -> str:
    """*name* (what a lookup found for *provider*), or
    :data:`MODEL_SERVER_WORDS` when it is no name: a node still wearing the
    label the registry seeded ("Custom endpoint"), or a config slot
    (``custom``, ``fleet-custom``, ``fleet-ollama``) with no label or only
    its id. Any other provider answers *name* unchanged (else its id).
    Never raises."""
    try:
        pid = " ".join(str(provider or "").split()).lower()
        n = " ".join(str(name or "").split())
        if pid != "custom" and not pid.startswith("fleet-"):
            return n
        if n in SEED_ENDPOINT_LABELS.values():
            return MODEL_SERVER_WORDS
        if pid in _SLOT_IDS and (not n or n.lower() == pid):
            return MODEL_SERVER_WORDS
        return n or str(provider or "")
    except Exception:  # noqa: BLE001 — wording only
        return str(name or "")


#: Brands spelled in lower case on purpose — never capitalised at the start
#: of a sentence ("llama.cpp couldn't finish this answer").
_LOWER_CASE_BRANDS: frozenset[str] = frozenset({"llama.cpp"})

#: The subscription CLIs a user SIGNS IN to (Accounts has a Sign in button
#: for each, v1.353.0 G33) — a refusal from one is about the sign-in, not a key.
#: v1.426.0 (E5): read from THE table (``providers/subscription_clis``).
SIGN_IN_CLIS: frozenset[str] = _SUBS.PROVIDER_SET

#: The words when the provider is unknown.
_SOMEONE = "the AI service"

#: v1.420.0: a 429 whose reset is at least this far away is the account's
#: usage limit, whatever the adapter said about transience.
LIMIT_RESET_S = 300.0


def _reset_words(secs: float) -> str:
    """" (in about N minutes|hours)" for a known reset, else ""."""
    if not secs or secs < 60:
        return ""
    mins = int(math.ceil(secs / 60))
    if mins < 120:
        return f" (in about {mins} minutes)"
    hours = int(math.ceil(secs / 3600))
    return f" (in about {hours} hours)"

#: The kinds ``ModelRouter._unavailable_error`` stamps on its refusals — and
#: (v1.378.0) ``"refusal"``, a provider's safety check declining the
#: conversation (``adapters.base.ProviderRefusal``).
REFUSAL_KINDS: frozenset[str] = frozenset(
    {"signed_out", "answered_error", "unreachable", "timeout", "interrupted", "cooldown", "refusal"}
)

#: v1.378.0: a vendor's refusal CATEGORY in plain words, for the ones whose
#: meaning is plain (Anthropic's ``stop_details.category``, Codex's
#: ``cyberPolicy``). Any other category — or none — is left out of the
#: sentence (it stays in the technical fold); a topic is never guessed.
REFUSAL_TOPICS: dict[str, str] = {
    "cyber": "computer security",
    "bio": "biology",
    "military_weapons": "weapons",
    "general_harms": "harmful content",
}

#: The way out of a declined conversation, per surface (v1.378.0). Retry can
#: never help (the same conversation is judged again), so none says "Retry".
REFUSAL_WAY_OUT: dict[str, str] = {
    SURFACE_CHAT: "Start a new chat, or edit an earlier message to go back before the part it flagged.",
    SURFACE_BUILD: "Rewind to before the message that set it off, or start a new session.",
    SURFACE_RUN: "Change the task, then run it again.",
    # v1.378.0 review: a way out each surface can really take.
    SURFACE_PHONE: "Send /new to start a new conversation.",
    SURFACE_PANE: "Open a new terminal to start a new conversation.",
    # v1.433.0 review: the sidebar's messages have no Edit; its header does.
    SURFACE_SIDEBAR: "Start a new conversation with the New conversation button at the top of the sidebar.",
}

#: ``"<provider> API error <status>: <detail>"`` — the one message shape
#: ``adapters.base.provider_error_from_response`` builds. The provider may
#: carry a parenthesised note ("openai (ChatGPT backend)").
_API_ERROR_RX = re.compile(
    r"^\s*(?P<p>[A-Za-z0-9_.\-]+)(?:\s*\([^)]{0,60}\))?\s+API error\s+(?P<s>\d{3})\b"
)

#: How far the cause chain is walked (the router wraps once; a lane may wrap
#: again). Bounded so a cyclic chain can never spin.
_CHAIN = 6


def plain_name(provider: str, manager: Any = None) -> str:
    """The plain name for *provider* ("" when there is none). A fleet node
    reads as the label the user gave it (``egress.friendly_name``); an
    adapter's ``"openai (ChatGPT backend)"`` reads as its first word's name;
    an unknown id reads as itself. Never raises."""
    p = " ".join(str(provider or "").split())
    if not p:
        return ""
    key = p.lower()
    if key in PLAIN_NAMES:
        return PLAIN_NAMES[key]
    head = key.split(" (", 1)[0].strip()
    if head in PLAIN_NAMES:
        return PLAIN_NAMES[head]
    if key.startswith("fleet-"):
        # v1.455.0: a config slot with no name of its own (no manager to
        # ask, no label) or a node with the seeded "Custom endpoint" label is
        # "your model server", never "Fleet-custom couldn't answer".
        try:
            from .egress import friendly_name

            return own_server_name(friendly_name(p, manager) or p, p)
        except Exception:  # noqa: BLE001 — wording only
            return own_server_name(p, p)
    return p


def heading(name: str) -> str:
    """*name* at the start of a sentence: OUR lower-case phrases ("your own
    endpoint") get a capital; a brand keeps its own casing ("xAI", never
    "XAI" — the v1.353.0 lane 3A review rule)."""
    if not name:
        return name
    first = name.split(" ")[0]
    if first != first.lower() or first in _LOWER_CASE_BRANDS:
        return name
    return name[0].upper() + name[1:]


class _Facts:
    """What a failure carries, read once off its cause chain."""

    __slots__ = ("kind", "provider", "cli", "status", "partial", "retry_in", "transport", "limit")

    def __init__(self) -> None:
        self.kind = ""
        self.provider = ""
        self.cli = ""
        self.status: int | None = None
        self.partial = False
        self.retry_in = 0.0
        self.transport = ""
        #: v1.420.0: a 429 that is the ACCOUNT'S OWN limit (the adapter said
        #: ``transient=False``, or its reset is minutes away), not a passing
        #: busy moment — "Run it again shortly" would be a lie for hours.
        self.limit = False


def _cli_sign_in_refusal(text: str) -> str:
    """The CLI provider whose OWN sign-in refusal *text* carries ("" when
    none). Every CLI sign-in failure (``cli_auth.cli_failure_message``, the
    Claude transport's ``signed_out_message``) puts ``cli_auth.SIGN_IN_FIX``
    verbatim in its message: matched against that one constant, never
    guessed from loose words. Never raises."""
    if not text:
        return ""
    try:
        from .cli_auth import SIGN_IN_BINARIES, SIGN_IN_FIX

        for provider, binary in SIGN_IN_BINARIES.items():
            fix = SIGN_IN_FIX.get(binary, "")
            if fix and fix in text:
                return provider
    except Exception:  # noqa: BLE001 — wording only
        return ""
    return ""


def _transport_kind(text: str) -> "tuple[str, bool]":
    """``(kind, partial)`` for an error the Claude transport made, read off
    the transport's OWN constants (``claude_native.transport.TIMEOUT_PREFIX``
    / ``INCOMPLETE_PREFIX`` / ``DROPPED``), never loose words — the fallback
    for an error that arrives without the ``kind`` the transport stamps on it
    (v1.358.0: a Claude Code timeout read as an anonymous "couldn't finish").
    ``("", False)`` when it is not one. Never raises."""
    if not text:
        return "", False
    try:
        from .adapters.claude_native.transport import DROPPED, INCOMPLETE_PREFIX, TIMEOUT_PREFIX

        t = text.lstrip()
        if t.startswith(TIMEOUT_PREFIX):
            return "timeout", False
        if t.startswith(INCOMPLETE_PREFIX):
            return "interrupted", True
        if t.startswith(DROPPED):
            return "interrupted", False
    except Exception:  # noqa: BLE001 — wording only
        return "", False
    return "", False


#: ``"<provider id>: …"`` — the prefix an adapter puts on its own errors
#: ("claude-cli: CLI timed out …"). Counted only for a provider id this
#: module knows (:data:`PLAIN_NAMES`), so an unrelated "error: …" names no one.
_PROVIDER_PREFIX_RX = re.compile(r"^\s*(?P<p>[a-z][a-z0-9_.\-]{1,40}):\s")


def _provider_error_type() -> "type | tuple":
    """The adapters' typed failure class (``()`` if it cannot be imported —
    ``isinstance(x, ())`` is simply False)."""
    try:
        from .adapters.base import ProviderError

        return ProviderError
    except Exception:  # noqa: BLE001 — wording only
        return ()


def _prefix_provider(text: str) -> str:
    m = _PROVIDER_PREFIX_RX.match(text or "")
    if m is None:
        return ""
    p = m.group("p")
    return p if p in PLAIN_NAMES and p not in ("auto", "mock") else ""


def failure_facts(exc: BaseException | None) -> _Facts:
    """The typed fields of *exc* and what it was raised from (the first value
    found for each field wins, outermost first). Never raises."""
    f = _Facts()
    seen = 0
    cur = exc
    while cur is not None and seen < _CHAIN:
        try:
            if not f.kind:
                # Only the router's own refusal kinds count: another
                # exception's unrelated ``kind`` attribute must not steer
                # the words.
                k = str(getattr(cur, "kind", "") or "")
                f.kind = k if k in REFUSAL_KINDS else ""
            if not f.kind:
                # The CLI's OWN sign-in refusal (a mid-turn "not logged
                # in" — the probe had not said so yet) carries no typed
                # kind, only cli_auth's one remedy sentence (v1.354.0
                # review): read as signed out, never "press Retry".
                cli = _cli_sign_in_refusal(str(cur) or "")
                if cli:
                    f.kind = "signed_out"
                    if not f.cli:
                        f.cli = cli
            if not f.kind:
                # v1.358.0: the Claude transport's own timeout / cut-off
                # answer, by its constants, when it arrived untyped.
                tkind, tpartial = _transport_kind(str(cur) or "")
                if tkind:
                    f.kind = tkind
                    if tpartial:
                        f.partial = True
            if not f.provider:
                f.provider = str(getattr(cur, "failed_provider", "") or "")
            if not f.cli:
                f.cli = str(getattr(cur, "cli", "") or "")
            if not f.partial:
                f.partial = bool(getattr(cur, "partial", False) is True)
            if not f.retry_in:
                try:
                    f.retry_in = float(getattr(cur, "retry_in", 0.0) or 0.0)
                except (TypeError, ValueError):
                    f.retry_in = 0.0
            if f.status is None:
                st = getattr(cur, "status_code", None)
                if isinstance(st, int) and not isinstance(st, bool):
                    f.status = st
                    if st == 429 and not f.limit:
                        try:
                            ra = float(getattr(cur, "retry_after", 0.0) or 0.0)
                        except (TypeError, ValueError):
                            ra = 0.0
                        if getattr(cur, "transient", None) is False or ra >= LIMIT_RESET_S:
                            f.limit = True
                            if not f.retry_in and ra:
                                f.retry_in = ra
            m = _API_ERROR_RX.match(str(cur) or "")
            if m is not None:
                if not f.provider:
                    f.provider = m.group("p")
                if f.status is None:
                    f.status = int(m.group("s"))
            if not f.provider and isinstance(cur, _provider_error_type()):
                # v1.358.0: an adapter's own "<provider id>: …" prefix names
                # the provider that failed ("claude-cli: CLI timed out").
                f.provider = _prefix_provider(str(cur) or "")
            if not f.transport:
                try:
                    from .router import local_failure_kind

                    if isinstance(cur, Exception):
                        f.transport = local_failure_kind(cur) or ""
                except Exception:  # noqa: BLE001 — wording only
                    f.transport = ""
        except Exception:  # noqa: BLE001 — a hostile __str__/attr is no reason to fail
            pass
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return f


#: Harness gaps review: secret shapes a failure's words can carry that the
#: shared mask (``detections.redact.mask``) leaves as they are — a bare
#: ``Bearer <value>`` (not after an ``Authorization`` key: a proxy's own 401
#: text), and the key shapes of Google (``AIza…``), xAI (``xai-…``), Groq
#: (``gsk_…``) and Hugging Face (``hf_…``). A coding session KEEPS these words
#: on its reply line (``errorDetail``: on disk, in backups), so they are taken
#: out here, for the live frame and the line alike. Each rule needs a digit or
#: a long run, so a sentence ("Bearer authentication failed") is never touched;
#: every rule is linear (no nested repetition).
#:
#: v1.532.0 (D2): the shared mask now carries these same three rules (verbatim,
#: pinned by ``tests/test_fourth_review_mask_shapes_v1532.py``), so every
#: surface that masks catches them; they stay here as the belt for a shared
#: mask that faults (masking twice changes nothing).
_FAILURE_MASKS: tuple[tuple["re.Pattern[str]", str], ...] = (
    (
        re.compile(r"(\bbearer:?\s+)(?![*]{3})(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        r"\1***",
    ),
    (re.compile(r"\b(AIza)[0-9A-Za-z_-]{30,}"), r"\1***"),
    (re.compile(r"\b(xai-|gsk_|hf_)[A-Za-z0-9]{20,}"), r"\1***"),
)


def mask_failure_text(text: str, *, strict: bool = False) -> str:
    """*text* with every secret-looking value masked: the shared mask, then
    the shapes it does not know (``_FAILURE_MASKS``). Never raises — a step
    that faults is skipped and the rest still run (a failure's words must
    always reach the user).

    v1.423.0 (Wave 3 lane D, item 6): ``strict`` — a step that faults RAISES
    instead, so a caller that would rather drop a value than show it unmasked
    can fail closed ("Copy as a fix request" pastes its text into another
    agent's prompt: ``agents/fix_request.clean``). The default is unchanged."""
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""
    try:
        from ..detections.redact import mask

        masked = mask(text)
        if strict and not isinstance(masked, str):
            raise TypeError("the mask answered no text")
        text = masked
    except Exception:  # noqa: BLE001 — never fail on wording
        if strict:
            raise
    for rx, repl in _FAILURE_MASKS:
        try:
            text = rx.sub(repl, text)
        except Exception:  # noqa: BLE001
            if strict:
                raise
    return text


def technical_text(exc: BaseException | None, detail: str | None = None) -> str:
    """The original detail (*detail* when the caller already built it — the
    chat lanes' ``_error_detail``), secret-shaped values masked, bounded."""
    text = detail if detail is not None else ""
    if not text and exc is not None:
        try:
            text = str(exc).strip()
        except Exception:  # noqa: BLE001
            text = ""
        if not text:
            try:
                from .router import failure_reason

                text = f"{type(exc).__name__}: {failure_reason(exc)}"  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001
                text = type(exc).__name__
    # Harness gaps review: the shared mask AND the shapes it does not know.
    text = mask_failure_text(text)
    # v1.358.0: a wrapper's "claude-cli: claude-cli: …" is said once.
    return undoubled(str(text or ""))[:2000]


def _is_local(provider: str) -> bool:
    try:
        from .local import is_local_provider

        return bool(provider) and is_local_provider(provider)
    except Exception:  # noqa: BLE001
        return False


def _is_peer(provider: str) -> bool:
    """A model server a PAIRED computer shares (next leaps 42-a)."""
    try:
        from ..fleet.registry import is_peer_provider

        return bool(provider) and is_peer_provider(provider)
    except Exception:  # noqa: BLE001
        return False


def _peer_said(exc: BaseException | None) -> str:
    """The paired computer's own sentence the router's refusal carries
    (``peer_said``, 42-a review round 3), else ""."""
    cur, seen = exc, 0
    while cur is not None and seen < _CHAIN:
        said = getattr(cur, "peer_said", "")
        if isinstance(said, str) and said.strip():
            return said.strip()[:300]
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return ""


#: Next leaps 42-a review round 5 (VOCABULARY.md): a chat, a default or a run
#: that still names a model a paired computer no longer shares with this one
#: (its "Use my models" turned off, the pairing removed, a restart since).
PEER_GONE = "{computer} no longer shares its models with this computer."
#: What follows it in the refusal's own text (the chat's detail).
PEER_GONE_NOT_ANSWERED = "This turn was not answered, and Iron Jarvis never moves it to another model."
#: The not-connected banner's reason, said after the computer's name.
PEER_GONE_REASON = "no longer shares its models with this computer"


def peer_gone_words(computer: str) -> str:
    """:data:`PEER_GONE` for *computer* ("desk"); a computer whose name was
    never known here is "A paired computer". Never an id. Never raises."""
    try:
        from ..fleet.registry import is_peer_provider
        from .egress import PEER_UNNAMED

        who = " ".join(str(computer or "").split())
        if not who or is_peer_provider(who) or who.lower().startswith("fleet-"):
            who = PEER_UNNAMED
        if who == PEER_UNNAMED:
            who = heading(who)
        return PEER_GONE.format(computer=who)
    except Exception:  # noqa: BLE001 — wording only
        return PEER_GONE.format(computer="A paired computer")


def refusal_words(
    exc: BaseException | None, *, name: str = "", surface: str | None = None
) -> "tuple[str, str]":
    """``(title, fix)`` for a provider's SAFETY REFUSAL (v1.378.0,
    ``adapters.base.ProviderRefusal``) — one sentence the user can act on,
    never "Press Retry" (the same conversation is judged again). Read off the
    refusal's typed fields: ``partial`` (some of the answer arrived),
    ``whole_conversation`` (the vendor judges the whole conversation — every
    new message in it is declined too) and ``category`` (said in plain words
    only when :data:`REFUSAL_TOPICS` knows it). The way out depends on WHERE
    it is read (:data:`REFUSAL_WAY_OUT`). Never raises."""
    try:
        from .adapters.base import refusal_of

        refused = refusal_of(exc)
    except Exception:  # noqa: BLE001 — wording only
        refused = None
    where = surface or current_surface()
    if where not in REFUSAL_WAY_OUT:
        where = SURFACE_CHAT
    run = where == SURFACE_RUN
    Name = heading(name or _SOMEONE)
    partial = bool(getattr(refused, "partial", False))
    whole = bool(getattr(refused, "whole_conversation", False))
    topic = REFUSAL_TOPICS.get(str(getattr(refused, "category", "") or "").strip().lower(), "")
    check = f"Its safety check on {topic}" if topic else "Its safety check"
    if run:
        title = f"{Name} declined to finish this task" if partial else f"{Name} declined to do this task"
        flagged = (
            f"{check} flagged something in this task, so running it again as it is will be declined too."
            if whole
            else f"{check} declined this answer and may decline it again."
        )
        lead = "Its answer is incomplete. " if partial else ""
    else:
        title = (
            f"{Name} declined to finish this answer" if partial
            else f"{Name} declined to answer this conversation"
        )
        flagged = (
            f"{check} flagged something in this conversation, so every new message here will be declined too."
            if whole
            else f"{check} declined this answer and may decline new messages in this conversation too."
        )
        lead = "The reply above is incomplete. " if partial else ""
    return (title, f"{lead}{flagged} {REFUSAL_WAY_OUT[where]}")


def refusal_reason(exc: BaseException | None, *, manager: Any = None) -> str:
    """The run's plain sentence (:func:`plain_reason`) when *exc* is — or was
    raised from — a provider's SAFETY REFUSAL, else "" (v1.378.0 review).

    The ONE rule for every place that used to print a failed run's exception
    raw ("ProviderRefusal: claude-cli: … stop_reason refusal …"): a phone-
    started job, a workflow's agent step, a delegated / spawned helper's
    report to its parent. Nothing reached anyone, so ``partial`` is read as
    False. Any other failure is the caller's to word, exactly as before.
    Never raises."""
    try:
        from .adapters.base import refusal_of

        refused = refusal_of(exc)
        if refused is None:
            return ""
        refused.partial = False
        return plain_reason(exc, manager=manager)
    except Exception:  # noqa: BLE001 — wording only
        return ""


def classify(
    exc: BaseException | None,
    *,
    provider: str = "",
    manager: Any = None,
    surface: str | None = None,
) -> "tuple[str, str] | None":
    """``(title, fix)`` for a failure this module RECOGNISES, else ``None``
    (the caller decides the generic words). Neither ever carries the
    server's own text — that is ``technical``'s job.

    ``surface`` (v1.359.0) says where the words are read: "chat" (the
    chat's own sentence, byte for byte as before) or "run" (a run read
    outside the chat: "Run it again, or choose another model in Settings.");
    None reads :func:`current_surface`. The headline never changes."""
    f = failure_facts(exc)
    who = f.provider or str(provider or "").strip()
    name = plain_name(who, manager) or _SOMEONE
    Name = heading(name)
    kind = f.kind
    run = (surface or current_surface()) == SURFACE_RUN
    other = (
        f"choose another model in {RUN_MODEL_PLACE}"
        if run
        else f"pick another model for {this_place(surface)}"
    )
    again = "run it again" if run else "retry"
    retry = press_retry(surface)

    if kind == "refusal":
        return refusal_words(exc, name=name, surface=surface)
    if kind == "signed_out":
        cli = f.cli or who
        cname = plain_name(cli, manager) or name
        return (
            f"{heading(cname)} isn't signed in",
            f"Press Sign in beside {cname} in {ACCOUNTS_PLACE}, then {again}.",
        )
    if kind == "answered_error" and _is_peer(who):
        # Next leaps 42-a review round 3: a paired computer's refusal is its
        # own sentence (written for people there), and no setting moves its
        # server's work to another model, so none is hinted at.
        return (
            _peer_said(exc) or f"{Name} did not answer this",
            f"Iron Jarvis never moves this to another model. Check {name.split(' · ')[0]},"
            f" or {other}, and {again}.",
        )
    if kind == "answered_error":
        return (
            f"{Name} answered with an error",
            f"Check it, or {other}, and {again}. Iron Jarvis"
            " won't switch to a different AI without asking. You can allow that in"
            " Settings.",
        )
    if kind == "cooldown":
        secs = int(math.ceil(max(0.0, f.retry_in))) if f.retry_in else 0
        when = f"in {secs} s" if secs else "in a moment"
        lead = "Run it again" if run else "Try again"
        return (
            f"{Name} failed several times in a row",
            f"{lead} {when}, or {other}.",
        )
    transport = kind if kind in ("timeout", "interrupted", "unreachable") else ""
    if not kind and f.status is None:
        transport = f.transport
    if transport == "timeout":
        if _is_local(who):
            fix = f"Give it time to finish loading, or {other}, and {again}."
        elif run:
            fix = f"Run it again, or {other}."
        else:
            fix = f"{retry}, or {other}."
        return (f"{Name} didn't answer in time", fix)
    if transport == "interrupted":
        if f.partial:
            return (
                f"The connection to {name} dropped mid-answer",
                "Its answer is incomplete. Run it again."
                if run
                else f"The reply above is incomplete. {retry}.",
            )
        return (
            f"The connection to {name} dropped",
            ("Run it again." if run else f"{retry}.")
            + f" If it keeps happening, check your internet connection or {other}.",
        )
    if transport == "unreachable":
        gone = _peer_said(exc) if _is_peer(who) else ""
        if gone:
            # Next leaps 42-a review round 5: a model a paired computer no
            # longer shares: the router's own sentence naming the computer,
            # and the one way on (nothing here can bring it back).
            return (gone, f"{heading(other)}, and {again}.")
        if _is_local(who):
            fix = f"Bring it back up, or {other}, and {again}."
        else:
            fix = f"Check your internet connection, or {other}, and {again}."
        return (f"{Name} isn't connected right now", fix)

    status = f.status
    if status in (401, 403):
        if who in SIGN_IN_CLIS:
            return (
                f"{Name} refused your sign-in",
                f"Press Sign in beside {name} in {ACCOUNTS_PLACE}, then {again}.",
            )
        return (f"{Name} refused your key", f"Update it in {ACCOUNTS_PLACE}.")
    if status == 429 and f.limit:
        # v1.420.0: the account's own limit, which can last hours.
        when = _reset_words(f.retry_in)
        lead = "Run it again" if run else "Try again"
        return (f"{Name} hit its usage limit", f"{lead} after it resets{when}, or {other}.")
    if status == 429 or (status is not None and 500 <= status <= 599):
        lead = "Run it again shortly" if run else "Try again shortly"
        return (f"{Name} is busy", f"{lead}, or {other}.")
    if status is not None:
        return (
            f"{Name} answered with an error",
            f"{'Run it again' if run else 'Retry'}, or {other}.",
        )
    return None


#: The generic words when nothing typed says more.
GENERIC_TITLE = "Iron Jarvis couldn't finish this answer"
GENERIC_FIX = "Press Retry. If it happens again, pick another model for this chat."
#: v1.389.0: the same words in a CODING SESSION (Build), which is not a chat —
#: its model is picked in the session's own box.
GENERIC_FIX_BUILD = "Press Retry. If it happens again, pick another model for this session."
#: v1.433.0 review: the same words in the browser SIDEBAR, which has no Retry
#: button: the user sends the message again.
GENERIC_FIX_SIDEBAR = "Send your message again. If it happens again, pick another model for this chat."


def press_retry(surface: str | None = None) -> str:
    """The chat's "Press Retry", said for WHERE it is read (v1.433.0 review):
    "Send your message again" in the browser sidebar, which has no Retry
    button; "Press Retry" everywhere else (byte for byte as before). *surface*
    None reads :func:`current_surface`. Never raises."""
    try:
        if (surface or current_surface()) == SURFACE_SIDEBAR:
            return "Send your message again"
    except Exception:  # noqa: BLE001 — wording only
        pass
    return "Press Retry"


def _generic_fix(surface: str | None = None) -> str:
    """The generic fix of a failure read in a chat-like place: a coding
    session's (:data:`GENERIC_FIX_BUILD`), the sidebar's
    (:data:`GENERIC_FIX_SIDEBAR`), else the chat's (:data:`GENERIC_FIX`)."""
    where = surface or current_surface()
    if where == SURFACE_BUILD:
        return GENERIC_FIX_BUILD
    if where == SURFACE_SIDEBAR:
        return GENERIC_FIX_SIDEBAR
    return GENERIC_FIX


def this_place(surface: str | None = None) -> str:
    """What the reader's conversation is called in a fix (v1.389.0): "this
    session" in a coding session (Build), else "this chat"."""
    return "this session" if (surface or current_surface()) == SURFACE_BUILD else "this chat"
#: v1.359.0: the generic fix read OUTSIDE the chat (a run, see ``_SURFACE``).
GENERIC_FIX_RUN = f"Run it again. If it happens again, choose another model in {RUN_MODEL_PLACE}."
#: v1.358.0 (the re-audit's confirmed regression): the generic headline's
#: ending — said after the provider's own name when the failure came from a
#: provider it knows ("Claude Code couldn't finish this answer"), never an
#: anonymous "Iron Jarvis" over a model's failure.
GENERIC_TITLE_TAIL = " couldn't finish this answer"
#: Readiness 12A (G28): the generic headline READ OUTSIDE THE CHAT. A run is
#: a task, not an answer: "Codex couldn't finish this task" on its run page,
#: its Schedules row, the bell and the phone — where the raw text ("codex-cli:
#: CLI exited 1: error: unexpected status 400 …") used to stand.
GENERIC_TITLE_RUN_TAIL = " couldn't finish this task"
GENERIC_TITLE_RUN = f"Iron Jarvis{GENERIC_TITLE_RUN_TAIL}"
#: Readiness 12A (G28): the run's generic fix when NO model caused the
#: failure (Iron Jarvis's own fault): there is no other model to choose, so it
#: says where the folded technical text is — the run page's "Details" fold
#: (``Session.failure_detail``), which every surface's row links to. Short on
#: purpose: the bell clips a row at 140 characters, and "The run failed: " +
#: the title + this must fit (dashboard/__tests__/wave7-seams-v13570).
GENERIC_FIX_RUN_OWN = "Run it again. If it happens again, open the run to see the details."
#: Readiness 12A review (the doer's open point 4): Iron Jarvis's own fault
#: BEFORE any run existed (a schedule's fire that could not create its run).
#: There is no run to open — the Schedules row has no "open run" link — so
#: the words never point at one; Jarvis reads its own recent errors when
#: asked (``tools/selfcare.app_health``, the Help page's same advice).
GENERIC_TITLE_UNSTARTED = "Iron Jarvis couldn't start this task"
GENERIC_FIX_UNSTARTED = "Run it again. If it happens again, ask Jarvis “what's wrong?” in chat."


#: v1.420.0 (C6.5): the fix under an ACCOUNT refusal Iron-Proxy worded (a
#: limit, a sign-in, every account parked): where the accounts are — the
#: Iron-Proxy card's Check again / Sign in / turn-on presses live there.
ACCOUNTS_FIX = f"Open {ACCOUNTS_PLACE} to see your accounts on the Iron-Proxy card."

_ACCOUNT_WORDS_RX = re.compile(r"\b(?:Iron-Proxy|accounts?)\b", re.IGNORECASE)


def _about_accounts(text: str) -> bool:
    return bool(_ACCOUNT_WORDS_RX.search(text or ""))


def _worded_headline(exc: BaseException | None) -> str:
    """:func:`worded_message` as a HEADLINE: one sentence with its closing
    stop left off (the page joins ``title. fix``). "" when the failure was not
    written for a person. Never raises."""
    try:
        text = worded_message(exc)
    except Exception:  # noqa: BLE001 — wording only
        return ""
    return text.rstrip().rstrip(".").rstrip() if text else ""


def generic_title(name: str = "", *, run: bool = False) -> str:
    """The generic headline: "<Name> couldn't finish this answer" for a
    provider it knows, else :data:`GENERIC_TITLE`. ``run`` (readiness 12A,
    G28): read outside the chat, "… couldn't finish this task". Pure."""
    n = " ".join(str(name or "").split())
    tail = GENERIC_TITLE_RUN_TAIL if run else GENERIC_TITLE_TAIL
    if n:
        return f"{heading(n)}{tail}"
    return GENERIC_TITLE_RUN if run else GENERIC_TITLE


def is_generic_title(title: Any) -> bool:
    """Is *title* the generic headline (named or not, a chat's or a run's)?
    The stream lane asks, to say a failure before the answer began as what
    it is. Pure."""
    t = str(title or "")
    return (
        t in (GENERIC_TITLE, GENERIC_TITLE_RUN)
        or t.endswith(GENERIC_TITLE_TAIL)
        or t.endswith(GENERIC_TITLE_RUN_TAIL)
    )


def _generic_name(exc: BaseException | None, provider: str, manager: Any) -> str:
    """Whose name the generic headline carries: the provider the failure
    itself names (the router's ``failed_provider``, an adapter's own
    "<provider>: …" / "<provider> API error" text), else the caller's hint
    — but only for a PROVIDER's failure (a typed ``ProviderError`` in the
    chain); Iron Jarvis's own fault, or Auto, stays "Iron Jarvis". Never
    raises."""
    try:
        # v1.417.0 (C4.9): a coding tool Build › Code drives names ITSELF
        # (``hosted.words.HostedToolError.tool_label``): "Claude Code
        # couldn't finish this answer", never an anonymous "Iron Jarvis".
        cur, seen = exc, 0
        while cur is not None and seen < _CHAIN:
            own = getattr(cur, "tool_label", None)
            if isinstance(own, str) and own.strip():
                return " ".join(own.split())[:60]
            cur = cur.__cause__ or cur.__context__
            seen += 1
        f = failure_facts(exc)
        who = f.provider
        if not who:
            pe = _provider_error_type()
            cur, seen = exc, 0
            while cur is not None and seen < _CHAIN:
                if isinstance(cur, pe):
                    who = str(provider or "").strip()
                    break
                cur = cur.__cause__ or cur.__context__
                seen += 1
        if not who or who.lower() in ("auto",):
            return ""
        return plain_name(who, manager)
    except Exception:  # noqa: BLE001 — wording only
        return ""


#: "claude-cli: claude-cli: …" — a wrapper that prefixes the provider onto
#: an error that already carries it (``router.stream``'s "busy" sentence).
_DOUBLED_PREFIX_RX = re.compile(r"(?<![\w.-])([a-z][a-z0-9_.\-]{1,40}):\s+\1:")


def undoubled(text: str) -> str:
    """*text* with a provider prefix said twice in a row said once
    ("claude-cli: claude-cli: CLI timed out" -> "claude-cli: CLI timed
    out"). Pure; never raises."""
    try:
        prev = None
        out = str(text or "")
        while prev != out:  # "a: a: a:" folds all the way
            prev = out
            out = _DOUBLED_PREFIX_RX.sub(r"\1:", out)
        return out
    except Exception:  # noqa: BLE001
        return str(text or "")


def _not_moved(exc: BaseException | None, manager: Any = None) -> str:
    """v1.424.0 (the owner's decision D1): the ONE sentence a failure carries
    when the failover LEFT OUT pay-per-use models because the call's own pick
    was not one ("Iron Jarvis didn't switch to OpenAI, which bills per use,
    because you didn't choose a pay-per-use model for this."), read off the
    router's stamp (``providers/billing.mark_left_out``); ``""`` otherwise.
    Never raises."""
    try:
        from .billing import not_moved_for

        return not_moved_for(exc, manager)
    except Exception:  # noqa: BLE001 — wording only
        return ""


def _with_not_moved(text: str, exc: BaseException | None, manager: Any = None) -> str:
    """*text* with :func:`_not_moved`'s sentence after it, when there is one."""
    note = _not_moved(exc, manager)
    if not note:
        return text
    return f"{text} {note}" if text else note


def friendly_error(
    exc: BaseException | None,
    *,
    provider: str = "",
    manager: Any = None,
    technical: str | None = None,
    surface: str | None = None,
) -> dict[str, str]:
    """``{title, fix, technical}`` for *exc* (see the module docstring).
    *provider* is the caller's hint (the provider the turn asked for), used
    only when the failure names none itself. A failure the words cannot
    classify still names the provider it came from (v1.358.0,
    :func:`generic_title`); the technical text stays in ``technical``.
    *surface* (v1.359.0): where the fix is read — None reads
    :func:`current_surface` (a chat turn: the chat's words). Never raises."""
    run = (surface or current_surface()) == SURFACE_RUN
    try:
        words = classify(exc, provider=provider, manager=manager, surface=surface)
    except Exception:  # noqa: BLE001 — words are never a new failure
        words = None
    worded = "" if words is not None else _worded_headline(exc)
    if words is not None:
        title, fix = words
    elif worded:
        # v1.420.0 (C6.5): a refusal ALREADY written for a person (Iron-Proxy's
        # account sentences, a held Build session — ``worded_message``) is
        # the headline itself; "Press Retry" under it hid the one sentence
        # that says which account and when it frees up. An account's fix
        # names where the accounts are.
        title = worded
        fix = ACCOUNTS_FIX if _about_accounts(worded) else (
            GENERIC_FIX_RUN if run else _generic_fix(surface)
        )
    elif run:
        # Readiness 12A (G28): the run's own generic words (see
        # :func:`_run_generic_words`), so the router's background-task banner
        # and the run's summary say one thing.
        title, fix = _run_generic_words(exc, provider, manager)
    else:
        title = generic_title(_generic_name(exc, provider, manager))
        fix = _generic_fix(surface)
    # v1.424.0 (decision D1): a failover that left pay-per-use models out
    # says so, after the fix, in one sentence. Byte-identical otherwise.
    fix = _with_not_moved(fix, exc, manager)
    return {"title": title, "fix": fix, "technical": technical_text(exc, technical)}


def _run_generic_words(
    exc: BaseException | None, provider: str, manager: Any, *, started: bool = True
) -> "tuple[str, str]":
    """``(title, fix)`` for a RUN's failure nothing recognised (readiness 12A,
    G28): WHAT failed — the provider by its plain name when a provider's
    error is in the chain ("Codex couldn't finish this task"), else Iron
    Jarvis itself — and what to do next: choose another model when a model
    failed, else where the details are. Never the failure's own text (that is
    the technical detail, kept apart). ``started`` False (12A review): no run
    existed, so Iron Jarvis's own fault never says "open the run" (there is
    none) — :data:`GENERIC_TITLE_UNSTARTED`. Never raises."""
    try:
        name = _generic_name(exc, provider, manager)
    except Exception:  # noqa: BLE001 — wording only
        name = ""
    if name:
        return generic_title(name, run=True), GENERIC_FIX_RUN
    if not started:
        return GENERIC_TITLE_UNSTARTED, GENERIC_FIX_UNSTARTED
    return generic_title("", run=True), GENERIC_FIX_RUN_OWN


def worded_message(exc: BaseException | None) -> str:
    """The failure's OWN sentence when it was already written for a person,
    else "" (readiness 12A, G28). Those failures carry a marker, never a
    guess from their words:

    * ``no_failover`` — the refusals worded BY KIND for the user (Iron-Proxy's
      account sentences, a local-only chat's refusal, a held Build session,
      Codex's own session cap);
    * ``plain_words`` — Iron Jarvis's own refusals written as one sentence
      (``agents.orchestrator.EmergencyStopOn``).

    A safety refusal (:class:`~.adapters.base.ProviderRefusal`) is not one
    here: :func:`classify` words it for where it is read. The adapter's
    "<provider id>: " prefix is left out (an engine id, never the user's
    word), secret-shaped values masked, cut to 400. Never raises."""
    seen = 0
    cur = exc
    while cur is not None and seen < _CHAIN:
        try:
            marked = getattr(cur, "no_failover", False) is True or getattr(
                cur, "plain_words", False
            ) is True
            if marked and str(getattr(cur, "kind", "") or "") != "refusal":
                text = " ".join(str(cur or "").split())
                m = _PROVIDER_PREFIX_RX.match(text)
                if m is not None and m.group("p") in PLAIN_NAMES:
                    text = text[m.end():].strip()
                if text:
                    try:
                        from ..detections.redact import mask

                        text = mask(text)
                    except Exception:  # noqa: BLE001
                        pass
                    return undoubled(text)[:400]
        except Exception:  # noqa: BLE001 — a hostile __str__ is no reason to fail
            pass
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return ""


def _hint(provider: str) -> str:
    """A caller's provider hint that may NAME a failure: never Auto (a choice,
    not a provider) or the demo model (it never fails a call)."""
    p = " ".join(str(provider or "").split())
    return "" if p.lower() in ("auto", "mock") else p


def title_and_fix(title: str, fix: str) -> str:
    """*title* and *fix* as one text: "<title>. <fix>", the title's own end
    kept when it already is one (a paired computer's sentence: "desk no
    longer shares its models with this computer.", 42-a review round 6),
    never "computer.. Choose". Any other title reads exactly as before.
    Pure; never raises."""
    t = str(title or "")
    end = "" if t.rstrip().endswith((".", "!", "?")) else "."
    return f"{t.rstrip() if not end else t}{end} {fix}"


def run_failure_words(
    exc: BaseException | None, *, manager: Any = None, provider: str = "", started: bool = True
) -> "tuple[str, str]":
    """``(reason, technical)`` for a failed RUN (readiness 12A, G28) — the ONE
    rule every surface outside the chat reads (the run's summary, so its run
    page, its Schedules row, the bell, the phone, the computer a task came
    from):

    * ``reason`` — one plain sentence, never the server's or the adapter's
      raw text: a recognised failure's headline and fix (:func:`classify`,
      worded for a run); a failure already written for a person, as it is
      (:func:`worded_message`); else WHAT failed and what to do next
      (:func:`_run_generic_words`: "Codex couldn't finish this task. Run it
      again. If it happens again, choose another model in Settings.");
    * ``technical`` — the failure's own text (masked, bounded) for the run
      page's folded Details, or "" when the reason already IS that text.

    ``provider`` is the run's provider, a hint used only when the failure
    names none itself. ``started`` (12A review): False when the failure came
    BEFORE any run existed (a schedule's fire) — Iron Jarvis's own fault then
    never says "open the run". Never raises; the reason is never empty."""
    hint = _hint(provider)
    try:
        words = classify(exc, provider=hint, manager=manager, surface=SURFACE_RUN)
    except Exception:  # noqa: BLE001
        words = None
    try:
        technical = technical_text(exc)
    except Exception:  # noqa: BLE001
        technical = ""
    # v1.424.0 (decision D1): every reason below ends with the one sentence
    # saying the run was not moved to a pay-per-use model, when it was not.
    if words is not None:
        return _with_not_moved(title_and_fix(words[0], words[1]), exc, manager), technical
    worded = worded_message(exc)
    if worded:
        return _with_not_moved(worded, exc, manager), ""
    title, fix = _run_generic_words(exc, hint, manager, started=started)
    return _with_not_moved(title_and_fix(title, fix), exc, manager), technical


def plain_reason(
    exc: BaseException | None, *, manager: Any = None, provider: str = "", started: bool = True
) -> str:
    """One plain sentence for a run summary ("The run failed: <this>"):
    :func:`run_failure_words`' reason — the headline and its fix when the
    failure is recognised, a failure already worded for a person as it is,
    else what failed and what to do next. Never the exception's CLASS and,
    since readiness 12A (G28), never the failure's raw text (that rides the
    run's folded Details). Never raises; never empty.

    v1.359.0 (wave 9): a run's summary is read OUTSIDE the chat (its
    Schedules row, its run page, the bell, the phone), so its fix is always
    the run's ("Run it again, or choose another model in Settings."), never
    "Press Retry, or pick another model for this chat."."""
    try:
        return run_failure_words(exc, manager=manager, provider=provider, started=started)[0]
    except Exception:  # noqa: BLE001
        if not started:
            return f"{GENERIC_TITLE_UNSTARTED}. {GENERIC_FIX_UNSTARTED}"
        return f"{GENERIC_TITLE_RUN}. {GENERIC_FIX_RUN_OWN}"
