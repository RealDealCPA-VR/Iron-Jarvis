"""Context-window discovery, transcript fitting, overflow refitting, and reply accounting.

Extracted from :mod:`iron_jarvis.daemon.chat_turn` and re-exported there for
100% caller and monkeypatch compatibility.
"""

from __future__ import annotations

import copy as _copy
import json as _json
import re as _re
import threading as _threading
from collections import OrderedDict as _OrderedDict
from pathlib import Path
from typing import Any

from ...core.logging import get_logger

log = get_logger("daemon.chat_turn")


def _ct():
    from .. import chat_turn

    return chat_turn


def split_query_tail(full: str, head: str, tail: str) -> "tuple[str, str]":
    """v1.420.0 (C3.7): ``(head', tail)`` after :func:`_apply_compaction` was
    handed ``head + tail`` and answered ``full`` — what it appended (a stored
    summary) joins the HEAD, so the query-dependent ``tail`` still goes last.
    When ``full`` does not start with ``head + tail`` (nothing to split), the
    whole of it is the head and the tail is ``""`` — never a section twice."""
    joined = head + tail
    if tail and full.startswith(joined):
        return head + full[len(joined):], tail
    return full, ""


def _C_DEFAULT_WINDOW() -> int:
    from ...context.budget import DEFAULT_WINDOW

    return DEFAULT_WINDOW



def _answer_reserve(d, provider: str, model: str, window: "int | None") -> "int | None":
    """The room the history planner holds back for the ANSWER (v1.387.0).

    For a LOCAL endpoint (``custom``, ``ollama``, ``fleet-*``) it is the reply
    budget's own reserve — ``providers.reply_budget.reserve_for(window, cap)``
    with the cap the answering adapter will ask up to — so the planner and the
    adapter agree: a planned transcript always leaves room for at least this
    much answer, and the planner never holds back more than the adapter can
    use. ``None`` for every other provider (and on any fault): the planner
    keeps its long-standing ``output_reserve`` — hosted turns are planned
    byte-identically. Resolution mirrors ``_context_window`` (empty provider/
    model = the configured defaults). Used by every planner caller: both chat
    lanes (``_plan_context``, ``_fit_turn_transcript``, ``_shrink_to_window``)
    and the agent runtime. Never raises."""
    try:
        providers = getattr(getattr(d, "platform", None), "providers", None)
        cap_of = getattr(providers, "reply_cap", None)
        if not callable(cap_of):
            return None
        cfg = getattr(d.platform, "config", None)
        provider = (provider or "").strip() or str(getattr(cfg, "default_provider", "") or "")
        model = (model or "").strip() or str(getattr(cfg, "default_model", "") or "")
        cap = cap_of(provider, model)
        if not cap:
            return None
        from ...providers.reply_budget import reserve_for

        return reserve_for(window, cap)
    except Exception:  # noqa: BLE001 — the classic reserve, never a crash
        return None


def _reserve_kw(d, provider: str, model: str, window: "int | None") -> dict:
    """``{"reserve": n}`` for a planner call when :func:`_answer_reserve`
    has one, else ``{}`` (v1.387.0)."""
    n = _ct()._answer_reserve(d, provider, model, window)
    return {"reserve": n} if n is not None else {}



def _keep_spec_order(before, after) -> list:
    """Release 7: tool definitions rebuilt in the middle of a reply (a tool a
    lookup found joins) keep the order the reply was already sending them in;
    a tool that joins goes at the END. Never raises."""
    try:
        from ...context.prefix import order_specs, spec_name

        return order_specs(after, [spec_name(s) for s in before or ()])
    except Exception:  # noqa: BLE001 — the rebuilt list as it came
        return list(after or ())


_TOOL_SPEC_CACHE_LOCK = _threading.Lock()
_TOOL_SPEC_CACHE_MAX = 32
_TOOL_SPEC_CACHE: "_OrderedDict[tuple[Any, ...], tuple[list[Any], int]]" = _OrderedDict()


def _tool_spec_cache_key(specs: list[Any], ratio: "float | None") -> tuple[Any, ...]:
    names = tuple(
        s.get("name") if isinstance(s, dict) else getattr(s, "name", None)
        for s in specs
    )
    return (len(specs), names, ratio)


def _tool_spec_tokens(tools, ratio: "float | None" = None) -> int:
    """What the tool definitions sent beside a completion cost, in tokens
    (v1.499.3) — the agent loop's estimate (``agents/runtime``: the specs as
    sorted JSON, through the same estimator). 0 for no tools or any fault."""
    if not tools:
        return 0
    try:
        from ...context.budget import estimate_tokens

        specs = list(tools)
        if not specs:
            return 0
        key = _tool_spec_cache_key(specs, ratio)
        with _TOOL_SPEC_CACHE_LOCK:
            hit = _TOOL_SPEC_CACHE.get(key)
            if hit is not None and hit[0] == specs:
                _TOOL_SPEC_CACHE.move_to_end(key)
                return hit[1]
        blob = _json.dumps(specs, ensure_ascii=False, sort_keys=True, default=str)
        toks = estimate_tokens(blob, ratio)
        try:
            snap = _copy.deepcopy(specs)
        except Exception:  # noqa: BLE001 — uncopyable test double: skip cache
            snap = None
        if snap is not None:
            with _TOOL_SPEC_CACHE_LOCK:
                _TOOL_SPEC_CACHE[key] = (snap, toks)
                _TOOL_SPEC_CACHE.move_to_end(key)
                while len(_TOOL_SPEC_CACHE) > _TOOL_SPEC_CACHE_MAX:
                    _TOOL_SPEC_CACHE.popitem(last=False)
        return toks
    except Exception:  # noqa: BLE001 — an estimate never breaks a turn
        return 0


def note_tools_sent(tally, d, tools, provider: str, model: str) -> None:
    """WHAT THE REPLY WAS SENT (v1.572.0): one model call of this reply went
    out with *tools* as its tool definitions. The reply's tally keeps their
    NAMES and their estimated size (:func:`_tool_spec_tokens`, the figure the
    window is already priced with), and the reply's usage row saves both
    (:func:`_sent_fields`). Called beside the ``tally.add`` of every call that
    sends tool definitions, on BOTH lanes: MIRROR NOTE (lock-step)
    ``run_chat_turn``'s round call, the stream lane's round call, and
    :func:`look_first_call`. A call that sends none (the no-tools final answer, a
    summary) is not noted. Names and a count only. Never raises."""
    note = getattr(tally, "note_tools", None)
    if not callable(note):
        return
    try:
        specs = list(tools or ())
        ratio = _ct()._history_ratio(d, provider, model)
        # Release 6 of the intelligence plan: where they came from (Iron
        # Jarvis's own, or which extension), by size and count. Names of
        # extensions and numbers only; the same seam, so both lanes and
        # ``look_first_call`` keep it without another call site.
        from ...context.breakdown import tool_origins

        note(specs, _tool_spec_tokens(specs, ratio), tool_origins(specs, ratio))
    except Exception:  # noqa: BLE001 — a record never breaks a reply
        log.debug("could not note a reply's tool definitions", exc_info=True)


def _sent_fields(tally) -> "dict[str, Any]":
    """The usage row's "what the reply was sent" columns from a lane's tally
    (v1.572.0). ONLY what is known: no cache figure reported means no cache
    columns (they stay None, never a made-up 0), and tool names are saved
    only when a call noted them (``[]`` is "sent none"). ``{}`` for no tally
    or any fault."""
    out: dict[str, Any] = {}
    try:
        if tally is None:
            return out
        if getattr(tally, "cache_known", False):
            out["cache_read_input_tokens"] = max(0, int(tally.cache_read_input_tokens or 0))
            out["cache_creation_input_tokens"] = max(
                0, int(tally.cache_creation_input_tokens or 0))
        if getattr(tally, "tools_known", False):
            out["tools_sent_json"] = _json.dumps(list(tally.tools_sent), ensure_ascii=False)
            out["tool_spec_tokens"] = max(0, int(tally.tool_spec_tokens or 0))
    except Exception:  # noqa: BLE001 — accounting never breaks a reply
        log.debug("could not read what a reply was sent", exc_info=True)
        return {}
    out.update(_used_fields(tally))
    # Intent-first release 2: what the understanding step took the request
    # to need (`capability_search/understood`): feature names and codes only.
    # Its own guard, so a fault here never costs the columns above.
    try:
        understood = getattr(tally, "understood", None)
        if understood is not None:
            got = understood.to_json()
            if got:
                out["understood_json"] = got
    except Exception:  # noqa: BLE001 — accounting never breaks a reply
        log.debug("could not read what the reply understood", exc_info=True)
    return out


def _used_fields(tally) -> "dict[str, Any]":
    """The usage row's "what the reply USED" columns (the intelligence plan,
    release 6), from the reply's facts (``eval.reply_facts``; the lane hangs
    them on its tally, ``tally.facts``) and the tally's own tool origins:
    ``parts_json`` (the size of each part when the reply began, the room, and
    where the tool definitions came from), ``model_ms`` / ``model_calls`` and
    ``first_word_ms``. ONLY what is known: a part that was not measured is
    absent from the JSON, a reply whose calls were not timed has no time, the
    POST lane has no first word. Sizes and names only. ``{}`` for no facts or
    any fault; never raises (its own guard, so a fault here never costs the
    v1.572.0 columns)."""
    out: dict[str, Any] = {}
    try:
        facts = getattr(tally, "facts", None)
        record: dict[str, Any] = dict(getattr(facts, "parts", None) or {})
        origins = getattr(tally, "tool_origins", None)
        if isinstance(origins, dict) and origins:
            from ...context.breakdown import RECORD_VERSION

            record.setdefault("v", RECORD_VERSION)
            record["tools"] = origins
        # The input of the calls that reported a cache figure: what the share
        # reused is read against (the row's cache counts cover only those).
        if record and getattr(tally, "cache_known", False):
            record["cache_input"] = max(0, int(getattr(tally, "cache_input_tokens", 0) or 0))
        if record:
            out["parts_json"] = _json.dumps(record, ensure_ascii=False, sort_keys=True)
        fields = getattr(facts, "fields", None)
        if callable(fields):
            out.update(fields())
    except Exception:  # noqa: BLE001 — accounting never breaks a reply
        log.debug("could not read what a reply used", exc_info=True)
        return {}
    return out


def _fit_turn_transcript(
    d, msgs, system: str, provider: str, model: str, *, head: int, tools=None,
    compactor=None,
):
    """Fit the tool loop's GROWING transcript to the window, every completion.

    ``_plan_context`` fits the HISTORY once, before round 0. Each tool round
    then appends an assistant turn plus its ``role="tool"`` results (up to
    12,000 chars each) and re-sends the lot, so by round 5 a 16k local model
    was being sent far more than 16k tokens (v1.287.0, chat-04). The agent
    lane budgets every step with ``plan_agent_transcript``; this is that SAME
    ladder, not a second planner — older rounds' tool output becomes the
    trimmed marker first, then whole rounds go oldest-first, an assistant
    ``tool_use`` and its results always moving as ONE unit.

    ``msgs[:head]`` is the planned history ending in the user's question. The
    question is the ladder's protected task; the history before it is a fixed
    cost (it was already fitted). Returns ``(messages, system)`` to SEND —
    copies, never ``msgs`` edited in place, because the loop keeps appending to
    it. Any recap of dropped rounds rides in the returned SYSTEM prompt.

    Acts ONLY when the window is known and the transcript overflows it: an
    unknown window, a turn that fits, or a plan that would lose the question or
    the current round's results sends exactly what it sent before. Never raises.

    Shared by both lanes so they can never disagree. MIRROR NOTE (lock-step):
    every completion in chat_turn's loop AND the stream lane's goes through it.

    v1.499.3 — EVERYTHING SENT IS PRICED, ROUND 0 INCLUDED. ``tools`` (the
    completion's tool definitions) are counted against the window as
    ``fixed_tokens``, like the agent loop does, and ``system`` is the prompt
    AS SENT (everything added after the history planner ran). The history
    was planned without either, so when the whole request is still over the
    window, the OLDEST history messages are left out (from a user message
    on, the question and this turn's rounds never), and the model is told
    (``OVERFLOW_NOTE``). Before, round 0 was sent as-is and the tools were
    never counted: a local model with a known window was sent more than it
    holds and refused it.

    v1.790.0 (F1/F2): for local providers, resolves a concrete local window
    via :func:`_local_effective_window` (never silently no-oping on ``None``),
    and when ``compactor`` (:class:`~iron_jarvis.harness.compactor.CheckpointCompactor`)
    is supplied on local coding turns, preserves the earlier prefix byte-identical
    up to 78% before compacting once down to ~45% into a conversation checkpoint
    without mutating ``system``.
    """
    try:
        ct = _ct()
        window = ct._context_window(d, provider, model)
        if not window:
            window = ct._local_effective_window(d, provider, model)
        if not window or head <= 0:
            return msgs, system
        ratio = ct._history_ratio(d, provider, model)
        fixed = _tool_spec_tokens(tools, ratio)
        reserve = ct._answer_reserve(d, provider, model, window)
        from ...context.budget import output_reserve

        total_budget = window - (output_reserve(window) if reserve is None else reserve)
        budget = total_budget - fixed
        if compactor is not None:
            from ...harness.compactor import SOFT_CEILING_DEFAULT_LARGE as _SOFT_CEILING_LARGE

            _soft_ceiling = _SOFT_CEILING_LARGE if (isinstance(window, int) and window >= 200_000) else None
            _fit_kw: dict[str, Any] = {
                "head": head,
                "budget_tokens": total_budget,
                "fixed_tokens": fixed,
                "ratio": ratio,
            }
            try:
                compacted, _did = compactor.fit(
                    msgs,
                    system,
                    **_fit_kw,
                    window_tokens=window,
                    soft_ceiling_tokens=_soft_ceiling,
                )
            except TypeError:
                compacted, _did = compactor.fit(msgs, system, **_fit_kw)
            if ct._tokens_of(compacted, system, d, provider, model) <= budget:
                return compacted, system
            msgs = compacted
        sent, sent_system = ct._fit_rounds(
            d, msgs, system, provider, model, head=head, window=window, fixed=fixed,
        )
        if ct._tokens_of(sent, sent_system, d, provider, model) <= budget:
            return sent, sent_system
        q = min(head, len(msgs)) - 1
        while q >= 0 and getattr(msgs[q], "role", "") != "user":
            q -= 1
        if q <= 0:
            return sent, sent_system
        system2 = system + "\n\n" + OVERFLOW_NOTE
        keep_from = 0
        use_fast = (
            ct._tokens_of is _tokens_of
            and ct._fit_rounds is _fit_rounds
            and len(msgs) <= head
        )
        if use_fast:
            from ...context.budget import estimate_tokens, message_tokens

            sys2_toks = estimate_tokens(system2 or "", ratio)
            n_msgs = len(msgs)
            suffix = [0] * (n_msgs + 1)
            for idx in range(n_msgs - 1, -1, -1):
                suffix[idx] = suffix[idx + 1] + message_tokens(msgs[idx], ratio)
            while keep_from < q:
                keep_from += 1
                while keep_from < q and getattr(msgs[keep_from], "role", "") != "user":
                    keep_from += 1
                if sys2_toks + suffix[keep_from] <= budget:
                    return msgs[keep_from:], system2
        else:
            while keep_from < q:
                keep_from += 1
                while keep_from < q and getattr(msgs[keep_from], "role", "") != "user":
                    keep_from += 1
                kept = msgs[keep_from:]
                sent2, system3 = ct._fit_rounds(
                    d, kept, system2, provider, model, head=head - keep_from,
                    window=window, fixed=fixed,
                )
                if ct._tokens_of(sent2, system3, d, provider, model) <= budget:
                    return sent2, system3
        # Even the question and this turn's rounds alone do not fit: send what
        # was sent before (the provider's refusal is shrunk and retried once).
        return sent, sent_system
    except Exception:  # noqa: BLE001 — a budget refinement never breaks a turn
        log.warning("in-turn context fitting failed; sending as-is", exc_info=True)
        return msgs, system


def _fit_rounds(
    d, msgs, system: str, provider: str, model: str, *, head: int, window: int, fixed: int = 0,
):
    """The tool rounds' half of :func:`_fit_turn_transcript` (the ladder
    described there), against a known ``window`` with ``fixed`` tokens of tool
    definitions priced beside it. ``(msgs, system)`` untouched when there is
    no round yet, it all fits, or a plan would lose the question or the
    newest round."""
    try:
        if head <= 0 or len(msgs) <= head:
            return msgs, system
        q = head - 1
        while q >= 0 and getattr(msgs[q], "role", "") != "user":
            q -= 1
        if q < 0:
            return msgs, system
        from ...context.agent_window import blocks_of, plan_agent_transcript

        tail = list(msgs[head:])
        history = "\n".join(getattr(m, "content", "") or "" for m in msgs[:q])
        history += "\n".join(getattr(m, "content", "") or "" for m in msgs[q + 1 : head])
        plan = plan_agent_transcript(
            [msgs[q], *tail],
            window=window,
            system_text=system + "\n" + history,
            chars_per_token=_ct()._history_ratio(d, provider, model),
            # v1.387.0: the local reply budget's reserve (lock-step with
            # `_plan_context`; omitted for every other provider).
            **_ct()._reserve_kw(d, provider, model, window),
            # v1.499.3: the tool definitions, priced like the agent loop's.
            **({"fixed_tokens": fixed} if fixed else {}),
        )
        if not plan.changed:
            return msgs, system
        sent = plan.messages
        # The question must survive whole, and the newest round must arrive
        # INTACT (its results are what the model is about to act on) — else a
        # smaller-but-wrong transcript would be worse than today's overflow.
        newest = blocks_of(tail)[-1]
        if plan.clipped_task or not sent or sent[0] is not msgs[q]:
            return msgs, system
        if len(sent) < len(newest) or any(
            a is not b for a, b in zip(sent[-len(newest):], newest)
        ):
            return msgs, system
        fitted_system = system + ("\n\n" + plan.recap if plan.recap else "")
        return [*msgs[:q], *sent[:1], *msgs[q + 1 : head], *sent[1:]], fitted_system
    except Exception:  # noqa: BLE001 — a budget refinement never breaks a turn
        log.warning("in-turn context fitting failed; sending as-is", exc_info=True)
        return msgs, system


# --------------------------------------------------------------------------- #
# CONTEXT OVERFLOW: shrink and try once more (v1.335.0, from pi-durable's
# "when a provider rejects a request because the context is too long,
# generation compacts and retries once").
# --------------------------------------------------------------------------- #
#: A refusal that says the request did not fit the model's window. Matched
#: on the error's text (and its causes'): every provider words it its own way.
_OVERFLOW_RE = _re.compile(
    r"context[_ ]length[_ ]exceeded|maximum context length|prompt is too long"
    r"|input is too long|too many (?:input )?tokens|reduce the length of the"
    r"|exceeds? (?:the )?(?:model'?s? )?(?:maximum )?context(?: window| length| size)?"
    r"|context (?:window|length|size)[^.\n]{0,40}exceed"
    r"|request exceeds the available context size|context limit reached",
    _re.IGNORECASE,
)
#: The window the refusal names, when it names one ("maximum context length
#: is 32768 tokens", "215000 tokens > 200000 maximum", "n_ctx: 4096").
_OVERFLOW_LIMIT_RES = (
    _re.compile(r"maximum context length is\s*([\d,]+)", _re.IGNORECASE),
    _re.compile(r">\s*([\d,]+)\s*maximum", _re.IGNORECASE),
    _re.compile(r"context (?:length|window|size)(?: of| is|:)?\s*([\d,]{4,})", _re.IGNORECASE),
    _re.compile(r"n_ctx\W{0,4}([\d,]{3,})", _re.IGNORECASE),
)
#: Windows the providers taught us this process, keyed "provider::model".
_LEARNED_WINDOWS: dict[str, int] = {}
#: Below this a refit is not worth trying — nothing useful fits.
_MIN_REFIT_WINDOW = 1024
#: The note the model sees when older messages were left out to fit.
OVERFLOW_NOTE = (
    "Some earlier messages in this conversation were left out because they "
    "did not fit this model's context window."
)


def _error_text_chain(exc: BaseException) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    cur: "BaseException | None" = exc
    while cur is not None and id(cur) not in seen and len(parts) < 5:
        seen.add(id(cur))
        parts.append(str(cur) or "")
        detail = getattr(cur, "detail", None) or getattr(cur, "body", None)
        if detail:
            parts.append(str(detail))
        cur = cur.__cause__ or cur.__context__
    return "\n".join(parts)


def is_context_overflow(exc: BaseException) -> bool:
    """True when ``exc`` is a provider refusing a request as too long for
    the model's window. Never raises."""
    try:
        # v1.378.0 review: a SAFETY REFUSAL is never "too long", whatever its
        # words say (the vendor's explanation rides its message) — reading it
        # so sent the declined conversation again, shrunk, and learned a
        # smaller window for every later turn of that model.
        if _ct().refusal_of(exc) is not None:
            return False
        return bool(_OVERFLOW_RE.search(_error_text_chain(exc)))
    except Exception:  # noqa: BLE001
        return False


def overflow_limit(exc: BaseException) -> "int | None":
    """The window the refusal names, when it names a plausible one."""
    try:
        text = _error_text_chain(exc)
        for rx in _OVERFLOW_LIMIT_RES:
            m = rx.search(text)
            if m:
                n = int(m.group(1).replace(",", ""))
                if 512 <= n <= 20_000_000:
                    return n
    except Exception:  # noqa: BLE001
        pass
    return None


def _window_key(d, provider: str, model: str) -> str:
    cfg = getattr(getattr(d, "platform", None), "config", None)
    provider = (provider or "").strip() or str(getattr(cfg, "default_provider", "") or "")
    model = (model or "").strip() or str(getattr(cfg, "default_model", "") or "")
    return f"{provider}::{model}"


def learned_window(d, provider: str, model: str) -> "int | None":
    try:
        key = _window_key(d, provider, model)
        n = _ct()._LEARNED_WINDOWS.get(key)
        # v1.387.0: a window a server named in a "budget does not fit" refusal
        # the ADAPTER retried (the lanes never saw that error) — the planner
        # plans against it too (providers/reply_budget.learned_context).
        from ...providers.reply_budget import learned_context

        said = learned_context(*key.split("::", 1))
        if said and (not n or said < n):
            n = said
        return n
    except Exception:  # noqa: BLE001
        return None


def learn_window(d, provider: str, model: str, window: int) -> None:
    key = _window_key(d, provider, model)
    old = _ct()._LEARNED_WINDOWS.get(key)
    _ct()._LEARNED_WINDOWS[key] = min(old, window) if old else window


def _tokens_of(msgs, system: str, d, provider: str, model: str) -> int:
    from ...context.budget import estimate_tokens, message_tokens

    ratio = _ct()._history_ratio(d, provider, model)
    total = estimate_tokens(system or "", ratio)
    for m in msgs or []:
        total += message_tokens(m, ratio)
    return total


def _shrink_to_window(
    d, msgs, system: str, provider: str, model: str, *, head: int, window: int, tools=None,
):
    """``(messages, system, dropped)`` that fit ``window`` — ``dropped`` is
    how many older messages were left out — or None when even the
    question and the current tool round cannot. Drops the OLDEST history
    first (never the question, never the newest round), starting the kept
    history on a user message, then lets :func:`_fit_turn_transcript` trim
    older tool rounds against the (now learned) window."""
    from ...context.budget import estimate_tokens, message_tokens, output_reserve

    q = min(head, len(msgs)) - 1
    while q >= 0 and getattr(msgs[q], "role", "") != "user":
        q -= 1
    if q < 0:
        return None
    # v1.387.0: the answer's room is the local reply budget's reserve when the
    # answering endpoint has one (the planners' rule), else the classic one.
    _reserve = _ct()._answer_reserve(d, provider, model, window)
    # v1.499.3: the tool definitions ride every request and no shrink can
    # make them smaller — they come off the budget first.
    _ratio = _ct()._history_ratio(d, provider, model)
    _fixed = _tool_spec_tokens(tools, _ratio)
    budget = (
        int(window * 0.9) - (output_reserve(window) if _reserve is None else _reserve) - _fixed
    )
    system2 = system + "\n\n" + OVERFLOW_NOTE
    keep_from = 0
    if _ct()._tokens_of is _tokens_of:
        sys2_toks = estimate_tokens(system2 or "", _ratio)
        n_msgs = len(msgs)
        suffix = [0] * (n_msgs + 1)
        for idx in range(n_msgs - 1, -1, -1):
            suffix[idx] = suffix[idx + 1] + message_tokens(msgs[idx], _ratio)
        while keep_from < q and (sys2_toks + suffix[keep_from]) > budget:
            keep_from += 1
            while keep_from < q and getattr(msgs[keep_from], "role", "") != "user":
                keep_from += 1
    else:
        while keep_from < q and _ct()._tokens_of(msgs[keep_from:], system2, d, provider, model) > budget:
            keep_from += 1
            while keep_from < q and getattr(msgs[keep_from], "role", "") != "user":
                keep_from += 1
    kept = list(msgs[keep_from:])
    new_head = head - keep_from
    # v1.355.0 integrate (lane 5A's note): the model is told older messages
    # were left out ONLY when some were. A retry that only shortened this
    # turn's own tool results (dropped 0) used to carry the note anyway,
    # while the user's receipt says "No messages were left out".
    fit_system = system2 if keep_from > 0 else system
    sent, sent_system = _ct()._fit_turn_transcript(
        d, kept, fit_system, provider, model, head=new_head, tools=tools,
    )
    # Release 7: before giving up, what the app FOUND for the message (the
    # found part of the block beside the question) is left out, one line
    # saying so. Never any of the person's own words.
    # ORDER: older history (above), then the found part of the block, then
    # the rest of the block; the person's own words last.
    for lighten in (_question_without_found, _question_without_block):
        if _ct()._tokens_of(sent, sent_system, d, provider, model) + _fixed <= int(window * 0.98):
            break
        lighter = lighten(kept, new_head)
        if lighter is not None:
            kept = lighter
            sent, sent_system = _ct()._fit_turn_transcript(
                d, lighter, fit_system, provider, model, head=new_head, tools=tools,
            )
    # Still too big — including when nothing could be taken out, since an
    # unchanged request is over the learned window by construction: a retry
    # would be the same refusal again.
    if _ct()._tokens_of(sent, sent_system, d, provider, model) + _fixed > int(window * 0.98):
        return None
    return sent, sent_system, keep_from


def _found_was_left_out(before, after) -> bool:
    """Did the refit leave out what was found for the question (the found
    part of its block, or the whole block)? Read off the two requests."""
    from ...context import prefix as _prefix

    def said(msgs, mark: str) -> bool:
        return any(mark in (getattr(m, "content", "") or "") for m in msgs or () if getattr(m, "role", "") == "user")

    try:
        # The found part, or the whole block (one with no found part, too:
        # its memory and tools notes were left out all the same).
        return any(said(before, mark) and not said(after, mark)
                   for mark in (_prefix.FOUND_TOP, _prefix.ONCE_TOP))
    except Exception:  # noqa: BLE001 — a note never breaks a reply
        return False


def _question_without_found(msgs, head: int):
    """*msgs* with the found part of the question's block left out
    (``context/prefix.without_found``), or None when there is none to leave
    out. A new list and a new message: *msgs* is never edited in place."""
    import dataclasses

    from ...context.prefix import without_found

    q = min(head, len(msgs)) - 1
    while q >= 0 and getattr(msgs[q], "role", "") != "user":
        q -= 1
    if q < 0:
        return None
    content = getattr(msgs[q], "content", "") or ""
    lighter = without_found(content)
    if lighter == content:
        return None
    return [*msgs[:q], dataclasses.replace(msgs[q], content=lighter), *msgs[q + 1:]]


def _question_without_block(msgs, head: int):
    """*msgs* with the question as the person's own words alone (the whole
    block beside it left out), or None when it carries no block. The step
    after :func:`_question_without_found`; a new list and a new message."""
    import dataclasses

    from ...context.prefix import own_words

    q = min(head, len(msgs)) - 1
    while q >= 0 and getattr(msgs[q], "role", "") != "user":
        q -= 1
    if q < 0:
        return None
    content = getattr(msgs[q], "content", "") or ""
    words = own_words(content)
    if words == content:
        return None
    return [*msgs[:q], dataclasses.replace(msgs[q], content=words, stable_chars=0), *msgs[q + 1:]]


def _overflow_refit(
    d, msgs, system: str, provider: str, model: str, *, head: int,
    record: "dict[str, int] | None" = None, tools=None,
):
    """The ``refit`` both lanes hand their model call (lock-step): on a
    too-long refusal, learn the window (the one the refusal names, else 3/4
    of what was sent) and return the shrunk request, or None to give up.
    Called at most once per completion.

    ``record`` (v1.355.0, G55): the turn's own dict. A refit that is going
    to be retried writes ``record["dropped"]`` — how many OLDER messages of
    the conversation it left out (the most any round of the turn left out,
    since every round starts from the whole history) — so both lanes can
    say it on the reply (:func:`refit_receipt`). Only the model was told
    before (``OVERFLOW_NOTE``)."""

    def refit(exc: BaseException, sent, sent_system: str):
        try:
            ct = _ct()
            window = ct.overflow_limit(exc) or int(
                (ct._tokens_of(sent, sent_system, d, provider, model)
                 + _tool_spec_tokens(tools, ct._history_ratio(d, provider, model))) * 0.75
            )
            if window < ct._MIN_REFIT_WINDOW:
                return None
            ct.learn_window(d, provider, model, window)
            fitted = ct._shrink_to_window(
                d, msgs, system, provider, model, head=head, window=window, tools=tools,
            )
            if fitted is None:
                return None
            sent2, system2, dropped = fitted
            if record is not None:
                record["dropped"] = max(int(record.get("dropped", 0) or 0), int(dropped))
                if _found_was_left_out(msgs, sent2):
                    record["found_left_out"] = True
            log.info(
                "chat: %s refused the request as too long; retrying once in %d tokens",
                provider or "the default model", window,
            )
            return sent2, system2
        except Exception:  # noqa: BLE001 — the original refusal stands
            log.warning("overflow refit failed", exc_info=True)
            return None

    return refit


def _named_pieces(
    *, system_before: str, system: str, harness: Any, harness_rules: str = "",
    grounding: Any = None, brain: Any = None, pieces: "dict[str, list[str]] | None" = None,
) -> "dict[str, list[str]]":
    """The strings of a turn's prompt, by the part they belong to: the lane's
    own appended sections (``pieces``) plus what the grounding, the brain and
    (a coding session only) the harness added. ONE collector for the coding
    session's Context drop-down (:func:`harness_context_breakdown`, v1.415.0)
    and every reply's record (:func:`note_reply_parts`), so the two can never
    name a string differently. Reads only; may raise (its callers guard)."""
    parts: dict[str, list[str]] = {k: list(v) for k, v in (pieces or {}).items()}

    def add(key: str, *texts: Any) -> None:
        parts.setdefault(key, []).extend(t for t in texts if isinstance(t, str) and t)

    g = grounding
    add("rules", getattr(g, "folder_rules", ""), harness_rules)
    add("memory", getattr(g, "lessons", ""), getattr(g, "index", ""), getattr(g, "fabric", ""),
        getattr(g, "connector", ""))
    # v1.499.0 (clients): the client block (the stable head) and the work
    # record (the query tail) are memory too — named by their part, never
    # left to "System prompt".
    add("memory", getattr(g, "client", ""), getattr(g, "work", ""))
    if brain is not None:
        add("memory", getattr(brain, "block", ""))
        try:
            add("memory", brain.without_tools())
        except Exception:  # noqa: BLE001
            pass
    add("project", getattr(g, "project", ""), getattr(g, "project_query", ""))
    if harness is not None:
        # A coding session's own sections (they read the session's state).
        from ...harness.compact import prompt_section as _summary_section
        from ...harness.picked_skill import prompt_section as _skill_section
        from ...harness.branches import prompt_line as _branch_line

        _map = str(getattr(getattr(harness, "project_map", None), "text", "") or "")
        if _map:
            add("project", "\n\n" + _map)
        add("project", _branch_line())
        add("skills", _skill_section())
        add("summary", _summary_section())
    if system.startswith(system_before) and len(system) > len(system_before):
        # _apply_compaction's own summary of the older messages.
        add("summary", system[len(system_before):])
    return parts


def note_reply_parts(
    d, facts: Any, report: Any, *, system_before: str, system: str, messages: Any,
    harness: Any = None, harness_rules: str = "", grounding: Any = None, brain: Any = None,
    pieces: "dict[str, list[str]] | None" = None, plan: Any = None, riders: Any = None,
) -> None:
    """WHAT THE REPLY WAS SENT, BY PART (the intelligence plan, release 6):
    the size of each part of this reply's prompt as it BEGAN, kept on the
    reply's facts (``eval.reply_facts``) and saved on its usage row
    (:func:`_used_fields`). EVERY chat reply, plain or coding; the same
    strings and the same counting as the coding session's drop-down
    (:func:`_named_pieces`, ``context.breakdown.sent_record``), measured where
    the fullness report was (``system`` / ``messages`` are what
    :func:`_apply_compaction` returned), so the parts add up to the meter's
    percent. ``riders`` (v1.630.0): what is sent again beside the chat's
    earlier messages (``StableTurn.held_beside``, by place in the whole
    chat); the meter counts it (:func:`_apply_compaction`), so the parts do
    too, under what Iron Jarvis remembered. Sizes only, never a string. It
    READS: it changes nothing that
    is sent. MIRROR NOTE (lock-step): both chat lanes call this at the same
    seam, right after the history is planned, OFF the loop
    (``asyncio.to_thread``: it estimates the whole prompt). Never raises."""
    if facts is None or not isinstance(report, dict):
        return
    try:
        from ...context.breakdown import sent_record
        from ...context.budget import estimate_tokens

        # The blocks beside the messages that are SENT (a stored summary
        # covers the chat's first messages: `messages` is what is left).
        beside = [str(r or "") for r in (riders or ())]
        count = len(list(messages or ()))
        beside = beside[max(0, len(beside) - count):]
        record = sent_record(
            system=system, messages=messages, window=int(report.get("window") or 0),
            window_known=report.get("window_known") is not False,
            percent=report.get("percent"),
            left_out=getattr(plan, "dropped", None),
            held=sum(estimate_tokens(r) for r in beside if r),
            pieces=_named_pieces(
                system_before=system_before, system=system, harness=harness,
                harness_rules=harness_rules, grounding=grounding, brain=brain, pieces=pieces,
            ),
        )
        if record is not None and harness is not None:
            record["kind"] = "code"  # a coding session's reply (read apart from plain chat)
        facts.note_parts(record)
    except Exception:  # noqa: BLE001 — a record never breaks a reply
        log.debug("could not measure what a reply was sent", exc_info=True)


def harness_context_breakdown(
    d, report: Any, *, system_before: str, system: str, messages: Any, harness: Any,
    harness_rules: str = "", grounding: Any = None, brain: Any = None,
    pieces: "dict[str, list[str]] | None" = None, tool_specs: Any = (),
) -> None:
    """v1.415.0: put ``breakdown`` — what fills the conversation, part by part
    (``context.breakdown.harness_breakdown``) — on a HARNESS turn's context
    report, additively (every key the report already had is unchanged). Only
    a harness turn (a coding session) gets it; every other turn's report is
    byte for byte as before. ``system_before`` / ``system`` / ``messages`` are
    the prompt handed to and returned by :func:`_apply_compaction` (so the
    parts add up to its ``tokens``); ``pieces`` are the lane's own appended
    sections (profile, attachments, the "/" skill …). MIRROR NOTE
    (lock-step): both chat lanes call this at the same seam, OFF the loop
    (``asyncio.to_thread`` — it estimates the whole prompt). Never raises."""
    if harness is None or not isinstance(report, dict):
        return
    try:
        from ...context.breakdown import harness_breakdown

        parts = _named_pieces(
            system_before=system_before, system=system, harness=harness,
            harness_rules=harness_rules, grounding=grounding, brain=brain, pieces=pieces,
        )
        _suggest, auto_at = _ct()._compaction_thresholds(d)
        window = report.get("window") or 0
        b = harness_breakdown(
            system=system, messages=messages, window=int(window), pieces=parts,
            tool_specs=list(tool_specs or ()), auto_at=auto_at,
            rule_files=list(getattr(grounding, "folder_rules_used", None) or []),
            enabled=_ct()._compaction_enabled(d),
        )
        if b:
            report["breakdown"] = b
    except Exception:  # noqa: BLE001 — a breakdown never breaks a turn
        log.debug("context breakdown failed", exc_info=True)


def refit_receipt(record: "dict[str, int] | None") -> "dict[str, int] | None":
    """The receipt's ``refit`` (v1.355.0, G55): ``{"dropped": n}`` when a
    too-long refusal was shrunk and retried this turn (n may be 0 — only the
    turn's own earlier tool output was trimmed), else None. ALWAYS PRESENT on
    both lanes (null, never absent), like ``adapted``. MIRROR NOTE
    (lock-step): chat_turn's POST response and routes/chat.py's done frame
    both carry it from here."""
    if not record or ("dropped" not in record and not record.get("found_left_out")):
        return None
    try:
        out = {"dropped": max(0, int(record.get("dropped", 0) or 0))}
    except (TypeError, ValueError):
        return None
    # Release 7: what was attached or remembered for the message was left
    # out so the request fits (the person's own words were sent whole). The
    # key is present only then.
    if record.get("found_left_out"):
        out["found_left_out"] = True
    return out


#: How many approvals one reply records (v1.355.0, G64). A turn answers a
#: card per call group, up to its round budget; past this the receipt is a
#: list nobody reads.
APPROVED_MAX = 20

#: The answers that let a call run (``core.approvals.DECISIONS`` minus
#: ``deny``); a card that timed out is not an approval either.
_APPROVING_DECISIONS = frozenset({"once", "tab", "conversation", "always"})


def approved_entry(tool: str, decision: str, count: int = 1) -> "dict[str, Any] | None":
    """One approval the user gave this turn, for the reply's receipt
    (v1.355.0, G64): ``{tool, decision}`` plus ``count`` when ONE card
    covered a batch. The decision is the one the ``approval_resolved``
    frame carried (a local-only or priced card's wider answer already read
    as ``once``). None for a refusal or a card nobody answered. Names only,
    never arguments. MIRROR NOTE (lock-step): the stream lane appends these
    to ``approved`` on its done frame; the POST lane never cards, so its
    ``approved`` is always []."""
    d = str(decision or "").strip().lower()
    name = str(tool or "").strip()
    if not name or d not in _APPROVING_DECISIONS:
        return None
    out: dict[str, Any] = {"tool": name, "decision": d}
    try:
        n = int(count)
    except (TypeError, ValueError):
        n = 1
    if n > 1:
        out["count"] = n
    return out


async def _complete_refitting(router, *, refit=None, handed_key: str = "", **kwargs):
    """``router.complete`` with ONE shrink-and-retry on a too-long refusal
    (the POST lane's twin of ``routes.chat._router_frames(refit=)``).

    20-c review 5: *handed_key* (the turn's ``join.turn_key``; the round's call
    passes it) records every message list handed to the model, the shrunk one
    too (``capability_search/handed``): what a lookup's words are checked
    against. MIRROR NOTE (lock-step): ``routes.chat._router_frames``."""
    from ...capability_search.handed import HANDED

    HANDED.note(handed_key, kwargs.get("messages"))
    try:
        return await router.complete(**kwargs)
    except Exception as exc:
        if refit is None or not _ct().is_context_overflow(exc):
            raise
        fitted = refit(exc, kwargs.get("messages"), kwargs.get("system") or "")
        if fitted is None:
            raise
        HANDED.note(handed_key, fitted[0])
        return await router.complete(**{**kwargs, "messages": fitted[0], "system": fitted[1]})



_CTX_REQ_GUARD = _threading.local()


def _raw_context_window_source(d, provider: str, model: str) -> "tuple[int | None, str]":
    """The raw ladder + learned refusal window without consulting
    ``adapter.requested_num_ctx()``. Used by ``platform._reply_facts`` so
    ``OllamaAdapter.requested_num_ctx()`` can inspect raw pin / loaded / show
    facts without recursion."""
    n, src = _ct()._ladder_window_source(d, provider, model)
    learned = _ct().learned_window(d, provider, model)
    if learned and (not n or learned < n):
        return learned, "learned"
    return n, src


def _adapter_requested_num_ctx(
    d,
    provider: str,
    model: str,
    *,
    raw_window: "int | None" = None,
    raw_source: str = "",
) -> "int | None":
    """Return ``adapter.requested_num_ctx()`` when the resolved adapter exposes
    one (e.g. :class:`OllamaAdapter`), else ``None``. Re-entrancy guarded."""
    if getattr(_CTX_REQ_GUARD, "active", False):
        return None
    _CTX_REQ_GUARD.active = True
    try:
        prov = (provider or "").strip() or str(
            getattr(getattr(getattr(d, "platform", None), "config", None), "default_provider", "") or ""
        )
        mod = (model or "").strip() or str(
            getattr(getattr(getattr(d, "platform", None), "config", None), "default_model", "") or ""
        )
        providers = getattr(getattr(d, "platform", None), "providers", None)
        if providers is None or not prov:
            return None
        adapter = providers.get(prov, mod)
        fn = getattr(adapter, "requested_num_ctx", None)
        if not callable(fn):
            return None
        from ...providers.adapters.ollama import OllamaAdapter

        _rb = getattr(adapter, "_reply_budget", None)
        _rb_facts: dict[str, Any] = {}
        if _rb is not None and callable(getattr(_rb, "facts", None)):
            try:
                _got = _rb.facts(mod)
                if isinstance(_got, dict):
                    _rb_facts = _got
            except Exception:  # noqa: BLE001
                _rb_facts = {}
        if (
            isinstance(adapter, OllamaAdapter)
            and not _rb_facts
            and getattr(adapter, "_explicit_num_ctx", None) is None
        ):
            facts: dict[str, Any] = {}
            if raw_window is not None:
                facts["window"] = raw_window
            if raw_source:
                facts["window_source"] = raw_source
            fleet = getattr(getattr(d, "platform", None), "fleet", None)
            sampler = getattr(getattr(d, "platform", None), "fleet_sampler", None)
            if fleet is not None and mod:
                try:
                    from ...fleet.windows import probed_entry_details

                    details = probed_entry_details(fleet, sampler, prov, mod)
                    if details.get("loaded_ctx"):
                        facts["loaded_ctx"] = details["loaded_ctx"]
                    if details.get("max_model_len"):
                        facts["max_model_len"] = details["max_model_len"]
                    if details.get("vram_ratio") is not None or details.get("vram_spilled"):
                        facts["vram_spilled"] = bool(details.get("vram_spilled"))
                        facts["vram_ratio"] = details.get("vram_ratio")
                except Exception:  # noqa: BLE001
                    pass
            val = fn(facts=facts)
        else:
            val = fn()
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
        return None
    except Exception:  # noqa: BLE001
        return None
    finally:
        _CTX_REQ_GUARD.active = False


def _context_window_source(d, provider: str, model: str) -> "tuple[int | None, str]":
    """``(window, source)`` — the ladder below, then ONE more rung (v1.335.0):
    a window the provider ITSELF reported when it refused a request as too
    long (``"learned"``, see :func:`_overflow_refit`) wins whenever it is
    smaller than what the ladder believes, or the ladder knows nothing.

    v1.790.0 (F1): when the active adapter exposes ``requested_num_ctx()``
    (e.g. ``OllamaAdapter`` capping a cold model's ``/api/show`` 131k max down
    to the ``options.num_ctx = 32_768`` actually sent to Ollama), bound an
    unpinned/unmeasured window by ``req_ctx`` so planners never exceed the real
    request room (while honoring explicit pins, measured envelopes, loaded
    ``/api/ps`` rooms, and keeping unprobed ``None`` as ``None``)."""
    ct = _ct()
    n, src = ct._raw_context_window_source(d, provider, model)
    if n is not None and src not in ("pin", "measured"):
        req_ctx = ct._adapter_requested_num_ctx(
            d, provider, model, raw_window=n, raw_source=src,
        )
        if req_ctx is not None:
            if src == "learned":
                return min(n, req_ctx), src
            if req_ctx < n:
                return req_ctx, src
    return n, src


#: Safe concrete context floor for local providers whose window is neither
#: pinned, probed, nor declared by an Ollama adapter (prevents ``window=None``
#: from silently turning in-turn transcript fitting and ReplySummary into no-ops).
LOCAL_FALLBACK_WINDOW = 16_384


def _local_effective_window(d, provider: str, model: str) -> "int | None":
    """Resolved context window for budgeting / compaction.

    Cloud providers and ``mock`` keep ``_ct()._context_window(d, provider, model)``
    verbatim (so ``None`` stays ``None``). For local providers
    (:func:`is_local_provider`), resolves a concrete window so
    ``_fit_turn_transcript`` and ``ReplySummary`` never silently become no-ops,
    honors user pins and measured envelopes, and bounds cold Ollama models to
    ``adapter.requested_num_ctx()`` (never exceeding ``options.num_ctx`` even
    when cold ``/api/show`` advertises 131k). Never raises."""
    try:
        from ...providers.local import is_local_provider

        eff_prov = (provider or "").strip() or str(
            getattr(getattr(getattr(d, "platform", None), "config", None), "default_provider", "") or ""
        )
        if not is_local_provider(eff_prov):
            return _ct()._context_window(d, provider, model)
    except Exception:  # noqa: BLE001
        return _ct()._context_window(d, provider, model)
    ct = _ct()
    try:
        win, src = ct._raw_context_window_source(d, provider, model)
    except Exception:  # noqa: BLE001
        win, src = None, "default"
    if win and src in ("pin", "measured"):
        return win
    req_ctx = ct._adapter_requested_num_ctx(
        d, provider, model, raw_window=win, raw_source=src,
    )
    if req_ctx is not None:
        if src == "learned" and win:
            return min(win, req_ctx)
        return req_ctx
    if win:
        return win
    return ct.LOCAL_FALLBACK_WINDOW


def _live_room_over_load_pin(d, provider: str, model: str, key: str, n: int) -> "int | None":
    """The server's own reading of *model*'s room when the pin *key* = *n*
    is one the model library's Load wrote and the reading differs; else
    ``None``. A cached read (the sampler's last snapshot), never a request.
    Never raises."""
    if key != f"{provider}::{model}":
        return None
    try:
        from ...fleet.library import written_by_load

        if not written_by_load(d.platform.config, key, n):
            return None
        fleet = getattr(d.platform, "fleet", None)
        if fleet is None:
            return None
        from ...fleet.windows import probed_window

        live = probed_window(fleet, getattr(d.platform, "fleet_sampler", None), provider, model)
    except Exception:  # noqa: BLE001 — the pin answers as before
        return None
    if isinstance(live, int) and not isinstance(live, bool) and live > 0 and live != n:
        return int(live)
    return None


#: v1.420.0 (C3.5): Codex's context windows when its own catalog cannot be
#: read — COPIED FROM IT, not guessed. Codex writes its model catalog to
#: ``<CODEX_HOME or ~/.codex>/models_cache.json``; read on this PC on
#: 2026-10-31 (codex-cli 0.157.0), every model it lists (gpt-6-astra, -sol,
#: -luna; gpt-5.6-sol, -terra, -luna) states ``context_window`` 272000 and
#: ``effective_context_window_percent`` 95, i.e. 258,400 tokens Codex itself
#: lets a thread fill. Matched by id PREFIX (first match wins); an id no row
#: matches stays unknown (the planner's conservative default).
CODEX_WINDOW_TABLE: tuple[tuple[str, int], ...] = (
    ("gpt-6", 258_400),
    ("gpt-5.6", 258_400),
    ("gpt-5", 258_400),
    ("codex-", 258_400),
)
#: How long a reading of Codex's catalog is trusted before it is read again
#: (in the background — a turn never waits for the 300 KB file).
CODEX_CATALOG_TTL_S = 300.0
_CODEX_CATALOG: dict[str, Any] = {"at": 0.0, "rows": None, "busy": False}
_CODEX_CATALOG_LOCK = _threading.Lock()


def _codex_home() -> Path:
    # v1.424.0: ONE rule for where Codex keeps its files (codex_models).
    from ...providers.codex_models import codex_home

    return codex_home()


def refresh_codex_windows() -> "dict[str, int] | None":
    """Read Codex's own model catalog (``models_cache.json``) READ-ONLY and
    keep ``{model id: effective window}`` (``context_window`` x
    ``effective_context_window_percent``). BLOCKING (a ~300 KB file): called
    on a background thread by :func:`codex_context_window`, or directly by a
    test. Never raises; None when the file is missing or unreadable.

    v1.424.0 (D2): the file is parsed by ``providers.codex_models`` — the ONE
    reader the model menus and Build › Code's Codex list read too — and this
    one reading also refreshes theirs."""
    ct = _ct()
    rows: "dict[str, int] | None" = None
    try:
        from ...providers import codex_models as _codex_models

        data = _codex_models.read_catalog(ct._codex_home())
        if data is not None:
            rows = {}
            for m in data["models"]:
                win = m.get("window")
                if not isinstance(win, int) or win <= 0:
                    continue
                if m.get("listed"):
                    rows[m["id"]] = win
                else:
                    rows.setdefault("\x00hidden:" + m["id"], win)
    except Exception:  # noqa: BLE001 — an unreadable catalog is "use the table"
        log.debug("reading Codex's model catalog failed", exc_info=True)
        rows = None
    with _CODEX_CATALOG_LOCK:
        ct._CODEX_CATALOG.update({"at": ct._time.monotonic(), "rows": rows, "busy": False})
    return rows


def codex_context_window(model: str) -> "int | None":
    """The window (tokens) a Codex turn on ``model`` plans against: Codex's own
    catalog when it has been read, else :data:`CODEX_WINDOW_TABLE`. A
    placeholder pick ("", "default", "subscription", "auto" — Codex's own
    default model) answers only when every model the catalog lists agrees.
    Never blocks: a stale reading is refreshed on a background thread and the
    last one (or the table) answers meanwhile. Never raises."""
    try:
        ct = _ct()
        with _CODEX_CATALOG_LOCK:
            stale = ct._time.monotonic() - float(ct._CODEX_CATALOG["at"] or 0.0) > ct.CODEX_CATALOG_TTL_S
            start = (stale or not ct._CODEX_CATALOG["at"]) and not ct._CODEX_CATALOG["busy"]
            if start:
                ct._CODEX_CATALOG["busy"] = True
            rows = ct._CODEX_CATALOG["rows"]
        if start:
            _threading.Thread(target=ct.refresh_codex_windows, name="codex-windows", daemon=True).start()
        name = str(model or "").strip()
        if rows:
            hit = rows.get(name) or rows.get("\x00hidden:" + name)
            if hit:
                return int(hit)
            listed = {v for k, v in rows.items() if not k.startswith("\x00")}
            if name.lower() in ("", "default", "subscription", "auto"):
                return int(next(iter(listed))) if len(listed) == 1 else None
        if name.lower() in ("", "default", "subscription", "auto"):
            wins = {w for _p, w in ct.CODEX_WINDOW_TABLE}
            return int(next(iter(wins))) if len(wins) == 1 else None
        low = name.lower()
        for prefix, win in ct.CODEX_WINDOW_TABLE:
            if low.startswith(prefix):
                return int(win)
    except Exception:  # noqa: BLE001 — unknown window, conservative budgets
        log.debug("the Codex window lookup failed", exc_info=True)
    return None

