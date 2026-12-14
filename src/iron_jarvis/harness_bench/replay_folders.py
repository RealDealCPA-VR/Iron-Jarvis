"""28-c (R5.19): the folders the nightly test is on.

The setting ``nightly_test_folders`` (Settings > Agents & automation > Night
shift, the panel "This folder's record", or chat's ``config_change``) holds
one folder per entry. It is EMPTY by default (D-28.3): nothing is tested at
night until the user turns it on for a folder. A folder is kept once, by the
coding record's own key (``harness/sessions.folder_key``), so the panel's
switch and the night pass agree on which folder is meant. Pure apart from
that one import.
"""

from __future__ import annotations

import os
from typing import Any

#: The most folders the nightly test can be on.
MAX_FOLDERS = 20


def key(path: Any) -> str:
    """A folder as the coding record keys it."""
    from ..harness.sessions import folder_key

    return folder_key(str(path or ""))


def clean(value: Any) -> list[str]:
    """The setting's value, cleaned: one full folder location per entry
    (a text is read one folder per line), blanks dropped, each folder kept
    once by :func:`key`. RAISES ``ValueError`` for anything else."""
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = value.splitlines()
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError("Give the folders as a list, one per line.")
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = str(raw if raw is not None else "").strip().strip("\"'").strip()
        if not text:
            continue
        if not os.path.isabs(text):
            raise ValueError(f"“{text[:200]}” is not a folder's full location.")
        k = key(text)
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(text)
    if len(out) > MAX_FOLDERS:
        raise ValueError(f"The nightly test can be on for at most {MAX_FOLDERS} folders.")
    return out


def folders_of(config: Any) -> list[str]:
    """The folders the nightly test is on now (never raises: an unreadable
    value is no folder)."""
    try:
        return clean(getattr(config, "nightly_test_folders", None) or [])
    except (ValueError, TypeError):
        return []


def is_on(config: Any, folder: Any) -> bool:
    """Is the nightly test on for ``folder``?"""
    k = key(folder)
    return bool(k) and any(key(f) == k for f in folders_of(config))


def with_folder(current: Any, folder: str, on: bool) -> list[str]:
    """``current`` with ``folder`` added (``on``) or taken out. Pure apart
    from :func:`key`."""
    k = key(folder)
    kept = [f for f in clean(current or []) if key(f) != k]
    return clean([*kept, folder]) if on else kept


__all__ = ["MAX_FOLDERS", "clean", "folders_of", "is_on", "key", "with_folder"]
