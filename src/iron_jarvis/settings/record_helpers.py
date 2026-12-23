"""Shared low-level helpers across ``settings/records*.py`` modules.

Centralizes utilities previously copy-pasted across 3-11 sibling record modules:
* :data:`NEEDS_THE_APP` — standard refusal when the running app is absent
* :class:`PendingDesc` — per-call Undo descriptor ``ContextVar`` + ``stash`` / ``note``
* :func:`deps_of` — shared ``records._d`` lookup
* :func:`quote_text`, :func:`fold_key`, :func:`is_network_folder`, :func:`engine_of`, :func:`iso_str`
* :func:`strip_pressed_flag` — shared ``capture_undo`` guard stripping ``pressed``
"""

from __future__ import annotations

import contextvars
import json
import re
from typing import Any

#: Standard refusal when a chat record tool requires the running app's deps object.
NEEDS_THE_APP = "This can only be done while the Iron Jarvis app is running."


class PendingDesc:
    """Per-call Undo descriptor stash backed by a ``ContextVar``.

    ``capture_undo`` calls :meth:`stash`, and ``execute`` calls :meth:`note` after
    a successful write to attach post-write fields (such as ``after``) onto the
    pending ``pre_inline`` JSON payload. Direct ``execute`` calls with no capture
    find ``None`` and no-op cleanly.
    """

    def __init__(self, var_name: str, *, clear_on_note: bool = True) -> None:
        self.var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
            var_name, default=None
        )
        self._clear_on_note = clear_on_note

    def stash(self, desc: dict[str, Any] | None) -> dict[str, Any] | None:
        self.var.set(desc)
        return desc

    def note(self, **fields: Any) -> None:
        desc = self.var.get()
        if self._clear_on_note:
            self.var.set(None)
        if not desc:
            return
        try:
            meta = json.loads(desc.get("pre_inline") or "{}")
        except (TypeError, ValueError):
            return
        if not isinstance(meta, dict):
            return
        meta.update(fields)
        desc["pre_inline"] = json.dumps(meta, default=str)


def deps_of(platform: Any) -> Any:
    """Resolve the daemon deps object attached to *platform*."""
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def quote_text(text: Any, cap: int = 80, *, ellipsis: bool = False) -> str:
    """Normalize whitespace and wrap *text* in typographic quotes, bounded to *cap* chars."""
    words = " ".join(str(text or "").split())
    if ellipsis and len(words) > cap:
        words = words[: cap - 1] + "…"
    else:
        words = words[:cap]
    return f"“{words}”"


def fold_key(text: Any) -> str:
    """Lowercase alphanumeric-only fold for fuzzy record-name matching."""
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def is_network_folder(text: Any) -> bool:
    """True when *text* is spelled as a UNC share or device path (judged purely on text)."""
    t = str(text or "").strip().replace("/", "\\")
    return t.startswith("\\\\")


def engine_of(platform: Any) -> Any:
    """Return ``platform.engine`` (or ``None`` when absent)."""
    return getattr(platform, "engine", None)


def iso_str(value: Any) -> str:
    """Best-effort ISO-8601 string for a datetime-like value, or ``""``."""
    if value is None:
        return ""
    fn = getattr(value, "isoformat", None)
    return str(fn()) if callable(fn) else str(value)


def strip_pressed_flag(got: dict[str, Any] | None) -> dict[str, Any] | None:
    """Ensure ``pressed`` is absent from a captured Undo descriptor (only ``perform_undo`` sets it)."""
    if got is None:
        return None
    desc = json.loads(got["pre_inline"])
    desc.pop("pressed", None)
    return {**got, "pre_inline": json.dumps(desc, default=str)}


__all__ = [
    "NEEDS_THE_APP",
    "PendingDesc",
    "deps_of",
    "engine_of",
    "fold_key",
    "is_network_folder",
    "iso_str",
    "quote_text",
    "strip_pressed_flag",
]
