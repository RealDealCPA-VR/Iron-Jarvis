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
    file (a second Word, or one started by another program), never opened."""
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
            if not name.endswith(WORD_ENDINGS):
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
    front = _active("Word.Application")
    if front is not None:
        apps.append(front)
        try:
            for doc in front.Documents:
                pairs.setdefault(os.path.normcase(str(doc.FullName)), (front, doc))
        except Exception:  # noqa: BLE001
            pass
    for doc in _rot_documents():
        try:
            key = os.path.normcase(str(doc.FullName))
            if key not in pairs:
                pairs[key] = (doc.Application, doc)
                apps.append(doc.Application)
        except Exception:  # noqa: BLE001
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

    docs = sorted(pairs.values(), key=rank)
    if front is not None and docs and rank(docs[0]) == 1 << 30:
        # No window order known: Word's own active document goes first.
        try:
            act = os.path.normcase(str(front.ActiveDocument.FullName))
            docs.sort(key=lambda p: os.path.normcase(str(p[1].FullName)) != act)
        except Exception:  # noqa: BLE001
            pass
    return docs, protected, bool(apps)


def _find_doc(docs: "list[tuple[Any, Any]]", ref: Any, protected: "list[str]", *, exact: bool = False) -> "tuple[Any, Any]":
    """The document *ref* names (a full path, a file name, or a name without
    its ending); with no *ref*, the front-most. ``exact``: only the document
    open from exactly that place."""
    want = str(ref or "").strip()
    if want and any(doc_stem(p) == doc_stem(os.path.basename(want)) or p == want for p in protected):
        raise Refusal(
            f"'{os.path.basename(want)}' is open in Protected View. Press Enable Editing in Word first.", "protected_view"
        )
    if not docs:
        if protected:
            raise Refusal("The only document open in Word is in Protected View. Press Enable Editing in Word first.", "protected_view")
        raise Refusal("No document is open in Word on this PC. Open it in Word first.", "no_word")
    if not want:
        return docs[0]
    hits = [(a, d) for a, d in docs if _same_path(str(d.FullName), want)]
    low = want.lower()
    if not hits and not exact:
        hits = [(a, d) for a, d in docs if str(d.Name).lower() == low]
    if not hits and not exact:
        hits = [(a, d) for a, d in docs if doc_stem(str(d.Name)) == doc_stem(low)]
    if not hits and exact:
        raise Refusal(f"'{os.path.basename(want)}' is not open in Word now, so the change made in it cannot be put back.", "no_such_document")
    if not hits:
        names = ", ".join(sorted(str(d.Name) for _, d in docs)[:12])
        raise Refusal(f"No open document is called '{want}'. Open in Word now: {names}.", "no_such_document")
    if len(hits) > 1:
        raise Refusal(f"More than one open document is called '{want}'. Give its full path.", "ambiguous_document")
    return hits[0]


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
        return {"ok": True, "word_open": running, "documents": [], "protected_view": protected}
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
        return {"ok": True, "open": False, "running": running, "protected_view": protected}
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
    app = _active("PowerPoint.Application")
    if app is None:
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


def _part(read: Any) -> dict:
    for attempt in range(3):
        try:
            return read()
        except Refusal as r:
            return {"ok": False, "code": r.code, "error": r.words}
        except Exception as exc:  # noqa: BLE001
            if not _is_busy(exc) or attempt == 2:
                return {"ok": False, "code": "busy" if _is_busy(exc) else "refused",
                        "error": BUSY_WORDS if _is_busy(exc) else f"It did not answer: {_word_words(exc)}"}
            time.sleep(0.4 * (attempt + 1))
    return {"ok": False, "code": "busy", "error": BUSY_WORDS}


def op_now(req: dict) -> dict:
    """Names only, for the apps the daemon saw running (one child for all three)."""
    asked = req.get("apps") if isinstance(req.get("apps"), list) else ["excel", "word", "powerpoint"]
    want = [a for a in asked if a in ("excel", "word", "powerpoint")]
    out: dict[str, Any] = {"ok": True}
    if "excel" in want:
        out["excel"] = _excel_now()
    if "word" in want:
        out["word"] = _part(_word_now)
    if "powerpoint" in want:
        out["powerpoint"] = _part(_powerpoint_now)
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
    app, doc = _find_doc(docs, req.get("document"), protected)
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
    app, doc = _find_doc(docs, req.get("document"), protected)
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


def answer(request: Any) -> dict:
    """One request, one answer. Never raises."""
    if not isinstance(request, dict) or request.get("op") not in HANDLERS:
        return {"ok": False, "code": "bad_request", "error": "unknown request"}
    if request.get("op") != "now" and str(request.get("app") or "word") != "word":
        return {"ok": False, "code": "bad_request", "error": "only Word can be worked in so far"}
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": "Working in an open Word document needs Word on Windows."}
    try:
        pythoncom, _ = _com()
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "no_bridge", "error": "This copy of Iron Jarvis cannot talk to Word (its Windows bridge is missing)."}
    pythoncom.CoInitialize()
    try:
        last: "BaseException | None" = None
        for attempt in range(1 if request["op"] in ("apply", "restore") else 4):
            try:
                return HANDLERS[request["op"]](request)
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
            return {"ok": False, "code": "busy", "error": BUSY_WORDS}
        return {"ok": False, "code": "word_refused", "error": f"Word refused: {_word_words(last) if last else 'unknown'}"}
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:  # noqa: BLE001
            pass


def main(argv: "list[str] | None" = None) -> int:
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8") or "null")
    except Exception:  # noqa: BLE001
        request = None
    out = answer(request)
    sys.stdout.write(json.dumps(out, ensure_ascii=True, default=str))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised as a child process
    raise SystemExit(main())
