"""A program Jarvis may read, switched OFF from chat (next leaps 35-a).

"Stop reading Notepad", "don't let Jarvis look at my mail program any more":
``desktop_program_off`` (allow: it only narrows what Jarvis reads, like
``peer_allow_off``) sets the program's row in ``desktopapp`` to ``off``. Its
Undo puts the earlier answer back ONLY on a person's Undo press
(``perform_undo(pressed=True)``): switching a program ON is the user's own
answer (its card, or its switch under Settings › Permissions & ledger ›
Programs), never a model's. The reader is ``desktop_programs``
(``desktop/tools.py``).

Not on a low run's roster (``core/trust.LOW_TRUST_DENY``): a run that read
outside text must not change what Jarvis may read.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from ..tools.base import Tool, ToolContext, ToolResult
from . import records as R

WRITER = "desktop_program_off"
READER = "desktop_programs"
#: The record kind this module's Undo serves (``records.restore``).
KIND = "desktop_program"
TIERS: dict[str, str] = {WRITER: "allow"}
DOOR = {"href": "/settings?section=permissions-programs", "label": "Open Programs"}
WHICH = "Say which program: its name as Jarvis listed it (desktop_programs lists them)."
ON_IS_YOURS = (
    "Switching a program on is your own answer: on its card, or its switch under Settings › "
    "Permissions & ledger › Programs."
)
PRESS_TO_UNDO = (
    "Letting Jarvis read that program again takes your own press: press Undo under the change, or "
    "switch it on under Settings › Permissions & ledger › Programs. Nothing was changed."
)
SCAN_CHARS = 2000


def _store(platform: Any) -> Any:
    return getattr(platform, "desktop_programs", None)


def find(platform: Any, words: str) -> list[dict[str, Any]]:
    """The program rows the words name. BLOCKING."""
    store = _store(platform)
    if store is None:
        return []
    return store.find(words)


def snap(platform: Any, path: str) -> dict[str, Any] | None:
    """``{"access": ..., "name": ...}`` for the program at ``path``, or None.
    BLOCKING."""
    store = _store(platform)
    row = store.get(path) if store is not None else None
    if row is None:
        return None
    return {"access": row["access"], "name": row["name"]}


def restore_kind(platform: Any, path: str, prior: dict[str, Any] | None, desc: dict[str, Any]) -> str:
    """Undo of ``desktop_program_off``: put the earlier answer back (Read
    only, or Read and act), only on a person's Undo press, only while the
    program is still off. BLOCKING."""
    if desc.get("pressed") is not True:
        raise R.RecordError(PRESS_TO_UNDO)
    store = _store(platform)
    prior = prior if isinstance(prior, dict) else {}
    name = str(prior.get("name") or path)
    if store is None:
        raise R.RecordError("This install cannot keep which programs Jarvis may read, so nothing was put back.")
    before = str(prior.get("access") or "")
    if before not in ("read", "act"):
        return f"undo: nothing to put back for {name}"
    # Checked and written in ONE transaction: still off, and not on the never
    # list. The earlier answer comes back whole (35-b review): Read and act
    # gives back acting too, never a "read only" the user did not choose.
    try:
        store.switch(path, before, expect="off")
    except KeyError:
        raise R.RecordError(f"{name} is no longer in the list of programs, so nothing was put back.") from None
    except LookupError:
        raise R.RecordError(f"What Jarvis may do in {name} was changed since, so nothing was put back.") from None
    except PermissionError:
        raise R.RecordError(
            f"{name} is on the list of programs Jarvis never touches, so nothing was put back."
        ) from None
    if before == "act":
        return f"undo: Jarvis may read and act in {name} again"
    return f"undo: Jarvis may read {name} again"


class DesktopProgramOffTool(R._RecordTool):
    name = WRITER
    RECORD = KIND
    description = (
        "Switch a program OFF so Jarvis no longer reads its windows: `program` is its name as "
        "desktop_programs lists it (one program per call). It only ever switches a program off; "
        "switching one on is the user's own answer. The change has an Undo the user presses."
    )
    input_schema = {
        "type": "object",
        "properties": {"program": {"type": "string"}},
        "required": ["program"],
    }
    # Its answers name the program by the program file's own words (its
    # version resource), which any program sets for itself: outside text.
    returns_untrusted_content = True

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("program") or "").strip()

    def _resolve(self, args: dict[str, Any]) -> str:
        rows = find(self.platform, self._target(args))
        return rows[0]["program_path"] if len(rows) == 1 else ""

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        got = await super().capture_undo(args, ctx)
        if got is None:
            return None
        desc = json.loads(got["pre_inline"])
        desc.pop("pressed", None)  # only perform_undo says a person pressed
        return {**got, "pre_inline": json.dumps(desc, default=str)}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        store = _store(self.platform)
        if store is None:
            return ToolResult(ok=False, error="This install cannot keep which programs Jarvis may read.",
                              data={"door": DOOR})
        rows = await asyncio.to_thread(find, self.platform, self._target(args))
        if not rows:
            return ToolResult(ok=False, error=WHICH, data={"door": DOOR})
        if len(rows) > 1:
            names = ", ".join(sorted({r["name"] or r["program_path"] for r in rows})[:6])
            return ToolResult(ok=False, error=f"Several programs match that: {names}. Say which one.",
                              data={"door": DOOR})
        row = rows[0]
        name = row["name"] or row["program_path"]
        if row["access"] == "off":
            return ToolResult(ok=False, error=f"{name} is already switched off, so nothing was changed.",
                              data={"door": DOOR})
        try:
            before, _after = await asyncio.to_thread(store.set_access, row["program_path"], "off")
        except KeyError:
            return ToolResult(ok=False, error=WHICH, data={"door": DOOR})
        return ToolResult(
            ok=True,
            output=f"{name} is switched off: Jarvis no longer reads its windows. {ON_IS_YOURS}",
            data={
                "record_change": self._card("Switched off", f"Jarvis reading {name}",
                                            (before or {}).get("access"), "off",
                                            f"desktop_program.{row['program_path']}"),
                "door": DOOR,
            },
        )


def desktop_record_tools(platform: Any) -> list[Tool]:
    return [DesktopProgramOffTool(platform)]


# --------------------------------------------------------------------------- #
# the words that bring them to a chat reply
# --------------------------------------------------------------------------- #
#: Talk about which programs Jarvis may read.
_PROGRAMS_TALK = re.compile(
    r"(?i)\b(?:"
    r"which\s+programs?\s+(?:can|may|does|is)\s+(?:jarvis|you)"
    r"|programs?\s+(?:jarvis|you)\s+(?:can|may|is\s+allowed\s+to)\s+(?:read|see|use|look\s+at)"
    r"|(?:read|reading|look(?:ing)?\s+at|see(?:ing)?)\s+(?:my\s+|the\s+)?(?:program|app|window)s?\b[^.?!]{0,40}\b(?:allowed|permission|switch)"
    r"|never[\s-]touch(?:ed)?\s+list|programs?\s+(?:jarvis|you)\s+never\s+touch"
    r")\b"
)
#: A program named beside reading it ("stop reading Notepad").
_STOP_READING = re.compile(
    r"(?i)\b(?:stop|quit|no\s+longer|never|don['’]?t|do\s+not)\s+(?:let\s+(?:jarvis|you)\s+)?"
    r"(?:read(?:ing)?|look(?:ing)?\s+at|see(?:ing)?|touch(?:ing)?)\s+(?:the\s+|my\s+)?(?:windows?\s+of\s+)?\S"
    r"|\b(?:switch|turn)\s+(?:off\s+\S+|\S+(?:\s+\S+)?\s+off)\b[^.?!]{0,30}\b(?:program|app|window|reading)"
)


def program_names(platform: Any) -> list[str]:
    """The names of the programs Jarvis asked about (one SQLite read; both
    lanes call it off the loop). Never raises."""
    store = _store(platform)
    if store is None:
        return []
    try:
        rows = store.all()
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for r in rows:
        exe = r["program_path"].rsplit("\\", 1)[-1]
        for n in (r["name"], exe, exe.removesuffix(".exe")):
            n = " ".join(str(n or "").split())
            if len(n) >= 3 and n.casefold() not in {x.casefold() for x in out}:
                out.append(n)
    return out


def _names_one(t: str, names: "list[str] | tuple[str, ...]") -> bool:
    low = t.casefold()
    for n in names:
        if re.search(r"(?<![\w])" + re.escape(n.casefold()) + r"(?![\w])", low):
            return True
    return False


def tools_for(text: str, names: "list[str] | tuple[str, ...]" = ()) -> list[str]:
    """The program tools a chat message asks for: the reader when it talks
    about which programs Jarvis may read, or asks to stop reading a program
    Jarvis asked about (by its name); the writer too for that stop, unless
    it is a question. Pure; linear in the text times the names."""
    t = str(text or "")[:SCAN_CHARS]
    out: list[str] = []
    talk = bool(_PROGRAMS_TALK.search(t))
    stop = bool(_STOP_READING.search(t)) and _names_one(t, names)
    if talk or stop:
        out.append(READER)
    if stop and not R.is_question(t):
        out.append(WRITER)
    return out


ALL_PATTERNS = (_PROGRAMS_TALK, _STOP_READING)
