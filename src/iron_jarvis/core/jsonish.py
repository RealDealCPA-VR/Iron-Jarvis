"""Lenient JSON recovery for MODEL OUTPUT (v1.225.0).

Local models — the daily driver's default is a fleet endpoint — hand back
"almost JSON" all the time: a fenced block, prose around the object, a
trailing comma, single quotes, a reply that names the object and then writes
it. Every caller that used to do ``json.loads`` and give up on failure
silently turned those near-misses into "no tool call" / "no workflow", which
the user experienced as chat workflows being unreliable.

One recovery ladder, in one place, so every caller degrades the same way:

1. ``json.loads`` as-is;
2. the first fenced block that parses;
3. the balanced ``{…}`` / ``[…]`` slices, FIRST first, found with a
   string-aware scan (braces inside strings do not count; an unterminated
   object fails). A slice that does not parse no longer ends the search
   (v1.499.3): "Set the {name} field: {\"name\": \"Q3\"}" reads the object
   after the placeholder. One pass per bracket kind and at most
   :data:`MAX_BALANCED` slices tried, so hostile text stays linear;
4. the same candidates after the two repairs models actually make —
   trailing commas before ``}``/``]`` and single-quoted keys/strings.

Nothing here invents content: a candidate either parses or is rejected, and
``None`` is the honest answer when none does.
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")
_SINGLE_QUOTED = re.compile(r"'([^'\\\n]*(?:\\.[^'\\\n]*)*)'")


#: How many balanced slices :func:`loads_lenient` tries, per text (v1.499.3).
#: Each try parses at most the whole text, so the work is bounded by this
#: many passes however many braces a hostile reply holds.
MAX_BALANCED = 16

#: How the bracket scans walk a text, one character a step: ``enumerate``
#: itself, behind one name so a test can count the steps (H-10:
#: ``test_the_scan_is_linear_in_the_text`` measures work, never wall time).
_scan = enumerate


def _try(text: str) -> Any | None:
    try:
        return json.loads(text)
    except ValueError:
        # Local models often emit raw unescaped newlines/tabs inside JSON
        # string literals. Fall back to strict=False ONLY after explicitly
        # rejecting NUL bytes (preventing null-byte smuggling).
        if isinstance(text, str) and "\x00" not in text:
            try:
                return json.loads(text, strict=False)
            except (TypeError, ValueError, RecursionError):
                return None
        return None
    except (TypeError, RecursionError):
        # RecursionError: a deeply nested "[[[[…" is not a value we can use,
        # and must never escape the one parser every caller trusts.
        return None


def _repaired(text: str) -> str:
    fixed = _TRAILING_COMMA.sub(r"\1", text)
    if '"' not in fixed and "'" in fixed:
        fixed = _SINGLE_QUOTED.sub(lambda m: '"' + m.group(1).replace('"', '\\"') + '"', fixed)
    return fixed


def first_balanced(text: str, opener: str = "{") -> str | None:
    """The first balanced ``{…}`` (or ``[…]``) in *text*, string-aware.
    Returns the raw slice, or None when no complete one exists."""
    closer = "}" if opener == "{" else "]"
    start, depth, in_str, escape = -1, 0, False, False
    for i, ch in _scan(text):
        if start < 0:
            if ch == opener:
                start, depth = i, 1
            continue
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def balanced_spans(text: str, opener: str = "{") -> list[tuple[int, int]]:
    """Every balanced ``{…}`` (or ``[…]``) in *text* as ``(start, end)``
    spans (end exclusive), top-level ones only, ordered by where they start
    (v1.499.3). ONE string-aware pass with a stack, so the cost is linear in
    ``len(text)`` however many openers it holds. Outside any bracket a quote
    is prose (an apostrophe, a quoted word) and is not tracked, exactly as
    :func:`first_balanced` reads it."""
    closer = "}" if opener == "{" else "]"
    spans: list[tuple[int, int]] = []
    stack: list[int] = []
    in_str = escape = False
    for i, ch in _scan(text):
        if not stack:
            if ch == opener:
                stack.append(i)
                in_str = escape = False
            continue
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opener:
            stack.append(i)
        elif ch == closer:
            start = stack.pop()
            # TOP-LEVEL spans only (v1.499.3 CI): a span nested inside an
            # opener that never closes is a FRAGMENT of a torn value. A
            # truncated config file read back as its inner server entry, so
            # the importer took a broken file for a readable one.
            if not stack:
                spans.append((start, i + 1))
    spans.sort(key=lambda s: s[0])
    return spans


def _wanted_openers(want: type | tuple[type, ...]) -> tuple[str, ...]:
    """Which bracket openers can possibly produce a value of type *want*."""
    kinds = want if isinstance(want, tuple) else (want,)
    want_obj = any(k is dict or (isinstance(k, type) and issubclass(dict, k)) for k in kinds)
    want_arr = any(k is list or (isinstance(k, type) and issubclass(list, k)) for k in kinds)
    if want_obj and not want_arr:
        return ("{",)
    if want_arr and not want_obj:
        return ("[",)
    return ("{", "[")


def loads_lenient(text: Any, *, want: type | tuple[type, ...] = (dict, list)) -> Any | None:
    """Recover a JSON value of type *want* from model text, or None."""
    if isinstance(text, want):
        return text
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None

    def _check(cand: str) -> Any | None:
        obj = _try(cand)
        if isinstance(obj, want):
            return obj
        rep = _repaired(cand)
        if rep != cand:
            obj = _try(rep)
            if isinstance(obj, want):
                return obj
        return None

    # 1. Fast path: try the whole trimmed payload BEFORE any regex/char scan.
    hit = _check(stripped)
    if hit is not None:
        return hit

    # 2. Fenced JSON blocks, checked lazily before full-text bracket scans.
    if "```" in text:
        for m in _FENCE.finditer(text):
            cand = m.group(1).strip()
            if cand:
                hit = _check(cand)
                if hit is not None:
                    return hit

    # 3. Balanced slices for ONLY the bracket kind(s) that match *want*
    # (so "[1]" citations never steal the MAX_BALANCED budget when want=dict).
    openers = _wanted_openers(want)
    if len(openers) == 1:
        spans = balanced_spans(text, openers[0])
    else:
        spans = sorted(
            (*balanced_spans(text, "{"), *balanced_spans(text, "[")),
            key=lambda s: s[0],
        )
    for a, b in spans[:MAX_BALANCED]:
        hit = _check(text[a:b])
        if hit is not None:
            return hit
    return None


def loads_object(text: Any) -> dict | None:
    """A JSON OBJECT recovered from model text, or None."""
    obj = loads_lenient(text, want=dict)
    return obj if isinstance(obj, dict) else None


#: JSON-schema scalar/container names → the Python types a tool argument of
#: that declared type may arrive as. ``bool`` is a subclass of ``int`` in
#: Python, so integer/number exclude it explicitly (``true`` is not a count).
JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def json_type_ok(value: Any, declared: Any) -> bool:
    """Cheap TOP-LEVEL check of *value* against a schema ``type`` name.

    Only the six plain names are judged; anything else (a list of types,
    ``null``, no type at all) is accepted — this is a guardrail for the
    model's most common slip, not a validator. A STRING is accepted for every
    declared type: models stringify ("5", "true", a newline-separated list)
    and tools coerce those on purpose (``worklist_add`` takes ``items`` as
    text, v1.174.0) — refusing them here would undo that leniency. What is
    refused is a value that cannot be what the schema says: a number for a
    path, a list for a string, a dict for an array.
    """
    kinds = JSON_TYPES.get(declared) if isinstance(declared, str) else None
    if kinds is None or isinstance(value, str):
        return True
    if isinstance(value, bool) and bool not in kinds:
        return False
    return isinstance(value, kinds)


def unwrap_arguments(obj: Any) -> Any:
    """Peel the ``{"arguments": …}`` ENVELOPE a local model wraps a tool call in.

    Live (2026-08-03 ``file_search``, 2026-08-16 ``shell``): the model put its
    real arguments one level down — ``{"arguments": "{\\"query\\": \\"*\\"}"}``
    — mirroring the wire field name. That is valid JSON, so ``json.loads``
    succeeded, the recovery ladder never ran, and the tool crashed on
    ``KeyError: 'query'``. An object whose ONLY key is ``arguments`` holding a
    dict (or a string that :func:`loads_object` turns into one) is the
    envelope, never the arguments: return the inner dict. Anything else comes
    back untouched — a tool that genuinely takes an ``arguments`` parameter
    alongside others is not affected.
    """
    if not isinstance(obj, dict) or set(obj) != {"arguments"}:
        return obj
    inner = obj["arguments"]
    if isinstance(inner, dict):
        return inner
    if isinstance(inner, str):
        loaded = loads_object(inner)
        if isinstance(loaded, dict):
            return loaded
    return obj
