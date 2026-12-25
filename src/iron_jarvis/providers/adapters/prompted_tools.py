"""Prompted tool-calling scaffold for text-only completers (§6, v1.131.0).

A local model (fleet/custom endpoint, subscription CLI) that cannot emit native
``tool_calls`` declares ``tool_use: False`` and was therefore barred from every
agentic run by the router's capability routing. :class:`PromptedToolsAdapter`
wraps ANY inner :class:`LLMAdapter` and closes that gap in-band:

* tools are rendered into the system prompt with a STRICT output contract
  (one fenced ``tool_call`` JSON block per turn, plain text to answer);
* the inner reply is parsed back into a structured :class:`ToolCall`;
* a malformed-but-tool-intent reply gets up to two REPAIR rounds — the raw
  reply plus the precise validation error are appended and the inner model is
  re-asked. Repairs exhausted → the raw text is returned as a plain answer.
  The wrapper never fabricates a call and never invents an answer, so the
  honest-failure contract (CLAUDE.md) holds: everything the caller sees came
  from the real inner model.

The wrapper reports the inner's capabilities with ``tool_use: True`` and
``tool_use_mode: "prompted"`` so callers can tell scaffolded tool use from
native. Streaming stays the base default (complete + one chunk): stream-parsing
a fence mid-flight would leak half a tool call as user-visible text.
"""

from __future__ import annotations

import inspect
import json
import re
import uuid
from typing import Any, Iterable

from ...core.jsonish import loads_object, unwrap_arguments
from ..local import is_local_provider
from .base import LLMAdapter, LLMMessage, LLMResponse, ProviderError, ToolCall

#: Above this many tools the rendered section switches from full JSON Schema
#: blocks to compact typed parameter signatures (e.g.
#: ``- edit_file(path: str, old?: str, new: str) — ...``) so a small local
#: model keeps every parameter name and required flag without drowning in
#: verbose schema boilerplate.
COMPACT_THRESHOLD = 24

#: Per-tool clip bounds — keep the rendered section prompt-sized.
_DESC_CLIP = 300
_SCHEMA_CLIP = 600
_COMPACT_SIG_CLIP = 260
_COMPACT_MAX_PARAMS = 16

_SHORT_TYPES: dict[str, str] = {
    "string": "str",
    "integer": "int",
    "number": "num",
    "boolean": "bool",
    "array": "list",
    "object": "obj",
}

#: Malformed replies get at most this many repair rounds before the wrapper
#: degrades to returning the raw text as a plain answer.
MAX_REPAIRS = 2

#: The fence OPENING only (case-insensitive, tolerant of ``` tool_call`` /
#: ``Tool_Call`` variants small models emit). The payload is NOT captured by
#: regex: a non-greedy ``(.*?)``` `` match truncates at the first ``` INSIDE the
#: JSON (a write_file whose content contains a markdown fence — the canonical
#: agent action) — instead :func:`_find_fence` json-decodes forward from the
#: opening, which is immune to embedded backticks.
_FENCE_OPEN_RE = re.compile(r"```[ \t]*tool_call\b[ \t]*\r?\n?", re.IGNORECASE)
_JSON_FENCE_OPEN_RE = re.compile(r"```[ \t]*json\b[ \t]*\r?\n?", re.IGNORECASE)
_XML_TOOL_CALL_RE = re.compile(
    r"<\s*tool_call\s*>(.*?)<\s*/\s*tool_call\s*>",
    re.IGNORECASE | re.DOTALL,
)
_XML_TOOL_CALL_OPEN_RE = re.compile(r"<\s*tool_call\s*>", re.IGNORECASE)
_XML_FUNCTION_RE = re.compile(
    r"<\s*function\s*=\s*[\"']?([A-Za-z0-9_.\-]+)[\"']?\s*>(.*?)<\s*/\s*function\s*>",
    re.IGNORECASE | re.DOTALL,
)
_XML_INVOKE_RE = re.compile(
    r"<\s*invoke\s+name\s*=\s*[\"']([A-Za-z0-9_.\-]+)[\"'][^>]*>(.*?)<\s*/\s*invoke\s*>",
    re.IGNORECASE | re.DOTALL,
)
_XML_PARAM_EQ_RE = re.compile(
    r"<\s*parameter\s*=\s*[\"']?([A-Za-z0-9_.\-]+)[\"']?\s*>(.*?)<\s*/\s*parameter\s*>",
    re.IGNORECASE | re.DOTALL,
)
_XML_PARAM_NAME_RE = re.compile(
    r"<\s*parameter\s+name\s*=\s*[\"']([A-Za-z0-9_.\-]+)[\"'][^>]*>(.*?)<\s*/\s*parameter\s*>",
    re.IGNORECASE | re.DOTALL,
)

#: Zero-width/BOM characters some local-model tokenizers leak around output;
#: stripped before the bare-JSON check (``str.strip()`` does NOT remove them).
_ZERO_WIDTH = "﻿​‌‍⁠"

_JSON_DECODER = json.JSONDecoder()

_CONTRACT = (
    "## Tool calling (prompted mode)\n"
    "You can use the tools listed below. To call a tool, reply with ONLY a\n"
    "fenced block in exactly this form — no other text before or after it:\n"
    "```tool_call\n"
    '{"name": "<tool name>", "arguments": { ... }}\n'
    "```\n"
    "Rules: ONE tool call per reply; \"arguments\" must be a JSON object\n"
    "matching the tool's parameters. After a tool result comes back you may\n"
    "call another tool or answer. To answer the user directly, reply with\n"
    "plain text and NO tool_call block.\n"
    "\n"
    "Example — user: \"What's in notes.txt?\" — you reply:\n"
    "```tool_call\n"
    '{"name": "read_file", "arguments": {"path": "notes.txt"}}\n'
    "```\n"
)


def _clip(s: str, limit: int) -> str:
    s = s or ""
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _first_sentence(s: str) -> str:
    s = (s or "").strip().split("\n", 1)[0]
    dot = s.find(". ")
    if dot != -1:
        s = s[: dot + 1]
    return _clip(s, 140)


def _spec_fields(spec: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Name/description/params from either spec shape — the registry emits
    Anthropic-style ``{name, description, input_schema}``; tolerate the
    OpenAI-style ``{"function": {...}}`` nesting so a pass-through caller
    doesn't render blank tools."""
    fn = spec.get("function")
    if isinstance(fn, dict):
        spec = fn
    params = spec.get("input_schema") or spec.get("parameters") or {}
    if not isinstance(params, dict):
        params = {}
    return str(spec.get("name") or ""), str(spec.get("description") or ""), params


_COMPACT_ENUM_MAX = 5
_COMPACT_ENUM_CLIP = 40


def _short_type(prop: Any) -> str:
    """Concise type label for a JSON Schema property (never raises)."""
    if not isinstance(prop, dict):
        return "any"
    enum_vals = prop.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        scalars = [v for v in enum_vals if isinstance(v, (str, int, float, bool))]
        if len(scalars) == len(enum_vals) and len(scalars) <= _COMPACT_ENUM_MAX:
            rendered = "|".join(str(v) for v in scalars)
            if rendered and len(rendered) <= _COMPACT_ENUM_CLIP:
                return rendered
    raw_type = prop.get("type")
    if isinstance(raw_type, list):
        parts: list[str] = []
        for t in raw_type:
            if not t or t == "null":
                continue
            if t == "array" and isinstance(prop.get("items"), dict):
                inner = _short_type(prop["items"])
                parts.append(f"list[{inner}]" if inner and len(inner) <= 24 else "list")
            else:
                parts.append(_SHORT_TYPES.get(str(t), str(t)))
        return "|".join(parts) if parts else "any"
    if raw_type == "array":
        items = prop.get("items")
        if isinstance(items, dict):
            inner = _short_type(items)
            if inner and len(inner) <= 24:
                return f"list[{inner}]"
        return "list"
    if isinstance(raw_type, str) and raw_type:
        return _SHORT_TYPES.get(raw_type, raw_type)
    if isinstance(enum_vals, list) and enum_vals:
        return "str"
    return "any"


def _compact_signature(params: dict[str, Any]) -> str:
    """Render a compact typed parameter list like ``(path: str, new: str, old?: str)``.

    Required parameters are placed first (in schema order) followed by optional
    parameters (in schema order) so truncation at :data:`_COMPACT_MAX_PARAMS`
    or :data:`_COMPACT_SIG_CLIP` trims trailing optional parameters and never
    drops a required parameter. Returns ``""`` when the tool declares no
    properties so zero-arg tools stay minimal.
    """
    props = params.get("properties")
    if not isinstance(props, dict) or not props:
        return ""
    raw_req = params.get("required")
    req = set(raw_req) if isinstance(raw_req, (list, tuple, set)) else set()
    req_items = [(k, v) for k, v in props.items() if str(k) in req]
    opt_items = [(k, v) for k, v in props.items() if str(k) not in req]
    ordered = req_items + opt_items
    parts: list[str] = []
    limit = max(_COMPACT_MAX_PARAMS, len(req_items))
    truncated = len(ordered) > limit
    for key, schema in ordered[:limit]:
        name = str(key)
        opt = "" if name in req else "?"
        parts.append(f"{name}{opt}: {_short_type(schema)}")
    if truncated:
        parts.append("…")
    inner = ", ".join(parts)
    if len(inner) > _COMPACT_SIG_CLIP:
        req_parts = [f"{str(k)}: {_short_type(v)}" for k, v in req_items]
        req_inner = ", ".join(req_parts)
        if req_parts and len(req_inner) + 3 <= _COMPACT_SIG_CLIP:
            kept = list(req_parts)
            for p in parts[len(req_parts) :]:
                if p == "…":
                    continue
                candidate = ", ".join(kept + [p, "…"])
                if len(candidate) <= _COMPACT_SIG_CLIP:
                    kept.append(p)
                else:
                    break
            inner = ", ".join(kept + ["…"])
        elif req_parts:
            inner = f"{req_inner}, …" if opt_items else req_inner
        else:
            inner = inner[: _COMPACT_SIG_CLIP - 1].rstrip(", ") + "…"
    return f"({inner})"


def render_tools_section(tools: list[dict[str, Any]]) -> str:
    """The system-prompt section: contract + few-shot + bounded tool list."""
    compact = len(tools) > COMPACT_THRESHOLD
    lines = [_CONTRACT, "### Available tools"]
    for spec in tools:
        name, desc, params = _spec_fields(spec)
        if not name:
            continue
        if compact:
            sig = _compact_signature(params)
            lines.append(f"- {name}{sig} — {_first_sentence(desc)}")
        else:
            entry = f"- {name} — {_clip(desc.strip(), _DESC_CLIP)}"
            if params:
                try:
                    schema = json.dumps(params, separators=(",", ":"))
                except (TypeError, ValueError):
                    schema = ""
                if schema and schema != "{}":
                    entry += f"\n  Parameters (JSON Schema): {_clip(schema, _SCHEMA_CLIP)}"
            lines.append(entry)
    return "\n".join(lines)


def convert_tool_turns(messages: list[LLMMessage]) -> list[LLMMessage]:
    """Replay a tool-loop transcript in words a text-only model understands.

    ``role="tool"`` results become plain user turns ('Tool "x" returned: ...'),
    and an assistant turn that carried structured ``tool_calls`` is re-rendered
    as the fenced block it would have written under the contract — otherwise the
    model sees an empty assistant turn followed by an unexplained tool result.
    Builds NEW message objects; the caller's transcript is never mutated (it is
    persisted and may be replayed to a native adapter after a failover).
    """
    out: list[LLMMessage] = []
    for m in messages:
        if m.role == "tool":
            name = m.name or m.tool_call_id or "tool"
            out.append(
                LLMMessage(role="user", content=f'Tool "{name}" returned:\n{m.content}')
            )
        elif m.role == "assistant" and m.tool_calls:
            parts = [m.content] if m.content else []
            for tc in m.tool_calls:
                try:
                    args = json.dumps(tc.arguments, separators=(",", ":"))
                except (TypeError, ValueError):
                    args = "{}"
                parts.append(
                    f'```tool_call\n{{"name": {json.dumps(tc.name)}, "arguments": {args}}}\n```'
                )
            out.append(LLMMessage(role="assistant", content="\n".join(parts)))
        else:
            out.append(m)
    return out


def _find_fence(
    raw: str, pos: int = 0
) -> tuple[int, int | None, bool, Any, str] | None:
    """Locate + decode the next ``tool_call`` fence at/after ``pos``.

    Returns ``None`` when no opening fence exists, else
    ``(start, span_end, parsed, payload, json_error)``:

    * ``parsed=True`` — the payload decoded (strict ``raw_decode`` first, then
      :func:`iron_jarvis.core.jsonish.loads_object` for trailing commas/minor
      recovery); ``span_end`` covers through the closing fence (or the JSON's
      own end when the model forgot the closing ``` — the value is complete, so
      we accept it);
    * ``parsed=False, span_end=None`` — opened but the payload never decodes
      AND no closing ``` exists (a truncated reply: tool INTENT, not answer);
    * ``parsed=False, span_end=int`` — a closed block whose payload is not
      valid JSON; ``json_error`` carries the decoder's message.
    """
    m = _FENCE_OPEN_RE.search(raw, pos)
    if m is None:
        return None
    idx = m.end()
    while idx < len(raw) and (raw[idx].isspace() or raw[idx] in _ZERO_WIDTH):
        idx += 1
    try:
        payload, jend = _JSON_DECODER.raw_decode(raw, idx)
    except ValueError as exc:
        close = raw.find("```", idx)
        if close == -1:
            return m.start(), None, False, None, str(exc)
        inner = raw[idx:close].strip()
        recovered = loads_object(inner)
        if isinstance(recovered, dict):
            return m.start(), close + 3, True, recovered, ""
        return m.start(), close + 3, False, None, str(exc)
    close = raw.find("```", jend)
    span_end = close + 3 if close != -1 else jend
    return m.start(), span_end, True, payload, ""


def _canonical_name(name: str, allowed: set[str]) -> str | None:
    """Canonicalize ``name`` against ``allowed`` (exact, else unambiguous case-fold)."""
    if not name:
        return None
    if not allowed:
        return name
    if name in allowed:
        return name
    ci = [k for k in allowed if k.lower() == name.lower()]
    return ci[0] if len(ci) == 1 else None


def _coerce_arg_value(raw: str) -> Any:
    """Decode an XML ``<parameter>`` body: JSON literal if structured/bool/num, else string."""
    s = raw.strip()
    if not s:
        return ""
    if s in ("true", "false", "null") or (s[0] in "[{\"" and s[-1] in "]}\""):
        try:
            return json.loads(s)
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+", s):
        try:
            return int(s)
        except ValueError:
            pass
    return raw.strip("\r\n")


def _parse_xml_params(body: str) -> dict[str, Any]:
    """Parse ``<parameter=k>v</parameter>``, ``<parameter name="k">v</parameter>``,
    or a JSON object inside an XML function/invoke body."""
    params: dict[str, Any] = {}
    for rx in (_XML_PARAM_EQ_RE, _XML_PARAM_NAME_RE):
        for pm in rx.finditer(body):
            key = pm.group(1).strip()
            if key:
                params[key] = _coerce_arg_value(pm.group(2))
    if params:
        return params
    stripped = body.strip()
    if stripped.startswith("{"):
        obj = loads_object(stripped)
        if isinstance(obj, dict):
            unwrapped = unwrap_arguments(obj)
            if isinstance(unwrapped, dict):
                return unwrapped
    return {}


_ALLOWED_JSON_CALL_KEYS = frozenset({
    "name", "tool", "tool_name", "function",
    "arguments", "args", "parameters", "input",
})
_ARGS_KEYS = ("arguments", "args", "parameters", "input")
_ANY_FENCE_RE = re.compile(r"```[^\n]*\n.*?(?:```|\Z)", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)


def _mask_code_for_xml(raw: str) -> str:
    """Return a copy of ``raw`` with the EXACT same length where all fenced
    code blocks (```` ```...``` ````) and inline backtick spans are replaced
    with spaces, so XML tool-call extraction never executes documentation or
    test snippets quoted inside markdown code regions."""
    chars = list(raw)
    for m in _ANY_FENCE_RE.finditer(raw):
        chars[m.start() : m.end()] = [" "] * (m.end() - m.start())
    masked_fences = "".join(chars)
    for m in _INLINE_CODE_RE.finditer(masked_fences):
        chars[m.start() : m.end()] = [" "] * (m.end() - m.start())
    return "".join(chars)


def _payload_to_call(
    payload: Any,
    allowed: set[str],
    *,
    strict_keys: bool = False,
    require_args_key: bool = False,
    call_keys_only: bool = False,
) -> ToolCall | None:
    """Turn a decoded JSON dict into a :class:`ToolCall`, or ``None``."""
    if not isinstance(payload, dict):
        return None
    if call_keys_only and not set(payload.keys()).issubset(_ALLOWED_JSON_CALL_KEYS):
        return None
    # Support OpenAI-style nested {"function": {"name": ..., "arguments": ...}}
    if isinstance(payload.get("function"), dict) and "name" not in payload:
        payload = payload["function"]
        if call_keys_only and not set(payload.keys()).issubset(_ALLOWED_JSON_CALL_KEYS):
            return None
    if strict_keys and set(payload.keys()) != {"name", "arguments"}:
        return None
    raw_name = payload.get("name") or payload.get("tool") or payload.get("tool_name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    name = _canonical_name(raw_name.strip(), allowed)
    if not name:
        return None
    has_args_key = False
    raw_args: Any = {}
    for k in _ARGS_KEYS:
        if k in payload:
            raw_args = payload.get(k)
            has_args_key = True
            break
    if require_args_key and not has_args_key:
        return None
    if raw_args is None:
        raw_args = {}
    if isinstance(raw_args, str):
        decoded = loads_object(raw_args)
        if isinstance(decoded, dict):
            raw_args = decoded
        else:
            return None
    if not isinstance(raw_args, dict):
        return None
    args = unwrap_arguments(raw_args)
    if not isinstance(args, dict):
        return None
    return ToolCall(id=f"ptc_{uuid.uuid4().hex[:12]}", name=name, arguments=args)


def _strip_spans(raw: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return raw.strip()
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = []
    for s, e in ordered:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    parts: list[str] = []
    cur = 0
    for s, e in merged:
        if s > cur:
            parts.append(raw[cur:s])
        cur = e
    if cur < len(raw):
        parts.append(raw[cur:])
    return "".join(parts).strip()


def extract_tool_calls(
    text: str,
    *,
    allowed_names: "Iterable[str] | None" = None,
    require_markup: bool = True,
) -> tuple[list[ToolCall], str]:
    """Extract one or more structured :class:`ToolCall` objects from model text.

    Supports:
      * `` ```tool_call ... ``` `` fences (single or multiple);
      * `` ```json ... ``` `` fences whose payload names an allowed tool;
      * ``<tool_call>...</tool_call>`` (JSON or nested ``<function=...>``);
      * ``<function=name>...</function>`` (JSON or ``<parameter=...>`` tags);
      * ``<invoke name="name">...</invoke>`` (JSON or ``<parameter name=...>``).

    When ``allowed_names`` is given, ONLY calls matching an allowed tool name
    (exact or unambiguous case-fold) are returned. Uses
    :func:`iron_jarvis.core.jsonish.loads_object` for resilient JSON decoding.
    Returns ``(calls, cleaned_text)``; never raises.
    """
    raw = str(text or "")
    if not raw.strip():
        return [], raw
    allowed = {str(n) for n in (allowed_names or ()) if n}
    found: list[tuple[int, int, ToolCall]] = []
    used_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= us or s >= ue) for us, ue in used_spans)

    # 1. ```tool_call fences (all occurrences, forward raw_decode)
    pos = 0
    while pos < len(raw):
        fence = _find_fence(raw, pos)
        if fence is None:
            break
        start, span_end, parsed, payload, _jerr = fence
        if span_end is None:
            break
        pos = max(span_end, start + 1)
        if parsed and not _overlaps(start, span_end):
            tc = _payload_to_call(payload, allowed)
            if tc is not None:
                found.append((start, span_end, tc))
                used_spans.append((start, span_end))

    # Mask all fenced code blocks and inline backticks before XML extraction
    # (steps 2-4) so quoted docs/test snippets inside code blocks never execute.
    xml_raw = _mask_code_for_xml(raw)

    # 2. <tool_call>...</tool_call> blocks (JSON or nested <function=...>)
    for m in _XML_TOOL_CALL_RE.finditer(xml_raw):
        s, e = m.span()
        if _overlaps(s, e):
            continue
        inner = (m.group(1) or "").strip()
        if not inner:
            continue
        sub_fn = list(_XML_FUNCTION_RE.finditer(inner))
        if sub_fn:
            matched_any = False
            for fm in sub_fn:
                cname = _canonical_name(fm.group(1).strip(), allowed)
                if cname:
                    args = _parse_xml_params(fm.group(2) or "")
                    found.append((s, e, ToolCall(id=f"ptc_{uuid.uuid4().hex[:12]}", name=cname, arguments=args)))
                    matched_any = True
            if matched_any:
                used_spans.append((s, e))
                continue
        obj = loads_object(inner)
        tc = _payload_to_call(obj, allowed)
        if tc is not None:
            found.append((s, e, tc))
            used_spans.append((s, e))

    # 3. Standalone <function=name>...</function>
    for m in _XML_FUNCTION_RE.finditer(xml_raw):
        s, e = m.span()
        if _overlaps(s, e):
            continue
        cname = _canonical_name(m.group(1).strip(), allowed)
        if not cname:
            continue
        args = _parse_xml_params(m.group(2) or "")
        found.append((s, e, ToolCall(id=f"ptc_{uuid.uuid4().hex[:12]}", name=cname, arguments=args)))
        used_spans.append((s, e))

    # 4. Standalone <invoke name="name">...</invoke>
    for m in _XML_INVOKE_RE.finditer(xml_raw):
        s, e = m.span()
        if _overlaps(s, e):
            continue
        cname = _canonical_name(m.group(1).strip(), allowed)
        if not cname:
            continue
        args = _parse_xml_params(m.group(2) or "")
        found.append((s, e, ToolCall(id=f"ptc_{uuid.uuid4().hex[:12]}", name=cname, arguments=args)))
        used_spans.append((s, e))

    # 5. ```json fences containing an explicit tool-call payload naming an
    # allowed tool (requires explicit arguments/args/parameters/input key and
    # rejects schema/doc objects carrying keys like description/properties/type).
    if allowed:
        pos = 0
        while pos < len(raw):
            jm = _JSON_FENCE_OPEN_RE.search(raw, pos)
            if jm is None:
                break
            idx = jm.end()
            while idx < len(raw) and (raw[idx].isspace() or raw[idx] in _ZERO_WIDTH):
                idx += 1
            try:
                payload, jend = _JSON_DECODER.raw_decode(raw, idx)
                close = raw.find("```", jend)
                span_end = close + 3 if close != -1 else jend
            except ValueError:
                close = raw.find("```", idx)
                if close == -1:
                    break
                payload = loads_object(raw[idx:close].strip())
                span_end = close + 3
            pos = max(span_end, jm.start() + 1)
            if _overlaps(jm.start(), span_end):
                continue
            tc = _payload_to_call(
                payload, allowed, require_args_key=True, call_keys_only=True
            )
            if tc is not None:
                found.append((jm.start(), span_end, tc))
                used_spans.append((jm.start(), span_end))

    # 6. Optional bare-JSON fallback (when require_markup is False)
    if not found and not require_markup:
        stripped = raw.strip().strip(_ZERO_WIDTH).strip()
        if stripped.startswith("{"):
            obj = loads_object(stripped)
            tc = _payload_to_call(obj, allowed, strict_keys=True)
            if tc is not None:
                return [tc], ""

    if not found:
        return [], raw
    found.sort(key=lambda item: item[0])
    calls = [tc for _s, _e, tc in found]
    cleaned = _strip_spans(raw, used_spans)
    return calls, cleaned


def _strip_fences(raw: str, first: tuple[int, int]) -> str:
    """The reply text with the parsed fence (and any further complete
    ``tool_call`` blocks — a model that emitted two despite the ONE rule)
    removed; the surviving prose is the user-visible text."""
    out = raw[: first[0]] + raw[first[1] :]
    while True:
        nxt = _find_fence(out)
        if nxt is None or nxt[1] is None:
            break
        out = out[: nxt[0]] + out[nxt[1] :]
    return out.strip()


def repair_args_schema_format(
    tool_name: str = "",
    input_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a portable OpenAI ``response_format`` dict for JSON-constrained
    local tool repair (automatically translated to native ``format`` by
    :class:`~iron_jarvis.providers.adapters.ollama.OllamaAdapter`).

    * With no ``input_schema`` (default): returns ``{"type": "json_object"}``
      (Ollama translates this to ``format="json"``).
    * With a non-empty JSON Schema ``input_schema`` (e.g. repairing a single
      native tool call's malformed arguments): returns a portable
      ``json_schema`` ``response_format`` dict (Ollama translates this to its
      native schema ``format`` dict, and both adapters automatically downgrade
      or strip on HTTP 400). Never mutates ``input_schema``.
    """
    if isinstance(input_schema, dict) and input_schema:
        schema = dict(input_schema)
        if "type" not in schema:
            schema["type"] = "object"
        safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", str(tool_name or "tool_args"))[:64].strip("_")
        if not safe_name:
            safe_name = "tool_args"
        return {
            "type": "json_schema",
            "json_schema": {
                "name": safe_name,
                "strict": False,
                "schema": schema,
            },
        }
    return {"type": "json_object"}


def _accepts_kw(fn: Any, kw: str) -> bool:
    if fn is None:
        return False
    try:
        sig = inspect.signature(fn)
        return kw in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except Exception:  # noqa: BLE001
        return False


def _is_local_adapter(inner: Any) -> bool:
    """True when *inner* targets a local-network non-cloud model server."""
    if inner is None:
        return False
    prov = str(getattr(inner, "provider", "") or "")
    if not is_local_provider(prov):
        return False
    model = str(getattr(inner, "model", "") or "")
    try:
        from ...fleet.library import is_cloud_name

        if is_cloud_name(model):
            return False
    except Exception:  # noqa: BLE001 — fail closed
        return False
    endpoint = str(getattr(inner, "_endpoint", "") or "")
    if endpoint:
        if endpoint == "https://api.openai.com/v1/chat/completions":
            return False
        try:
            from .. import egress as _egress

            if not _egress.private_host(endpoint):
                return False
        except Exception:  # noqa: BLE001 — fail closed
            return False
    rb = getattr(inner, "_reply_budget", None)
    if rb is not None and callable(getattr(rb, "facts", None)):
        try:
            facts = rb.facts(model) or {}
            if isinstance(facts, dict) and facts.get("cloud"):
                return False
        except Exception:  # noqa: BLE001
            return False
    return True


def _parse_reply(
    text: str, known: set[str], *, repair_round: bool = False
) -> tuple[list[ToolCall], str, str | None]:
    """Parse an inner reply against the prompted-tools contract.

    Returns ``(calls, cleaned_text, error)`` — ``calls`` is non-empty on a
    valid parse (supporting multiple calls per reply across `` ```tool_call ``,
    `` ```json ``, ``<tool_call>``, ``<function=...>``, ``<invoke ...>``),
    ``error`` carries the precise validation message for a repair round, and
    both empty/None marks a plain answer.
    """
    raw = text or ""
    fence = _find_fence(raw)
    payload: Any = None
    span: tuple[int, int] | None = None
    if fence is not None:
        start, span_end, parsed, payload, jerr = fence
        if not parsed:
            if span_end is None:
                # Opened-but-never-completed fence is tool INTENT, not an answer.
                return [], raw, "the tool_call block is missing its closing ``` fence"
            return [], raw, f"the tool_call block is not valid JSON ({jerr})"
        span = (start, span_end)
        if not isinstance(payload, dict):
            return [], raw, "the tool_call payload must be a JSON object"
    else:
        # Check XML / ```json structured tool calls before bare-JSON fallback.
        xml_calls, xml_cleaned = extract_tool_calls(
            raw, allowed_names=known if known else None, require_markup=True
        )
        if xml_calls:
            return xml_calls, xml_cleaned, None
        # Detect leaked / malformed <tool_call> markup outside fenced/inline
        # code blocks so it enters repair instead of returning broken XML text.
        masked = _mask_code_for_xml(raw)
        if _XML_TOOL_CALL_OPEN_RE.search(masked):
            return (
                [],
                raw,
                "the <tool_call> block was malformed JSON or incomplete",
            )
        # Bare-JSON fallback: models drop the fence but keep the shape. Only a
        # top-level object with EXACTLY the contract keys counts on round 0 —
        # anything else is a plain answer that merely happens to be JSON.
        # Zero-width/BOM tokenizer leakage is stripped first (str.strip()
        # doesn't cover it).
        stripped = raw.strip().strip(_ZERO_WIDTH).strip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except (TypeError, ValueError):
                obj = loads_object(stripped)
            if isinstance(obj, dict):
                if set(obj.keys()) == {"name", "arguments"}:
                    payload = obj
                elif repair_round:
                    tc = _payload_to_call(
                        obj, known, require_args_key=True, call_keys_only=True
                    )
                    if tc is not None:
                        return [tc], "", None
        if not isinstance(payload, dict):
            return [], raw, None  # plain answer
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        return [], raw, '"name" must be a string naming one of the available tools'
    if known and name not in known:
        # Tolerate a wrong-CASE name when it is unambiguous — a repair round
        # for `Read_File` vs `read_file` just burns tokens.
        ci = [k for k in known if k.lower() == name.lower()]
        if len(ci) == 1:
            name = ci[0]
        else:
            return (
                [],
                raw,
                f'unknown tool "{name}" — available tools: {", ".join(sorted(known))}',
            )
    args = payload.get("arguments", {})
    if args is None:
        args = {}
    if isinstance(args, str):
        # Double-encoded arguments ("arguments": "{\"path\": ...}") — a common
        # small-model slip; accept it when the string decodes to an object.
        decoded = loads_object(args)
        if isinstance(decoded, dict):
            args = decoded
    if not isinstance(args, dict):
        return (
            [],
            raw,
            f'"arguments" must be a JSON object, got {type(args).__name__}',
        )
    args = unwrap_arguments(args)
    if not isinstance(args, dict):
        return (
            [],
            raw,
            f'"arguments" must be a JSON object, got {type(args).__name__}',
        )
    # If the reply emitted multiple valid tool_call blocks, extract all of them!
    if span is not None:
        multi_calls, multi_cleaned = extract_tool_calls(
            raw, allowed_names=known if known else None, require_markup=True
        )
        if len(multi_calls) > 1:
            return multi_calls, multi_cleaned, None
    cleaned = _strip_fences(raw, span) if span is not None else ""
    call = ToolCall(id=f"ptc_{uuid.uuid4().hex[:12]}", name=name, arguments=args)
    return [call], cleaned, None


class PromptedToolsAdapter(LLMAdapter):
    """Wrap a text-only :class:`LLMAdapter` so it can drive the agent tool loop."""

    def __init__(self, inner: LLMAdapter, *, max_repairs: int = MAX_REPAIRS) -> None:
        self.inner = inner
        self._max_repairs = max(0, int(max_repairs))
        self._json_repair_rejected = False

    # The wrapper IS the inner model as far as routing identity goes — the
    # router's per-provider health/dedup/events key off these two fields.
    @property
    def provider(self) -> str:  # type: ignore[override]
        return getattr(self.inner, "provider", "")

    @property
    def model(self) -> str:  # type: ignore[override]
        return getattr(self.inner, "model", "")

    def capabilities(self) -> dict[str, Any]:
        try:
            caps = dict(self.inner.capabilities() or {})
        except Exception:  # noqa: BLE001 — a bare fake without caps still wraps
            caps = {"provider": self.provider, "model": self.model}
        caps["tool_use"] = True
        caps["tool_use_mode"] = "prompted"
        return caps

    # stream() is deliberately NOT overridden: the base default (complete + one
    # chunk) applies. Stream-parsing the fence would either leak a half-written
    # tool_call block as user-visible text or require buffering the whole reply
    # anyway — which is exactly what the default does.

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted so callers can pass them
        # uniformly across adapters; on round 0 IGNORED here so the prompted
        # text protocol stays untouched. On local repair rounds (round_no > 0),
        # JSON-constrained output (response_format={"type": "json_object"} /
        # Ollama format="json") is requested with automatic 400 fallback.
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> LLMResponse:
        inner_complete = self.inner.complete
        fwd_kw: dict[str, Any] = {}
        if reasoning:
            fwd_kw["reasoning"] = reasoning
        if think is not None and _accepts_kw(inner_complete, "think"):
            fwd_kw["think"] = think
        if sampling is not None and _accepts_kw(inner_complete, "sampling"):
            fwd_kw["sampling"] = sampling
        if slot_id is not None and _accepts_kw(inner_complete, "slot_id"):
            fwd_kw["slot_id"] = slot_id

        if not tools:
            # No tools in play → the wrapper is invisible (system untouched,
            # transcript untouched). Keeps the no-tools path byte-identical.
            return await inner_complete(
                system=system, messages=messages, tools=tools, **fwd_kw,
            )

        section = render_tools_section(tools)
        scaffold_system = f"{system}\n\n{section}" if system else section
        known = {n for n in (_spec_fields(t)[0] for t in tools) if n}
        convo = convert_tool_turns(messages)
        usage = {"input_tokens": 0, "output_tokens": 0}
        can_json_repair = _is_local_adapter(self.inner) and _accepts_kw(
            inner_complete, "response_format"
        )

        resp: LLMResponse | None = None
        for round_no in range(self._max_repairs + 1):
            # Inner gets tools=[] — it is a text-only completer; the tools live
            # in the system section above.
            call_kw = dict(fwd_kw)
            use_json_rf = (
                round_no > 0 and can_json_repair and not self._json_repair_rejected
            )
            if use_json_rf:
                call_kw["response_format"] = repair_args_schema_format()
            try:
                resp = await inner_complete(
                    system=scaffold_system, messages=convo, tools=[], **call_kw,
                )
            except ProviderError as exc:
                if use_json_rf and exc.status_code == 400:
                    # Server rejected JSON-constrained repair -> fall back
                    # cleanly to unconstrained repair on the same round.
                    self._json_repair_rejected = True
                    call_kw.pop("response_format", None)
                    resp = await inner_complete(
                        system=scaffold_system, messages=convo, tools=[], **call_kw,
                    )
                else:
                    raise
            for k in usage:
                try:
                    usage[k] += int((resp.usage or {}).get(k, 0))
                except (TypeError, ValueError):
                    pass
            calls, cleaned, error = _parse_reply(
                resp.text, known, repair_round=(round_no > 0)
            )
            # Release 9: a reply that needed a repair round was not usable the
            # first time (router._note_form records it per model).
            if calls:
                return LLMResponse(
                    text=cleaned,
                    tool_calls=calls,
                    finish_reason="tool_use",
                    usage=usage,
                    thinking=getattr(resp, "thinking", "") or "",
                    form_repaired=round_no > 0,
                )
            if error is None:
                # Plain answer — pass the inner's text through untouched.
                return LLMResponse(
                    text=resp.text, finish_reason=resp.finish_reason, usage=usage,
                    # v1.323.0: display-only reasoning rides through untouched.
                    thinking=getattr(resp, "thinking", "") or "",
                    form_repaired=round_no > 0,
                )
            if round_no >= self._max_repairs:
                break
            # REPAIR: feed the raw reply + the precise error back and re-ask.
            # New list — the caller's message objects are never mutated.
            next_json = can_json_repair and not self._json_repair_rejected
            if next_json:
                repair_msg = (
                    f"Your tool call was invalid: {error}.\n"
                    "Reply with ONLY a valid JSON object matching:\n"
                    '{"name": "<tool name>", "arguments": { ... }}\n'
                    "using one of the available tools."
                )
            else:
                repair_msg = (
                    f"Your tool call was invalid: {error}.\n"
                    "To call a tool, reply with ONLY a fenced block:\n"
                    "```tool_call\n"
                    '{"name": "<tool name>", "arguments": { ... }}\n'
                    "```\n"
                    "using one of the available tools — or answer in plain "
                    "text with no tool_call block."
                )
            convo = convo + [
                LLMMessage(role="assistant", content=resp.text),
                LLMMessage(role="user", content=repair_msg),
            ]
        # Repairs exhausted: honest degradation — the model's own words, as a
        # plain answer. Never fabricate a call it didn't manage to make.
        assert resp is not None
        return LLMResponse(text=resp.text, finish_reason="stop", usage=usage, form_repaired=True)
