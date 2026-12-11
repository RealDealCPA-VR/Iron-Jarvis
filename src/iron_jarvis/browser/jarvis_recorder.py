"""Record a task in the Jarvis browser itself (next leaps 07-c, idea 07).

The add-on records a task in Your browser (``content/recorder.ts`` in the
page, ``background/recorder.ts`` keeping the list). The Jarvis browser has no
add-on, so its page reader (``content/managed.ts``, the same build of the same
recorder) sends each step to Iron Jarvis as it happens, through a binding the
daemon installs in the page reader's isolated world
(``managed_backend.EdgePageHost.record_pump``). This module is the worker's
half for the Jarvis browser: it keeps the list, adds the pages the window
moves to, and hands the list back on Stop. Nothing is saved here: the person
reviews the list on the Jarvis browser card and saves it through the same
door as a recording made in the sidebar (``POST /browser/recordings``,
``browser/recording.save_recording``: every field checked again, page words
scanned, no typed text kept).

WHAT A STEP SAYS is the recorder's: an element's role and accessible name, its
tag, a field's declared type, the words outside any field, a css selector; a
"type" step names WHICH field, never what was typed. A step is untrusted
input (a page shares the DOM with the reader), so each one is kept only in
the shape a step has, bounded, as ``background/recorder.ts`` keeps it.

ADDRESSES keep scheme, host and path only. A page the window reaches within
:data:`ARRIVE_AFTER_STEP_S` of a step is that step's RESULT ("arrive"); any
other page change is a "navigate" step (the person typed an address).
"""

from __future__ import annotations

import threading
from typing import Any, Mapping

from . import protocol as P

#: A page change this soon after a step is that step's result (seconds).
ARRIVE_AFTER_STEP_S = 4.0

#: The steps the page reader sends (pages are added here).
STEP_KINDS = frozenset({"click", "type", "select", "key", "file"})

#: The words the card shows for a recording that ended by itself.
ENDED_WINDOW = "The recording window was closed."
ENDED_IDLE = "The recording stopped after a long time with nothing done."


def _page(href: Any) -> str:
    from .recording import page_url

    return page_url(href)


def clean_step(raw: Any, now: float) -> "dict[str, Any] | None":
    """A step from a page in the shape a step has, bounded; None for
    anything else. Pure."""
    if not isinstance(raw, Mapping):
        return None
    kind = str(raw.get("kind") or "")
    if kind not in STEP_KINDS:
        return None
    out: dict[str, Any] = {"kind": kind, "at": float(now)}
    if isinstance(raw.get("key"), str):
        out["key"] = str(raw["key"])[:40]
    if raw.get("sensitive") is True:
        out["sensitive"] = True
    target = raw.get("target")
    if isinstance(target, Mapping):

        def s(key: str, n: int) -> str:
            return str(target.get(key) or "")[:n]

        out["target"] = {
            "role": s("role", 40),
            "name": s("name", 200),
            "text": s("text", 300),
            "tag": s("tag", 30),
            "input_type": s("input_type", 30),
            "css": s("css", 300),
            "unique_name": target.get("unique_name") is True,
        }
    return out


class JarvisRecording:
    """One recording's list. Any thread (the binding's handler and the pump
    run on the browser thread; the routes read a count): every change under
    one lock."""

    def __init__(self, now: float) -> None:
        self.started_at = float(now)
        self.steps: list[dict[str, Any]] = []
        self.dropped = 0
        #: Why it ended by itself ("" while it runs, or after Stop).
        self.ended = ""
        self._lock = threading.Lock()

    def _add(self, step: dict[str, Any]) -> None:
        if len(self.steps) >= P.RECORDING_MAX_STEPS:
            self.dropped += 1
            return
        self.steps.append(step)

    def _last_url(self) -> str:
        for step in reversed(self.steps):
            if step.get("url"):
                return str(step["url"])
        return ""

    def add_page(self, href: Any, now: float) -> None:
        """The window is at ``href``: a navigate or an arrive step, or
        nothing (the same page, or not a web page)."""
        url = _page(href)
        with self._lock:
            if not url or url == self._last_url():
                return
            last = self.steps[-1] if self.steps else None
            caused = bool(last and not last.get("url") and now - float(last.get("at") or 0) <= ARRIVE_AFTER_STEP_S)
            self._add({"kind": "arrive" if caused else "navigate", "url": url, "at": float(now)})

    def add_step(self, raw: Any, now: float, href: Any = "") -> bool:
        """One step the person took (on the page at ``href``, added first
        when the list has not seen it yet). Whether it was kept."""
        if href:
            self.add_page(href, now)
        step = clean_step(raw, now)
        if step is None:
            return False
        with self._lock:
            self._add(step)
        return True

    def end(self, why: str) -> None:
        with self._lock:
            if not self.ended:
                self.ended = why

    def count(self) -> int:
        with self._lock:
            return len(self.steps)

    def result(self) -> dict[str, Any]:
        """What Stop hands the card: the steps (without their clock), how
        many were left out, and why it ended by itself ("" when stopped)."""
        with self._lock:
            steps = [{k: v for k, v in s.items() if k != "at"} for s in self.steps]
            return {"steps": steps, "dropped": self.dropped, "ended": self.ended}


__all__ = [
    "ARRIVE_AFTER_STEP_S",
    "ENDED_IDLE",
    "ENDED_WINDOW",
    "JarvisRecording",
    "STEP_KINDS",
    "clean_step",
]
