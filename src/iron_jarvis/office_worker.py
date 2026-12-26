"""The live-Office child (idea 32, phase 32-a): talks to a Word the USER has open.

The second COM child, on the contract of ``excel_worker.py``: ``documents/office_live``
starts this module as a short-lived process (``ironjarvis.exe office-worker``),
hands it ONE JSON request on stdin, reads ONE JSON answer from stdout and kills
it at its deadline. A call into Word can wait forever (a dialog box is open), and
nothing that can wait inside Windows runs in the daemon (the v1.410.2 rule). This
module and ``excel_worker.py`` are the only ones that import ``pythoncom`` /
``win32com``, and both import them inside functions, so the pure helpers at the
top load anywhere.

WHAT IT NEVER DOES. It never starts Word, PowerPoint or Excel (it only attaches
to what Windows' table of running objects already holds: no ``Dispatch``, no
``GetObject(path)``), never opens, saves or closes a document, and never
switches Track Changes (D-32.1: an edit follows the document's own setting).
The one write to disk besides the undo file: before a slide is removed, a COPY
of the deck (PowerPoint's ``SaveCopyAs``, which leaves the deck's own place and
name alone), into the folder the daemon names.

REQUESTS (``{"op": ...}``):

* ``now``      NAMES ONLY of what is in front in Excel, Word and PowerPoint, in
               ONE child for all three (the "In front" line above the chat's
               message box). Excel's part is ``excel_worker.op_look`` itself, so
               it says exactly what ``GET /excel/live/now`` says.
* ``look``     Word: the open documents, the selection's text, start and end,
               the paragraphs around it with their styles, the table it is in,
               Track Changes on or off.
* ``plan``     check a list of edit steps against the document as it is now
               and say what they would touch; changes nothing.
* ``apply``    make the steps, ALL OR NOTHING. Before each step the text it
               replaces is written to the undo file (the range's
               ``WordOpenXML``, so its look comes back too). The whole change is
               ONE entry in Word's own undo list (``Application.UndoRecord``).
* ``restore``  put one ``apply`` back, a step only while its place still holds
               exactly what the change left there.

Steps (each ``{"op": ...}``; places are Word's character positions, as ``look``
gave them):

* ``replace_range {start, end, expect, text}``  refused when the range no longer
  holds ``expect``; an empty ``text`` removes it.
* ``insert_after {start, end, expect, text}``   new paragraph(s) after the
  paragraph that ends the range, in its style.
* ``set_style {start, end, expect, style}``     a paragraph style on the
  paragraphs of the range.
* ``set_cell {table, row, column, expect, text}``  one cell of a table.

Fields, content controls, comments, footnotes, pictures, text that already holds
tracked changes, protected documents and documents in Protected View are refused
in words: Jarvis changes plain text, and only what it can put back.

POWERPOINT (32-b): a request with ``"app": "powerpoint"`` works in the deck open
in PowerPoint with the same four requests (``look``, ``plan``, ``apply``,
``restore``) and the same contract; its steps and their Undo are described at
the PowerPoint section below. ``restore`` goes to the program its own undo
record names.

Every answer is ``{"ok": bool, ...}``; a refusal carries ``error`` (one plain
sentence) and ``code``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any

# --------------------------------------------------------------- pure helpers --

STEP_OPS = ("replace_range", "insert_after", "set_style", "set_cell")
MAX_OPS = 30
MAX_STEP_CHARS = 20_000
#: Undo records are capped per change: one range's look kept for Undo, in bytes.
MAX_XML_CHARS = 4_000_000
LOOK_TEXT_CHARS = 6_000
PARA_CHARS = 1_500
AROUND_DEFAULT, AROUND_MAX = 2, 12
SELECTED_PARAS_MAX = 40
TABLE_CELLS_MAX = 200
#: Text compared before and after a change's place, so an Undo never writes
#: into a place that moved (the user typed above it since).
CONTEXT_CHARS = 16
UNDO_LABEL = "Iron Jarvis change"
UNDO_BACK_LABEL = "Iron Jarvis Undo"
WORD_ENDINGS = (".docx", ".docm", ".doc", ".dotx", ".dotm", ".dot", ".rtf", ".odt")
#: How Windows' table of running objects names a running Word (Word.Application's class), lower case.
WORD_CLASS_ENTRY = "!{000209ff-0000-0000-c000-000000000046}"

# Word's own numbers (WdInformation, WdStyleType, WdProtectionType).
WD_WITHIN_TABLE = 12
WD_START_ROW, WD_START_COLUMN = 13, 16
WD_IN_FIELD_CODE, WD_IN_FIELD_RESULT, WD_IN_CONTENT_CONTROL = 44, 45, 46
WD_NO_PROTECTION = -1
WD_PARAGRAPH_STYLES = (1, 5, 6)  # paragraph, paragraph only, linked
PARA_FORMAT_KEYS = (
    "LeftIndent", "RightIndent", "FirstLineIndent", "SpaceBefore", "SpaceAfter",
    "Alignment", "LineSpacingRule", "LineSpacing",
    "KeepWithNext", "KeepTogether", "PageBreakBefore", "WidowControl",
)
#: What a paragraph's look is compared by, before a style change and after its
#: Undo: Undo says "put back" only when every one of these reads as it did.
FONT_KEYS = ("Bold", "Italic", "Underline", "Color", "Name", "Size", "HighlightColorIndex", "StrikeThrough")
WORD_LOOK_KEYS = ("Bold", "Italic", "Underline", "Color")
LOOK_WORDS_MAX = 80
WD_UNDEFINED = 9999999  # Word's answer for "mixed"

CHANGED_WORDS = (
    "the text at that place is not what was read any more (it was changed since, or the places moved). "
    "Look again (word_live_look) and use the new places"
)


class Refusal(Exception):
    """A request Word cannot or must not do, said in one plain sentence."""

    def __init__(self, words: str, code: str = "refused") -> None:
        super().__init__(words)
        self.words, self.code = words, code


def norm_text(s: Any) -> str:
    """Word's text as plain text: a paragraph mark or a line break is a new
    line, a table cell's end mark is gone. Pure."""
    t = str(s or "")
    t = t.replace("\r\x07", "\n").replace("\x07", "")
    return t.replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n")


def word_text(s: Any) -> str:
    """Plain text as Word writes it: each new line is a new paragraph. Pure."""
    t = str(s or "").replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in t if ch == "\n" or ch == "\t" or ord(ch) >= 32).replace("\n", "\r")


def word_len(s: str) -> int:
    """How many places Word counts for *s* (UTF-16 units). Pure."""
    return len(s.encode("utf-16-le")) // 2


def _int(op: dict, key: str, n: int, *, least: int = 0) -> int:
    v = op.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v or int(v) < least:
        raise Refusal(f"step {n} ({op.get('op')}) needs '{key}' as a whole number of at least {least}", "bad_step")
    return int(v)


def _str(op: dict, key: str, n: int, *, empty: bool = True) -> str:
    v = op.get(key)
    if not isinstance(v, str) or (not empty and not v.strip()):
        raise Refusal(f"step {n} ({op.get('op')}) needs '{key}' as text", "bad_step")
    if len(v) > MAX_STEP_CHARS:
        raise Refusal(f"step {n} ({op.get('op')}): '{key}' is longer than {MAX_STEP_CHARS} characters; make it several steps", "bad_step")
    return v


def check_steps(ops: Any) -> "list[dict]":
    """The steps, checked for shape before Word is asked anything. Two steps
    on overlapping text are refused: each step's place is read from the
    document as it was looked at. Pure."""
    if not isinstance(ops, list) or not ops:
        raise Refusal("give at least one step in 'ops'", "bad_step")
    if len(ops) > MAX_OPS:
        raise Refusal(f"at most {MAX_OPS} steps in one change", "bad_step")
    out: list[dict] = []
    for n, op in enumerate(ops, start=1):
        if not isinstance(op, dict) or op.get("op") not in STEP_OPS:
            raise Refusal(f"step {n} has no known 'op' (one of: {', '.join(STEP_OPS)})", "bad_step")
        kind = str(op["op"])
        step: dict[str, Any] = {"op": kind, "n": n, "expect": _str(op, "expect", n)}
        if kind == "set_cell":
            for key in ("table", "row", "column"):
                step[key] = _int(op, key, n, least=1)
            step["text"] = _str(op, "text", n)
        else:
            step["start"], step["end"] = _int(op, "start", n), _int(op, "end", n)
            if step["end"] < step["start"]:
                raise Refusal(f"step {n} ({kind}): 'end' comes before 'start'", "bad_step")
            if kind == "set_style":
                step["style"] = _str(op, "style", n, empty=False).strip()
            else:
                step["text"] = _str(op, "text", n, empty=(kind == "replace_range"))
        out.append(step)
    spans = sorted((s["start"], s["end"], s["n"]) for s in out if "start" in s and s["op"] != "set_style")
    for (a1, b1, n1), (a2, _b2, n2) in zip(spans, spans[1:]):
        if a2 < b1 or (a2 == a1 and a2 == b1):
            raise Refusal(f"steps {n1} and {n2} change the same text; make them one step", "bad_step")
    return out


def read_undo(path: str) -> "tuple[dict, list[dict]]":
    """The undo file as (head, steps in the order they were made): each step
    ``{"i", "inverse", "after"}``, where a step with no ``after`` was cut off
    part-way. A line cut off by a kill is skipped. Pure."""
    head: dict = {}
    steps: dict[int, dict] = {}
    order: list[int] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if "head" in row:
                head = row["head"] if isinstance(row["head"], dict) else {}
            elif "inverse" in row:
                i = int(row["i"])
                if i not in steps:
                    order.append(i)
                steps.setdefault(i, {"i": i})["inverse"] = row["inverse"]
            elif "after" in row:
                steps.setdefault(int(row["i"]), {"i": int(row["i"])})["after"] = row["after"]
    return head, [steps[i] for i in order if "inverse" in steps[i]]


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


_DOC_ENDING = re.compile(r"\.(?:docx|docm|doc|dotx|dotm|dot|rtf|odt|txt)$")


def doc_stem(name: str) -> str:
    """A document's name without its Word ending (only that). Pure."""
    return _DOC_ENDING.sub("", name.lower())


# ------------------------------------------------------------------ attaching --

_BUSY = {-2147418111, -2147417846, -2146777998}
BUSY_WORDS = (
    "Word is busy and did not take the request. Close the dialog box that is open in Word "
    "(or finish what you are typing in it), then try again."
)


def _rot_miss_hint(program: str) -> str:
    return (
        f"{program} is running on this PC, but Iron Jarvis could not attach to it. "
        f"Close any open modal dialog box in {program}, and check that {program} "
        "and Iron Jarvis run at the same Windows privilege level (neither started "
        "as Administrator while the other is not), then try again."
    )


def _office_process_running(app_key: str) -> bool:
    """True when the Windows process for *app_key* (``word``/``powerpoint``/``excel``)
    is detected even though COM ROT missed it. Never raises."""
    if sys.platform != "win32":
        return False
    try:
        from .excel_worker import _running_office_processes  # noqa: PLC0415

        return bool(_running_office_processes().get(app_key))
    except Exception:  # noqa: BLE001
        return False


def _com():
    import pythoncom  # noqa: PLC0415
    import win32com.client as wc  # noqa: PLC0415

    return pythoncom, wc


def _is_busy(exc: BaseException) -> bool:
    return getattr(exc, "hresult", None) in _BUSY or (
        isinstance(getattr(exc, "excepinfo", None), tuple) and len(exc.excepinfo) > 5 and exc.excepinfo[5] in _BUSY  # type: ignore[attr-defined]
    )


def _word_words(exc: BaseException) -> str:
    """Word's own message from a COM error, else the error's name."""
    info = getattr(exc, "excepinfo", None)
    if isinstance(info, tuple) and len(info) > 2 and info[2]:
        return str(info[2]).strip()
    return type(exc).__name__


def _active(prog_id: str) -> Any:
    """The running application registered as *prog_id*, or None. Never
    starts one."""
    _pythoncom, wc = _com()
    try:
        return wc.GetActiveObject(prog_id)
    except Exception:  # noqa: BLE001 — none running
        return None


def _rot_documents() -> "list[Any]":
    """Every Word document Windows' table of running objects names by its
    file, and every running Word it names by Word's class (a second Word, or
    one started by another program), never opened. A document never saved has
    no file, so its Word is reached by its class or through a saved document
    (H-26: ``_docs`` lists every document of each Word reached)."""
    pythoncom, wc = _com()
    out: list[Any] = []
    try:
        rot = pythoncom.GetRunningObjectTable()
        ctx = pythoncom.CreateBindCtx(0)
        for mk in rot:
            try:
                name = str(mk.GetDisplayName(ctx, None)).lower()
            except Exception:  # noqa: BLE001
                continue
            if not name.endswith(WORD_ENDINGS) and not name.startswith(WORD_CLASS_ENTRY):
                continue
            try:
                obj = wc.Dispatch(rot.GetObject(mk).QueryInterface(pythoncom.IID_IDispatch))
                if "word" in str(obj.Application.Name).lower():
                    out.append(obj)
            except Exception:  # noqa: BLE001 — not Word's, or gone
                continue
    except Exception:  # noqa: BLE001
        pass
    return out


def _z_order() -> "dict[int, int]":
    try:
        import win32gui  # noqa: PLC0415

        seen: list[int] = []
        win32gui.EnumWindows(lambda h, _: seen.append(h) or True, None)
        return {h: i for i, h in enumerate(seen)}
    except Exception:  # noqa: BLE001
        return {}


def _docs() -> "tuple[list[tuple[Any, Any]], list[str], bool]":
    """(the open documents as (app, document) front-most first, the names
    open in Protected View, whether Word runs at all). Never starts Word."""
    pairs: dict[str, tuple[Any, Any]] = {}
    apps: list[Any] = []
    protected: list[str] = []

    def add_word(app: Any) -> None:
        # Every document open in this Word, its own active one first: a Word
        # reached only through the table is listed whole, so a never-saved
        # Document1 in it is seen (H-26), not only the saved one that led here.
        if any(app == a for a in apps):
            return
        apps.append(app)
        listed: list[Any] = []
        try:
            listed.append(app.ActiveDocument)
        except Exception:  # noqa: BLE001 — no document open
            pass
        try:
            listed.extend(app.Documents)
        except Exception:  # noqa: BLE001
            pass
        for doc in listed:
            try:
                pairs.setdefault(os.path.normcase(str(doc.FullName)), (app, doc))
            except Exception:  # noqa: BLE001
                continue

    front = _active("Word.Application")
    if front is not None:
        add_word(front)
    for obj in _rot_documents():
        try:
            app = obj.Application  # a document's Word, or a Word itself
            add_word(app)
        except Exception:  # noqa: BLE001
            continue
        try:  # the document that led here, if its Word's list did not answer
            pairs.setdefault(os.path.normcase(str(obj.FullName)), (app, obj))
        except Exception:  # noqa: BLE001 — a Word itself has no FullName
            continue
    for app in apps[:4]:
        try:
            for w in app.ProtectedViewWindows:
                try:
                    cap = str(w.Document.Name)
                except Exception:  # noqa: BLE001
                    cap = str(w.Caption)
                if cap not in protected:
                    protected.append(cap)
        except Exception:  # noqa: BLE001
            continue
    order = _z_order()

    def rank(pair: "tuple[Any, Any]") -> int:
        try:
            return order.get(int(pair[1].ActiveWindow.Hwnd), 1 << 30)
        except Exception:  # noqa: BLE001
            return 1 << 30

    # No window order known: the order listed stands (the sort keeps it), so
    # Word's own active document goes first, the Word that answers first first.
    docs = sorted(pairs.values(), key=rank)
    return docs, protected, bool(apps)


def _find_doc(docs: "list[tuple[Any, Any]]", ref: Any, protected: "list[str]", *, exact: bool = False,
              program: str = "Word", thing: str = "document", none_code: str = "no_word",
              stem: Any = None) -> "tuple[Any, Any]":
    """The document *ref* names (a full path, a file name, or a name without
    its ending); with no *ref*, the front-most. ``exact``: only the document
    open from exactly that place. ``program``/``thing``/``none_code``/``stem``
    say it for PowerPoint's decks (32-b); Word's words are the default."""
    stem = stem or doc_stem
    want = str(ref or "").strip()
    if want and any(stem(p) == stem(os.path.basename(want)) or p == want for p in protected):
        raise Refusal(
            f"'{os.path.basename(want)}' is open in Protected View. Press Enable Editing in {program} first.", "protected_view"
        )
    if not docs:
        if protected:
            raise Refusal(f"The only {thing} open in {program} is in Protected View. Press Enable Editing in {program} first.", "protected_view")
        if _office_process_running(program.lower()):
            raise Refusal(_rot_miss_hint(program), none_code)
        raise Refusal(f"No {thing} is open in {program} on this PC. Open it in {program} first.", none_code)
    if not want:
        return docs[0]
    hits = [(a, d) for a, d in docs if _same_path(str(d.FullName), want)]
    low = want.lower()
    if not hits and not exact:
        hits = [(a, d) for a, d in docs if str(d.Name).lower() == low]
    if not hits and not exact:
        hits = [(a, d) for a, d in docs if stem(str(d.Name)) == stem(low)]
    if not hits and exact:
        raise Refusal(f"'{os.path.basename(want)}' is not open in {program} now, so the change made in it cannot be put back.", "no_such_document")
    if not hits:
        names = ", ".join(sorted(str(d.Name) for _, d in docs)[:12])
        raise Refusal(f"No open {thing} is called '{want}'. Open in {program} now: {names}.", "no_such_document")
    if len(hits) > 1:
        raise Refusal(f"More than one open {thing} is called '{want}'. Give its full path.", "ambiguous_document")
    return hits[0]


def _looked_doc(docs: "list[tuple[Any, Any]]", looked: dict, protected: "list[str]", *, program: str = "Word",
                thing: str = "document", none_code: str = "no_word", stem: Any = None) -> "tuple[Any, Any]":
    """H-23: the document the daemon's look READ, and only it: open from
    exactly the place the look named (by its name only for a stand-in that
    gave no place). Gone: refused. A look of "the one in front" (``front``)
    whose document is no longer in front: refused, never moved to the one in
    front now. Before anything is changed."""
    stem = stem or doc_stem
    path = str(looked.get("path") or "").strip()
    name = str(looked.get("name") or "").strip() or os.path.basename(path)
    if not docs:
        if protected:
            raise Refusal(f"The only {thing} open in {program} is in Protected View. Press Enable Editing in {program} first.", "protected_view")
        if _office_process_running(program.lower()):
            raise Refusal(_rot_miss_hint(program), none_code)
        raise Refusal(f"No {thing} is open in {program} on this PC. Open it in {program} first.", none_code)
    if path:
        hits = [(a, d) for a, d in docs if _same_path(str(d.FullName), path)]
    else:
        hits = [(a, d) for a, d in docs if str(d.Name).lower() == name.lower()]
    if not hits:
        if any(p == name or stem(p) == stem(name) for p in protected):
            raise Refusal(f"'{name}' is open in Protected View. Press Enable Editing in {program} first.", "protected_view")
        raise Refusal(f"'{name}', the {thing} the look read, is no longer open in {program}. Look again.", "looked_gone")
    if len(hits) > 1:
        raise Refusal(f"More than one open {thing} is called '{name}'. Give its full path.", "ambiguous_document")
    if looked.get("front") and hits[0][1] is not docs[0][1]:
        raise Refusal(f"'{name}', the {thing} the look read, is no longer the one in front in {program} "
                      f"('{docs[0][1].Name}' is in front now). Look again before changing it.", "looked_moved")
    return hits[0]


def _doc_of(req: dict, docs: "list[tuple[Any, Any]]", protected: "list[str]") -> "tuple[Any, Any]":
    """The document a plan or a change is for: the one the look read when the
    daemon names it (``looked``, H-23), else as ``document`` names it."""
    looked = req.get("looked")
    if isinstance(looked, dict):
        return _looked_doc(docs, looked, protected)
    return _find_doc(docs, req.get("document"), protected)


def _guard_doc(doc: Any) -> None:
    if bool(doc.ReadOnly):
        raise Refusal(f"'{doc.Name}' is open read-only in Word, so it cannot be changed.", "read_only")
    try:
        prot = int(doc.ProtectionType)
    except Exception:  # noqa: BLE001
        prot = WD_NO_PROTECTION
    if prot != WD_NO_PROTECTION:
        raise Refusal(f"'{doc.Name}' is protected in Word (Restrict Editing), so Jarvis does not change it.", "protected")


def _track(doc: Any) -> bool:
    try:
        return bool(doc.TrackRevisions)
    except Exception:  # noqa: BLE001
        return False


# ----------------------------------------------------------------------- look --


def _doc_info(doc: Any, front_key: str) -> dict:
    info: dict[str, Any] = {"name": str(doc.Name), "path": str(doc.FullName)}
    for key, read in (("saved", lambda: bool(doc.Saved)), ("read_only", lambda: bool(doc.ReadOnly)),
                      ("track_changes", lambda: _track(doc)),
                      ("protected", lambda: int(doc.ProtectionType) != WD_NO_PROTECTION)):
        try:
            info[key] = read()
        except Exception:  # noqa: BLE001
            info[key] = False
    info["active"] = os.path.normcase(str(doc.FullName)) == front_key
    return info


def _para_view(p: Any, selected: bool) -> dict:
    r = p.Range
    start, end = int(r.Start), int(r.End)
    text = norm_text(r.Text)
    if text.endswith("\n"):
        text, end = text[:-1], end - 1  # the paragraph's own text, its mark left alone
    one: dict[str, Any] = {"start": start, "end": end, "text": text[:PARA_CHARS]}
    if len(text) > PARA_CHARS:
        one["cut"] = True
    try:
        one["style"] = str(p.Style.NameLocal)
    except Exception:  # noqa: BLE001
        try:
            one["style"] = str(p.Style)
        except Exception:  # noqa: BLE001
            pass
    if selected:
        one["selected"] = True
    return one


def _selection_of(doc: Any, around: int) -> dict:
    try:
        sel = doc.ActiveWindow.Selection
    except Exception:  # noqa: BLE001
        sel = doc.Windows(1).Selection
    start, end = int(sel.Start), int(sel.End)
    rng = doc.Range(start, end)
    text = norm_text(rng.Text)
    if text.endswith("\n") and end > start:
        text, end = text[:-1], end - 1  # a whole paragraph selected: its text, not its mark
    out: dict[str, Any] = {"start": start, "end": end, "text": text[:LOOK_TEXT_CHARS], "empty": start == end}
    if len(text) > LOOK_TEXT_CHARS:
        out["cut"] = True
    for key, coll in (("fields", "Fields"), ("content_controls", "ContentControls"), ("comments", "Comments"),
                      ("pictures", "InlineShapes"), ("tracked_changes", "Revisions")):
        try:
            n = int(getattr(rng, coll).Count)
            if n:
                out[key] = n
        except Exception:  # noqa: BLE001
            continue
    paras: list[dict] = []
    try:
        chosen = rng.Paragraphs
        first, count = chosen(1), int(chosen.Count)
        before: list[dict] = []
        p = first.Previous(1)
        while p is not None and len(before) < around:
            before.insert(0, _para_view(p, False))
            p = p.Previous(1)
        paras.extend(before)
        for k in range(1, min(count, SELECTED_PARAS_MAX) + 1):
            paras.append(_para_view(chosen(k), True))
        p = chosen(count).Next(1)
        n = 0
        while p is not None and n < around:
            paras.append(_para_view(p, False))
            p, n = p.Next(1), n + 1
    except Exception:  # noqa: BLE001 — a selection in a picture or a frame
        pass
    out["paragraphs"] = paras
    try:
        if bool(sel.Information(WD_WITHIN_TABLE)):
            index = int(doc.Range(0, start).Tables.Count) or 1
            table = doc.Tables(index)
            out["table"] = {"table": index, "row": int(sel.Information(WD_START_ROW)), "column": int(sel.Information(WD_START_COLUMN)),
                            "rows": int(table.Rows.Count), "columns": int(table.Columns.Count), "cells": _cells(table)}
    except Exception:  # noqa: BLE001
        pass
    return out


def _cells(table: Any) -> "list[dict]":
    cells: list[dict] = []
    for c in table.Range.Cells:
        if len(cells) >= TABLE_CELLS_MAX:
            break
        cells.append({"row": int(c.RowIndex), "column": int(c.ColumnIndex), "text": norm_text(c.Range.Text).rstrip("\n")[:300]})
    return cells


def op_look(req: dict) -> dict:
    docs, protected, running = _docs()
    if not docs:
        out_empty: dict[str, Any] = {"ok": True, "word_open": running, "documents": [], "protected_view": protected}
        if not running and _office_process_running("word"):
            out_empty["process_running"] = True
            out_empty["hint"] = _rot_miss_hint("Word")
        return out_empty
    app, doc = _find_doc(docs, req.get("document"), protected)
    front_key = os.path.normcase(str(docs[0][1].FullName))
    out: dict[str, Any] = {"ok": True, "word_open": True, "protected_view": protected}
    if req.get("only"):
        out["documents"] = [_doc_info(doc, front_key)]
    else:
        out["documents"] = [_doc_info(d, front_key) for _a, d in docs[:30]]
    try:
        around = max(0, min(int(req.get("around") if req.get("around") is not None else AROUND_DEFAULT), AROUND_MAX))
    except (TypeError, ValueError):
        around = AROUND_DEFAULT
    sel = _selection_of(doc, around)
    out["selection"] = {"document": str(doc.Name), "path": str(doc.FullName), "track_changes": _track(doc), **sel}
    return out


# ------------------------------------------------------------------------ now --


def _excel_now() -> dict:
    from . import excel_worker  # noqa: PLC0415 - the same child, Excel's own look

    for attempt in range(3):
        try:
            return excel_worker.op_look({})
        except excel_worker.Refusal as r:
            return {"ok": False, "code": r.code, "error": r.words}
        except Exception as exc:  # noqa: BLE001
            if not excel_worker._is_busy(exc) or attempt == 2:
                return {"ok": False, "code": "busy" if excel_worker._is_busy(exc) else "excel_refused",
                        "error": excel_worker.BUSY_WORDS if excel_worker._is_busy(exc) else f"Excel refused: {excel_worker._excel_words(exc)}"}
            time.sleep(0.4 * (attempt + 1))
    return {"ok": False, "code": "busy", "error": excel_worker.BUSY_WORDS}


def _word_now() -> dict:
    docs, protected, running = _docs()
    if not docs:
        out_empty: dict[str, Any] = {"ok": True, "open": False, "running": running, "protected_view": protected}
        if not running and _office_process_running("word"):
            out_empty["process_running"] = True
            out_empty["hint"] = _rot_miss_hint("Word")
        return out_empty
    _app, doc = docs[0]
    out: dict[str, Any] = {"ok": True, "open": True, "document": str(doc.Name), "path": str(doc.FullName),
                           "others": len(docs) - 1, "protected_view": protected}
    try:
        out["unsaved"] = not bool(doc.Saved)
    except Exception:  # noqa: BLE001
        out["unsaved"] = False
    try:
        sel = doc.ActiveWindow.Selection
        out["words"] = len(norm_text(sel.Text).split()) if int(sel.End) > int(sel.Start) else 0
    except Exception:  # noqa: BLE001
        out["words"] = 0
    return out


def _powerpoint_now() -> dict:
    # Idea 32-c: the deck is on the "In front" line now, so PowerPoint is
    # found as the look finds it (``_ppt``): through the table of running
    # objects when ``GetActiveObject`` does not answer.
    app = _active("PowerPoint.Application") or _rot_powerpoint()
    if app is None:
        if _office_process_running("powerpoint"):
            return {"ok": True, "open": False, "process_running": True, "hint": _rot_miss_hint("PowerPoint")}
        return {"ok": True, "open": False}
    try:
        count = int(app.Presentations.Count)
    except Exception:  # noqa: BLE001
        count = 0
    if not count:
        return {"ok": True, "open": False, "running": True}
    pres = app.ActivePresentation
    out: dict[str, Any] = {"ok": True, "open": True, "presentation": str(pres.Name), "path": str(pres.FullName), "others": count - 1}
    try:
        out["unsaved"] = int(pres.Saved) == 0
    except Exception:  # noqa: BLE001
        out["unsaved"] = False
    try:
        out["slide"] = int(app.ActiveWindow.View.Slide.SlideIndex)
    except Exception:  # noqa: BLE001
        out["slide"] = 0
    return out


def _now_part(read: Any, program: str, busy_words: str) -> dict:
    """One program's answer for the "In front" line, with the busy retries,
    in that program's own words. (H-26: this was ``_part``, and 32-b's
    ``_part(obj, attr)`` replaced it when the module loaded; a top-level name
    defined twice is red in ``tests/test_h26_no_name_defined_twice.py``.)"""
    for attempt in range(3):
        try:
            return read()
        except Refusal as r:
            return {"ok": False, "code": r.code, "error": r.words}
        except Exception as exc:  # noqa: BLE001
            if not _is_busy(exc) or attempt == 2:
                return {"ok": False, "code": "busy" if _is_busy(exc) else "refused",
                        "error": busy_words if _is_busy(exc) else f"{program} did not answer: {_word_words(exc)}"}
            time.sleep(0.4 * (attempt + 1))
    return {"ok": False, "code": "busy", "error": busy_words}


def op_now(req: dict) -> dict:
    """Names only, for the apps the daemon saw running (one child for all
    three). One program's fault is that program's answer: it never turns the
    others' answers, or the whole answer, into a refusal."""
    asked = req.get("apps") if isinstance(req.get("apps"), list) else ["excel", "word", "powerpoint"]
    want = [a for a in asked if a in ("excel", "word", "powerpoint")]
    reads = {"excel": ("Excel", _excel_now),
             "word": ("Word", lambda: _now_part(_word_now, "Word", BUSY_WORDS)),
             "powerpoint": ("PowerPoint", lambda: _now_part(_powerpoint_now, "PowerPoint", PPT_BUSY_WORDS))}
    out: dict[str, Any] = {"ok": True}
    for app, (program, read) in reads.items():
        if app not in want:
            continue
        try:
            out[app] = read()
        except Exception as exc:  # noqa: BLE001 - a fault outside the program's own read
            out[app] = {"ok": False, "code": f"{app}_refused",
                        "error": f"Iron Jarvis could not read what is open in {program}: {_word_words(exc)}"}
    return out


# ---------------------------------------------------------- plan and apply --


class Cx:
    """One ``plan`` or ``apply`` in progress."""

    def __init__(self, app: Any, doc: Any, *, planning: bool, undo_path: str = "") -> None:
        self.app, self.doc, self.planning, self.undo_path = app, doc, planning, undo_path
        self.track = _track(doc)
        self.steps: list[dict] = []
        self.changes: list[dict] = []
        self.paragraphs = 0
        self.i = 0

    def undo(self, inverse: dict) -> None:
        """Write what this step is about to replace, BEFORE it happens."""
        self._write({"i": self.i, "inverse": inverse})

    def after(self, facts: dict) -> None:
        self._write({"i": self.i, "after": facts})

    def _write(self, row: dict) -> None:
        if self.planning or not self.undo_path:
            return
        with open(self.undo_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=True) + "\n")
            fh.flush()


def _context(doc: Any, start: int, end: int) -> dict:
    total = int(doc.Content.End)
    return {"before_ctx": norm_text(doc.Range(max(0, start - CONTEXT_CHARS), start).Text),
            "after_ctx": norm_text(doc.Range(end, min(total, end + CONTEXT_CHARS)).Text)}


def _count(rng: Any, coll: str) -> int:
    try:
        return int(getattr(rng, coll).Count)
    except Exception:  # noqa: BLE001
        return 0


def _strict(rng: Any, coll: str) -> int:
    """How many *coll* a place holds, or an error when Word cannot say: before
    a write, "cannot tell" is never read as "nothing there"."""
    return int(getattr(rng, coll).Count)


def _revs(doc: Any, start: int, end: int) -> "list[list] | None":
    """The tracked changes in a place, each as [kind, start, end, words], or
    None when Word cannot say."""
    try:
        out = []
        for rev in list(doc.Range(start, end).Revisions):
            r = rev.Range
            out.append([int(rev.Type), int(r.Start), int(r.End), norm_text(r.Text)])
        return sorted(out)
    except Exception:  # noqa: BLE001
        return None


def _beside_tracked(cx: "Cx", start: int, end: int, n: int, op: str) -> None:
    """With Track Changes on, Word joins a new change to a tracked change right
    beside it, and Undo (which rejects the change) would take that one too."""
    if not cx.track:
        return
    total = int(cx.doc.Content.End)
    if _strict(cx.doc.Range(max(0, start - 1), min(total, end + 1)), "Revisions"):
        raise Refusal(f"step {n} ({op}): that text is right beside tracked changes, which Word would join to this change, "
                      "so Undo could not take back only this change. Accept or reject them in Word first.", "tracked")


def _info(rng: Any, what: int) -> bool:
    try:
        return bool(rng.Information(what))
    except Exception:  # noqa: BLE001
        return False


def _not_plain(doc: Any, rng: Any, *, revisions: bool = True) -> "tuple[str, str] | None":
    """What a place holds that a change of its words (or Undo writing its kept
    words back) would take away: (code, what), or None when it is plain."""
    start, end = int(rng.Start), int(rng.End)
    edges = (doc.Range(start, start), doc.Range(end, end))
    if _strict(rng, "Fields") or any(_info(e, WD_IN_FIELD_CODE) or _info(e, WD_IN_FIELD_RESULT) for e in edges):
        return "field", "a field"
    if _strict(rng, "ContentControls") or any(_info(e, WD_IN_CONTENT_CONTROL) for e in edges):
        return "content_control", "a content control (a form box)"
    for coll, what in (("Comments", "a comment"), ("Footnotes", "a footnote"), ("Endnotes", "an endnote"),
                       ("InlineShapes", "a picture"), ("ShapeRange", "a picture or a shape")):
        if _strict(rng, coll):
            return "not_plain", what
    if revisions and _strict(rng, "Revisions"):
        return "tracked", "tracked changes"
    if _count(rng, "Cells") > 1:
        return "cells", "more than one table cell"
    return None


def _plain_only(doc: Any, rng: Any, n: int, op: str) -> None:
    """Refuse a place Jarvis cannot change and put back exactly."""
    found = _not_plain(doc, rng)
    if found is None:
        return
    code, what = found
    if code == "field":
        raise Refusal(f"step {n} ({op}): that text holds a field (a page number, a date, a link, a cross-reference). "
                      "Jarvis does not change fields; the user can change it in Word.", "field")
    if code == "content_control":
        raise Refusal(f"step {n} ({op}): that text is in a content control (a form box). Jarvis does not change those.", "content_control")
    if code == "not_plain":
        raise Refusal(f"step {n} ({op}): that text holds {what}, which a change of its words would remove. "
                      "Choose the text around it.", "not_plain")
    if code == "tracked":
        raise Refusal(f"step {n} ({op}): that text holds tracked changes. Accept or reject them in Word first.", "tracked")
    raise Refusal(f"step {n} ({op}): that text crosses a table's cells; change one cell at a time (set_cell).", "cells")


def _added_since(doc: Any, start: int, end: int, *, revisions: bool = True) -> "str | None":
    """Before Undo writes over a place: what the user added there since (a
    comment, a footnote, a picture...) that the write would wipe out. The
    change itself only ever left plain words there."""
    try:
        found = _not_plain(doc, doc.Range(start, end), revisions=revisions)
    except Exception:  # noqa: BLE001 — Word could not say: never write blind
        return "something Word could not describe"
    return found[1] if found else None


def _held(doc: Any, start: int, end: int, expect: str, n: int, op: str) -> Any:
    total = int(doc.Content.End)
    if end > total:
        raise Refusal(f"step {n} ({op}): the document is shorter than that now. {CHANGED_WORDS}.", "changed")
    rng = doc.Range(start, end)
    have = norm_text(rng.Text)
    if have != norm_text(expect) and have.rstrip("\n") != norm_text(expect).rstrip("\n"):
        raise Refusal(f"step {n} ({op}): {CHANGED_WORDS}.", "changed")
    if have.endswith("\n") and not norm_text(expect).endswith("\n"):
        rng = doc.Range(start, end - 1)  # the paragraph mark (its look) stays
    return rng


def _xml(rng: Any, n: int) -> str:
    xml = str(rng.WordOpenXML)
    if len(xml) > MAX_XML_CHARS:
        raise Refusal(f"step {n}: that text is too large to keep for Undo; change a smaller part at a time.", "too_large")
    return xml


def _describe(text: str) -> str:
    t = " ".join(text.split())
    return f"\"{t[:60]}{'...' if len(t) > 60 else ''}\"" if t else "(nothing)"


def _replace(cx: Cx, rng: Any, new: str, n: int, op: str, where: str) -> dict:
    """Write *new* over *rng* (checked), recording it for Undo first."""
    start, end = int(rng.Start), int(rng.End)
    before = norm_text(rng.Text)
    paras = max(1, _count(rng, "Paragraphs")) if end > start else 0
    summary = f"{where}: {_describe(before)} -> {_describe(norm_text(new))}"
    _beside_tracked(cx, start, end, n, op)
    if cx.planning:
        cx.paragraphs += paras
        return {"op": op, "summary": summary, "start": start, "end": end, "paragraphs": paras}
    cx.undo({"kind": "range", "start": start, "end": end, "text": before, "xml": _xml(rng, n) if end > start else "",
             "track": cx.track, **_context(cx.doc, start, end)})
    if cx.track:
        rng.Text = new
        # Tracked: the old words stay in the document as a deletion beside the
        # new ones. The whole place is what the change left.
        span_end = start + word_len(before) + word_len(new)
        span = cx.doc.Range(start, span_end)
        got = norm_text(span.Text)
        if got not in (before + norm_text(new), norm_text(new) + before):
            span_end, span = int(rng.End), rng
            got = norm_text(span.Text)
        # The tracked changes the change made: Undo rejects these and no others.
        cx.after({"start": start, "end": span_end, "text": got, "revisions": _revs(cx.doc, start, span_end),
                  **_context(cx.doc, start, span_end)})
    else:
        rng.Text = new
        new_end = start + word_len(new)
        got = norm_text(cx.doc.Range(start, new_end).Text)
        cx.after({"start": start, "end": new_end, "text": got, **_context(cx.doc, start, new_end)})
    cx.paragraphs += paras
    cx.changes.append({"where": where, "before": before[:400], "after": norm_text(new)[:400]})
    return {"op": op, "summary": summary}


def h_replace_range(cx: Cx, op: dict) -> dict:
    rng = _held(cx.doc, op["start"], op["end"], op["expect"], op["n"], op["op"])
    _plain_only(cx.doc, rng, op["n"], op["op"])
    return _replace(cx, rng, word_text(op["text"]), op["n"], op["op"], f"characters {op['start']}-{op['end']}")


def h_set_cell(cx: Cx, op: dict) -> dict:
    n = op["n"]
    try:
        table = cx.doc.Tables(op["table"])
    except Exception:  # noqa: BLE001
        raise Refusal(f"step {n} (set_cell): this document has no table {op['table']} (it has {_count(cx.doc, 'Tables')}).", "no_cell") from None
    try:
        cell = table.Cell(op["row"], op["column"])
    except Exception:  # noqa: BLE001
        raise Refusal(f"step {n} (set_cell): table {op['table']} has no cell at row {op['row']}, column {op['column']} "
                      "(merged cells are not counted that way).", "no_cell") from None
    crng = cell.Range
    rng = cx.doc.Range(int(crng.Start), int(crng.End) - 1)  # the cell's text, not its end mark
    if norm_text(rng.Text) != norm_text(op["expect"]):
        raise Refusal(f"step {n} (set_cell): {CHANGED_WORDS}.", "changed")
    _plain_only(cx.doc, rng, n, "set_cell")
    return _replace(cx, rng, word_text(op["text"]), n, "set_cell", f"table {op['table']}, row {op['row']}, column {op['column']}")


def h_insert_after(cx: Cx, op: dict) -> dict:
    n = op["n"]
    rng = _held(cx.doc, op["start"], op["end"], op["expect"], n, op["op"])
    para = cx.doc.Range(int(rng.End), int(rng.End)).Paragraphs(1)
    pos = int(para.Range.End) - 1  # just before that paragraph's mark
    new = "\r" + word_text(op["text"])
    where = f"after the paragraph ending at {pos}"
    _beside_tracked(cx, pos, pos, n, "insert_after")
    if cx.planning:
        return {"op": "insert_after", "summary": f"{where}: add {_describe(norm_text(new))}", "start": pos, "end": pos}
    cx.undo({"kind": "inserted", "start": pos, "end": pos, "text": "", "track": cx.track, **_context(cx.doc, pos, pos)})
    cx.doc.Range(pos, pos).InsertAfter(new)
    end = pos + word_len(new)
    got = norm_text(cx.doc.Range(pos, end).Text)
    cx.after({"start": pos, "end": end, "text": got, **({"revisions": _revs(cx.doc, pos, end)} if cx.track else {}),
              **_context(cx.doc, pos, end)})
    cx.changes.append({"where": where, "before": "", "after": norm_text(new).lstrip("\n")[:400]})
    return {"op": "insert_after", "summary": f"{where}: add {_describe(norm_text(new))}"}


def _para_format(p: Any) -> dict:
    fm: dict[str, Any] = {}
    pf = p.Format
    for key in PARA_FORMAT_KEYS:
        try:
            fm[key] = float(getattr(pf, key))
        except Exception:  # noqa: BLE001
            continue
    return fm


def _read(obj: Any, key: str) -> Any:
    try:
        v = getattr(obj, key)
    except Exception:  # noqa: BLE001
        return None
    return v if isinstance(v, (str, bool, type(None))) else float(v)


def _body(doc: Any, r: Any) -> Any:
    """A paragraph's own text, its mark (or a cell's end mark) left out."""
    start, end = int(r.Start), int(r.End)
    if end > start and norm_text(r.Text).endswith("\n"):
        end -= 1
    return doc.Range(start, end)


def _look(doc: Any, p: Any) -> dict:
    """What a paragraph looks like, as far as Word says: its style, its list
    numbering, its format, its font over the whole text and word by word."""
    r = p.Range
    body = _body(doc, r)
    look: dict[str, Any] = {"style": None, "list": None, "format": _para_format(p)}
    try:
        look["style"] = str(p.Style.NameLocal)
    except Exception:  # noqa: BLE001
        pass
    try:
        look["list"] = str(r.ListFormat.ListString)
    except Exception:  # noqa: BLE001
        pass
    for key, read in (("borders", lambda: p.Borders.Enable), ("shading", lambda: p.Shading.BackgroundPatternColor),
                      ("tabs", lambda: p.TabStops.Count)):
        try:
            look[key] = float(read())
        except Exception:  # noqa: BLE001
            continue
    if int(body.End) > int(body.Start):
        try:
            font = body.Font
            look["font"] = {k: _read(font, k) for k in FONT_KEYS}
        except Exception:  # noqa: BLE001
            pass
        # Word by word only when the text is mixed (part bold, two colours):
        # one look over all of it says everything already, and costs one call.
        if any(v in ("", float(WD_UNDEFINED)) for v in (look.get("font") or {}).values()):
            try:
                words = []
                for k, w in enumerate(body.Words, start=1):
                    if k > LOOK_WORDS_MAX:
                        break
                    wf = w.Font
                    words.append([_read(wf, key) for key in WORD_LOOK_KEYS])
                look["words"] = words
            except Exception:  # noqa: BLE001
                pass
    return look


def _differs(was: dict, now: dict) -> "list[str]":
    """The parts of a paragraph's look that are not what they were."""
    plain = {"style": "its style", "list": "its list numbering", "format": "its spacing or indents", "borders": "its border",
             "shading": "its shading", "tabs": "its tab stops", "font": "its font", "words": "the font of some of its words"}
    return [words for key, words in plain.items() if was.get(key) != now.get(key)]


def _direct_font(p: Any, body: Any) -> bool:
    """Whether the paragraph's text carries a look of its own (bold, a colour,
    a font) beside its style's: Word may take that away with a new style."""
    try:
        font, own = body.Font, p.Style.Font
    except Exception:  # noqa: BLE001
        return True
    for key in FONT_KEYS:
        have, base = _read(font, key), _read(own, key)
        if key == "HighlightColorIndex":
            base = 0.0
        if have is None:
            continue  # Word did not say (an older Word): nothing to compare
        if have in (WD_UNDEFINED, float(WD_UNDEFINED), "") or have != base:
            return True
    return False


def _restylable(cx: Cx, p: Any, n: int) -> "tuple[Any, bool]":
    """Refuse a paragraph whose style change Undo could not put back exactly.
    Answers its text range and whether that text is plain (no field, comment,
    picture...), so Undo may write its kept look back over it."""
    r = p.Range
    body = _body(cx.doc, r)
    try:
        listed = int(r.ListFormat.ListType) != 0
    except Exception:  # noqa: BLE001
        listed = False
    if listed:
        raise Refusal(f"step {n} (set_style): that paragraph is in a numbered or bulleted list, and Word takes its "
                      "numbering away with a new style in a way Jarvis cannot put back exactly. Change its style in Word.", "list")
    if _strict(r, "Revisions"):
        raise Refusal(f"step {n} (set_style): that paragraph holds tracked changes. Accept or reject them in Word first.", "tracked")
    try:
        _plain_only(cx.doc, body, n, "set_style")
        plain = True
    except Refusal:
        plain = False
    if (cx.track or not plain) and _direct_font(p, body):
        why = ("with Track Changes on, Word does not track it when a new style takes that look away"
               if cx.track else "that paragraph also holds a field, a comment or a picture")
        raise Refusal(f"step {n} (set_style): that paragraph has bold, a colour or a font of its own, and {why}, so "
                      "Undo could not bring its look back. Change its style in Word.", "own_look")
    return body, plain


def h_set_style(cx: Cx, op: dict) -> dict:
    n = op["n"]
    rng = _held(cx.doc, op["start"], op["end"], op["expect"], n, op["op"])
    try:
        style = cx.doc.Styles(op["style"])
        kind = int(style.Type)
    except Exception:  # noqa: BLE001
        raise Refusal(f"step {n} (set_style): this document has no style called '{op['style']}'.", "no_style") from None
    if kind not in WD_PARAGRAPH_STYLES:
        raise Refusal(f"step {n} (set_style): '{op['style']}' is not a paragraph style.", "no_style")
    paras = [rng.Paragraphs(k) for k in range(1, int(rng.Paragraphs.Count) + 1)]
    bodies = [_restylable(cx, p, n) for p in paras]
    where = f"{len(paras)} paragraph(s) from {op['start']}"
    if cx.planning:
        return {"op": "set_style", "summary": f"{where}: style {op['style']}", "start": op["start"], "end": op["end"]}
    held = []
    for p, (body, plain) in zip(paras, bodies):
        r = p.Range
        one = {"start": int(r.Start), "end": int(r.End), "text": norm_text(r.Text),
               "style": str(p.Style.NameLocal), "format": _para_format(p), "look": _look(cx.doc, p),
               "body": [int(body.Start), int(body.End)]}
        if plain and not cx.track and int(body.End) > int(body.Start):
            # The text's own look (bold, colour, fonts), put back over it by Undo.
            one["xml"] = _xml(body, n)
        held.append(one)
    cx.undo({"kind": "styles", "paragraphs": held, "track": cx.track})
    whole = cx.doc.Range(held[0]["start"], held[-1]["end"])
    whole.Style = style
    # Under Track Changes Word records one new style over several paragraphs
    # as ONE tracked change spanning them all: Undo checks and rejects the
    # step's whole place at once, so its tracked changes are read over it.
    cx.after({"paragraphs": [{"start": h["start"], "end": h["end"], "text": norm_text(cx.doc.Range(h["start"], h["end"]).Text),
                              "look": _look(cx.doc, cx.doc.Range(h["start"], h["start"]).Paragraphs(1))} for h in held],
              **({"revisions": _revs(cx.doc, held[0]["start"], held[-1]["end"])} if cx.track else {})})
    cx.changes.append({"where": where, "before": ", ".join(sorted({h["style"] for h in held}))[:200], "after": str(op["style"])[:200], "style": True})
    return {"op": "set_style", "summary": f"{where}: style {op['style']}"}


OPS = {"replace_range": h_replace_range, "insert_after": h_insert_after, "set_style": h_set_style, "set_cell": h_set_cell}


def _cell_span(doc: Any, op: dict) -> "tuple[int, int] | None":
    try:
        r = doc.Tables(op["table"]).Cell(op["row"], op["column"]).Range
        return int(r.Start), int(r.End)
    except Exception:  # noqa: BLE001
        return None


def _order(doc: Any, ops: "list[dict]") -> "list[dict]":
    """The steps from the END of the document to its start, so a step never
    moves the place of one still to come; two steps on the same cell refused."""
    spans: list[tuple[int, int, dict]] = []
    for op in ops:
        span = _cell_span(doc, op) if op["op"] == "set_cell" else (op["start"], op["end"])
        spans.append((*(span or (-1, -1)), op))
    cells = sorted((a, b, o["n"]) for a, b, o in spans if o["op"] == "set_cell" and a >= 0)
    others = [(a, b, o["n"]) for a, b, o in spans if o["op"] in ("replace_range", "insert_after") and a >= 0]
    for a, b, k in cells:
        for c, d, m in cells + others:
            if m != k and a < d and c < b:
                raise Refusal(f"steps {min(k, m)} and {max(k, m)} change the same text; make them one step", "bad_step")
    return [o for _a, _b, o in sorted(spans, key=lambda s: (s[0], s[2]["n"]), reverse=True)]


def _run(cx: Cx, ops: "list[dict]") -> None:
    for op in _order(cx.doc, ops):
        cx.i = op["n"]
        try:
            info = OPS[op["op"]](cx, op)
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 — Word's own refusal of the step
            if _is_busy(exc):
                raise
            raise Refusal(f"step {op['n']} ({op['op']}): Word refused it: {_word_words(exc)}", "word_refused") from None
        cx.steps.append({"n": op["n"], **info})
    cx.steps.sort(key=lambda s: s["n"])


def _checked(doc: Any, cx: Cx, ops: "list[dict]") -> None:
    """Check the steps. A refusal carries the document's place: its words can
    quote the document, and the daemon must be able to say "not a folder
    Jarvis may read" instead of passing those on."""
    try:
        _run(cx, ops)
    except Refusal as r:
        r.path = str(doc.FullName)  # type: ignore[attr-defined]
        raise


def op_plan(req: dict) -> dict:
    ops = check_steps(req.get("ops"))
    docs, protected, _running = _docs()
    app, doc = _doc_of(req, docs, protected)
    _guard_doc(doc)
    cx = Cx(app, doc, planning=True)
    _checked(doc, cx, ops)
    return {"ok": True, "document": str(doc.Name), "path": str(doc.FullName), "steps": cx.steps,
            "paragraphs": cx.paragraphs, "track_changes": cx.track}


class _Record:
    """Word's own undo list: the whole change is ONE entry (Ctrl+Z in Word
    takes it back too). Never raises; an older Word without it is fine."""

    def __init__(self, app: Any, label: str) -> None:
        self.rec, self.started = None, False
        try:
            self.rec = app.UndoRecord
            if not bool(self.rec.IsRecordingCustomRecord):
                self.rec.StartCustomRecord(label)
                self.started = True
        except Exception:  # noqa: BLE001
            self.rec = None

    def end(self) -> None:
        if self.started and self.rec is not None:
            try:
                self.rec.EndCustomRecord()
            except Exception:  # noqa: BLE001
                pass


def op_apply(req: dict) -> dict:
    ops = check_steps(req.get("ops"))
    docs, protected, _running = _docs()
    app, doc = _doc_of(req, docs, protected)
    _guard_doc(doc)
    # Everything is checked before anything is changed.
    _checked(doc, Cx(app, doc, planning=True), ops)
    undo_path = str(req.get("undo_path") or "")
    cx = Cx(app, doc, planning=False, undo_path=undo_path)
    if undo_path:
        with open(undo_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"head": {"document": str(doc.Name), "path": str(doc.FullName), "steps": len(ops),
                                          "track_changes": cx.track}}) + "\n")
    record = _Record(app, UNDO_LABEL)
    try:
        _run(cx, ops)
    except BaseException as exc:
        # All or nothing: put back what the finished steps changed.
        rolled = _roll_back(doc, undo_path) if undo_path else {"left": ["no undo record was kept"]}
        words = exc.words if isinstance(exc, Refusal) else (BUSY_WORDS if _is_busy(exc) else f"Word refused: {_word_words(exc)}")
        done = len(cx.steps)
        if rolled.get("left"):
            return {"ok": False, "code": "partly_done", "partly": True, "done_steps": done,
                    "error": f"{words} The {done} step(s) before it were made and could not all be put back: {'; '.join(rolled['left'])[:400]}"}
        back = f" The {done} step(s) before it were put back." if done else ""
        return {"ok": False, "code": getattr(exc, "code", "word_refused"), "unchanged": True, "error": f"{words}{back}"}
    finally:
        record.end()
    return {"ok": True, "document": str(doc.Name), "path": str(doc.FullName), "steps": cx.steps, "changes": cx.changes,
            "paragraphs": cx.paragraphs, "track_changes": cx.track, "saved": bool(doc.Saved),
            "word_undo": record.started}


def _roll_back(doc: Any, undo_path: str) -> dict:
    for attempt in range(4):
        try:
            return _restore_file(doc, undo_path, forgiving=True)
        except BaseException as exc:  # noqa: BLE001
            if not _is_busy(exc) or attempt == 3:
                return {"left": ["Word stopped taking requests while the steps were being put back"], "restored": 0}
            time.sleep(0.5 * (attempt + 1))
    return {"left": ["the steps could not be put back"], "restored": 0}


# -------------------------------------------------------------------- restore --


def _holds(doc: Any, after: dict) -> bool:
    """Whether the change's place still holds exactly what it left there,
    with the same text on either side."""
    try:
        start, end = int(after["start"]), int(after["end"])
        if end > int(doc.Content.End):
            return False
        if norm_text(doc.Range(start, end).Text) != str(after.get("text") or ""):
            return False
        ctx = _context(doc, start, end)
        return ctx["before_ctx"] == after.get("before_ctx", "") and ctx["after_ctx"] == after.get("after_ctx", "")
    except Exception:  # noqa: BLE001
        return False


def _tracked_since(doc: Any, start: int, end: int, made: Any) -> "str | None":
    """Under Track Changes, Undo rejects the tracked changes in the place. It
    does so only while they are exactly the ones the change made: a tracked
    edit the user made there since (a deletion leaves the words in place and
    the look as it was) is never rejected with it."""
    if made is None:
        return "Word could not say which tracked changes the change made there"
    now = _revs(doc, start, end)
    if now is None:
        return "Word could not say which tracked changes are there now"
    if not now and made:
        return "the tracked change it made was accepted or rejected in Word since"
    if now != made:
        return "another tracked change was made there since"
    return None


def _reject_in(doc: Any, start: int, end: int) -> None:
    """Reject the tracked changes in a place (checked by _tracked_since to be
    exactly the ones the change made)."""
    for rev in list(doc.Range(start, end).Revisions):
        rev.Reject()


def _unstyle_tracked(doc: Any, i: int, pairs: list, after: dict) -> "tuple[int, list[str]]":
    """Under Track Changes, put a step's new style back by rejecting it. Word
    records one new style over several paragraphs as ONE tracked change, and
    rejecting it puts every paragraph back at once: so the step is one place,
    checked whole, rejected once, and then each paragraph is read against how
    it was before the change. Never says "left as it is" over a paragraph that
    is back, nor "put back" over one that is not."""
    left = ("that paragraph's style was left as it is" if len(pairs) == 1
            else f"the {len(pairs)} paragraphs it restyled were left as they are")
    for _held, now in pairs:
        start, end = int(now["start"]), int(now["end"])
        if norm_text(doc.Range(start, end).Text) != now["text"]:
            return 0, [f"step {i}: a paragraph was changed again since, so {left}"]
        if "look" in now and _look(doc, doc.Range(start, start).Paragraphs(1)) != now["look"]:
            return 0, [f"step {i}: a paragraph's look was changed again since, so {left}"]
    start, end = int(pairs[0][1]["start"]), int(pairs[-1][1]["end"])
    why = _tracked_since(doc, start, end, after.get("revisions"))
    if why:
        return 0, [f"step {i}: {why}, so {left}"]
    if not after.get("revisions"):
        # Word recorded no tracked change for the new style (its "Track
        # formatting" is off), so a reject would put nothing back: the old
        # style is written back directly. _restylable refused, under Track
        # Changes, every paragraph with a look of its own, so nothing is lost.
        back, notes = 0, []
        for held, now in pairs:
            n, why_not = _unstyle(doc, i, held, now)
            back += n
            notes.extend(why_not)
        return (1 if back else 0), notes
    _reject_in(doc, start, end)
    notes = []
    for held, now in pairs:
        a = int(now["start"])
        if norm_text(doc.Range(a, int(now["end"])).Text) != now["text"]:
            notes.append(f"step {i}: a paragraph's style was put back, but its words read differently now; look at it in Word")
            continue
        off = _differs(held["look"], _look(doc, doc.Range(a, a).Paragraphs(1))) if held.get("look") else []
        if off:
            notes.append(f"step {i}: a paragraph's style was put back, but not all of its look ({', '.join(off)}); look at it in Word")
    return 1, notes


def _unstyle(doc: Any, i: int, held: dict, now: dict) -> "tuple[int, list[str]]":
    """Put one paragraph's style back, and its look with it; answers what is
    left as it is, in words. Never says "put back" over a look that differs."""
    start, end = int(now["start"]), int(now["end"])
    r = doc.Range(start, end)
    if norm_text(r.Text) != now["text"]:
        return 0, [f"step {i}: a paragraph was changed again since, so its style was left as it is"]
    if "look" in now and _look(doc, doc.Range(start, start).Paragraphs(1)) != now["look"]:
        return 0, [f"step {i}: a paragraph's look was changed again since, so its style was left as it is"]
    kept_out = None
    r.Style = held["style"]
    pf = r.Paragraphs(1).Format
    for key, v in (held.get("format") or {}).items():
        try:
            setattr(pf, key, v)
        except Exception:  # noqa: BLE001
            continue
    if held.get("look") and held.get("xml") and _look(doc, doc.Range(start, start).Paragraphs(1)) != held["look"]:
        a, b = held.get("body") or [start, end - 1]
        # The kept words were plain when the change was made; whatever the
        # user added since (a comment, a picture) the write would wipe out.
        kept_out = _added_since(doc, int(a), int(b))
        if kept_out is None:
            doc.Range(int(a), int(b)).InsertXML(str(held["xml"]))
    if norm_text(doc.Range(start, end).Text) != now["text"]:
        return 1, [f"step {i}: a paragraph's style was put back, but its words read differently now; look at it in Word"]
    if held.get("look"):
        off = _differs(held["look"], _look(doc, doc.Range(start, start).Paragraphs(1)))
        if off and kept_out:
            return 1, [f"step {i}: a paragraph's style was put back, but {kept_out} was added there since, so its "
                       f"bold, colours and fonts were left as they are ({', '.join(off)}); look at it in Word"]
        if off:
            return 1, [f"step {i}: a paragraph's style was put back, but not all of its look ({', '.join(off)}); look at it in Word"]
    return 1, []


def _undo_step(doc: Any, step: dict, forgiving: bool) -> "tuple[int, list[str]]":
    inv, after, i = step.get("inverse") or {}, step.get("after"), step["i"]
    kind = inv.get("kind")
    if after is None:
        # Cut off part-way: nothing to put back when the place is as it was.
        if kind in ("range", "inserted") and _holds(doc, {"start": inv["start"], "end": inv["end"], "text": inv.get("text", ""),
                                                          "before_ctx": inv.get("before_ctx", ""), "after_ctx": inv.get("after_ctx", "")}):
            return 0, []
        return 0, [f"step {i} was stopped part-way, so what it did could not be checked and was left as it is"]
    if kind == "styles":
        pairs = list(zip(inv.get("paragraphs") or [], after.get("paragraphs") or []))
        if inv.get("track") and pairs:
            return _unstyle_tracked(doc, i, pairs, after)
        back, left = 0, []
        for held, now in pairs:
            n, why = _unstyle(doc, i, held, now)
            back += n
            left.extend(why)
        return (1 if back else 0), left
    if not _holds(doc, after):
        return 0, [f"step {i}: that text was changed again since, so it was left as it is"]
    start, end = int(after["start"]), int(after["end"])
    # The change left only plain words there. Anything the user added since (a
    # comment, a footnote, a picture) the write below would wipe out.
    added = _added_since(doc, start, end, revisions=not inv.get("track"))
    if added:
        return 0, [f"step {i}: {added} was added to that text since, so it was left as it is"]
    if inv.get("track"):
        why = _tracked_since(doc, start, end, after.get("revisions"))
        if why:
            return 0, [f"step {i}: {why}, so it was left as it is"]
        if not after.get("revisions") and str(after.get("text") or "") != (str(inv.get("text") or "") if kind == "range" else ""):
            # Word recorded no tracked change for it: a reject would take nothing back.
            return 0, [f"step {i}: Word did not record it as a tracked change, so Undo could not take it back and it was left as it is"]
        _reject_in(doc, start, end)
        if kind == "range":
            want = str(inv.get("text") or "")
            if norm_text(doc.Range(start, start + word_len(word_text(want))).Text) != want:
                return 1, [f"step {i}: put back, but its words read differently now; look at it in Word"]
        return 1, []
    if kind == "inserted":
        doc.Range(start, end).Delete()
        return 1, []
    rng = doc.Range(start, end)
    xml = str(inv.get("xml") or "")
    if xml:
        rng.InsertXML(xml)
    else:
        rng.Text = word_text(inv.get("text") or "")
    want = str(inv.get("text") or "")
    got = norm_text(doc.Range(start, start + word_len(word_text(want))).Text)
    if got != want:
        return 1, [f"step {i}: put back, but its words read differently now; look at it in Word"]
    return 1, []


def _restore_file(doc: Any, path: str, *, forgiving: bool) -> dict:
    _head, steps = read_undo(path)
    restored, left = 0, []
    for step in reversed(steps):  # the last step made is put back first
        try:
            n, why = _undo_step(doc, step, forgiving)
        except Exception as exc:  # noqa: BLE001
            if _is_busy(exc):
                raise
            n, why = 0, [f"step {step['i']} could not be put back: Word refused: {_word_words(exc)}"]
        restored += n
        left.extend(why)
    return {"restored": restored, "left": left, "steps": len(steps)}


def op_restore(req: dict) -> dict:
    path = str(req.get("undo_path") or "")
    head, steps = read_undo(path)
    if not steps:
        raise Refusal("there is nothing recorded to put back", "nothing")
    docs, protected, _running = _docs()
    # By the place the document was open from, and nothing looser: another
    # document that merely has the same NAME is never "put back".
    _app, doc = _find_doc(docs, head.get("path") or head.get("document"), protected, exact=True)
    _guard_doc(doc)
    record = _Record(doc.Application, UNDO_BACK_LABEL)
    try:
        out = _restore_file(doc, path, forgiving=bool(req.get("forgiving")))
    finally:
        record.end()
    return {"ok": True, "document": str(doc.Name), **out}


HANDLERS = {"now": op_now, "look": op_look, "plan": op_plan, "apply": op_apply, "restore": op_restore}


# ================================================== PowerPoint (idea 32-b) ==
#
# The deck open in PowerPoint, slide by slide, on the same contract as Word:
# attach to what runs (never start PowerPoint), never open, save or close a
# deck, ALL OR NOTHING, the undo file written BEFORE each step, Undo only
# where the deck still holds what the change left. A step names its slide by
# the number the look gave and ``expect``: for ``set_text`` the shape's whole
# text, for ``set_notes`` the notes' text, for a slide step the slide's title
# ("" for a slide with none). Every slide is resolved to its SlideID before
# the first step runs, so a step never lands on a slide an earlier step moved.
#
# Steps (each ``{"op": ...}``):
#
# * ``set_text {slide, shape, expect, text}``  a shape's words (``shape`` is
#   its number or name from the look); the new words take the look of its
#   FIRST run. Undo keeps every run (text and font) and paragraph (level,
#   alignment, bullets, spacing) and writes them back.
# * ``set_notes {slide, expect, text}``        the slide's speaker notes.
# * ``duplicate_slide {slide, expect}``        a copy right after it.
# * ``add_slide {slide, expect, layout}``      a new slide after slide
#   ``slide`` (0 = at the start), on a layout of that slide's design.
# * ``move_slide {slide, expect, to}``         to place ``to`` (counted as the
#   deck is when that step runs).
# * ``delete_slide {slide, expect}``           CANNOT be undone. Only in a call
#   of its own; the deck as it is is saved first as a copy
#   (``SaveCopyAs`` into the place the daemon names, ``office-live/copies``).
#
# Undo reverses structure by exact inverses: an added slide is removed only
# while it is exactly as the change left it (``_print``) and only after the
# deck as it is was saved as a copy (``_copy_before_undo``), a moved slide
# goes back only while the slides are in the order the change left them.

SLIDE_OPS = ("set_text", "set_notes", "duplicate_slide", "add_slide", "move_slide", "delete_slide")
REMOVE_OPS = ("delete_slide",)
TEXT_OPS = ("set_text", "set_notes")
PPT_ENDINGS = (".pptx", ".pptm", ".ppt", ".potx", ".potm", ".pot", ".ppsx", ".ppsm", ".pps", ".odp")
SLIDES_LISTED = 200
SHAPES_LISTED = 60
SHAPE_TEXT_CHARS = 4_000
#: Runs and paragraphs kept for Undo in one shape: past these, Undo could not
#: write its look back in time, so the step is refused before anything changes.
RUNS_MAX = 400
MSO_TRUE = -1
#: ppPlaceholderTitle, ppPlaceholderCenterTitle, ppPlaceholderVerticalTitle.
PP_TITLE_TYPES = (1, 3, 5)
PP_NOTES_BODY = 2  # ppPlaceholderBody
MSO_PLACEHOLDER, MSO_GROUP = 14, 6
#: Placeholders PowerPoint fills in itself: their text is not words to write.
PP_FILLED_IN = {13: "a slide number", 16: "a date", 15: "a footer", 14: "a header"}
PP_KIND = {1: "title", 3: "title", 5: "title", 2: "body", 4: "subtitle", 7: "content"}
PPT_FONT_KEYS = ("Name", "Size", "Bold", "Italic", "Underline", "Shadow", "Emboss", "BaselineOffset")
PPT_PARA_KEYS = ("Alignment", "SpaceBefore", "SpaceAfter", "SpaceWithin")
PPT_BUSY_WORDS = (
    "PowerPoint is busy and did not take the request. Close the dialog box that is open in PowerPoint "
    "(or finish what you are typing in it), then try again."
)
SLIDE_CHANGED_WORDS = (
    "that is not what was read any more (it was changed since, or the slides moved). "
    "Look again (slides_live_look) and use the new numbers"
)
_PPT_FIND = {"program": "PowerPoint", "thing": "presentation", "none_code": "no_powerpoint"}
_DECK_ENDING = re.compile(r"\.(?:pptx|pptm|ppt|potx|potm|pot|ppsx|ppsm|pps|odp)$")


def deck_stem(name: str) -> str:
    """A deck's name without its PowerPoint ending (only that). Pure."""
    return _DECK_ENDING.sub("", name.lower())


def check_slide_steps(ops: Any) -> "list[dict]":
    """PowerPoint's steps, checked for shape before PowerPoint is asked
    anything. A removal is a call of its own (it cannot be undone; every other
    step can) and gives its slide's id; any step may. Two steps on the same
    text, notes or slide are refused. Pure."""
    if not isinstance(ops, list) or not ops:
        raise Refusal("give at least one step in 'ops'", "bad_step")
    if len(ops) > MAX_OPS:
        raise Refusal(f"at most {MAX_OPS} steps in one change", "bad_step")
    out: list[dict] = []
    for n, op in enumerate(ops, start=1):
        if not isinstance(op, dict) or op.get("op") not in SLIDE_OPS:
            raise Refusal(f"step {n} has no known 'op' (one of: {', '.join(SLIDE_OPS)})", "bad_step")
        kind = str(op["op"])
        step: dict[str, Any] = {"op": kind, "n": n, "slide": _int(op, "slide", n, least=0 if kind == "add_slide" else 1)}
        # A new slide at the start goes after no slide, so there is nothing to expect.
        step["expect"] = "" if kind == "add_slide" and step["slide"] == 0 and op.get("expect") is None else _str(op, "expect", n)
        # The slide's id from the look ties the step to the slide that was
        # read, not only to its number and title (two slides may share a
        # title, or have none). A removal cannot be undone, so it must give it.
        if kind in REMOVE_OPS and op.get("id") is None:
            raise Refusal(f"step {n} (delete_slide) needs 'id': the slide's id from the look. A removal cannot be undone, "
                          "so it names its slide by its id as well as its number and title.", "bad_step")
        if op.get("id") is not None and step["slide"] >= 1:
            step["id"] = _int(op, "id", n, least=1)
        if kind == "set_text":
            shape = op.get("shape")
            step["shape"] = shape.strip() if isinstance(shape, str) and shape.strip() else _int(op, "shape", n, least=1)
            step["text"] = _str(op, "text", n)
        elif kind == "set_notes":
            step["text"] = _str(op, "text", n)
        elif kind == "add_slide":
            step["layout"] = _str(op, "layout", n, empty=False).strip()
        elif kind == "move_slide":
            step["to"] = _int(op, "to", n, least=1)
        out.append(step)
    kinds = {s["op"] for s in out}
    if kinds & set(REMOVE_OPS) and kinds - set(REMOVE_OPS):
        raise Refusal("removing a slide is a change of its own: give the delete_slide steps in a call by themselves "
                      "(every other step can be undone; a removal cannot)", "bad_step")
    return out


def _tri(v: Any) -> bool:
    """An Office yes/no (-1 / 0, or True / False) as a bool."""
    try:
        return int(v) != 0
    except (TypeError, ValueError):
        return bool(v)


def _rot_powerpoint() -> Any:
    """The PowerPoint that holds a deck Windows' table of running objects
    names by its file, or None. Never opens one."""
    pythoncom, wc = _com()
    try:
        rot = pythoncom.GetRunningObjectTable()
        ctx = pythoncom.CreateBindCtx(0)
        for mk in rot:
            try:
                name = str(mk.GetDisplayName(ctx, None)).lower()
            except Exception:  # noqa: BLE001
                continue
            if not name.endswith(PPT_ENDINGS):
                continue
            try:
                obj = wc.Dispatch(rot.GetObject(mk).QueryInterface(pythoncom.IID_IDispatch))
                app = obj.Application
                if "powerpoint" in str(app.Name).lower():
                    return app
            except Exception:  # noqa: BLE001 — not PowerPoint's, or gone
                continue
    except Exception:  # noqa: BLE001
        pass
    return None


def _ppt() -> "tuple[Any, list[Any], list[str]]":
    """(PowerPoint, its open decks front-most first, the names open in
    Protected View). PowerPoint runs once per user, so there is one. Never
    starts it."""
    app = _active("PowerPoint.Application")
    if app is None:
        app = _rot_powerpoint()
    if app is None:
        return None, [], []
    decks: list[Any] = []
    try:
        decks = list(app.Presentations)
    except Exception:  # noqa: BLE001
        decks = []
    protected: list[str] = []
    try:
        for w in app.ProtectedViewWindows:
            try:
                cap = str(w.Presentation.Name)
            except Exception:  # noqa: BLE001
                cap = str(w.Caption)
            if cap not in protected:
                protected.append(cap)
    except Exception:  # noqa: BLE001
        pass
    try:
        act = os.path.normcase(str(app.ActivePresentation.FullName))
        decks.sort(key=lambda p: os.path.normcase(str(p.FullName)) != act)
    except Exception:  # noqa: BLE001 — none in a window: the order PowerPoint lists them
        pass
    return app, decks, protected


def _find_deck(ref: Any, *, exact: bool = False) -> "tuple[Any, Any]":
    app, decks, protected = _ppt()
    return _find_doc([(app, p) for p in decks], ref, protected, exact=exact, stem=deck_stem, **_PPT_FIND)


def _deck_of(req: dict) -> "tuple[Any, Any]":
    """The deck a plan or a change is for: the one the look read when the
    daemon names it (``looked``, H-23), else as ``presentation`` names it."""
    looked = req.get("looked")
    if isinstance(looked, dict):
        app, decks, protected = _ppt()
        return _looked_doc([(app, p) for p in decks], looked, protected, stem=deck_stem, **{**_PPT_FIND, "thing": "deck"})
    return _find_deck(req.get("presentation"))


def _guard_deck(pres: Any) -> None:
    try:
        ro = _tri(pres.ReadOnly)
    except Exception:  # noqa: BLE001
        ro = False
    if ro:
        raise Refusal(f"'{pres.Name}' is open read-only in PowerPoint, so it cannot be changed.", "read_only")
    try:
        final = _tri(pres.Final)
    except Exception:  # noqa: BLE001
        final = False
    if final:
        raise Refusal(f"'{pres.Name}' is marked as final in PowerPoint, so Jarvis does not change it. "
                      "The user can press Edit Anyway in PowerPoint first.", "final")


def _deck_info(pres: Any, front_key: str) -> dict:
    info: dict[str, Any] = {"name": str(pres.Name), "path": str(pres.FullName)}
    for key, read in (("saved", lambda: _tri(pres.Saved)), ("read_only", lambda: _tri(pres.ReadOnly)),
                      ("final", lambda: _tri(pres.Final)), ("autosave", lambda: _tri(pres.AutoSaveOn)),
                      ("slides", lambda: int(pres.Slides.Count))):
        try:
            info[key] = read()
        except Exception:  # noqa: BLE001
            info[key] = 0 if key == "slides" else False
    info["active"] = os.path.normcase(str(pres.FullName)) == front_key
    return info


def _placeholder(shape: Any) -> int:
    """The placeholder's kind (PowerPoint's number), or 0 for a shape that is
    not a placeholder."""
    try:
        if int(shape.Type) != MSO_PLACEHOLDER:
            return 0
        return int(shape.PlaceholderFormat.Type)
    except Exception:  # noqa: BLE001
        return 0


def _has_text(shape: Any) -> bool:
    try:
        return _tri(shape.HasTextFrame)
    except Exception:  # noqa: BLE001
        return False


def _shape_text(shape: Any) -> str:
    if not _has_text(shape):
        return ""
    try:
        return norm_text(shape.TextFrame.TextRange.Text)
    except Exception:  # noqa: BLE001
        return ""


def _shape_kind(shape: Any) -> str:
    ph = _placeholder(shape)
    if ph:
        return PP_FILLED_IN.get(ph, PP_KIND.get(ph, "placeholder")).replace("a ", "", 1)
    for attr, kind in (("HasTable", "table"), ("HasChart", "chart"), ("HasSmartArt", "SmartArt")):
        try:
            if _tri(getattr(shape, attr)):
                return kind
        except Exception:  # noqa: BLE001
            continue
    try:
        t = int(shape.Type)
    except Exception:  # noqa: BLE001
        t = 0
    return {MSO_GROUP: "group", 13: "picture", 17: "text box", 16: "video or sound"}.get(t, "text shape" if _has_text(shape) else "shape")


def _title_of(slide: Any) -> str:
    """A slide's title: its title placeholder's text, or "" when it has none."""
    try:
        for shape in slide.Shapes:
            if _placeholder(shape) in PP_TITLE_TYPES:
                return _shape_text(shape)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _notes_shape(slide: Any) -> Any:
    """The slide's speaker-notes box, or None."""
    try:
        for shape in slide.NotesPage.Shapes.Placeholders:
            if _placeholder(shape) == PP_NOTES_BODY:
                return shape
    except Exception:  # noqa: BLE001
        pass
    return None


def _layout_name(slide: Any) -> str:
    try:
        return str(slide.CustomLayout.Name)
    except Exception:  # noqa: BLE001
        return ""


def _font_of(font: Any) -> dict:
    """One run's look, as far as PowerPoint says it."""
    out: dict[str, Any] = {}
    for key in PPT_FONT_KEYS:
        try:
            out[key] = _read(font, key)
        except Exception:  # noqa: BLE001
            out[key] = None
    try:
        color = font.Color
        out["color"] = [_read(color, "Type"), _read(color, "RGB"), _read(color, "ObjectThemeColor"), _read(color, "Brightness")]
    except Exception:  # noqa: BLE001
        out["color"] = None
    return out


def _para_of(tr: Any) -> dict:
    out: dict[str, Any] = {}
    try:
        out["IndentLevel"] = _read(tr, "IndentLevel")
    except Exception:  # noqa: BLE001
        out["IndentLevel"] = None
    try:
        pf = tr.ParagraphFormat
        for key in PPT_PARA_KEYS:
            out[key] = _read(pf, key)
        out["bullet"] = [_read(pf.Bullet, "Visible"), _read(pf.Bullet, "Type")]
    except Exception:  # noqa: BLE001
        pass
    return out


def _spans(tr: Any, part: str, read: Any) -> "list[list]":
    """[start, length, what] for each run or paragraph of a text, with two
    side by side that read the same joined (PowerPoint splits runs as it
    likes: only the look at each place is compared)."""
    coll = getattr(tr, part)
    n = int(coll().Count)
    if n > RUNS_MAX:
        raise Refusal(f"that text has {n} differently formatted parts, more than Jarvis keeps for Undo; "
                      "change it in PowerPoint", "too_large")
    out: list[list] = []
    for k in range(1, n + 1):
        one = coll(k)
        start, length, what = int(one.Start), int(one.Length), read(one)
        if out and out[-1][2] == what and out[-1][0] + out[-1][1] == start:
            out[-1][1] += length
        else:
            out.append([start, length, what])
    return out


def _run_acts(r: Any) -> list:
    """A run's click and mouse-over actions with their link (a web address,
    a jump to a slide). When PowerPoint cannot say, the error stops the step,
    as in ``_links``."""
    acts = r.ActionSettings
    out = []
    for k in (1, 2):  # ppMouseClick, ppMouseOver
        one = acts(k)
        link = _part(one, "Hyperlink")
        out.append([_read(one, "Action"), _read(link, "Address"), _read(link, "SubAddress")])
    return out


def _text_look(tr: Any) -> dict:
    """A text's words exactly as PowerPoint holds them (paragraph and line
    breaks kept apart), its runs' fonts, its paragraphs' look and the links
    on its words."""
    return {"raw": str(tr.Text), "runs": _spans(tr, "Runs", lambda r: _font_of(r.Font)),
            "paras": _spans(tr, "Paragraphs", _para_of), "acts": _spans(tr, "Runs", _run_acts)}


def _look_differs(was: dict, now: dict) -> "list[str]":
    out = []
    if was.get("raw") != now.get("raw"):
        out.append("its words")
    if was.get("runs") != now.get("runs"):
        out.append("its font")
    if was.get("paras") != now.get("paras"):
        out.append("its paragraphs' level, alignment, bullets or spacing")
    if was.get("acts") != now.get("acts"):
        out.append("its links")
    return out


def _whole(v: Any) -> Any:
    """A number read back as a float (``_read``) given to PowerPoint as the
    whole number it was, where it was one (a yes/no, a colour)."""
    return int(v) if isinstance(v, float) and v.is_integer() else v


def _set_font(font: Any, look: dict) -> None:
    for key in PPT_FONT_KEYS:
        v = look.get(key)
        if v is None or v == "":
            continue
        try:
            setattr(font, key, _whole(v))
        except Exception:  # noqa: BLE001
            continue
    color = look.get("color")
    if isinstance(color, list) and len(color) == 4:
        kind, rgb, theme, bright = color
        try:
            if theme not in (None, 0, 0.0) and theme > 0:
                font.Color.ObjectThemeColor = int(theme)
                if bright is not None:
                    font.Color.Brightness = bright
            elif rgb is not None and rgb >= 0:
                font.Color.RGB = int(rgb)
        except Exception:  # noqa: BLE001
            pass


def _put_look(tr: Any, look: dict) -> None:
    """Write a text back exactly as it was kept: its words, then each
    paragraph's look, then each run's font (a level brings its master's font,
    so the fonts go last)."""
    tr.Text = str(look.get("raw") or "")
    for start, length, para in look.get("paras") or []:
        if length <= 0:
            continue
        part = tr.Characters(start, length)
        if para.get("IndentLevel") not in (None, "") and para["IndentLevel"] >= 1:
            try:
                part.IndentLevel = int(para["IndentLevel"])
            except Exception:  # noqa: BLE001
                pass
        try:
            pf = part.ParagraphFormat
            for key in PPT_PARA_KEYS:
                if para.get(key) is not None:
                    try:
                        setattr(pf, key, _whole(para[key]))
                    except Exception:  # noqa: BLE001
                        continue
            bullet = para.get("bullet")
            if isinstance(bullet, list) and bullet[0] is not None:
                pf.Bullet.Visible = _whole(bullet[0])
                if bullet[1] not in (None, 0, 0.0) and _tri(bullet[0]):
                    pf.Bullet.Type = _whole(bullet[1])
        except Exception:  # noqa: BLE001
            pass
    for start, length, font in look.get("runs") or []:
        if length > 0:
            _set_font(tr.Characters(start, length).Font, font)


def _links(tr: Any) -> bool:
    """Whether any of the text carries a link or another action (a run's
    click or mouse-over action: a web address, a jump to a slide): a change
    of its words would take it away, and Undo could not put it back. When
    PowerPoint cannot say, the error stops the step (never read as "none")."""
    n = int(tr.Runs().Count)
    for k in range(1, min(n, RUNS_MAX) + 1):
        acts = tr.Runs(k).ActionSettings
        if int(acts(1).Action) != 0 or int(acts(2).Action) != 0:  # ppMouseClick, ppMouseOver; 0 = ppActionNone
            return True
    return False


def _slide_ids(pres: Any) -> "list[int]":
    return [int(s.SlideID) for s in pres.Slides]


def _by_id(pres: Any, sid: int) -> Any:
    """The slide with that id, or None (removed since)."""
    try:
        return pres.Slides.FindBySlideID(int(sid))
    except Exception:  # noqa: BLE001
        return None


def _shape_by_id(slide: Any, shid: int) -> Any:
    try:
        for shape in slide.Shapes:
            if int(shape.Id) == int(shid):
                return shape
    except Exception:  # noqa: BLE001
        pass
    return None


#: What the "changed since" print reads of a shape besides its words: its
#: kind, place, size, turn, flips, whether it shows, its place in the stack
#: and its outline's form (a rectangle changed to a rounded one).
PPT_SHAPE_KEYS = ("Type", "Left", "Top", "Width", "Height", "Rotation", "HorizontalFlip", "VerticalFlip", "Visible",
                  "ZOrderPosition", "AutoShapeType")
PPT_COLOR_KEYS = ("Type", "RGB", "ObjectThemeColor", "Brightness")
PPT_FILL_KEYS = ("Visible", "Type", "Transparency", "GradientStyle", "GradientVariant", "GradientAngle", "TextureType", "Pattern")
PPT_LINE_KEYS = ("Visible", "Weight", "DashStyle", "Style", "Transparency", "BeginArrowheadStyle", "EndArrowheadStyle")
PPT_PICTURE_KEYS = ("CropLeft", "CropTop", "CropRight", "CropBottom", "Brightness", "Contrast", "ColorType", "TransparentBackground")
PPT_FRAME_KEYS = ("MarginLeft", "MarginRight", "MarginTop", "MarginBottom", "WordWrap", "AutoSize", "VerticalAnchor", "Orientation")
PPT_SHOW_KEYS = ("Hidden", "EntryEffect", "Duration", "AdvanceOnClick", "AdvanceOnTime", "AdvanceTime")
#: A shape's effects: shadow, glow, soft edges, reflection, 3-D.
PPT_EFFECTS = (("Shadow", ("Visible", "OffsetX", "OffsetY", "Blur", "Size", "Transparency")), ("Glow", ("Radius", "Transparency")),
               ("SoftEdge", ("Type", "Radius")), ("Reflection", ("Type",)),
               ("ThreeD", ("Visible", "BevelTopType", "BevelBottomType", "Depth", "PresetMaterial", "PresetLighting",
                           "RotationX", "RotationY", "RotationZ")))
#: PowerPoint's fill kinds that hold a picture (msoFillTextured, msoFillPicture):
#: PowerPoint gives no fingerprint of the picture itself.
PPT_PICTURE_FILLS = (4, 6)
#: One animation: what it does, to which shape, when and how long.
PPT_EFFECT_KEYS = ("EffectType", "Exit", "Paragraph")
PPT_TIMING_KEYS = ("TriggerType", "TriggerDelayTime", "Duration", "RepeatCount", "AutoReverse", "Rewind", "Accelerate",
                   "Decelerate", "Speed")
PPT_EFFECT_PARAM_KEYS = ("Direction", "Amount", "Size", "Relative")
#: The kinds of shape (PowerPoint's msoShapeType) whose whole content the
#: print reads: a shape, callout, freeform, group (item by item), line,
#: placeholder (unless it holds a picture, chart, video or object:
#: ``ContainedType``), WordArt, text box and table (cell by cell). Anything
#: else (a picture of any kind, a chart, SmartArt, an embedded object, a
#: video or sound, ink, a 3-D model) holds what Jarvis cannot read in full,
#: so a slide holding one is never taken away by Undo (``_unchecked``).
PPT_PRINTED = {1, 2, 5, MSO_GROUP, 9, MSO_PLACEHOLDER, 15, 17, 19}
#: A picture, a linked picture, an SVG picture and a linked one: PowerPoint
#: gives no fingerprint of the image, so a swapped picture of the same size
#: and place (Change Picture keeps both) could not be told apart.
PPT_PICTURE_KINDS = {11: "a picture", 13: "a picture", 28: "a picture", 29: "a picture"}
PPT_UNPRINTED_WORDS = {3: "a chart", 7: "an embedded object", 10: "a linked object", 12: "a control", 16: "a video or sound",
                       22: "ink", 23: "ink", 24: "SmartArt", 26: "a video", 27: "an add-in", 30: "a 3-D model",
                       31: "a 3-D model", **PPT_PICTURE_KINDS}
PRINT_SHAPES_MAX = 300
PRINT_CELLS_MAX = 400
#: Animations and comments the print reads on one slide; past these the
#: slide is not checked (never read as "unchanged").
PRINT_EFFECTS_MAX = 200
PRINT_COMMENTS_MAX = 100
PRINT_ADJUST_MAX = 16


def _part(obj: Any, attr: str) -> Any:
    """``obj.attr``, or None when PowerPoint does not answer it."""
    try:
        return getattr(obj, attr)
    except Exception:  # noqa: BLE001
        return None


def _vals(obj: Any, keys: "tuple[str, ...]") -> "list | None":
    return None if obj is None else [_read(obj, k) for k in keys]


def _flag(obj: Any, attr: str) -> bool:
    try:
        return _tri(getattr(obj, attr))
    except Exception:  # noqa: BLE001
        return False


def _fill_print(fill: Any) -> "list | dict | None":
    """A fill for the print: its kind, colours and a gradient's stops. A
    picture or texture fill is marked as not checked (PowerPoint gives no
    fingerprint of the picture)."""
    if fill is None:
        return None
    vals = _vals(fill, PPT_FILL_KEYS) or []
    if vals[1] in PPT_PICTURE_FILLS:
        return {"unchecked": "a picture fill"}
    out: list[Any] = [vals, _vals(_part(fill, "ForeColor"), PPT_COLOR_KEYS), _vals(_part(fill, "BackColor"), PPT_COLOR_KEYS)]
    if vals[1] == 3:  # msoFillGradient: each stop's place, colour and transparency
        try:
            stops = fill.GradientStops
            out.append([[_read(s, "Position"), _read(s, "Transparency"), _vals(_part(s, "Color"), PPT_COLOR_KEYS)]
                        for s in (stops.Item(k) for k in range(1, min(int(stops.Count), 16) + 1))])
        except Exception as exc:  # noqa: BLE001
            if _is_busy(exc):
                raise
            out.append(None)
    return out


def _adjust_print(shape: Any) -> "list | None":
    """A shape's adjustment handles (a rounded corner's radius, an arrow's
    head), or None when it has none PowerPoint names."""
    try:
        adj = shape.Adjustments
        return [float(adj.Item(k)) for k in range(1, min(int(adj.Count), PRINT_ADJUST_MAX) + 1)]
    except Exception as exc:  # noqa: BLE001
        if _is_busy(exc):
            raise
        return None


def _effects_print(seq: Any, budget: "list[int]") -> "list | dict":
    out: list[Any] = []
    for k in range(1, int(seq.Count) + 1):
        budget[0] += 1
        if budget[0] > PRINT_EFFECTS_MAX:
            return {"unchecked": "more animations than Jarvis checks"}
        e = seq.Item(k)
        timing = _part(e, "Timing")
        out.append([_vals(e, PPT_EFFECT_KEYS), _read(_part(e, "Shape"), "Id"), _vals(timing, PPT_TIMING_KEYS),
                    _read(_part(timing, "TriggerShape"), "Id"), _vals(_part(e, "EffectParameters"), PPT_EFFECT_PARAM_KEYS)])
    return out


def _animations_print(slide: Any) -> "dict | None":
    """Every animation on a slide, in its order: the ones that run in turn
    and the ones a click on a shape starts; each with its effect, shape,
    trigger and timing. Animations PowerPoint does not answer about are
    marked as not checked."""
    tl = _part(slide, "TimeLine")
    if tl is None:
        return None
    try:
        budget = [0]
        out: dict[str, Any] = {"main": _effects_print(tl.MainSequence, budget), "on_click": []}
        inter = tl.InteractiveSequences
        for k in range(1, int(inter.Count) + 1):
            out["on_click"].append(_effects_print(inter.Item(k), budget))
        return out
    except Exception as exc:  # noqa: BLE001
        if _is_busy(exc):
            raise
        return {"unchecked": "animations Jarvis could not read"}


def _comments_print(slide: Any) -> "list | dict | None":
    """Each comment's author, words and number of replies."""
    cs = _part(slide, "Comments")
    if cs is None:
        return None
    try:
        n = int(cs.Count)
        if n > PRINT_COMMENTS_MAX:
            return {"unchecked": "more comments than Jarvis checks"}
        return [[_read(c, "Author"), _read(c, "Text"), _read(_part(c, "Replies"), "Count")]
                for c in (cs.Item(k) for k in range(1, n + 1))]
    except Exception as exc:  # noqa: BLE001
        if _is_busy(exc):
            raise
        return {"unchecked": "comments Jarvis could not read"}


def _shape_actions(shape: Any) -> "list | None":
    """A shape's click and mouse-over actions with their link, for the print."""
    try:
        acts = shape.ActionSettings
        out = []
        for k in (1, 2):  # ppMouseClick, ppMouseOver
            one = acts(k)
            out.append([_read(one, "Action"), _read(_part(one, "Hyperlink"), "Address")])
        return out
    except Exception:  # noqa: BLE001
        return None


def _look_or_mark(tr: Any) -> dict:
    """A text's look for the print; words with more formatted parts than Undo
    keeps are marked as not checked (never read as "unchanged")."""
    try:
        return _text_look(tr)
    except Refusal:
        return {"unchecked": "words with more differently formatted parts than Jarvis checks"}


def _table_print(table: Any) -> dict:
    rows, cols = int(table.Rows.Count), int(table.Columns.Count)
    if rows * cols > PRINT_CELLS_MAX:
        return {"unchecked": "a table larger than Jarvis checks"}
    out: dict[str, Any] = {"rows": [_read(table.Rows(r), "Height") for r in range(1, rows + 1)],
                           "cols": [_read(table.Columns(c), "Width") for c in range(1, cols + 1)], "cells": []}
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            sh = table.Cell(r, c).Shape
            out["cells"].append([_fill_print(_part(sh, "Fill")), _look_or_mark(sh.TextFrame.TextRange)])
    return out


def _shape_print(shape: Any, budget: "list[int]") -> dict:
    """One shape as the print holds it: its id and name, place and size,
    fill, outline, picture crop, effects, alt text, link, its words with
    their look and its text frame; a table's cells; a group's items. A kind
    whose content cannot be read in full is marked ``unchecked``."""
    budget[0] += 1
    if budget[0] > PRINT_SHAPES_MAX:
        return {"unchecked": "more shapes than Jarvis checks"}
    try:
        kind = int(shape.Type)
        one: dict[str, Any] = {"id": int(shape.Id), "name": str(shape.Name), "at": _vals(shape, PPT_SHAPE_KEYS),
                               "adjust": _adjust_print(shape),
                               "fill": _fill_print(_part(shape, "Fill")),
                               "line": [_vals(_part(shape, "Line"), PPT_LINE_KEYS),
                                        _vals(_part(_part(shape, "Line"), "ForeColor"), PPT_COLOR_KEYS)],
                               "picture": _vals(_part(shape, "PictureFormat"), PPT_PICTURE_KEYS),
                               "effects": [_vals(_part(shape, part), keys) for part, keys in PPT_EFFECTS],
                               "effect_colors": [_vals(_part(_part(shape, "Shadow"), "ForeColor"), PPT_COLOR_KEYS),
                                                 _vals(_part(_part(shape, "Glow"), "Color"), PPT_COLOR_KEYS)],
                               "alt": [_read(shape, "AlternativeText"), _read(shape, "Title")],
                               "actions": _shape_actions(shape)}
        held = _read(_part(shape, "PlaceholderFormat"), "ContainedType") if kind == MSO_PLACEHOLDER else None
        if _flag(shape, "HasChart"):
            one["unchecked"] = "a chart"
        elif _flag(shape, "HasSmartArt"):
            one["unchecked"] = "SmartArt"
        elif _flag(shape, "HasTable"):
            one["table"] = _table_print(shape.Table)
        elif kind not in PPT_PRINTED:
            one["unchecked"] = PPT_UNPRINTED_WORDS.get(kind, "an object Jarvis cannot read")
        elif held is not None and int(held) in PPT_UNPRINTED_WORDS:
            # A placeholder holding a picture, a video or an object.
            one["unchecked"] = PPT_UNPRINTED_WORDS[int(held)]
        if kind == MSO_GROUP:
            one["items"] = [_shape_print(item, budget) for item in shape.GroupItems]
        if _has_text(shape):
            one["frame"] = _vals(_part(shape, "TextFrame"), PPT_FRAME_KEYS)
            one["text"] = _look_or_mark(shape.TextFrame.TextRange)
        return one
    except Exception as exc:  # noqa: BLE001 — a shape PowerPoint does not answer about is not checked
        if _is_busy(exc):
            raise
        return {"unchecked": "a shape Jarvis could not read"}


def _how_many(obj: Any, *path: str) -> Any:
    for attr in path:
        obj = _part(obj, attr)
    return _read(obj, "Count") if obj is not None else None


def _print(slide: Any) -> dict:
    """What a slide holds and how it looks, to tell later whether it was
    changed since: every shape (``_shape_print``: words with each run's font,
    colour and link, paragraphs, kind, form, place, size, fill, outline,
    crop, effects, alt text, link, table cells), the notes with their look,
    the layout and design, its own background (none while it follows the
    master's), the transition, every animation and every comment."""
    budget = [0]
    shapes = [_shape_print(shape, budget) for shape in slide.Shapes]
    notes = _notes_shape(slide)
    show = _part(slide, "SlideShowTransition")
    follow = _read(slide, "FollowMasterBackground")
    own = follow is None or not _tri(follow)
    return {"shapes": shapes, "notes": _look_or_mark(notes.TextFrame.TextRange) if notes is not None else None,
            "notes_page": _how_many(slide, "NotesPage", "Shapes"),
            "layout": _layout_name(slide), "design": _read(_part(slide, "Design"), "Name"), "follow_master": follow,
            "background": _fill_print(_part(_part(slide, "Background"), "Fill")) if own else None,
            "show": _vals(show, PPT_SHOW_KEYS), "animations": _animations_print(slide), "comments": _comments_print(slide)}


def _unchecked(held: Any) -> str:
    """What in a print Jarvis could not read in full ("" when nothing): a
    slide holding it is never taken away by Undo. Pure."""
    if isinstance(held, dict):
        if held.get("unchecked"):
            return str(held["unchecked"])
        held = list(held.values())
    if isinstance(held, list):
        for v in held:
            what = _unchecked(v)
            if what:
                return what
    return ""


def _shape_view(shape: Any, k: int) -> dict:
    text = _shape_text(shape)
    one: dict[str, Any] = {"shape": k, "id": int(shape.Id), "name": str(shape.Name), "kind": _shape_kind(shape),
                           "text": text[:SHAPE_TEXT_CHARS], "has_text": _has_text(shape)}
    if len(text) > SHAPE_TEXT_CHARS:
        one["cut"] = True
    if one["has_text"] and text:
        try:
            looks = {json.dumps(_font_of(r.Font), sort_keys=True, default=str)
                     for r in (shape.TextFrame.TextRange.Runs(j) for j in range(1, min(int(shape.TextFrame.TextRange.Runs().Count), 40) + 1))}
            one["looks"] = len(looks)
        except Exception:  # noqa: BLE001
            pass
    return one


def _slide_view(slide: Any, detail: bool) -> dict:
    one: dict[str, Any] = {"slide": int(slide.SlideIndex), "id": int(slide.SlideID), "title": _title_of(slide)[:300],
                           "layout": _layout_name(slide)}
    try:
        if _tri(slide.SlideShowTransition.Hidden):
            one["hidden"] = True
    except Exception:  # noqa: BLE001
        pass
    if detail:
        shapes = []
        for k, shape in enumerate(slide.Shapes, start=1):
            if k > SHAPES_LISTED:
                one["more_shapes"] = True
                break
            shapes.append(_shape_view(shape, k))
        one["shapes"] = shapes
        notes = _notes_shape(slide)
        one["notes"] = _shape_text(notes)[:SHAPE_TEXT_CHARS] if notes is not None else None
    return one


def _window_of(app: Any, pres: Any) -> Any:
    """The window that shows this deck: PowerPoint's active one when it does,
    else the deck's first; None for a deck open without a window."""
    key = os.path.normcase(str(pres.FullName))
    try:
        win = app.ActiveWindow
        if os.path.normcase(str(win.Presentation.FullName)) == key:
            return win
    except Exception:  # noqa: BLE001
        pass
    try:
        if int(pres.Windows.Count):
            return pres.Windows(1)
    except Exception:  # noqa: BLE001
        pass
    return None


def _selection_in(app: Any, pres: Any) -> dict:
    """The slide in front and what is selected in it, as far as the deck's
    window says."""
    win = _window_of(app, pres)
    out: dict[str, Any] = {"slide": 0, "kind": "none"}
    if win is None:
        out["no_window"] = True
        return out
    try:
        out["slide"] = int(win.View.Slide.SlideIndex)
    except Exception:  # noqa: BLE001
        pass
    try:
        sel = win.Selection
        kind = int(sel.Type)
    except Exception:  # noqa: BLE001
        return out
    out["kind"] = {1: "slides", 2: "shapes", 3: "text"}.get(kind, "none")
    try:
        if kind in (1, 2, 3):
            out["slides"] = [int(s.SlideIndex) for s in sel.SlideRange][:SLIDES_LISTED]
            if not out["slide"] and out["slides"]:
                out["slide"] = out["slides"][0]
        if kind in (2, 3):
            out["shapes"] = [str(s.Name) for s in sel.ShapeRange][:SHAPES_LISTED]
        if kind == 3:
            text = norm_text(sel.TextRange.Text)
            out["text"] = text[:LOOK_TEXT_CHARS]
    except Exception:  # noqa: BLE001
        pass
    return out


def op_slides_look(req: dict) -> dict:
    app, decks, protected = _ppt()
    if not decks:
        out_empty: dict[str, Any] = {
            "ok": True,
            "powerpoint_open": app is not None,
            "presentations": [],
            "protected_view": protected,
        }
        if app is None and _office_process_running("powerpoint"):
            out_empty["process_running"] = True
            out_empty["hint"] = _rot_miss_hint("PowerPoint")
        return out_empty
    _app, pres = _find_doc([(app, p) for p in decks], req.get("presentation"), protected, stem=deck_stem, **_PPT_FIND)
    front_key = os.path.normcase(str(decks[0].FullName))
    out: dict[str, Any] = {"ok": True, "powerpoint_open": True, "protected_view": protected}
    out["presentations"] = [_deck_info(pres, front_key)] if req.get("only") else [_deck_info(p, front_key) for p in decks[:30]]
    sel = _selection_in(app, pres)
    count = int(pres.Slides.Count)
    want = req.get("slide")
    shown = int(want) if isinstance(want, (int, float)) and not isinstance(want, bool) and 1 <= int(want) <= count else (sel.get("slide") or (1 if count else 0))
    slides = []
    for slide in pres.Slides:
        if len(slides) >= SLIDES_LISTED:
            break
        slides.append(_slide_view(slide, int(slide.SlideIndex) == shown))
    if shown > SLIDES_LISTED:
        # Past the listed ones: the slide asked for (or in front) is shown in
        # full all the same, with its id, so it can be changed or removed.
        slides.append(_slide_view(pres.Slides(shown), True))
    layouts: list[str] = []
    try:
        design = pres.Slides(shown).CustomLayout.Design if shown else pres.Designs(1)
        layouts = [str(cl.Name) for cl in design.SlideMaster.CustomLayouts][:40]
    except Exception:  # noqa: BLE001
        pass
    out["deck"] = {"presentation": str(pres.Name), "path": str(pres.FullName), "slides_count": count, "shown": shown,
                   "selection": sel, "slides": slides, "layouts": layouts}
    return out


class SlideCx(Cx):
    """One PowerPoint ``plan`` or ``apply`` in progress."""

    def __init__(self, pres: Any, *, planning: bool, undo_path: str = "") -> None:  # noqa: D107 — Cx's own fields
        self.app, self.doc, self.planning, self.undo_path = None, pres, planning, undo_path
        self.pres = pres
        self.track = False
        self.steps: list[dict] = []
        self.changes: list[dict] = []
        self.paragraphs = 0
        self.texts = 0
        self.removed: list[dict] = []
        #: While planning, the slides earlier steps would add (the deck itself
        #: is not changed then), so a later step's place is checked against
        #: the deck as it will be.
        self.extra = 0
        #: How many earlier steps of this call added, copied or moved a slide,
        #: counted the same way while planning and while applying: after one,
        #: a slide at its target place already is a step with nothing to do,
        #: never a refusal (the plan cannot tell it, and the apply must not
        #: refuse what the plan, and the user's card, accepted).
        self.reshaped = 0
        self.i = 0


def _slide_at(pres: Any, number: int, n: int, op: str) -> Any:
    count = int(pres.Slides.Count)
    if number > count:
        raise Refusal(f"step {n} ({op}): the deck has {count} slide(s) now, so there is no slide {number}. "
                      f"{SLIDE_CHANGED_WORDS}.", "changed")
    return pres.Slides(number)


def _shape_on(slide: Any, ref: Any, n: int, op: str) -> Any:
    if isinstance(ref, int):
        count = int(slide.Shapes.Count)
        if ref > count:
            raise Refusal(f"step {n} ({op}): slide {slide.SlideIndex} has {count} shape(s), so there is no shape {ref}. "
                          f"{SLIDE_CHANGED_WORDS}.", "changed")
        return slide.Shapes(ref)
    hits = [s for s in slide.Shapes if str(s.Name).lower() == str(ref).lower()]
    if not hits:
        raise Refusal(f"step {n} ({op}): slide {slide.SlideIndex} has no shape called '{ref}'. {SLIDE_CHANGED_WORDS}.", "changed")
    if len(hits) > 1:
        raise Refusal(f"step {n} ({op}): slide {slide.SlideIndex} has more than one shape called '{ref}'; "
                      "give its number from the look.", "bad_step")
    return hits[0]


def _resolve(pres: Any, ops: "list[dict]") -> None:
    """Each step's slide (and shape) by its id, from the deck as it is BEFORE
    any step runs, each checked against ``expect``. Two steps on the same
    text, notes or slide are refused."""
    seen: dict[tuple, int] = {}
    for op in ops:
        n, kind = op["n"], op["op"]
        if kind == "add_slide" and op["slide"] == 0:
            op["_sid"] = 0
            continue
        slide = _slide_at(pres, op["slide"], n, kind)
        op["_sid"] = int(slide.SlideID)
        if op.get("id") is not None and op["_sid"] != op["id"]:
            raise Refusal(f"step {n} ({kind}): slide {op['slide']} is not the slide with id {op['id']} that was read: "
                          f"{SLIDE_CHANGED_WORDS}.", "changed")
        if kind == "set_text":
            shape = _shape_on(slide, op["shape"], n, kind)
            op["_shid"], op["_shape_name"] = int(shape.Id), str(shape.Name)
            key: tuple = ("text", op["_sid"], op["_shid"])
            if not _has_text(shape):
                raise Refusal(f"step {n} (set_text): '{shape.Name}' on slide {op['slide']} is {_shape_kind(shape)}, which holds "
                              "no words Jarvis can change (a table, chart, SmartArt, group or picture is changed in PowerPoint).",
                              "no_text")
            if _shape_text(shape) != norm_text(op["expect"]):
                raise Refusal(f"step {n} (set_text): the words of '{shape.Name}' on slide {op['slide']}: {SLIDE_CHANGED_WORDS}.", "changed")
        elif kind == "set_notes":
            notes = _notes_shape(slide)
            if notes is None:
                raise Refusal(f"step {n} (set_notes): slide {op['slide']} has no speaker-notes box PowerPoint shows.", "no_notes")
            if _shape_text(notes) != norm_text(op["expect"]):
                raise Refusal(f"step {n} (set_notes): the notes of slide {op['slide']}: {SLIDE_CHANGED_WORDS}.", "changed")
            key = ("notes", op["_sid"])
        else:
            if _title_of(slide).strip() != norm_text(op["expect"]).strip():
                raise Refusal(f"step {n} ({kind}): slide {op['slide']}'s title: {SLIDE_CHANGED_WORDS}.", "changed")
            key = ("slide", op["_sid"]) if kind in ("move_slide", "delete_slide") else ("", n)
        if key in seen:
            raise Refusal(f"steps {seen[key]} and {n} change the same {key[0] or 'thing'} on slide {op['slide']}; "
                          "make them one step", "bad_step")
        seen[key] = n


def _plain_words(shape: Any, slide_no: int, n: int, op: str) -> Any:
    """The text range of a shape whose words Jarvis may change and put back
    exactly, or a refusal in words."""
    ph = _placeholder(shape)
    if ph in PP_FILLED_IN:
        raise Refusal(f"step {n} ({op}): '{shape.Name}' on slide {slide_no} is {PP_FILLED_IN[ph]} PowerPoint fills in itself; "
                      "Jarvis does not write over it.", "filled_in")
    tr = shape.TextFrame.TextRange
    if _links(tr):
        raise Refusal(f"step {n} ({op}): the words of '{shape.Name}' on slide {slide_no} hold a link, which a change of its "
                      "words would remove and Undo could not put back. Change it in PowerPoint.", "link")
    return tr


def _where(op: dict, shape_name: str = "") -> str:
    return f"slide {op['slide']}, {shape_name}" if shape_name else f"slide {op['slide']}"


def h_set_text(cx: SlideCx, op: dict, *, notes: bool = False) -> dict:
    n, kind = op["n"], op["op"]
    slide = _by_id(cx.pres, op["_sid"])
    shape = _notes_shape(slide) if notes else _shape_by_id(slide, op["_shid"])
    if slide is None or shape is None:
        raise Refusal(f"step {n} ({kind}): {SLIDE_CHANGED_WORDS}.", "changed")
    tr = _plain_words(shape, op["slide"], n, kind)
    before = norm_text(tr.Text)
    new = word_text(op["text"])
    where = f"slide {op['slide']}, speaker notes" if notes else _where(op, op.get("_shape_name", ""))
    summary = f"{where}: {_describe(before)} -> {_describe(norm_text(new))}"
    held = _text_look(tr)  # refuses a text too large to keep, before anything changes
    if cx.planning:
        cx.texts += 1
        return {"op": kind, "summary": summary}
    cx.undo({"kind": "notes" if notes else "text", "slide_id": op["_sid"], "shape_id": int(shape.Id), "text": before, "look": held})
    first = held["runs"][0][2] if held["runs"] else None
    tr.Text = new
    tr = shape.TextFrame.TextRange
    if first is not None and new:
        got = _spans(tr, "Runs", lambda r: _font_of(r.Font))
        if any(f != first for _s, _l, f in got):
            # The new words take the look of the text's first run, all of them.
            _set_font(tr.Font, first)
    cx.after({"text": norm_text(tr.Text), "look": _text_look(tr)})
    cx.texts += 1
    cx.changes.append({"where": where, "before": before[:400], "after": norm_text(new)[:400]})
    return {"op": kind, "summary": summary}


def h_set_notes(cx: SlideCx, op: dict) -> dict:
    return h_set_text(cx, op, notes=True)


def _added(cx: SlideCx, op: dict, make: Any, words: str) -> dict:
    cx.reshaped += 1
    if cx.planning:
        cx.extra += 1
        return {"op": op["op"], "summary": words}
    cx.undo({"kind": "added", "order": _slide_ids(cx.pres)})
    new = make()
    cx.after({"slide_id": int(new.SlideID), "print": _print(new), "order": _slide_ids(cx.pres)})
    cx.changes.append({"where": words, "before": "", "after": f"slide {int(new.SlideIndex)}"})
    return {"op": op["op"], "summary": f"{words}: it is slide {int(new.SlideIndex)} now"}


def h_duplicate_slide(cx: SlideCx, op: dict) -> dict:
    slide = _by_id(cx.pres, op["_sid"])
    if slide is None:
        raise Refusal(f"step {op['n']} (duplicate_slide): {SLIDE_CHANGED_WORDS}.", "changed")
    return _added(cx, op, lambda: slide.Duplicate()(1), f"a copy of slide {op['slide']}, right after it")


def _layout_for(pres: Any, slide: Any, name: str, n: int) -> Any:
    try:
        design = slide.CustomLayout.Design if slide is not None else pres.Designs(1)
        layouts = list(design.SlideMaster.CustomLayouts)
    except Exception:  # noqa: BLE001
        layouts = list(pres.SlideMaster.CustomLayouts)
    hits = [cl for cl in layouts if str(cl.Name).strip().lower() == name.lower()]
    if not hits:
        names = ", ".join(str(cl.Name) for cl in layouts[:30])
        raise Refusal(f"step {n} (add_slide): this deck has no layout called '{name}'. Its layouts: {names}.", "no_layout")
    return hits[0]


def h_add_slide(cx: SlideCx, op: dict) -> dict:
    n = op["n"]
    after = _by_id(cx.pres, op["_sid"]) if op["_sid"] else None
    if op["_sid"] and after is None:
        raise Refusal(f"step {n} (add_slide): {SLIDE_CHANGED_WORDS}.", "changed")
    layout = _layout_for(cx.pres, after, op["layout"], n)
    where = f"a new '{layout.Name}' slide " + (f"after slide {op['slide']}" if after is not None else "at the start")

    def make() -> Any:
        at = int(after.SlideIndex) + 1 if after is not None else 1
        return cx.pres.Slides.AddSlide(at, layout)

    return _added(cx, op, make, where)


def h_move_slide(cx: SlideCx, op: dict) -> dict:
    n = op["n"]
    slide = _by_id(cx.pres, op["_sid"])
    if slide is None:
        raise Refusal(f"step {n} (move_slide): {SLIDE_CHANGED_WORDS}.", "changed")
    count, here = int(cx.pres.Slides.Count) + cx.extra, int(slide.SlideIndex)
    if op["to"] > count:
        raise Refusal(f"step {n} (move_slide): the deck has {count} slide(s), so there is no place {op['to']}.", "bad_step")
    if op["to"] == here and not cx.reshaped:
        raise Refusal(f"step {n} (move_slide): slide {op['slide']} is at place {here} already.", "bad_step")
    where = f"slide {op['slide']} moved to place {op['to']}"
    cx.reshaped += 1
    if cx.planning:
        return {"op": "move_slide", "summary": where}
    cx.undo({"kind": "moved", "slide_id": op["_sid"], "from": here, "order": _slide_ids(cx.pres)})
    slide.MoveTo(op["to"])
    cx.after({"order": _slide_ids(cx.pres)})
    cx.changes.append({"where": where, "before": f"place {here}", "after": f"place {op['to']}"})
    return {"op": "move_slide", "summary": where}


def h_delete_slide(cx: SlideCx, op: dict) -> dict:
    n = op["n"]
    slide = _by_id(cx.pres, op["_sid"])
    if slide is None:
        raise Refusal(f"step {n} (delete_slide): {SLIDE_CHANGED_WORDS}.", "changed")
    title = _title_of(slide)
    where = f"slide {op['slide']} removed" + (f" ({_describe(title)})" if title else "")
    if cx.planning:
        return {"op": "delete_slide", "summary": where}
    cx.undo({"kind": "removed", "slide_id": op["_sid"], "slide": op["slide"], "title": title, "order": _slide_ids(cx.pres)})
    slide.Delete()
    cx.after({"order": _slide_ids(cx.pres)})
    cx.removed.append({"slide": op["slide"], "title": title[:200]})
    cx.changes.append({"where": where, "before": title[:400], "after": ""})
    return {"op": "delete_slide", "summary": where}


SLIDE_HANDLERS = {"set_text": h_set_text, "set_notes": h_set_notes, "duplicate_slide": h_duplicate_slide,
                  "add_slide": h_add_slide, "move_slide": h_move_slide, "delete_slide": h_delete_slide}


def _slides_run(cx: SlideCx, ops: "list[dict]") -> None:
    _resolve(cx.pres, ops)
    for op in ops:  # in the order given: every slide is named by its id already
        cx.i = op["n"]
        try:
            info = SLIDE_HANDLERS[op["op"]](cx, op)
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 — PowerPoint's own refusal of the step
            if _is_busy(exc):
                raise
            raise Refusal(f"step {op['n']} ({op['op']}): PowerPoint refused it: {_word_words(exc)}", "powerpoint_refused") from None
        cx.steps.append({"n": op["n"], **info})


def _slides_checked(pres: Any, cx: SlideCx, ops: "list[dict]") -> None:
    try:
        _slides_run(cx, [dict(o) for o in ops])
    except Refusal as r:
        r.path = str(pres.FullName)  # type: ignore[attr-defined]
        raise


def op_slides_plan(req: dict) -> dict:
    ops = check_slide_steps(req.get("ops"))
    _app, pres = _deck_of(req)
    _guard_deck(pres)
    cx = SlideCx(pres, planning=True)
    _slides_checked(pres, cx, ops)
    return {"ok": True, "presentation": str(pres.Name), "path": str(pres.FullName), "steps": cx.steps, "texts": cx.texts,
            "removes": sum(1 for o in ops if o["op"] in REMOVE_OPS)}


def _keep_copy(pres: Any, path: str) -> None:
    """The deck as it is now, saved as a COPY before a removal: the deck's own
    place, name and Saved flag are untouched (PowerPoint's SaveCopyAs). The
    copy goes only to a place that holds no file yet (an earlier copy is
    never written over), and is proven there, not empty, before anything is
    removed."""
    if os.path.exists(path):
        raise Refusal("a file is already at the place for the copy of the deck, and Jarvis never writes over it, "
                      "so nothing was removed.", "no_copy")
    pres.SaveCopyAs(path)
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise Refusal("the copy of the deck could not be saved first, so nothing was removed.", "no_copy")


def op_slides_apply(req: dict) -> dict:
    ops = check_slide_steps(req.get("ops"))
    _app, pres = _deck_of(req)
    _guard_deck(pres)
    # Everything is checked before anything is changed.
    _slides_checked(pres, SlideCx(pres, planning=True), ops)
    removal = any(o["op"] in REMOVE_OPS for o in ops)
    copy = str(req.get("copy_path") or "")
    if removal and not copy:
        raise Refusal("a removal needs a place for the copy of the deck first; nothing was removed.", "no_copy")
    undo_path = str(req.get("undo_path") or "")
    cx = SlideCx(pres, planning=False, undo_path=undo_path)
    if removal:
        try:
            _keep_copy(pres, copy)
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001
            if _is_busy(exc):
                raise
            raise Refusal(f"the copy of the deck could not be saved first ({_word_words(exc)}), so nothing was removed.", "no_copy") from None
    if undo_path:
        with open(undo_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"head": {"app": "powerpoint", "document": str(pres.Name), "path": str(pres.FullName),
                                          "steps": len(ops), "copy": copy}}) + "\n")
    try:
        _slides_run(cx, ops)
    except BaseException as exc:
        rolled = _slides_roll_back(pres, undo_path) if undo_path else {"left": ["no undo record was kept"]}
        words = exc.words if isinstance(exc, Refusal) else (PPT_BUSY_WORDS if _is_busy(exc) else f"PowerPoint refused: {_word_words(exc)}")
        done = len(cx.steps)
        if rolled.get("left"):
            return {"ok": False, "code": "partly_done", "partly": True, "done_steps": done,
                    "error": f"{words} The {done} step(s) before it were made and could not all be put back: {'; '.join(rolled['left'])[:400]}"}
        back = f" The {done} step(s) before it were put back." if done else ""
        return {"ok": False, "code": getattr(exc, "code", "powerpoint_refused"), "unchanged": True, "error": f"{words}{back}"}
    out = {"ok": True, "presentation": str(pres.Name), "path": str(pres.FullName), "steps": cx.steps, "changes": cx.changes,
           "texts": cx.texts, "removed": cx.removed, "copy": copy if removal else ""}
    for key, read in (("saved", lambda: _tri(pres.Saved)), ("autosave", lambda: _tri(pres.AutoSaveOn))):
        try:
            out[key] = read()
        except Exception:  # noqa: BLE001
            out[key] = False
    return out


def _slides_roll_back(pres: Any, undo_path: str) -> dict:
    for attempt in range(4):
        try:
            return _slides_restore_file(pres, undo_path)
        except BaseException as exc:  # noqa: BLE001
            if not _is_busy(exc) or attempt == 3:
                return {"left": ["PowerPoint stopped taking requests while the steps were being put back"], "restored": 0}
            time.sleep(0.5 * (attempt + 1))
    return {"left": ["the steps could not be put back"], "restored": 0}


def _text_holder(pres: Any, inv: dict) -> "tuple[Any, str]":
    """(the text range a text step changed, why it cannot be reached)."""
    slide = _by_id(pres, inv.get("slide_id", 0))
    if slide is None:
        return None, "its slide was removed since"
    shape = _notes_shape(slide) if inv.get("kind") == "notes" else _shape_by_id(slide, inv.get("shape_id", 0))
    if shape is None or not _has_text(shape):
        return None, "that shape was removed since"
    return shape.TextFrame.TextRange, ""


def _order_now(pres: Any, removed_later: "set[int]", want: "list[int]") -> bool:
    """Whether the slides are in the order *want* (leaving out slides a later
    step of the same change removed)."""
    return _slide_ids(pres) == [i for i in want if i not in removed_later]


def _copy_before_undo(pres: Any, kept: "dict | None") -> str:
    """Before Undo takes a slide away, the deck as it is now is saved as a
    COPY (once per Undo, into the place the daemon names): whatever of the
    user's the print does not read is in that copy. "" when the copy is
    there; else why it is not, and the slide is left. ``kept`` None is a
    change putting back its own earlier steps in the same call (nothing of
    the user's can be on a slide added a moment before), which needs none."""
    if kept is None or kept.get("copy"):
        return ""
    at = str(kept.get("at") or "")
    if not at:
        return "there was no place to keep a copy of the deck first"
    try:
        _keep_copy(pres, at)
    except Refusal:
        return "a copy of the deck could not be kept first"
    except Exception as exc:  # noqa: BLE001
        if _is_busy(exc):
            raise
        return "a copy of the deck could not be kept first"
    kept["copy"] = at
    return ""


def _undo_slide_step(pres: Any, step: dict, removed_later: "set[int]", copy: str,
                     kept: "dict | None" = None) -> "tuple[int, list[str]]":
    inv, after, i = step.get("inverse") or {}, step.get("after"), step["i"]
    kind = inv.get("kind")
    if kind == "removed":
        if after is None and int(inv.get("slide_id", 0)) in _slide_ids(pres):
            return 0, []  # stopped before it removed anything
        where = f" A copy of the deck from before is kept at {copy}." if copy else ""
        return 0, [f"step {i}: slide {inv.get('slide')} was removed, and a removal cannot be put back by Undo.{where}"]
    if after is None:
        # Cut off part-way: nothing to put back when the deck is as it was.
        if kind in ("text", "notes"):
            tr, _why = _text_holder(pres, inv)
            if tr is not None and norm_text(tr.Text) == str(inv.get("text") or ""):
                return 0, []
        elif kind in ("added", "moved") and _slide_ids(pres) == list(inv.get("order") or []):
            return 0, []
        return 0, [f"step {i} was stopped part-way, so what it did could not be checked and was left as it is"]
    if kind in ("text", "notes"):
        what = "speaker notes" if kind == "notes" else "words"
        tr, why = _text_holder(pres, inv)
        if tr is None:
            return 0, [f"step {i}: {why}, so its {what} were left as they are"]
        if norm_text(tr.Text) != str(after.get("text") or "") or _look_differs(after.get("look") or {}, _text_look(tr)):
            return 0, [f"step {i}: those {what} were changed again since, so they were left as they are"]
        _put_look(tr, inv.get("look") or {})
        off = _look_differs(inv.get("look") or {}, _text_look(tr))
        if off:
            return 1, [f"step {i}: its {what} were put back, but not all of their look ({', '.join(off)}); look at it in PowerPoint"]
        return 1, []
    if kind == "added":
        sid = int(after.get("slide_id", 0))
        slide = _by_id(pres, sid)
        if slide is None:
            return 0, []  # the slide it added is gone already: nothing to take away
        held = after.get("print")
        what = _unchecked(held)
        if what:
            return 0, [f"step {i}: the slide it added holds {what}, which Jarvis cannot check for changes made since, "
                       "so it was left in the deck (remove it in PowerPoint if it is not wanted)"]
        if _print(slide) != held:
            return 0, [f"step {i}: the slide it added was changed since, so it was left in the deck"]
        why = _copy_before_undo(pres, kept)
        if why:
            return 0, [f"step {i}: {why}, so the slide it added was left in the deck"]
        slide.Delete()
        return 1, []
    if kind == "moved":
        slide = _by_id(pres, inv.get("slide_id", 0))
        if slide is None:
            return 0, [f"step {i}: the slide it moved was removed since"]
        if not _order_now(pres, removed_later, list(after.get("order") or [])):
            return 0, [f"step {i}: the slides were moved or added to since, so the slide it moved was left where it is"]
        slide.MoveTo(int(inv.get("from") or 1))
        if not _order_now(pres, removed_later, list(inv.get("order") or [])):
            return 1, [f"step {i}: the slide was moved back, but the order reads differently now; look at it in PowerPoint"]
        return 1, []
    return 0, [f"step {i}: nothing is known about how to put it back, so it was left as it is"]


def _slides_restore_file(pres: Any, path: str, keep_copy_at: "str | None" = None) -> dict:
    """Put a change back, its last step first. ``keep_copy_at``: where the
    deck is copied before Undo takes a slide away ("" = no place, so no slide
    is taken away); None only for a change putting back its own earlier steps
    in the same call."""
    head, steps = read_undo(path)
    copy = str(head.get("copy") or "")
    restored, left = 0, []
    removed_later: set[int] = set()
    kept = None if keep_copy_at is None else {"at": keep_copy_at, "copy": ""}
    for step in reversed(steps):  # the last step made is put back first
        try:
            n, why = _undo_slide_step(pres, step, removed_later, copy, kept)
        except Refusal as r:
            n, why = 0, [f"step {step['i']} could not be put back: {r.words}"]
        except Exception as exc:  # noqa: BLE001
            if _is_busy(exc):
                raise
            n, why = 0, [f"step {step['i']} could not be put back: PowerPoint refused: {_word_words(exc)}"]
        inv = step.get("inverse") or {}
        if inv.get("kind") == "removed" and step.get("after") is not None:
            removed_later.add(int(inv.get("slide_id", 0)))
        restored += n
        left.extend(why)
    return {"restored": restored, "left": left, "steps": len(steps), "copy": (kept or {}).get("copy") or ""}


def op_slides_restore(req: dict) -> dict:
    path = str(req.get("undo_path") or "")
    head, steps = read_undo(path)
    if not steps:
        raise Refusal("there is nothing recorded to put back", "nothing")
    # By the place the deck was open from, and nothing looser.
    _app, pres = _find_deck(head.get("path") or head.get("document"), exact=True)
    _guard_deck(pres)
    out = _slides_restore_file(pres, path, keep_copy_at=str(req.get("copy_path") or ""))
    return {"ok": True, "document": str(pres.Name), **out}


PPT_HANDLERS = {"look": op_slides_look, "plan": op_slides_plan, "apply": op_slides_apply, "restore": op_slides_restore}
APPS = {"word": ("Word", HANDLERS, BUSY_WORDS), "powerpoint": ("PowerPoint", PPT_HANDLERS, PPT_BUSY_WORDS)}
NOT_WINDOWS_WORDS = {
    "word": (
        "Working in an open Word document needs Word on Windows. "
        "Use docx_edit (or write_document) to edit the saved .docx file instead."
    ),
    "powerpoint": (
        "Working in a deck open in PowerPoint needs PowerPoint on Windows. "
        "Use pptx_edit (or write_document) to edit the saved .pptx file instead."
    ),
}


def _app_of(request: dict) -> str:
    """Which program a request is for. An Undo goes to the program its own
    record names (a record from before PowerPoint was worked in is Word's)."""
    if request.get("op") == "restore":
        try:
            head, _steps = read_undo(str(request.get("undo_path") or ""))
            return str(head.get("app") or "word")
        except Exception:  # noqa: BLE001 — op_restore says it in words
            return "word"
    return str(request.get("app") or "word")


#: Exit after this long with no request (warm worker idle timeout).
IDLE_S = 120.0


def answer(request: Any) -> dict:
    """One request, one answer. Never raises."""
    if isinstance(request, dict) and request.get("op") == "ping":
        return {"ok": True, "pid": os.getpid()}
    if not isinstance(request, dict) or request.get("op") not in HANDLERS:
        return {"ok": False, "code": "bad_request", "error": "unknown request"}
    app = "word" if request.get("op") == "now" else _app_of(request)
    if app not in APPS:
        return {"ok": False, "code": "bad_request", "error": "only Word and PowerPoint can be worked in"}
    program, handlers, busy_words = APPS[app]
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": NOT_WINDOWS_WORDS[app]}
    try:
        pythoncom, _ = _com()
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "no_bridge", "error": f"This copy of Iron Jarvis cannot talk to {program} (its Windows bridge is missing)."}
    pythoncom.CoInitialize()
    try:
        last: "BaseException | None" = None
        for attempt in range(1 if request["op"] in ("apply", "restore") else 4):
            try:
                return handlers[request["op"]](request)
            except Refusal as r:
                out = {"ok": False, "code": r.code, "error": r.words}
                if getattr(r, "path", ""):
                    out["path"] = r.path  # type: ignore[attr-defined]
                return out
            except Exception as exc:  # noqa: BLE001
                last = exc
                if not _is_busy(exc):
                    break
                time.sleep(0.5 * (attempt + 1))
        if last is not None and _is_busy(last):
            return {"ok": False, "code": "busy", "error": busy_words}
        return {"ok": False, "code": f"{app}_refused", "error": f"{program} refused: {_word_words(last) if last else 'unknown'}"}
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:  # noqa: BLE001
            pass


def serve(
    lines: Any,
    write: Any,
    *,
    idle_s: float = IDLE_S,
    on_idle: Any = None,
) -> str:
    """Line-by-line JSON loop (same no-stdin-thread watchdog pattern as
    ``tts_worker.serve``). Works for both warm persistent sessions and
    one-shot EOF callers. Returns ``"eof"`` or ``"idle"``."""
    import threading  # noqa: PLC0415

    lock = threading.Lock()
    state = {"busy": False, "last": time.monotonic(), "idle": False}
    done = threading.Event()

    def _watch() -> None:
        while not done.is_set():
            with lock:
                left = idle_s - (time.monotonic() - state["last"])
                fire = not state["busy"] and left <= 0 and not state["idle"]
                if fire:
                    state["idle"] = True
            if fire:
                if on_idle is not None:
                    on_idle()
                return
            done.wait(min(max(left, 0.05), 1.0))

    threading.Thread(target=_watch, name="office-idle", daemon=True).start()
    try:
        for line in lines:
            with lock:
                if state["idle"]:
                    break
                state["busy"] = True
            try:
                text = line.strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except Exception:  # noqa: BLE001
                    req = None
                out = answer(req)
                write(json.dumps(out, ensure_ascii=True, default=str))
            finally:
                with lock:
                    state["busy"] = False
                    state["last"] = time.monotonic()
    finally:
        done.set()
    with lock:
        return "idle" if state["idle"] else "eof"


def _idle_limit() -> float:
    raw = os.environ.get("IRONJARVIS_WORKER_IDLE_S")
    if raw:
        try:
            v = float(raw)
            if v > 0:
                return v
        except ValueError:
            pass
    return IDLE_S


def main(argv: "list[str] | None" = None) -> int:
    del argv
    in_buf = getattr(sys.stdin, "buffer", None)
    out = sys.stdout
    lines = (
        (raw.decode("utf-8", errors="replace") for raw in iter(in_buf.readline, b""))
        if in_buf is not None
        else sys.stdin
    )

    def _write(text: str) -> None:
        out.write(text + "\n")
        out.flush()

    def _idle() -> None:
        try:
            out.flush()
        finally:
            os._exit(0)

    serve(lines, _write, idle_s=_idle_limit(), on_idle=_idle)
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised as a child process
    raise SystemExit(main())
