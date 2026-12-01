"""Live Word (idea 32, phase 32-a): change what the user SELECTED in a document
that is open in Word, in place, with Undo.

The file tools (``docx_edit``) work on a saved .docx and write a copy. These work
on the document as it is in Word right now, unsaved changes included, and change
it where it is.

Every question to Word is ONE short-lived child (``iron_jarvis.office_worker``,
killed at its deadline): a call into another program can wait forever, and
nothing that can wait inside Windows runs in the daemon (the v1.410.2 rule). The
same child answers the "In front" line for Excel, Word and PowerPoint at once
(:func:`now`), names only, at Excel's pace: read when the chat view gains focus
and on a press, never on a timer, and only while one of the three is running.

What a change leaves behind, under ``<home>/office-live/undo/<change id>.jsonl``:
what each step replaced (the range's ``WordOpenXML``, so its look comes back
too), written by the child BEFORE the step runs. The chat's Undo puts it back,
a step only while its place still holds exactly what the change left. It holds
the client's words, so the folder is left out of backups and swept after 30 days.

Iron Jarvis never saves the document (the user does), never starts Word and
never switches Track Changes: with it on, the change shows as tracked changes
(D-32.1). The whole change is one entry in Word's own undo list, so Ctrl+Z in
Word takes it back too.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from ..core.ids import new_id
from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

log = logging.getLogger("iron_jarvis.documents.office_live")

WORKER_SUBCOMMAND = "office-worker"
DIRNAME = "office-live"
#: Bounds on one question to Word (seconds), on top of the child's own start.
WORKER_START_S = 15.0
LOOK_S, PLAN_S, APPLY_S, RESTORE_S, NOW_S = 30.0, 30.0, 120.0, 120.0, 20.0
#: A change replacing more paragraphs than this is shown on a card first, even
#: when edits are already allowed in this chat.
PARAGRAPHS_CARD = 3
UNDO_KEEP_DAYS = 30
UNDO_KIND = "office_live_restore"
APPS = ("excel", "word", "powerpoint")
_PROCESS = {"excel.exe": "excel", "winword.exe": "word", "powerpnt.exe": "powerpoint"}
NOT_WINDOWS = "Working in an open Word document needs Word on Windows."
NO_ANSWER = (
    "Word did not answer in time. If a dialog box is open in Word, close it and try again."
)
EDIT_OPS = ("replace_range", "insert_after", "set_style", "set_cell")
#: "off" = never start the child (the test suite: a test must not look into the
#: developer's own Word). The tests of the real Word take it away.
OFF_ENV = "IRONJARVIS_OFFICE_LIVE"
#: Forces what :func:`apps_seen` says: "0" (nothing runs), "1" (all three), or
#: names ("word,powerpoint"). The test suite sets "0".
SEEN_ENV = "IRONJARVIS_OFFICE_SEEN"
SEEN_TTL_S = 5.0


# ------------------------------------------------------------------ the child --


def _worker_argv() -> "list[str]":
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.office_worker"]


def _ask_worker(request: dict, timeout: float) -> dict:
    """One request to a fresh child. BLOCKING; never raises. A child that does
    not answer is an ordinary refusal, in words."""
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": NOT_WINDOWS}
    if os.environ.get(OFF_ENV) == "off":
        return {"ok": False, "code": "off", "error": "Working in an open Word document is turned off here."}
    from ..core import procs  # noqa: PLC0415

    try:
        result = procs.run(_worker_argv(), timeout=timeout + WORKER_START_S, input=json.dumps(request).encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 — a refused spawn
        return {"ok": False, "code": "no_child", "error": f"Iron Jarvis could not start its Office helper ({type(exc).__name__})."}
    if result.timed_out:
        return {"ok": False, "code": "no_answer", "error": NO_ANSWER, "timed_out": True}
    try:
        out = json.loads((result.stdout or b"").decode("utf-8", errors="replace") or "null")
    except Exception:  # noqa: BLE001
        out = None
    if not isinstance(out, dict):
        return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's Office helper stopped without an answer."}
    return out


async def ask(request: dict, timeout: float) -> dict:
    return await asyncio.to_thread(_ask_worker, request, timeout)


_RUNNING: "tuple[float, dict]" = (0.0, {})


def apps_running() -> "dict[str, bool]":
    """Which of Excel, Word and PowerPoint run on this PC (one process listing
    for all three, remembered 3 s). BLOCKING; never raises."""
    global _RUNNING
    now = time.monotonic()
    if now - _RUNNING[0] < 3.0 and _RUNNING[1]:
        return dict(_RUNNING[1])
    found = {a: False for a in APPS}
    if sys.platform == "win32":
        try:
            import psutil  # noqa: PLC0415

            for p in psutil.process_iter(["name"]):
                app = _PROCESS.get(str(p.info.get("name") or "").lower())
                if app:
                    found[app] = True
        except Exception:  # noqa: BLE001
            pass
    _RUNNING = (now, found)
    return dict(found)


_SEEN: dict = {"at": 0.0, "value": {}, "thread": None}


def apps_seen() -> "dict[str, bool]":
    """Which of the three run, WITHOUT waiting: the last answer, refreshed in
    the background when older than a few seconds (the first call waits at most
    80 ms). Safe on the event loop."""
    import threading  # noqa: PLC0415

    forced = os.environ.get(SEEN_ENV)
    if forced is not None and forced.strip() != "":
        f = forced.strip().lower()
        return {a: (f == "1" or a in {x.strip() for x in f.split(",")}) for a in APPS}
    if sys.platform != "win32":
        return {a: False for a in APPS}
    now = time.monotonic()
    t = _SEEN["thread"]
    if now - _SEEN["at"] > SEEN_TTL_S and (t is None or not t.is_alive()):
        first = _SEEN["at"] == 0.0

        def look() -> None:
            _SEEN["value"] = apps_running()
            _SEEN["at"] = time.monotonic()

        t = threading.Thread(target=look, name="office-seen", daemon=True)
        _SEEN["thread"] = t
        t.start()
        if first:
            t.join(0.08)
    return {a: bool((_SEEN["value"] or {}).get(a)) for a in APPS}


def word_seen() -> bool:
    return apps_seen()["word"]


# -------------------------------------------------------------------- folders --


def live_dir(home: "str | Path", part: str) -> Path:
    d = Path(home) / DIRNAME / part
    d.mkdir(parents=True, exist_ok=True)
    return d


def sweep(home: "str | Path") -> None:
    """Remove undo records older than 30 days. BLOCKING; never raises."""
    now = time.time()
    try:
        for f in (Path(home) / DIRNAME / "undo").iterdir():
            try:
                if now - f.stat().st_mtime <= UNDO_KEEP_DAYS * 86400:
                    continue
                if f.is_dir():
                    shutil.rmtree(f, ignore_errors=True)
                else:
                    f.unlink()
            except OSError:
                continue
    except OSError:
        pass


def _read_refusal(path: str) -> str:
    """Why Jarvis may not read the document open from *path*, or "" (the same
    judge as an open workbook's: only a saved local file has a folder; a check
    that fails is a refusal)."""
    from .excel_live import _read_refusal as judge  # noqa: PLC0415

    return judge(path)


def hide_unreadable(out: dict) -> None:
    """Take out of a look's answer everything about a document open from a
    folder Jarvis may not read: its place, its selection and its words. Only
    its NAME stays, so the user can be told why. BLOCKING; changes *out*."""
    hidden: set[str] = set()
    docs = out.get("documents")
    for i, d in enumerate(docs if isinstance(docs, list) else []):
        if isinstance(d, dict) and _read_refusal(str(d.get("path") or "")):
            hidden.add(str(d.get("name") or ""))
            docs[i] = {"name": d.get("name"), "not_readable": True, "active": bool(d.get("active"))}
    sel = out.get("selection")
    if isinstance(sel, dict) and (_read_refusal(str(sel.get("path") or "")) or str(sel.get("document") or "") in hidden):
        out["selection"] = {"document": sel.get("document"), "not_readable": True}


# ------------------------------------------------------------------ rendering --


def _clip(text: Any, cap: int) -> str:
    t = str(text or "")
    return t if len(t) <= cap else t[:cap] + "..."


def render_look(out: dict) -> str:
    lines: list[str] = []
    docs = [d for d in out.get("documents") or [] if isinstance(d, dict)]
    for name in out.get("protected_view") or []:
        lines.append(f"open in Protected View (cannot be read or changed until the user presses Enable Editing): {name}")
    if not docs:
        lines.insert(0, "Word is not open on this PC (or no document is open in it)." if not out.get("word_open")
                     else "Word is open, but no document is open in it that Jarvis can work in.")
        return "\n".join(lines)
    for d in docs:
        if d.get("not_readable"):
            lines.append(f"open document: {d.get('name')} (in a folder that is not one Jarvis may read, so nothing in it is shown)")
            continue
        tags = []
        if d.get("active"):
            tags.append("in front")
        if not d.get("saved", True):
            tags.append("has unsaved changes")
        if d.get("track_changes"):
            tags.append("Track Changes on")
        if d.get("read_only"):
            tags.append("read-only")
        if d.get("protected"):
            tags.append("protected: cannot be changed")
        lines.append(f"open document: {d.get('name')}" + (f" ({', '.join(tags)})" if tags else ""))
    sel = out.get("selection") or {}
    if sel.get("not_readable"):
        lines.append(f"selected now: in {sel.get('document')} (not shown)")
        return "\n".join(lines)
    if not sel:
        return "\n".join(lines)
    lines.append("")
    if sel.get("empty"):
        lines.append(f"In {sel.get('document')} nothing is selected; the cursor is at place {sel.get('start')}.")
    else:
        lines.append(f"Selected now in {sel.get('document')}: places {sel.get('start')}-{sel.get('end')}"
                     + (" (cut: ask for less)" if sel.get("cut") else "") + ". The selected text:")
        lines.append("<<<")
        lines.append(str(sel.get("text") or ""))
        lines.append(">>>")
    holds = [f"{sel[k]} {w}" for k, w in (("fields", "field(s)"), ("content_controls", "content control(s)"),
                                          ("comments", "comment(s)"), ("pictures", "picture(s)"),
                                          ("tracked_changes", "tracked change(s)")) if sel.get(k)]
    if holds:
        lines.append("The selection holds " + ", ".join(holds) + ": Jarvis does not change those parts.")
    paras = [p for p in sel.get("paragraphs") or [] if isinstance(p, dict)]
    if paras:
        lines.append("Paragraphs around it ([start-end] style; the text without its paragraph mark; * = selected):")
        for p in paras:
            star = "* " if p.get("selected") else "  "
            lines.append(f"{star}[{p.get('start')}-{p.get('end')}] ({p.get('style') or 'no style'}) "
                         + _clip(p.get("text"), 1500).replace("\n", " / ") + (" (cut)" if p.get("cut") else ""))
    table = sel.get("table")
    if isinstance(table, dict):
        lines.append(f"The selection is in table {table.get('table')}, row {table.get('row')}, column {table.get('column')} "
                     f"({table.get('rows')} rows, {table.get('columns')} columns). Its cells:")
        for c in table.get("cells") or []:
            lines.append(f"  row {c.get('row')}, column {c.get('column')}: {_clip(c.get('text'), 300)}")
    lines.append("This document tracks changes: a change shows as tracked changes." if sel.get("track_changes")
                 else "Track Changes is off in this document.")
    lines.append("To change it, word_live_edit with these places; 'expect' is the exact text there now.")
    return "\n".join(lines)


_OP_WORDS = {
    "replace_range": ("text changed in {n} place", "text changed in {n} places"),
    "insert_after": ("{n} paragraph added", "{n} paragraphs added"),
    "set_style": ("{n} style changed", "{n} styles changed"),
    "set_cell": ("{n} table cell", "{n} table cells"),
}


def change_summary(out: dict) -> str:
    """One short phrase for the chat's change card, from the steps made."""
    counts: dict[str, int] = {}
    for s in out.get("steps") or []:
        if isinstance(s, dict) and s.get("op") in _OP_WORDS:
            counts[s["op"]] = counts.get(s["op"], 0) + 1
    parts = [(_OP_WORDS[op][0] if n == 1 else _OP_WORDS[op][1]).format(n=n) for op, n in counts.items()]
    return "; ".join(parts)[:200] or "1 change"


# ---------------------------------------------------------------------- tools --


class WordLiveLookTool(Tool):
    name = "word_live_look"
    description = (
        "Look at Word as it is open on the user's PC RIGHT NOW (unsaved changes included): which documents are "
        "open, what is SELECTED (its text and its places), the paragraphs around it with their styles, the table "
        "it is in, and whether Track Changes is on. Use this, not read_document, whenever the user talks about a "
        "document they have open in Word, 'this paragraph', 'the selected text' or 'what I highlighted'. Look "
        "first, then change it with word_live_edit using the places this gives."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "document": {"type": "string", "description": "File name or full path of an open document (default: the one in front)"},
            "around": {"type": "integer", "description": "Paragraphs to show before and after the selection (default 2, at most 12)"},
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        req = {"op": "look", **{k: args[k] for k in ("document", "around") if args.get(k) not in (None, "")}}
        out = await ask(req, LOOK_S)
        if not out.get("ok"):
            return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
        await asyncio.to_thread(hide_unreadable, out)
        data = {k: out[k] for k in ("word_open", "documents", "selection", "protected_view") if k in out}
        return ToolResult(ok=True, output=render_look(out), data=data)


_EDIT_HELP = (
    "Change a document that is OPEN in Word on the user's PC, in place. Look first (word_live_look): every step "
    "names its place by the 'start' and 'end' the look gave and 'expect', the exact text there now; a step whose "
    "place no longer holds 'expect' is refused, so look again. The steps are made ALL OR NOTHING. The user can "
    "undo the whole call from the chat, and one Ctrl+Z in Word takes it back too. Nothing is saved: the user "
    "saves. Track Changes is never switched: when the document tracks changes, the change shows as tracked "
    "changes. Steps (each {op, ...}):\n"
    "replace_range {start, end, expect, text} - rewrite that text (a new line in 'text' starts a new paragraph; "
    "an empty text removes it). To rewrite a whole paragraph, use its start and end from the look (its mark and "
    "its look are kept).\n"
    "insert_after {start, end, expect, text} - add new paragraph(s) after the paragraph that ends at 'end', in "
    "its style.\n"
    "set_style {start, end, expect, style} - a paragraph style (such as 'Heading 2') on those paragraphs.\n"
    "set_cell {table, row, column, expect, text} - one cell of a table (numbers from the look).\n"
    "Fields (page numbers, dates, links), content controls, comments, footnotes, pictures and text that already "
    "holds tracked changes are refused: choose the text around them."
)


class WordLiveEditTool(Tool):
    name = "word_live_edit"
    description = _EDIT_HELP
    input_schema = {
        "type": "object",
        "properties": {
            "document": {"type": "string", "description": "File name or full path of an open document (default: the one in front)"},
            "ops": {
                "type": "array",
                "description": "The steps (at most 30)",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": list(EDIT_OPS)},
                        "start": {"type": "integer"}, "end": {"type": "integer"},
                        "expect": {"type": "string"}, "text": {"type": "string"}, "style": {"type": "string"},
                        "table": {"type": "integer"}, "row": {"type": "integer"}, "column": {"type": "integer"},
                    },
                    "required": ["op"],
                },
            },
        },
        "required": ["ops"],
    }
    reversibility = Reversibility.REVERSIBLE
    returns_untrusted_content = True  # its answer quotes what the text was

    def __init__(self) -> None:
        # capture_undo -> execute hand-off: the registry calls both with the
        # SAME args object (the excel_live_edit pattern).
        self._pending: dict[int, dict[str, str]] = {}
        self._plans: dict[str, tuple[float, dict]] = {}
        # The document a call's card was shown for (its full path): "the
        # document in front" is worked out ONCE, for the card.
        self._targets: dict[str, str] = {}

    @staticmethod
    def _key(args: dict[str, Any]) -> str:
        return json.dumps([args.get("document"), args.get("ops")], sort_keys=True, default=str)

    async def _plan(self, args: dict[str, Any], document: str = "") -> dict:
        key = self._key(args)
        held = self._plans.get(key)
        if held and time.monotonic() - held[0] < 20:
            return held[1]
        out = await ask({"op": "plan", "document": document or args.get("document") or "", "ops": args.get("ops")}, PLAN_S)
        if len(self._plans) > 32:
            self._plans.clear()
        self._plans[key] = (time.monotonic(), out)
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """A change that replaces more than three paragraphs is shown on a
        card even when edits are already allowed in this chat. Everything else
        follows the ordinary approval."""
        if not isinstance(args.get("ops"), list) or not args["ops"]:
            return None
        key = self._key(args)
        self._targets.pop(key, None)  # each call's card names its document afresh
        out = await self._plan(args)
        if not out.get("ok"):
            return None  # execute says why
        if out.get("path"):
            if len(self._targets) > 64:
                self._targets.pop(next(iter(self._targets)))
            self._targets[key] = str(out["path"])
        if await asyncio.to_thread(_read_refusal, str(out.get("path") or "")):
            return None
        n = int(out.get("paragraphs") or 0)
        if n > PARAGRAPHS_CARD:
            name = str(out.get("document") or "the document")
            tracked = " It shows as tracked changes." if out.get("track_changes") else ""
            return SpendCheck(ask=True, words=f"In {name}, open in Word: this replaces {n} paragraphs.{tracked} It can be undone from the chat.",
                              dont_ask_skips=True)
        return None

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        change_id = new_id("wd")
        path = await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{change_id}.jsonl")
        self._pending[id(args)] = {"change_id": change_id, "undo_path": str(path)}
        if len(self._pending) > 64:
            self._pending.pop(next(iter(self._pending)))
        return {"kind": UNDO_KIND, "pre_ref": str(path), "pre_inline": json.dumps({"change_id": change_id})}

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        words, ok = await restore(undo)
        return ToolResult(ok=ok, output=words if ok else "", error=None if ok else words)

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1: the document Word changed, by its full path as Word names it
        (the call may name it by its file name, or not at all: "the one in
        front"), for the record of file changes. "" for a document Word has
        not saved anywhere yet."""
        return str((result.data or {}).get("path") or "")

    @staticmethod
    def _unchanged(ctx: ToolContext, why: str) -> ToolResult:
        """A refusal that left the document exactly as it was, said FIRST."""
        note_turn(ctx, False)
        return ToolResult(ok=False, error=f"{UNCHANGED_LEAD} {why}")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        held = self._pending.pop(id(args), None)
        if held is None:
            cid = new_id("wd")
            held = {"change_id": cid, "undo_path": str(await asyncio.to_thread(lambda: live_dir(ctx.config.home, "undo") / f"{cid}.jsonl"))}
        ops = args.get("ops")
        if not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, error="give the steps to make in 'ops'")
        await asyncio.to_thread(sweep, ctx.config.home)
        # The document the card was shown for, not "whichever is in front now".
        plan = await self._plan(args, self._targets.pop(self._key(args), ""))
        # A refusal can quote the document's words: for a document in a folder
        # Jarvis may not read, only that is said.
        bad = await asyncio.to_thread(_read_refusal, str(plan.get("path") or ""))
        if bad:
            return self._unchanged(ctx, bad)
        if not plan.get("ok"):
            return self._unchanged(ctx, str(plan.get("error") or NO_ANSWER))
        name = str(plan.get("document") or "document")
        self._plans.clear()
        out = await ask({"op": "apply", "document": plan.get("path") or args.get("document") or "", "ops": ops,
                         "undo_path": held["undo_path"]}, APPLY_S)
        if out.get("timed_out"):
            if not await asyncio.to_thread(lambda: Path(held["undo_path"]).is_file()):
                # The child writes its undo record before its first step: with
                # none, it was stopped before it changed anything.
                return self._unchanged(ctx, NO_ANSWER)
            words, ok = await restore({"pre_ref": held["undo_path"]}, forgiving=True)
            if ok or "nothing recorded" in words:
                note_turn(ctx, False)
                return ToolResult(ok=False, error=f"{NO_ANSWER} The change was stopped part-way. {words if ok else 'Nothing had been changed yet.'}")
            note_turn(ctx, True)  # what it had done may still be in the document: never "nothing was changed"
            return ToolResult(ok=False, error=(f"{NO_ANSWER} The change was stopped part-way and could not be put back ({words}) "
                                               "What it had already done may still be in the document: look before going on."))
        if not out.get("ok"):
            if out.get("partly"):
                note_turn(ctx, True)  # something DID change and could not all be put back
                return ToolResult(ok=False, error=str(out.get("error") or NO_ANSWER))
            return self._unchanged(ctx, str(out.get("error") or NO_ANSWER))
        note_turn(ctx, True)
        summary = change_summary(out)
        lines = [f"Changed {name}, open in Word ({summary}). It is NOT saved: the user saves it in Word."]
        if out.get("track_changes"):
            lines.append("This document tracks changes, so the change shows as tracked changes (Jarvis never switches that).")
        for s in sorted((s for s in out.get("steps") or [] if isinstance(s, dict)), key=lambda s: int(s.get("n") or 0)):
            lines.append(f"{s.get('n')}. {s.get('summary') or s.get('op')}")
        changes = [c for c in out.get("changes") or [] if isinstance(c, dict)]
        if changes:
            lines.append("what changed (before -> after):")
            for c in changes[:20]:
                lines.append(f"  {c.get('where')}: {_clip(c.get('before'), 300) or '(nothing)'} -> {_clip(c.get('after'), 300) or '(nothing)'}")
        lines.append("The user can undo this whole call from the chat (Undo on the change line)."
                     + (" In Word, one Ctrl+Z also takes the whole change back." if out.get("word_undo") else ""))
        card = {"title": "Word changed", "key": f"word:{name}", "label": name, "old": None, "new": summary,
                "change_id": held["change_id"]}
        data = {"document": name, "path": out.get("path"), "steps": [str(s.get("summary") or s.get("op")) for s in out.get("steps") or []],
                "changes": changes[:40], "track_changes": bool(out.get("track_changes")), "word_change": card}
        return ToolResult(ok=True, output="\n".join(lines), data=data)


UNCHANGED_LEAD = "NOTHING WAS CHANGED in the document."
#: What the reply is given when every change this turn tried in Word failed.
UNCHANGED_NOTE = "\n\n_Note: nothing was changed in the open document this turn._"
_TURNS: "dict[str, bool]" = {}


def note_turn(ctx: Any, changed: bool) -> None:
    """Remember, per chat turn, whether a change reached Word (bounded)."""
    turn = str(getattr(ctx, "turn_id", "") or "")
    if not turn:
        return
    _TURNS[turn] = bool(_TURNS.get(turn)) or changed
    while len(_TURNS) > 256:
        _TURNS.pop(next(iter(_TURNS)))


def unchanged_note(turn_id: Any, tools_used: Any) -> str:
    """The note for a reply whose turn TRIED to change the open document and
    never did. Decided from what ran, never from the reply's words. MIRROR NOTE
    (lock-step): both chat lanes append this beside Excel's. Never raises."""
    try:
        turn = str(turn_id or "")
        if not turn or turn not in _TURNS or _TURNS[turn] or "word_live_edit" in (tools_used or []):
            return ""
        return UNCHANGED_NOTE
    except Exception:  # noqa: BLE001
        return ""


async def restore(undo: dict[str, Any], *, forgiving: bool = False) -> "tuple[str, bool]":
    """Put one live-Word change back. Returns (words, whether anything was put
    back). Never raises."""
    path = str(undo.get("pre_ref") or "")
    if not path or not await asyncio.to_thread(lambda: Path(path).is_file()):
        return "The record of that change is no longer kept, so it cannot be undone.", False
    out = await ask({"op": "restore", "undo_path": path, "forgiving": forgiving}, RESTORE_S)
    if not out.get("ok"):
        return str(out.get("error") or NO_ANSWER), False
    left = [str(x) for x in out.get("left") or []]
    n = int(out.get("restored") or 0)
    name = str(out.get("document") or "the document")
    if n == 0 and left:
        return f"Nothing in {name} was put back: " + "; ".join(left)[:500], False
    if n == 0:
        return f"Nothing in {name} needed putting back.", True
    if left:
        return f"Put back part of that change in {name}. Left as it is: " + "; ".join(left)[:500], True
    return f"{name} is back to how it was before that change.", True


# ------------------------------------------------------------------- in front --


def _word_now_of(part: Any) -> dict:
    """Word's "In front" answer from the child's names, the folder checked
    (a document Jarvis may not read is not named as workable). BLOCKING."""
    if not isinstance(part, dict):
        return {"open": False}
    if not part.get("ok"):
        return {"open": False, "busy": str(part.get("error") or NO_ANSWER)[:300]}
    if not part.get("open"):
        pv = [str(x) for x in part.get("protected_view") or []]
        return {"open": False, "busy": f"{pv[0]} is open in Protected View in Word."[:300]} if pv else {"open": False}
    name = str(part.get("document") or "")[:260]
    if _read_refusal(str(part.get("path") or "")):
        return {"open": False, "busy": f"{name} is open from a folder that is not one Jarvis may read."}
    return {"open": True, "document": name, "words": max(0, int(part.get("words") or 0)),
            "unsaved": bool(part.get("unsaved")), "others": max(0, int(part.get("others") or 0))}


def _powerpoint_now_of(part: Any) -> dict:
    if not isinstance(part, dict):
        return {"open": False}
    if not part.get("ok"):
        return {"open": False, "busy": str(part.get("error") or NO_ANSWER)[:300]}
    if not part.get("open"):
        return {"open": False}
    name = str(part.get("presentation") or "")[:260]
    if _read_refusal(str(part.get("path") or "")):
        return {"open": False, "busy": f"{name} is open from a folder that is not one Jarvis may read."}
    return {"open": True, "presentation": name, "slide": max(0, int(part.get("slide") or 0)),
            "unsaved": bool(part.get("unsaved")), "others": max(0, int(part.get("others") or 0))}


async def now() -> dict:
    """What is in front in Excel, Word and PowerPoint: names only, one child
    for all three, and none at all while none of them runs. Never raises."""
    from . import excel_live  # noqa: PLC0415

    closed = {a: {"open": False} for a in APPS}
    running = await asyncio.to_thread(apps_running)
    want = [a for a in APPS if running.get(a)]
    if not want:
        return closed
    out = await ask({"op": "now", "apps": want}, NOW_S)
    if not out.get("ok"):
        busy = str(out.get("error") or NO_ANSWER)[:300]
        return {a: ({"open": False, "busy": busy} if a in want else {"open": False}) for a in APPS}
    answer = dict(closed)
    if "excel" in want:
        answer["excel"] = await excel_live.now_of_look(out.get("excel") if isinstance(out.get("excel"), dict) else {})
    if "word" in want:
        answer["word"] = await asyncio.to_thread(_word_now_of, out.get("word"))
    if "powerpoint" in want:
        answer["powerpoint"] = await asyncio.to_thread(_powerpoint_now_of, out.get("powerpoint"))
    return answer


def office_live_tools() -> "list[Tool]":
    return [WordLiveLookTool(), WordLiveEditTool()]
