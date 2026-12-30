"""Google Gemini adapter (§5 API-provider class).

Talks to the Generative Language API (``v1beta/models/{model}:generateContent``)
over raw ``httpx`` — no ``google-generativeai`` SDK dependency. The credential is
resolved lazily at call time from an explicit ``api_key`` or a ``credential()``
callable, and the async HTTP client is injectable so tests stay offline.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from collections.abc import AsyncIterator
from typing import Any, Callable

from .base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ProviderRefusal,
    TRANSIENT_STATUS,
    ToolCall,
    provider_error_from_response,
    scrub_sent_credentials,
)
from ..reasoning import budget_tokens

_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
#: C19-B12 (P1): Strict Gemini model-ID regex to block URL path/query/fragment injection.
_GOOGLE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _validated_google_model(raw_model: Any) -> str:
    """Normalize (strip optional single ``models/`` prefix) and validate a
    Gemini model identifier against URL path/query/fragment injection (C19-B12)."""
    m = str(raw_model or "").strip()
    if m.startswith("models/"):
        m = m[len("models/"):]
    if not m or ".." in m or not _GOOGLE_MODEL_ID_RE.match(m):
        raise ProviderError(
            "google: invalid model identifier",
            status_code=400,
            transient=False,
        )
    return m

#: ``candidates[].finishReason`` values that mean the model produced NO answer
#: because the request/response was REFUSED or filtered — not a completion.
#: ``STOP`` and ``MAX_TOKENS`` are normal endings and deliberately absent.
_REFUSAL_FINISH_REASONS: frozenset[str] = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "MALFORMED_FUNCTION_CALL",
        "UNEXPECTED_TOOL_CALL",
        "LANGUAGE",
        "OTHER",
    }
)

#: Abnormal non-safety finish reasons where Gemini aborted mid-generation
#: (malformed/unexpected tool call, copyright recitation, unsupported language,
#: or unspecified stop) — must raise a typed ProviderError even when partial
#: preamble text was emitted before the abort (C12-B13).
_ABNORMAL_FINISH_REASONS: frozenset[str] = frozenset(
    {
        "MALFORMED_FUNCTION_CALL",
        "UNEXPECTED_TOOL_CALL",
        "RECITATION",
        "LANGUAGE",
        "OTHER",
    }
)
#: Model-generation glitches that may succeed on a retry.
_RETRIABLE_ABNORMAL_FINISH_REASONS: frozenset[str] = frozenset(
    {
        "MALFORMED_FUNCTION_CALL",
        "UNEXPECTED_TOOL_CALL",
    }
)


#: v1.378.0: the ``promptFeedback.blockReason`` values that are Google's
#: SAFETY CHECK declining the prompt — the whole conversation as sent, so a
#: new message in it is blocked too (``whole_conversation``).
_SAFETY_BLOCK_REASONS: frozenset[str] = frozenset(
    {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "IMAGE_SAFETY"}
)
#: …and the candidate ``finishReason`` values that are the safety check
#: stopping THIS answer (it may answer the next message). RECITATION,
#: LANGUAGE, MALFORMED_FUNCTION_CALL and OTHER are not a safety refusal: they
#: keep the plain "no usable content" error.
_SAFETY_FINISH_REASONS: frozenset[str] = frozenset(
    {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}
)


def _safety_refusal(why: str, *, whole: bool, partial: bool = False) -> ProviderRefusal:
    """The typed refusal for a Gemini safety block (v1.378.0). No category:
    Google's block reason names the filter, not a topic — never guessed."""
    err = ProviderRefusal(
        f"google returned no usable content ({why})" if not partial
        else f"google's safety check stopped the answer ({why})",
        partial=partial,
        whole_conversation=whole,
    )
    err.blocked = True  # type: ignore[attr-defined] — never re-spent on the non-streaming path
    return err


def _thinking_config(body: dict[str, Any], reasoning: str) -> None:
    """Gemini's spelling of the reasoning level (v1.263.0): a thinking budget
    under ``generationConfig``. ``""`` adds nothing — byte-identical body."""
    budget = budget_tokens(reasoning)
    if not budget:
        return
    cfg = body.setdefault("generationConfig", {})
    # v1.323.0: `includeThoughts` is deliberately NOT sent — the v1.263.0 pin
    # (tests/test_reasoning_level_v1263.py) holds this object byte-for-byte.
    # A part that nevertheless comes back flagged `thought: true` is routed to
    # thinking, never to the answer (`_is_thought`).
    cfg["thinkingConfig"] = {"thinkingBudget": budget}


def _is_thought(part: Any) -> bool:
    """A Gemini part that is the model's THOUGHT, not its answer (v1.323.0)."""
    return isinstance(part, dict) and part.get("thought") is True


#: The ``raw_blocks`` entry this adapter writes for a model turn that asked
#: for tools and carried a thought signature (v1.355.0): Gemini's OWN parts,
#: verbatim, plus the projection (text + calls) they were written for.
#: Gemini 3 answers 400 when a ``functionCall`` of the current turn comes back
#: without the ``thoughtSignature`` it was sent with (Vertex AI "Thought
#: signatures", read 2026-10-19: "If a required thought signature is not
#: returned when using Gemini 3 models, the model will return a 400 error";
#: the Gemini API thinking guide: "You MUST always resend all thought blocks
#: exactly as they were received"), and the rebuilt turn dropped it -- so
#: every tool loop failed at its second request. Same shape as the claude-cli
#: carrier: replayed verbatim ONLY while the turn's current text + calls still
#: equal the projection, so a signature never rides content it did not sign.
#: Other adapters never replay it (anthropic.py's ``_own_blocks``).
GEMINI_CARRIER = "gemini_native"

#: Google's documented value for a ``functionCall`` part the API did not
#: write -- "transferring history from a model that does not include thought
#: signatures" (Vertex AI "Thought signatures", read 2026-10-19; "a last
#: resort"). Put on the FIRST call of a REBUILT model turn (parallel calls:
#: "only the first functionCall part will contain the thought_signature")
#: for a Gemini 3+ model only: another provider's turn after a failover, a
#: resumed run, an edited turn.
SKIP_SIGNATURE = "skip_thought_signature_validator"

_GEMINI_MAJOR = re.compile(r"gemini-(\d+)")


def _signs_function_calls(model: str) -> bool:
    """True for a Gemini 3+ model id (the family that validates signatures)."""
    m = _GEMINI_MAJOR.search((model or "").lower())
    return bool(m) and int(m.group(1)) >= 3


def _signature(part: Any) -> str | None:
    """The thought signature a part carries (REST spells it
    ``thoughtSignature``; one Google example writes ``thought_signature``)."""
    if not isinstance(part, dict):
        return None
    sig = part.get("thoughtSignature") or part.get("thought_signature")
    return sig if isinstance(sig, str) and sig else None


def _projection(text: str, calls: list[ToolCall]) -> str:
    """What a model turn says, canonical: its text and its calls in order."""
    return json.dumps(
        {
            "content": (text or "").strip(),
            "tool_calls": [{"name": c.name, "args": c.arguments} for c in calls],
        },
        sort_keys=True,
        default=str,
    )


def _carrier(parts: list[dict[str, Any]], text: str, calls: list[ToolCall]) -> list[dict[str, Any]]:
    """The ``raw_blocks`` for a response: ONE carrier when it asked for tools
    and a part carries a signature, else ``[]`` (nothing to keep)."""
    if not calls or not any(_signature(p) for p in parts):
        return []
    return [
        {
            "type": GEMINI_CARRIER,
            "version": 1,
            "parts": copy.deepcopy(parts),
            "projection": _projection(text, calls),
        }
    ]


def _replayable(message: LLMMessage) -> list[dict[str, Any]] | None:
    """The native parts to replay for a model turn, or None to rebuild:
    exactly one carrier, version 1, whose projection still equals the turn."""
    found = [
        b for b in (getattr(message, "raw_blocks", None) or [])
        if isinstance(b, dict) and b.get("type") == GEMINI_CARRIER
    ]
    if len(found) != 1:
        return None
    entry = found[0]
    parts = entry.get("parts")
    if entry.get("version") != 1 or not isinstance(parts, list) or not parts:
        return None
    if not all(isinstance(p, dict) for p in parts):
        return None
    if entry.get("projection") != _projection(message.content, message.tool_calls):
        return None
    return copy.deepcopy(parts)


def _fold_stream_part(raw: list[dict[str, Any]], part: dict[str, Any]) -> None:
    """Add one STREAMED part to the turn's native parts: a ``functionCall``
    part is kept whole (signature and all); text deltas join the text part
    they continue (a thought and the answer kept apart), and a signature that
    arrives on any of them -- or alone on an empty part -- stays on it."""
    if part.get("functionCall"):
        raw.append(copy.deepcopy(part))
        return
    text = part.get("text")
    text = text if isinstance(text, str) else ""
    sig = _signature(part)
    if not text and not sig:
        return
    thought = _is_thought(part)
    last = raw[-1] if raw else None
    if last is None or "functionCall" in last or bool(last.get("thought")) != thought:
        last = {"text": ""}
        if thought:
            last["thought"] = True
        raw.append(last)
    last["text"] = str(last.get("text") or "") + text
    if sig:
        last["thoughtSignature"] = sig


def _finish(finish_reason: Any, has_calls: bool) -> str:
    """The provider-neutral finish reason (v1.323.0): a function call is
    ``tool_use`` (MAX_TOKENS included — a call is a complete answer), a
    ``MAX_TOKENS`` stop with no call is ``max_tokens``, everything else
    ``stop``."""
    if has_calls:
        return "tool_use"
    if str(finish_reason or "").upper() == "MAX_TOKENS":
        return "max_tokens"
    return "stop"


class GoogleAdapter(LLMAdapter):
    provider = "google"

    def __init__(
        self,
        model: str = "gemini-1.5-flash",
        *,
        api_key: str | None = None,
        credential: Callable[[], str | None] | None = None,
        http: Any = None,
        oauth: bool = False,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._credential = credential
        self._http = http
        #: True when the credential is an OAuth access token (sent as a Bearer
        #: token); False for a true ``api_key`` connection (sent as x-goog-api-key).
        self._oauth = oauth

    # -- credential / transport --------------------------------------------
    def _resolve_key(self) -> str:
        key = self._api_key or (self._credential() if self._credential else None)
        if not key:
            raise RuntimeError(
                "GoogleAdapter: no API key (set api_key= or wire a credential())"
            )
        return key

    def _client(self) -> Any:
        return self._loop_http_client(timeout=60.0, follow_redirects=False)

    def _url(self) -> str:
        return f"{_BASE}/{_validated_google_model(self.model)}:generateContent"

    # -- request shaping ----------------------------------------------------
    @staticmethod
    def _to_contents(messages: list[LLMMessage], model: str = "") -> list[dict[str, Any]]:
        """The ``contents`` of a request. ``model`` (v1.355.0) decides whether a
        REBUILT tool-calling turn needs Google's skip placeholder (Gemini 3+)."""
        contents: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "tool":
                fr_part = {
                    "functionResponse": {
                        "name": m.name or "",
                        "response": {"result": m.content},
                    }
                }
                if (
                    contents
                    and contents[-1].get("role") == "user"
                    and isinstance(contents[-1].get("parts"), list)
                    and contents[-1]["parts"]
                    and all(
                        isinstance(p, dict) and "functionResponse" in p
                        for p in contents[-1]["parts"]
                    )
                ):
                    contents[-1]["parts"].append(fr_part)
                else:
                    contents.append({"role": "user", "parts": [fr_part]})
            elif m.role == "assistant" and m.tool_calls:
                # v1.355.0: the model's own parts, signatures included, when
                # the turn is still what it wrote (see GEMINI_CARRIER).
                native = _replayable(m)
                if native is not None:
                    contents.append({"role": "model", "parts": native})
                    continue
                parts: list[dict[str, Any]] = []
                if m.content:
                    parts.append({"text": m.content})
                for i, tc in enumerate(m.tool_calls):
                    call: dict[str, Any] = {
                        "functionCall": {"name": tc.name, "args": tc.arguments}
                    }
                    if i == 0 and _signs_function_calls(model):
                        call["thoughtSignature"] = SKIP_SIGNATURE
                    parts.append(call)
                contents.append({"role": "model", "parts": parts})
            else:
                role = "model" if m.role == "assistant" else "user"
                parts = [{"text": m.content}]
                if m.role == "user" and m.images:
                    # Multimodal user turn: append an inline_data part per image
                    # alongside the text part.
                    for img in m.images:
                        if not (isinstance(img, dict) and img.get("media_type") and img.get("data_b64")):
                            continue
                        parts.append(
                            {
                                "inline_data": {
                                    "mime_type": img["media_type"],
                                    "data": img["data_b64"],
                                }
                            }
                        )
                contents.append({"role": role, "parts": parts})
        return contents

    @staticmethod
    def _sanitize_gemini_schema(schema: Any) -> Any:
        """Ensure array properties carry a Gemini-compatible ``items`` schema
        (missing ``items`` or untyped ``anyOf`` inside ``items`` is rejected
        with HTTP 400 by Gemini's function_declarations validator, M2)."""
        if not isinstance(schema, dict):
            return schema
        changed = False
        out: dict[str, Any] = dict(schema)
        if out.get("type") == "array":
            raw_items = out.get("items")
            if not isinstance(raw_items, dict) or not raw_items:
                out["items"] = {"type": "string"}
                changed = True
            elif "anyOf" in raw_items and "type" not in raw_items:
                fallback_item: dict[str, Any] = {"type": "string"}
                if isinstance(raw_items.get("description"), str) and raw_items["description"]:
                    fallback_item["description"] = raw_items["description"]
                out["items"] = fallback_item
                changed = True
            else:
                sanitized_items = GoogleAdapter._sanitize_gemini_schema(raw_items)
                if sanitized_items is not raw_items:
                    out["items"] = sanitized_items
                    changed = True
        elif isinstance(out.get("items"), dict):
            sanitized_items = GoogleAdapter._sanitize_gemini_schema(out["items"])
            if sanitized_items is not out["items"]:
                out["items"] = sanitized_items
                changed = True
        props = out.get("properties")
        if isinstance(props, dict):
            new_props: dict[str, Any] = {}
            props_changed = False
            for k, v in props.items():
                nv = GoogleAdapter._sanitize_gemini_schema(v)
                new_props[k] = nv
                if nv is not v:
                    props_changed = True
            if props_changed:
                out["properties"] = new_props
                changed = True
        return out if changed else schema

    @staticmethod
    def _to_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "function_declarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": GoogleAdapter._sanitize_gemini_schema(
                            t.get("input_schema", {})
                        ),
                    }
                    for t in tools
                ]
            }
        ]

    # -- response parsing ---------------------------------------------------
    @staticmethod
    def _no_content_error(
        candidates: list[dict[str, Any]] | None,
        feedback: dict[str, Any] | None,
    ) -> ProviderError | None:
        """Typed error for a 200 body that carries NO usable candidate.

        Gemini answers HTTP 200 when it REFUSES: ``promptFeedback.blockReason``
        with ``candidates`` absent, or a candidate whose ``finishReason`` is
        SAFETY/RECITATION/... and whose ``content.parts`` is empty. Parsing that
        into ``text=""``/``finish_reason="stop"`` hands back a blank reply that
        reads as SUCCESS — the router records health, chat renders an empty
        bubble, and an agent step ends as if the model chose to say nothing,
        while the reason sat in the body and was discarded. Both the complete
        and the stream path raise this instead (lock-step).

        It is PERMANENT (``transient=False``, ``status_code=200`` so the
        router's status check can never read it as retryable): a content block
        is deterministic, so retry/failover would only replay it. Returns
        ``None`` when nothing in the body explains the emptiness — the caller
        then keeps the old blank-response behaviour rather than inventing a
        reason.
        """
        fb = feedback if isinstance(feedback, dict) else {}
        cands = (
            [c for c in candidates if isinstance(c, dict)]
            if isinstance(candidates, list)
            else []
        )
        block = str(fb.get("blockReason") or "").strip()
        finish = str((cands[0] if cands else {}).get("finishReason") or "").strip()
        # A real block is deterministic; a merely empty body may be transport
        # noise, and the stream path still degrades to non-streaming for it.
        blocked = True
        if block:
            why = f"blockReason={block}"
            note = str(fb.get("blockReasonMessage") or "").strip()
            if note:
                why = f"{why}: {note[:200]}"
            if block.upper() in _SAFETY_BLOCK_REASONS:
                # v1.378.0: the safety check declined the prompt itself.
                return _safety_refusal(why, whole=True)
        elif finish.upper() in _SAFETY_FINISH_REASONS:
            return _safety_refusal(f"finishReason={finish}", whole=False)
        elif finish.upper() in _REFUSAL_FINISH_REASONS:
            retriable = finish.upper() in _RETRIABLE_ABNORMAL_FINISH_REASONS
            err = ProviderError(
                f"google returned no usable content (finishReason={finish})",
                status_code=200,
                transient=retriable,
            )
            err.blocked = True
            return err
        elif not cands:
            why = "the response carried no candidates"
            blocked = False
        else:
            return None
        err = ProviderError(
            f"google returned no usable content ({why})",
            status_code=200,
            transient=False,
        )
        err.blocked = blocked
        return err

    @staticmethod
    def _abnormal_finish_error(
        finish_reason: Any, *, partial: bool = False
    ) -> ProviderError | None:
        """Typed error for abnormal non-safety Gemini ``finishReason`` values
        even when partial text was emitted before the abort (C12-B13)."""
        reason = str(finish_reason or "").strip()
        upper = reason.upper()
        if upper not in _ABNORMAL_FINISH_REASONS:
            return None
        retriable = upper in _RETRIABLE_ABNORMAL_FINISH_REASONS
        prefix = (
            "google stopped mid-response"
            if partial
            else "google returned no usable content"
        )
        err = ProviderError(
            f"{prefix} (finishReason={reason})",
            status_code=200,
            transient=retriable,
        )
        err.blocked = True  # type: ignore[attr-defined] — never silently degrade to complete()
        return err

    @staticmethod
    def _usage_from_meta(meta: Any) -> dict[str, int]:
        """Extract canonical ``LLMResponse.usage`` from Gemini ``usageMetadata``.

        Gemini's ``promptTokenCount`` already includes ``cachedContentTokenCount``;
        emit ``cache_read_input_tokens`` ONLY when clamped value is ``> 0``.
        """
        def _pos_int(v: Any) -> int:
            if isinstance(v, bool) or v is None:
                return 0
            try:
                return max(0, int(v))
            except (TypeError, ValueError):
                return 0

        m = meta if isinstance(meta, dict) else {}
        in_tok = _pos_int(m.get("promptTokenCount"))
        out_tok = _pos_int(m.get("candidatesTokenCount"))
        out: dict[str, int] = {"input_tokens": in_tok, "output_tokens": out_tok}
        raw_cached = _pos_int(m.get("cachedContentTokenCount"))
        clamped = min(raw_cached, in_tok)
        if clamped > 0:
            out["cache_read_input_tokens"] = clamped
        return out

    @staticmethod
    def _parse(data: dict[str, Any]) -> LLMResponse:
        if not isinstance(data, dict):
            data = {}
        raw_cands = data.get("candidates")
        candidates = (
            [c for c in raw_cands if isinstance(c, dict)]
            if isinstance(raw_cands, list)
            else []
        )
        candidate = candidates[0] if candidates else {}
        content_obj = candidate.get("content")
        raw_parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
        parts = [p for p in raw_parts if isinstance(p, dict)] if isinstance(raw_parts, list) else []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for part in parts:
            if _is_thought(part):
                # v1.323.0: a thought is display-only — never the answer.
                if isinstance(part.get("text"), str) and part["text"]:
                    thinking_parts.append(part["text"])
                continue
            if "text" in part and isinstance(part["text"], str):
                text_parts.append(part["text"])
            fc = part.get("functionCall")
            if isinstance(fc, dict):
                name = str(fc.get("name") or "")
                fc_args = fc.get("args")
                tool_calls.append(
                    ToolCall(
                        id=f"{name}_{len(tool_calls)}",
                        name=name,
                        arguments=dict(fc_args) if isinstance(fc_args, dict) else {},
                    )
                )
        text = "".join(text_parts)
        raw_parts = [p for p in parts if isinstance(p, dict)]
        if not text and not tool_calls:
            # No usable candidate: refuse honestly instead of returning a blank
            # reply that every layer above reads as a successful answer.
            err = GoogleAdapter._no_content_error(candidates, data.get("promptFeedback"))
            if err is not None:
                raise err
        elif str(candidate.get("finishReason") or "").upper() in _SAFETY_FINISH_REASONS:
            # v1.378.0: the safety check stopped the answer after it began —
            # the text written first is kept (`partial`), the rest declined.
            # MIRROR NOTE (lock-step): _stream_sse.
            raise _safety_refusal(
                f"finishReason={candidate.get('finishReason')}", whole=False, partial=bool(text),
            )
        else:
            abn = GoogleAdapter._abnormal_finish_error(
                candidate.get("finishReason"), partial=bool(text)
            )
            if abn is not None:
                raise abn
        finish = _finish(candidate.get("finishReason"), bool(tool_calls))
        usage_dict = GoogleAdapter._usage_from_meta(data.get("usageMetadata"))
        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage_dict,
            thinking="".join(thinking_parts),
            # v1.355.0: the parts verbatim, so the next round of a tool loop
            # sends each thought signature back (both chat lanes and the
            # agent runtime copy raw_blocks onto the assistant turn).
            raw_blocks=_carrier(raw_parts, text, tool_calls),
        )

    # -- the interface ------------------------------------------------------
    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted so callers can pass them
        # uniformly across adapters; IGNORED — not wired into the Gemini wire
        # format this wave (openai-compat family only).
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        # Resolve the credential off the event loop: an OAuth credential() may do
        # a blocking (up to 30s) httpx refresh, which must not stall the loop.
        key = await asyncio.to_thread(self._resolve_key)
        body: dict[str, Any] = {"contents": self._to_contents(messages, self.model)}
        if system:
            body["system_instruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = self._to_tools(tools)
        _thinking_config(body, reasoning)
        if self._oauth:
            # An OAuth access token authorizes via the standard Bearer header;
            # sent as x-goog-api-key it is rejected (401) and we silently mock.
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            }
        else:
            headers = {
                "x-goog-api-key": key,
                "Content-Type": "application/json",
            }
        resp = await self._client().post(self._url(), headers=headers, json=body)
        # Fail loudly on an HTTP error so the router falls back / surfaces it,
        # rather than parsing the error body into a blank successful reply.
        status = getattr(resp, "status_code", 200)
        if status >= 400:
            detail = ""
            try:
                err = resp.json().get("error")
                detail = str((err or {}).get("message") if isinstance(err, dict) else err)[:300]
            except Exception:
                detail = (getattr(resp, "text", "") or "")[:300]
            # Typed error (status + Retry-After) so the router classifies
            # transient (429/5xx) vs permanent (4xx) by status, not by string.
            raise provider_error_from_response("google", resp, detail)
        try:
            payload = resp.json()
        except ValueError as exc:
            from ...detections.redact import mask as redact_mask

            raw_snippet = (getattr(resp, "text", "") or "").strip().replace("\n", " ")[:200]
            snippet = redact_mask(scrub_sent_credentials(raw_snippet, resp))
            raise ProviderError(
                f"google: non-JSON HTTP {status} response"
                + (f": {snippet}" if snippet else ""),
                status_code=502,
                transient=True,
            ) from exc
        return self._parse(payload)

    # -- streaming (FX-01) --------------------------------------------------
    def _stream_url(self) -> str:
        # SSE variant of generateContent: incremental GenerateContentResponse
        # chunks, one per ``data:`` line, terminated by the stream closing.
        return f"{_BASE}/{_validated_google_model(self.model)}:streamGenerateContent?alt=sse"

    async def stream(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted-ignored, as in complete().
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """Real token stream via ``:streamGenerateContent?alt=sse`` (FX-01).

        Yields ``{"type":"text","text": <delta>}`` for each incremental
        ``candidates[].content.parts[].text`` as it arrives; ``functionCall``
        parts (which Gemini emits whole) are held, and the trailing
        ``usageMetadata`` becomes the final usage. The closing
        ``{"type":"final","response": LLMResponse}`` is assembled to equal what
        :meth:`complete` returns.

        On ANY failure BEFORE the first frame — including the injected offline
        transport having no streaming surface — we degrade to the base
        (non-streaming) stream, so a hiccup honestly falls back to a single-shot
        completion instead of fabricating output. A failure MID-stream re-raises
        honestly rather than re-running and double-emitting the answer. The ONE
        exception to the degrade is a CONTENT BLOCK (``err.blocked``): a safety
        refusal is deterministic, so re-running it non-streaming would only
        spend a second call to be refused again — it re-raises immediately.
        """
        started = False
        try:
            async for frame in self._stream_sse(
                system=system, messages=messages, tools=tools, reasoning=reasoning
            ):
                started = True
                yield frame
            return
        except Exception as exc:  # noqa: BLE001 — degrade only for stub transports or empty 200 SSE
            # Never double rate-limit pressure or turn 60s timeouts into 120s
            # hangs by retrying real HTTP/provider/transport errors through
            # complete(); re-raise them honestly to the router's retry logic.
            is_stub = isinstance(exc, (AttributeError, NotImplementedError))
            is_empty_sse = (
                isinstance(exc, ProviderError)
                and exc.status_code == 200
                and getattr(exc, "blocked", True) is False
            )
            if started or not (is_stub or is_empty_sse):
                raise
        async for frame in super().stream(
            system=system, messages=messages, tools=tools,
            **({"reasoning": reasoning} if reasoning else {}),
        ):
            yield frame

    async def _stream_sse(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        reasoning: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        key = await asyncio.to_thread(self._resolve_key)
        body: dict[str, Any] = {"contents": self._to_contents(messages, self.model)}
        if system:
            body["system_instruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = self._to_tools(tools)
        _thinking_config(body, reasoning)
        if self._oauth:
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            }
        else:
            headers = {
                "x-goog-api-key": key,
                "Content-Type": "application/json",
            }

        text_parts: list[str] = []
        thinking_parts: list[str] = []
        #: v1.355.0: the turn's native parts as they stream (see _fold_stream_part).
        raw_parts: list[dict[str, Any]] = []
        last_finish: Any = None
        tool_calls: list[ToolCall] = []
        usage_dict = {"input_tokens": 0, "output_tokens": 0}
        # Kept so a stream that produced nothing can say WHY (mirrors _parse).
        last_candidates: list[dict[str, Any]] = []
        prompt_feedback: dict[str, Any] = {}

        async with self._client().stream(
            "POST", self._stream_url(), headers=headers, json=body
        ) as resp:
            status = getattr(resp, "status_code", 200)
            if status >= 400:
                # Drain a bounded prefix of the streamed error body (C22-B13)
                # so .json()/.text is populated without OOM risk, then raise a
                # typed error (caught above -> non-streaming fallback).
                from .openai import _read_bounded_error_body

                raw_err = b""
                try:
                    raw_err = await _read_bounded_error_body(resp)
                except Exception:  # noqa: BLE001
                    pass
                detail = ""
                try:
                    err = resp.json().get("error")
                    detail = str(
                        (err or {}).get("message") if isinstance(err, dict) else err
                    )[:300]
                except Exception:  # noqa: BLE001
                    text_val = getattr(resp, "text", "") or ""
                    if not text_val and raw_err:
                        text_val = raw_err.decode("utf-8", errors="replace")
                    detail = text_val[:300]
                raise provider_error_from_response("google", resp, detail)

            async for line in resp.aiter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[len("data:") :].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                err = chunk.get("error")
                if err is not None:
                    # C16-B12 (P1): Honor structured in-stream Gemini errors
                    # over HTTP 200 SSE instead of dropping them and triggering
                    # a duplicate non-streaming complete() retry, and scrub any
                    # echoed API key / OAuth Bearer token before surfacing.
                    if isinstance(err, dict):
                        raw_code = err.get("code")
                        parsed_code: int | None = None
                        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
                            parsed_code = raw_code
                        elif isinstance(raw_code, str) and raw_code.strip().isdigit():
                            parsed_code = int(raw_code.strip())
                        code = (
                            parsed_code
                            if (parsed_code is not None and 400 <= parsed_code <= 599)
                            else 500
                        )
                        raw_msg = str(
                            err.get("message") or err.get("status") or "stream error"
                        ).strip()
                    else:
                        code = 500
                        raw_msg = str(err).strip() or "stream error"
                    cleaned = scrub_sent_credentials(raw_msg, resp)
                    if key and len(key) >= 4:
                        cleaned = cleaned.replace(key, "[key hidden]")
                    msg = cleaned[:300]
                    raise ProviderError(
                        f"google stream error {code}: {msg}",
                        status_code=code,
                        transient=code in TRANSIENT_STATUS,
                    )
                raw_candidates = chunk.get("candidates")
                candidates = raw_candidates if isinstance(raw_candidates, list) else []
                dict_candidates = [c for c in candidates if isinstance(c, dict)]
                if dict_candidates:
                    last_candidates = dict_candidates
                fb = chunk.get("promptFeedback")
                if isinstance(fb, dict) and fb.get("blockReason"):
                    prompt_feedback = fb
                candidate = dict_candidates[0] if dict_candidates else {}
                if candidate.get("finishReason"):
                    last_finish = candidate.get("finishReason")
                content_obj = candidate.get("content")
                parts_obj = content_obj.get("parts") if isinstance(content_obj, dict) else None
                for part in (parts_obj if isinstance(parts_obj, list) else []):
                    if not isinstance(part, dict):
                        continue
                    _fold_stream_part(raw_parts, part)
                    text = part.get("text")
                    if _is_thought(part):
                        # v1.323.0: a thought streams as `thinking` — never
                        # answer text, never in the final reply.
                        if isinstance(text, str) and text:
                            thinking_parts.append(text)
                            yield {"type": "thinking", "text": text}
                        continue
                    if isinstance(text, str) and text:
                        text_parts.append(text)
                        yield {"type": "text", "text": text}
                    fc = part.get("functionCall")
                    if isinstance(fc, dict):
                        name = str(fc.get("name") or "")
                        fc_args = fc.get("args")
                        tool_calls.append(
                            ToolCall(
                                id=f"{name}_{len(tool_calls)}",
                                name=name,
                                arguments=dict(fc_args) if isinstance(fc_args, dict) else {},
                            )
                        )
                meta = chunk.get("usageMetadata")
                if meta:  # cumulative — the last chunk carries the final totals
                    usage_dict = self._usage_from_meta(meta)

        text = "".join(text_parts)
        if not text and not tool_calls:
            # Same refusal as _parse: a blocked stream emits no text frames, and
            # a final frame of text="" finish_reason="stop" is a blank reply
            # presented as success.
            err = self._no_content_error(last_candidates, prompt_feedback)
            if err is not None:
                raise err
        elif str(last_finish or "").upper() in _SAFETY_FINISH_REASONS:
            # v1.378.0: the safety check stopped the answer mid-stream — the
            # streamed text stays on the user's screen. MIRROR NOTE
            # (lock-step): _parse.
            raise _safety_refusal(
                f"finishReason={last_finish}", whole=False, partial=bool(text),
            )
        else:
            abn = self._abnormal_finish_error(last_finish, partial=bool(text))
            if abn is not None:
                raise abn
        if last_finish is None:
            import httpx

            raise httpx.RemoteProtocolError(
                f"{self.provider}: stream ended before the server reported a finish reason"
            )

        yield {
            "type": "final",
            "response": LLMResponse(
                text=text,
                tool_calls=tool_calls,
                finish_reason=_finish(last_finish, bool(tool_calls)),
                usage=usage_dict,
                thinking="".join(thinking_parts),
                raw_blocks=_carrier(raw_parts, text, tool_calls),
            ),
        }
