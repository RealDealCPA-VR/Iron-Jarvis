"""Context-window protection (v1.146.0) — pure, offline, no model calls.

The defect this replaces was one line: ``for m in body.messages[-30:]``. Thirty
messages is not a size, it is a count. Thirty long turns plus a system prompt
carrying the profile, the memory index, project knowledge, and an attachment
overflows an 8k local window; thirty short ones waste a 200k cloud one. Either
way nothing in the app knew how close it was, so the failure surfaced as the
model erroring, truncating, or — on some local servers — appearing to hang.

:func:`plan_history` decides what actually goes into a turn, against the window
of the model that will answer it. It is deterministic and offline BY DESIGN:
the alternative, asking a model to summarize the conversation before answering,
doubles the latency and the spend of every long turn and can hallucinate the
recap it hands to the next call. A deterministic recap is smaller, free,
instant, and cannot invent a fact — and it is honest about being a recap.

THE LADDER, in the order the brief asked for it:

1. **Reserve room** for the system prompt and the reply itself.
2. **Trim stale tool output** — results from older rounds are the largest and
   least useful thing in a transcript, so they shrink to a marker first.
3. **Keep the newest turns** that fit, walking backwards.
4. **Summarize what fell off** into a compact recap line so the model knows the
   conversation did not begin where its context does.
5. **Clip the final message** only as a last resort, saying so out loud.
6. Report ``suggest_larger`` so the caller can offer a bigger-window model.

What it deliberately does NOT do: switch models on its own. A silent swap
breaks ``strict_model_pin``, changes the price of a turn, and is exactly the
kind of "helpful" surprise this app avoids. The caller gets the signal and
tells the user.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

#: Characters per token for ordinary prose in a Latin script. Real tokenizers
#: land near 4; code and JSON land nearer 3. We deliberately assume the DENSER
#: figure, because being wrong in that direction wastes a little window, and
#: being wrong in the other direction is the overflow this module exists to
#: prevent.
CHARS_PER_TOKEN = 3.6

#: CJK text is roughly one token per character — a 4x error if estimated as
#: Latin prose, which on a 8k window is the difference between fitting and not.
CJK_CHARS_PER_TOKEN = 1.1

#: Defensive bounds on a MEASURED chars-per-token ratio (v1.203.0, IronCore
#: Wave C5). The TOKEN-RATIO probe clamps to a sane range before persisting,
#: but the value crosses a JSON store on disk between the probe and this
#: divisor: a corrupt or hand-edited 0.0 must not zero every history budget
#: (dividing by ~0 makes any transcript "cost" millions of tokens), and an
#: absurd 1e9 must not make a 200k-char transcript "fit" an 8k window — the
#: exact overflow this module exists to prevent.
MEASURED_RATIO_MIN = 1.0
MEASURED_RATIO_MAX = 8.0

#: Share of the window kept free for the REPLY. A turn that fills the window
#: with input has nowhere to put an answer; local servers differ on whether
#: that is an error or a silent truncation, and neither is acceptable.
OUTPUT_RESERVE_RATIO = 0.25
OUTPUT_RESERVE_MIN = 512
OUTPUT_RESERVE_MAX = 4096

#: Assumed window when nothing is known (no pin, no probe). The old blind
#: slice behaved roughly like this, so an unknown model keeps today's shape.
DEFAULT_WINDOW = 32_000

#: Never trim below this many characters of the newest user message: an answer
#: to a mangled question is worse than an honest "this does not fit".
MIN_LAST_MESSAGE_CHARS = 400

#: Per-message hard cap on small/medium windows (``<= 65,536`` tokens),
#: unchanged from the pre-v1.146.0 slice.
MAX_MESSAGE_CHARS = 12_000

#: Windows at or below this threshold preserve the historical 12,000-char
#: per-message slice and 60-message cap byte-identically.
SMALL_WINDOW_MAX = 65_536

#: Upper char cap for the newest user message on large (128k–256k) and
#: ultra-large (>= 512k) context windows.
MAX_LAST_MESSAGE_CHARS_LARGE = 240_000
MAX_LAST_MESSAGE_CHARS_ULTRA = 480_000

#: Upper char cap for older history turns on large (>= 128k) windows.
MAX_HISTORY_MESSAGE_CHARS_LARGE = 60_000

#: Tool results from rounds older than this many messages back are replaced by
#: a marker. Two rounds is what a follow-up question realistically refers to.
STALE_TOOL_AFTER = 4

#: Room held back for the recap when the history will NOT fit.
#:
#: The recap is appended to the SYSTEM prompt after the history is chosen, so
#: without this reservation it lands OUTSIDE the budget it was created by — the
#: plan then overflows by exactly the size of the summary written to prevent
#: overflow. (Caught by
#: ``test_context_budget_v1146.py::test_the_plan_actually_fits_the_window``,
#: which is why that test asserts the arithmetic rather than the behaviour.)
#: Sized to ``build_recap``'s own cap plus its header, so it is a ceiling and
#: not an estimate. Charged ONLY when something is actually dropped.
RECAP_RESERVE = 300

_TOOL_TRIMMED = "[earlier tool output trimmed to fit the context window]"

_CJK_RANGES = (
    (0x3040, 0x30FF),   # kana
    (0x3400, 0x4DBF),   # CJK ext A
    (0x4E00, 0x9FFF),   # CJK unified
    (0xAC00, 0xD7AF),   # hangul
    (0xF900, 0xFAFF),   # compatibility
)


#: The same ranges as ONE compiled run class (v1.311.0). ``estimate_tokens``
#: used to classify every character with :func:`_is_cjk` — a Python call plus
#: five range compares per character, ~300 ms per 800k chars, several passes
#: per turn, ON the event loop before the first token. The regex engine walks
#: the text in C and a run class (``[...]+``) hands back one match per CJK
#: RUN rather than per character, so the count is the sum of run lengths:
#: ~50x faster, and BYTE-IDENTICAL because it is the same set of code points
#: (contract W3-2; ``tests/test_wave3_chat_helpers_v1311.py`` keeps the old
#: loop inline and compares). Built from ``_CJK_RANGES`` so the two can never
#: disagree; every bound is a BMP code point outside the surrogate block, so
#: none needs escaping inside a character class. A compiled pattern is safe
#: to share across the worker threads the chat lanes measure from.
_CJK_RUN = re.compile(
    "[" + "".join(f"{chr(lo)}-{chr(hi)}" for lo, hi in _CJK_RANGES) + "]+"
)


#: Per-image token estimate (aligned with ``providers.reply_budget.IMAGE_TOKENS``)
#: so messages carrying images are priced honestly without counting base64 text.
IMAGE_TOKENS = 2_048


def message_tokens(m: Any, chars_per_token: float | None = None) -> int:
    """Estimate tokens for one message (object or dict), including serialized
    ``tool_calls`` arguments and ``images`` (:data:`IMAGE_TOKENS` each), plus
    the 4-token per-message framing overhead.

    For plain text messages with no ``tool_calls`` or ``images``, this returns
    ``estimate_tokens(content or "", chars_per_token) + 4`` — byte-identical to
    the historical calculation.
    """
    is_dict = isinstance(m, dict)
    content = m.get("content") if is_dict else getattr(m, "content", "")
    images = m.get("images") if is_dict else getattr(m, "images", None)
    tool_calls = m.get("tool_calls") if is_dict else getattr(m, "tool_calls", None)

    total = 4
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                btype = block.get("type")
                if btype in ("image", "image_url", "input_image"):
                    total += IMAGE_TOKENS
                else:
                    text = block.get("text")
                    if text:
                        total += estimate_tokens(str(text), chars_per_token)
            elif isinstance(block, str) and block:
                total += estimate_tokens(block, chars_per_token)
    elif content:
        total += estimate_tokens(str(content), chars_per_token)

    if images:
        try:
            total += len(images) * IMAGE_TOKENS
        except TypeError:
            pass

    if tool_calls:
        serialized: list[Any] = []
        for tc in tool_calls:
            if isinstance(tc, dict):
                serialized.append(tc)
            else:
                serialized.append(
                    {
                        "name": getattr(tc, "name", "") or "",
                        "arguments": getattr(tc, "arguments", None),
                    }
                )
        try:
            tc_blob = json.dumps(serialized, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            tc_blob = str(serialized)
        total += estimate_tokens(tc_blob, chars_per_token)

    return total


def _is_cjk(ch: str) -> bool:
    """One character's class — kept for callers asking about ONE character.
    Never call it per character over a text; :data:`_CJK_RUN` is that path."""
    o = ord(ch)
    return any(lo <= o <= hi for lo, hi in _CJK_RANGES)


def effective_chars_per_token(chars_per_token: float | None) -> float:
    """The divisor :func:`estimate_tokens` actually uses for NON-CJK text.

    ``None`` → :data:`CHARS_PER_TOKEN` EXACTLY — the pinned pre-v1.203.0
    constant, so every unmeasured route estimates byte-identically to before.
    A measured value is clamped to
    [:data:`MEASURED_RATIO_MIN`, :data:`MEASURED_RATIO_MAX`]; anything that is
    not a finite number (a corrupt store row, a stub handing back a string)
    falls back to the default rather than poisoning a budget.
    """
    if chars_per_token is None:
        return CHARS_PER_TOKEN
    try:
        ratio = float(chars_per_token)
    except (TypeError, ValueError):
        return CHARS_PER_TOKEN
    if not math.isfinite(ratio):
        return CHARS_PER_TOKEN
    return max(MEASURED_RATIO_MIN, min(MEASURED_RATIO_MAX, ratio))


def estimate_tokens(text: str, chars_per_token: float | None = None) -> int:
    """A deliberately CONSERVATIVE token estimate for *text*.

    Not a tokenizer: shipping one would mean a per-provider vocabulary
    download in a frozen desktop app, for a number whose only job is to decide
    what to leave out. Overestimating slightly is the safe direction — see
    :data:`CHARS_PER_TOKEN`.

    ``chars_per_token`` (v1.203.0) is the answering model's MEASURED ratio —
    the capability envelope's TOKEN-RATIO probe → ``profile.chars_per_token``,
    provenance-gated by ``field_measured("chars_per_token")`` at the call
    site. It replaces ONLY the Latin-ish divisor: the probe measures
    latin-filler documents against server-reported prompt tokens, so it says
    nothing about CJK density — the CJK constant keeps that 4x error covered
    exactly as before. ``None`` (every unmeasured route) is byte-identical to
    the pre-v1.203.0 estimate.
    """
    if not text:
        return 0
    ratio = effective_chars_per_token(chars_per_token)
    cjk = sum(map(len, _CJK_RUN.findall(text)))
    other = len(text) - cjk
    return int(other / ratio + cjk / CJK_CHARS_PER_TOKEN) + 1


def output_reserve(window: int) -> int:
    """Tokens held back for the reply."""
    return int(
        max(OUTPUT_RESERVE_MIN, min(OUTPUT_RESERVE_MAX, window * OUTPUT_RESERVE_RATIO))
    )


@dataclass
class HistoryPlan:
    """What to send, and an honest account of what was left out."""

    #: ``[{role, content}]`` — the messages to send, oldest first.
    messages: list[dict[str, str]] = field(default_factory=list)
    #: Messages dropped entirely (they live on in ``recap``).
    dropped: int = 0
    #: Older tool results replaced by a marker.
    tools_trimmed: int = 0
    #: The deterministic summary of what fell off ("" when nothing did).
    recap: str = ""
    #: The newest message had to be clipped — the honest last resort.
    clipped_last: bool = False
    #: Estimated tokens of everything going to the model (system included).
    used_tokens: int = 0
    #: The window this was planned against.
    window: int = 0
    #: Tokens available for history after the system prompt + output reserve.
    history_budget: int = 0
    #: True when even the newest turn had to be cut — the caller should offer a
    #: larger-context model.
    suggest_larger: bool = False
    #: Tokens the UNTRIMMED conversation would need (system included).
    #:
    #: The number the v1.153.0 compaction thresholds key off, and it exists
    #: because ``used_tokens`` cannot answer the question: a planned transcript
    #: is <= the window BY CONSTRUCTION, so ``used_tokens/window`` saturates at
    #: 1.0 and can never report the 70%-full signal — still less the 130% that
    #: says a conversation has outgrown its model.
    raw_tokens: int = 0

    @property
    def headroom(self) -> int:
        return max(0, self.window - self.used_tokens)

    def as_dict(self) -> dict[str, Any]:
        """The wire shape (`context` on the chat response + the SSE done frame)."""
        return {
            "window": self.window,
            "used": self.used_tokens,
            "headroom": self.headroom,
            "dropped": self.dropped,
            "tools_trimmed": self.tools_trimmed,
            "clipped": self.clipped_last,
            "recap": bool(self.recap),
            "suggest_larger": self.suggest_larger,
        }

    def note(self) -> str:
        """A one-line honest note for the reply, or "" when nothing was cut.

        Silence here would be the real failure: a user whose earlier turns
        quietly stopped being visible should be told, not left wondering why
        the assistant forgot.
        """
        parts: list[str] = []
        if self.dropped:
            parts.append(
                f"{self.dropped} earlier message{'s' if self.dropped != 1 else ''} "
                f"summarized to fit this model's context window"
            )
        if self.tools_trimmed:
            parts.append(f"{self.tools_trimmed} older tool result(s) trimmed")
        if self.clipped_last:
            parts.append("your latest message was too long for this model and was clipped")
        if not parts:
            return ""
        tail = (
            " — a model with a larger context window would fit it all"
            if self.suggest_larger
            else ""
        )
        return "; ".join(parts) + tail


def _role_of(m: Any) -> str:
    role = getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else "")
    return str(role or "user")


def _content_of(m: Any) -> str:
    c = getattr(m, "content", None)
    if c is None and isinstance(m, dict):
        c = m.get("content")
    return str(c or "")


def build_recap(dropped: list[Any], *, max_chars: int = 900) -> str:
    """A deterministic summary of the messages that did not fit.

    One line per dropped turn, oldest first, clipped hard. It cannot invent
    anything because it only ever quotes the opening of a message the user
    actually sent — which is also why it is labelled as a partial record rather
    than presented as the conversation itself.
    """
    if not dropped:
        return ""
    lines: list[str] = []
    for m in dropped:
        role = "You" if _role_of(m) == "user" else "Iron Jarvis"
        text = " ".join(_content_of(m).split())
        if not text:
            continue
        lines.append(f"- {role}: {text[:160]}{'…' if len(text) > 160 else ''}")
    if not lines:
        return ""
    body = "\n".join(lines)
    if len(body) > max_chars:
        body = body[:max_chars].rsplit("\n", 1)[0]
    return (
        "# Earlier in this conversation (condensed — the full text no longer "
        "fits this model's context window)\n" + body
    )


#: The intelligence plan, release 7: when a plain chat's history leaves older
#: messages out (the room ran out, or the count cap below was reached), where
#: it starts is moved to the next multiple of this many messages (counted
#: from the first message the planner was handed), so the start stays where
#: it is for several replies instead of moving with every one. A start that
#: moves changes the first byte a model server can no longer reuse, and it
#: then reads the whole chat again. See :func:`_coarse_cut`.
CUT_STEP = 8
#: THE PRICE of that, and its bound: moving the start up leaves out a few more
#: messages than fitting requires. They may cost at most this share of the
#: room the history has (in tokens). When a whole step would cost more, half
#: a step is tried, then a quarter, then the start stays where fitting put it.
COARSE_SHARE = 0.10


def _coarse_cut(first_kept: int, costs: "list[int]", step: int, allowance: float) -> int:
    """How many MORE of the kept messages to leave out so the history starts
    on a multiple of *step*: *first_kept* is the index (in the whole chat) of
    the first message that fits, *costs* the token cost of each kept message
    in order, *allowance* the most tokens the extra messages may cost
    (:data:`COARSE_SHARE` of the history's room). The two newest messages
    always stay. Tries the step, then half of it, down to 2; 0 when none is
    within the allowance (or the start is already on a step). ``step`` < 2 =
    off."""
    s = int(step or 0)
    while s >= 2:
        extra = -first_kept % s
        if extra == 0:
            return 0
        if len(costs) - extra >= 2 and sum(costs[:extra]) <= allowance:
            return extra
        s //= 2
    return 0


#: Upper bound on messages considered for small windows (``<= 65,536`` tokens),
#: preserving the historical 60-turn replay guard byte-identically.
MAX_MESSAGES_SMALL = 60

#: Intermediate message cap for ~128k windows (``65,536 < window < 200,000``).
MAX_MESSAGES_MEDIUM = 120

#: Upper bound on messages considered on large windows (``>= 200,000`` tokens:
#: 200k–1M models). Still bounds pathological replays (e.g. 400 turns) without
#: prematurely slicing a 75-turn chat on a 256k–1M window.
MAX_MESSAGES = 200


def effective_max_messages(window: int, max_messages: int | None = None) -> int:
    """Resolve the history message count cap scaled to *window*.

    An explicit ``max_messages`` argument is always honored. When omitted
    (``None``): ``60`` for ``<= 65,536``, ``120`` for ``< 200,000``, and
    :data:`MAX_MESSAGES` (``200``) for ``>= 200,000``."""
    if max_messages is not None:
        return int(max_messages)
    if window <= SMALL_WINDOW_MAX:
        return MAX_MESSAGES_SMALL
    if window < 200_000:
        return MAX_MESSAGES_MEDIUM
    return MAX_MESSAGES


def _large_message_caps(win: int, budget: int) -> tuple[int, int]:
    """Return ``(history_cap, last_cap)`` character caps for ``win > SMALL_WINDOW_MAX``."""
    history_cap = min(
        MAX_HISTORY_MESSAGE_CHARS_LARGE,
        max(MAX_MESSAGE_CHARS, int(win * 0.25)),
    )
    ceiling = MAX_LAST_MESSAGE_CHARS_ULTRA if win >= 512_000 else MAX_LAST_MESSAGE_CHARS_LARGE
    budget_chars = max(MAX_MESSAGE_CHARS, int(max(0, budget) * 3))
    last_cap = min(budget_chars, ceiling)
    return history_cap, last_cap


def _clip_with_marker(text: str, cap: int) -> str:
    """Clip *text* to at most *cap* chars with an explicit truncation note."""
    if len(text) <= cap:
        return text
    lost = len(text) - cap
    marker = f"\n[... {lost} chars truncated]"
    if cap <= len(marker) + 32:
        return text[:cap]
    keep = cap - len(marker)
    lost_exact = len(text) - keep
    marker = f"\n[... {lost_exact} chars truncated]"
    keep = max(0, cap - len(marker))
    return text[:keep] + marker


def plan_history(
    messages: list[Any],
    *,
    window: int | None,
    system_text: str = "",
    max_messages: int | None = None,
    chars_per_token: float | None = None,
    reserve: int | None = None,
    riders: "list[str] | None" = None,
    fixed_tokens: int = 0,
    step: int = 0,
) -> HistoryPlan:
    """Choose the messages for one turn against a real token budget.

    ``messages`` are the conversation so far (objects or dicts with role +
    content), oldest first. ``window`` is the model's context window, or None
    when unknown (:data:`DEFAULT_WINDOW` is assumed). ``chars_per_token`` is
    the answering model's MEASURED ratio or None — see
    :func:`estimate_tokens`; it feeds EVERY estimate in the plan (and the
    token→char back-conversion of the clip path), because a ratio applied to
    some counters and not others makes the plan disagree with itself about
    what fits.

    ``reserve`` (v1.387.0) is the room held back for the ANSWER when the
    caller knows it — a local endpoint's reply budget
    (``providers.reply_budget.reserve_for``), so the planner and the adapter
    agree on what the answer gets. ``None`` = :func:`output_reserve`, the
    long-standing answer (byte-identical for every other provider).

    The intelligence plan, release 7 (each omitted = the plan it always made):

    * ``riders``: for each message (same order, same length), the text that
      rides BESIDE it ("" for none): today only the newest message's once-only
      block. It is counted with its message, kept or left out WITH it,
      never cut (a rider is a fenced block: a cut one would have no end), and
      handed back on the kept message as ``"rider"`` (the key is absent for a
      message with none). The NEWEST message's rider is room held back first,
      like the instructions (it is where that text rode before this release):
      it is always sent, whatever happens to the message it rides beside.
    * ``fixed_tokens``: what the TOOL DEFINITIONS sent beside the reply cost.
      They are counted before the history is chosen, so a chat with a large
      tool list sheds history here instead of overflowing afterwards.
    * ``step``: :data:`CUT_STEP`; where a history that leaves older messages
      out starts is moved to a multiple of it (:func:`_coarse_cut`), so it does
      not move every reply. It gives up at most :data:`COARSE_SHARE` of the
      history's room beyond what fitting requires.
    """
    win = int(window or DEFAULT_WINDOW)
    if win <= 0:
        win = DEFAULT_WINDOW
    cpt = chars_per_token

    # Each distinct text is measured ONCE per plan (v1.311.0). The plan used to
    # make three full passes — raw demand, ``full_cost`` and the backward walk —
    # re-estimating the same messages each time. Keyed by the EXACT text, never
    # by message index or a prefix: a message's raw content and its
    # MAX_MESSAGE_CHARS cut are different keys with different costs, and
    # reusing the raw figure for the cut would drop turns that fit. The
    # module-level ``estimate_tokens`` is still looked up at call time, so a
    # caller (or test) that swaps the estimator swaps every measurement.
    measured: dict[str, int] = {}

    def _est(text: str) -> int:
        n = measured.get(text)
        if n is None:
            n = measured[text] = estimate_tokens(text, cpt)
        return n

    system_tokens = _est(system_text)
    reserve = output_reserve(win) if reserve is None else int(reserve)
    budget = win - system_tokens - reserve - max(0, int(fixed_tokens or 0))
    # What rides beside each message, by position ("" for none).
    beside = [str(r or "") for r in (riders or ())][: len(messages)]
    beside += [""] * (len(messages) - len(beside))
    # The newest message's rider is held back first: it is always sent.
    newest_rider = beside[-1] if beside else ""
    budget -= _est(newest_rider) if newest_rider else 0
    # What THIS release takes from the room (the definitions and the newest
    # message's rider). Only that may give way to keep the person's newest
    # message whole (below); the caller's reserve and the recap's are never
    # spent on it, so a plan without riders or definitions is the one it
    # always was (a task door's room is held to the token).
    r7_room = max(0, int(fixed_tokens or 0)) + (_est(newest_rider) if newest_rider else 0)
    large_window = win > SMALL_WINDOW_MAX
    eff_max_messages = effective_max_messages(win, max_messages)
    if large_window:
        history_char_cap, last_char_cap = _large_message_caps(win, budget)
    else:
        history_char_cap = last_char_cap = MAX_MESSAGE_CHARS

    # ...and only when that sends the words WHOLE. A newest message longer
    # than the active per-message cap is cut whatever gives way, so nothing
    # gives way for it: the block beside it rides whole and the cut takes
    # the room the block leaves (as before release 7).
    if messages and len(_content_of(messages[-1])) > last_char_cap:
        r7_room = 0

    plan = HistoryPlan(window=win, history_budget=max(0, budget))
    # Raw demand, measured BEFORE any cap or trim: what this conversation would
    # cost if nothing were given up.
    plan.raw_tokens = system_tokens + sum(
        _est(_content_of(m)) + 4 for m in messages
    ) + sum(_est(r) for r in beside if r)
    if not messages:
        plan.used_tokens = system_tokens
        return plan

    # The count cap still applies as a cheap upper bound — scaled to window size
    # so 128k–1M models keep long conversations without pathological replay cost.
    recent = list(messages)[-eff_max_messages:]
    older = list(messages)[: max(0, len(messages) - len(recent))]
    beside_recent = beside[len(older):len(messages)]

    # Step 2: stale tool output goes first — it is the biggest, least-referenced
    # thing in a transcript, and losing it costs less than losing a user turn.
    prepared: list[dict[str, str]] = []
    tools_trimmed = 0
    pre_clipped_last = False
    last_idx = len(recent) - 1
    for i, m in enumerate(recent):
        role = _role_of(m)
        raw_content = _content_of(m)
        if i == last_idx and large_window:
            if len(raw_content) > last_char_cap:
                content = _clip_with_marker(raw_content, last_char_cap)
                pre_clipped_last = True
            else:
                content = raw_content
        else:
            cap = history_char_cap if large_window else MAX_MESSAGE_CHARS
            content = raw_content[:cap]
        if role == "tool" and (len(recent) - i) > STALE_TOOL_AFTER:
            content = _TOOL_TRIMMED
            tools_trimmed += 1
        prepared.append(
            {"role": role if role in ("user", "assistant", "tool") else "user",
             "content": content}
        )
        if beside_recent[i]:
            prepared[-1]["rider"] = beside_recent[i]
    plan.tools_trimmed = tools_trimmed
    newest = prepared[-1] if prepared else None

    def _cost(m: dict) -> int:
        # (The newest message's rider was held back above.)
        return _est(m["content"]) + 4 + (_est(m["rider"]) if m.get("rider") and m is not newest else 0)

    def _with_rider(clipped: dict) -> dict:
        if newest_rider:
            clipped["rider"] = newest_rider
        return clipped

    if budget <= 0:
        # The system prompt alone has eaten the window. Nothing sane fits; keep
        # the newest message (clipped) so the turn is still about something,
        # and tell the caller the model is too small for this conversation.
        last = prepared[-1] if prepared else {"role": "user", "content": ""}
        keep = max(MIN_LAST_MESSAGE_CHARS, 0)
        # The intelligence plan, release 7: the tool definitions and what
        # rides beside the newest message are counted now, and they alone can
        # bring the room to nothing. The person's newest message is not what
        # pays for that: while the system prompt and the reply reserve ALONE
        # still leave room for it, it is kept whole (as before this release,
        # which counted neither), and the per-call fit sheds history and, if
        # it must, the found part of the block (``chat_turn._shrink_to_window``).
        if budget + r7_room >= _est(last["content"]) + 4:
            keep = len(last["content"])
        plan.messages = [_with_rider({"role": last["role"], "content": last["content"][:keep]})]
        plan.clipped_last = pre_clipped_last or len(last["content"]) > keep
        plan.dropped = len(messages) - 1
        plan.recap = build_recap(list(older) + list(recent[:-1]))
        plan.suggest_larger = True
        plan.used_tokens = system_tokens + _est(plan.messages[0]["content"])
        return plan

    # Does it all fit as-is? Answer this FIRST: it is the overwhelmingly common
    # case, it keeps the untouched path exactly untouched, and it decides
    # whether the recap reserve below has to be charged at all.
    full_cost = sum(_cost(m) for m in prepared)
    fits_whole = full_cost <= budget and not older
    if not fits_whole:
        budget -= RECAP_RESERVE  # the recap rides in the system prompt

    # Step 3: walk BACKWARDS, keeping what fits.
    kept: list[dict[str, str]] = []
    used = 0
    for m in reversed(prepared):
        cost = _cost(m)  # role/format overhead, and what rides beside it
        if used + cost > budget and kept:
            break
        if used + cost > budget and not kept:
            # Step 5: the newest message alone overflows — clip it rather than
            # send an empty turn, and be loud about it. The token→char
            # conversion uses the SAME ratio as the estimates: clipping to
            # 3.6 chars/token while counting at a measured 2.0 would produce
            # a clip that still overflows the budget it was cut to fit.
            room_chars = max(
                MIN_LAST_MESSAGE_CHARS,
                int(budget * effective_chars_per_token(cpt)),
            )
            # Release 7 (the same test as the "no room at all" branch above):
            # the tool definitions and what rides beside the message are
            # counted now, and they are what gives first. While the room
            # WITHOUT them (the reply reserve and the recap's still held)
            # holds the person's newest message, it is kept whole. Never the
            # recap reserve: a caller that prices its own left-out line by it
            # (the task door) would overflow its room.
            if budget + r7_room >= _est(m["content"]) + 4:
                room_chars = len(m["content"])
            clipped = (
                _clip_with_marker(m["content"], room_chars)
                if (large_window and len(m["content"]) > room_chars)
                else m["content"][:room_chars]
            )
            kept.append(_with_rider({"role": m["role"], "content": clipped}))
            plan.clipped_last = pre_clipped_last or len(m["content"]) > len(clipped)
            plan.suggest_larger = True
            used += _est(clipped) + 4
            break
        kept.append(m)
        used += cost
    kept.reverse()

    # Release 7: a history that leaves older messages out (the room, or the
    # count cap) starts at a multiple of ``step``, so its start does not move
    # with every reply; within :data:`COARSE_SHARE` of its room.
    if step and (len(kept) < len(prepared) or older) and not plan.clipped_last:
        first = len(older) + len(prepared) - len(kept)
        extra = _coarse_cut(
            first, [_cost(m) for m in kept], step, max(0, plan.history_budget) * COARSE_SHARE,
        )
        if extra > 0:
            used -= sum(_cost(m) for m in kept[:extra])
            kept = kept[extra:]

    dropped_msgs = list(older) + list(recent[: len(prepared) - len(kept)])
    plan.messages = kept
    plan.dropped = len(dropped_msgs)
    plan.recap = build_recap(dropped_msgs)
    plan.used_tokens = system_tokens + used + _est(plan.recap) + (_est(newest_rider) if newest_rider else 0)
    if pre_clipped_last:
        plan.clipped_last = True
        plan.suggest_larger = True

    # A conversation that had to shed turns fits better on a bigger model — say
    # so once, not on every trim of a stale tool result. On large windows
    # (> 65,536), never claim a bigger window is needed when raw demand is well
    # under half the window (e.g. hitting only the replay message-count cap).
    if plan.dropped and (not large_window or plan.raw_tokens >= int(win * 0.5)):
        plan.suggest_larger = True
    return plan
