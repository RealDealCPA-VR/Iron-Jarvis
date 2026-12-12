"""H-26: the daemon's "In front" answer names the file in front in Excel, Word
and PowerPoint again while Word or PowerPoint runs.

v1.722.0 (idea 32-b) added a second top-level ``_part`` to ``office_worker.py``
(``_part(obj, attr)``: an attribute PowerPoint may not answer). Python kept the
later one, so ``op_now``'s ``_part(_word_now)`` and ``_part(_powerpoint_now)``
raised TypeError; ``answer`` turned that into ``ok: false`` with "Word refused:
TypeError", and ``documents/office_live.now`` (GET /office/live/now) answered
every program as not open. On screen: the chat's "In front" line reads only
Excel and Word, and asks that answer only while Word runs (with Word closed it
asks Excel's own read, which never went through ``op_now``), so while Word ran
the line was gone, Excel's name and Word's alike. A deck is not on that line
at all yet (32-c): this release does not put it there. No test ran ``op_now``
with Word or PowerPoint present (the release check asks the child for no app
at all).

Never real Office: the child's own answer (``office_worker.answer``, as the
child runs it on Windows, with a stand-in for its COM bridge) is read against
the suite's stand-in Word document (``FakeDoc``), its stand-in deck
(``FakePres``) and a stand-in Excel; and the daemon's ``office_live.now`` reads
that same answer from a stand-in child in this process. A file that was NEVER
SAVED (a new Document1, Presentation1 or Book1: a name and no folder) is named
in the answer like a saved one: it is the file only the open program holds.
Most tests here stand in for the layer that finds the open files (``_docs``,
``_active``, ``excel_worker._apps``), where a saved file and a never-saved one
are found differently. For Word that layer runs for real in the last test
(only the COM bridge and the window order are stand-ins): the user's own words
were that only a newly opened file never saved is missing, and ``_docs`` saw a
Word that ``GetActiveObject`` did not return only through a saved document,
so a never-saved Document1 in it was not seen and the saved one behind it was
named instead.

The kind (a name defined twice) is closed by
``tests/test_h26_no_name_defined_twice.py``.
"""

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

from iron_jarvis import excel_worker as X
from iron_jarvis import office_worker as W
from iron_jarvis.documents import office_live as O
from tests.test_leap32a_word_live import TEXT, FakeDoc
from tests.test_leap32b_slides_live import FakePres

#: A saved file's folder, spelled for the system the test runs on.
FOLDER = os.path.join(os.path.abspath(os.sep), "Work")
SETS = [["word"], ["powerpoint"], ["word", "powerpoint"], ["excel", "word", "powerpoint"]]
ALL = ["excel", "word", "powerpoint"]


class _Book:
    """A workbook as Excel names it (only what the "In front" answer reads)."""

    def __init__(self, name: str, full_name: str, saved: bool) -> None:
        self.Name, self.FullName, self.Saved, self.ReadOnly, self.AutoSaveOn = name, full_name, saved, False, False
        self.Worksheets = [SimpleNamespace(Name="Sheet1", Visible=-1)]


class _Excel:
    def __init__(self, book: _Book) -> None:
        self.Workbooks, self.ActiveWorkbook, self.ProtectedViewWindows, self.Calculation = [book], book, [], -4105
        self.ActiveSheet = SimpleNamespace(Name="Sheet1")
        self.Selection, self.ActiveCell = SimpleNamespace(Address="$B$4:$B$9"), SimpleNamespace(Address="$B$4")


class _PowerPoint:
    """PowerPoint as the "In front" answer reads it: how many decks are open,
    the one in front, and the slide shown."""

    def __init__(self, deck: FakePres) -> None:
        self.Presentations = SimpleNamespace(Count=1)
        self.ActivePresentation = deck
        self.ActiveWindow = SimpleNamespace(View=SimpleNamespace(Slide=SimpleNamespace(SlideIndex=2)))


class Office:
    """What is open: in each program a file in front, NEVER SAVED when
    ``fresh`` (a name and no folder), else saved in ``FOLDER``; Word has a
    saved document behind the one in front."""

    def __init__(self, fresh: bool) -> None:
        self.fresh, self.slept = fresh, []
        self.doc = FakeDoc(TEXT, "Document1" if fresh else os.path.join(FOLDER, "Letter.docx"))
        if fresh:
            self.doc.Name, self.doc.Saved = "Document1", False
        self.doc.ActiveWindow = SimpleNamespace(Selection=self.doc.Range(17, 51))  # "We are writing about the schedule."
        self.behind = FakeDoc(TEXT, os.path.join(FOLDER, "Notes.docx"))
        self.behind.Name = "Notes.docx"
        self.deck = FakePres("Presentation1" if fresh else os.path.join(FOLDER, "Deck.pptx"))
        if fresh:
            self.deck.Saved = 0
        self.book = _Book("Book1", "Book1", False) if fresh else _Book("Budget.xlsx", os.path.join(FOLDER, "Budget.xlsx"), True)
        self.names = {"word": "Document1" if fresh else "Letter.docx",
                      "powerpoint": "Presentation1" if fresh else "Deck.pptx",
                      "excel": "Book1" if fresh else "Budget.xlsx"}


@pytest.fixture()
def office(monkeypatch, request):
    """Every program a stand-in; nothing here can reach a real Office."""
    o = Office(getattr(request, "param", True))
    ppt = _PowerPoint(o.deck)
    monkeypatch.setattr(W, "_com", lambda: (SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None), None))
    monkeypatch.setattr(W, "_docs", lambda: ([(o.doc.Application, o.doc), (o.behind.Application, o.behind)], [], True))
    monkeypatch.setattr(W, "_active", lambda prog: ppt if prog == "PowerPoint.Application" else None)
    monkeypatch.setattr(X, "_apps", lambda: [_Excel(o.book)])
    monkeypatch.setattr(X, "_com", lambda: (_ for _ in ()).throw(AssertionError("the real Excel was asked")))
    # The child's waits between busy retries, through an injected clock.
    monkeypatch.setattr(W, "time", SimpleNamespace(sleep=o.slept.append))
    # The folder judge is not what is tested here: every folder may be read.
    monkeypatch.setattr("iron_jarvis.core.fs_policy.fs_read_ok", lambda p: (True, ""))
    return o


def _answer(request: dict) -> dict:
    """``office_worker.answer`` as the child runs it on Windows, through JSON
    as the real child's stdout carries it."""
    with pytest.MonkeyPatch.context() as m:
        m.setattr(sys, "platform", "win32")
        return json.loads(json.dumps(W.answer(request), default=str))


def _child_in_process(monkeypatch) -> "list[dict]":
    """A stand-in child for ``office_live``: the child's own answer."""
    asked: list[dict] = []

    def child(request: dict, timeout: float) -> dict:
        asked.append(request)
        return _answer(request)

    monkeypatch.setattr(O, "_ask_worker", child)
    return asked


# ------------------------------------------------------- the child's answer --


@pytest.mark.parametrize("office", [True, False], ids=["never-saved", "saved"], indirect=True)
@pytest.mark.parametrize("apps", SETS, ids="+".join)
def test_the_child_answers_each_program_asked_with_its_own_names(office, apps):
    out = _answer({"op": "now", "apps": apps})
    assert out.get("ok") is True, out
    assert set(out) == {"ok", *apps}, "only the programs asked about"
    if "word" in apps:
        assert out["word"] == {"ok": True, "open": True, "document": office.names["word"], "path": office.doc.FullName,
                               "others": 1, "protected_view": [], "unsaved": office.fresh, "words": 6}, out["word"]
    if "powerpoint" in apps:
        assert out["powerpoint"] == {"ok": True, "open": True, "presentation": office.names["powerpoint"],
                                     "path": office.deck.FullName, "others": 0, "unsaved": office.fresh, "slide": 2}, out["powerpoint"]
    if "excel" in apps:
        assert out["excel"]["ok"] is True and out["excel"]["active"]["workbook"] == office.names["excel"], out["excel"]
    if office.fresh:
        # Never saved: a name and no folder, and answered as open all the same.
        assert all(os.sep not in out[a]["path"] and out[a]["open"] is True for a in apps if a != "excel")


@pytest.mark.parametrize("asked", [{"op": "now", "apps": ["word"]}, {"op": "now", "app": "powerpoint", "apps": ["powerpoint"]}],
                         ids=["live_word", "live_powerpoint"])
def test_the_doctors_questions_are_answered_with_or_without_the_program_running(office, monkeypatch, asked):
    """The doctor's ``live_word`` and ``live_powerpoint`` rows ask the child
    exactly this (``onboarding/doctor.py``, pinned in
    ``tests/test_leap32a_worker_pin.py``). With the double ``_part`` both were
    refused even with the program closed: the rows said "Jarvis cannot reach
    Word on this PC (Word refused: TypeError)" wherever Word or PowerPoint was
    installed."""
    app = asked["apps"][0]
    out = _answer(asked)
    assert out["ok"] is True and out[app]["open"] is True, out
    monkeypatch.setattr(W, "_docs", lambda: ([], [], False))
    monkeypatch.setattr(W, "_active", lambda prog: None)
    out = _answer(asked)
    assert out["ok"] is True and out[app]["ok"] is True and out[app]["open"] is False, out


# ------------------------------------------------ the daemon's "In front" --


@pytest.mark.parametrize("office", [True, False], ids=["never-saved", "saved"], indirect=True)
@pytest.mark.parametrize("apps", SETS, ids="+".join)
async def test_in_front_offers_the_file_in_front_in_each_program_that_runs(office, apps, monkeypatch):
    asked = _child_in_process(monkeypatch)
    monkeypatch.setattr(O, "apps_running", lambda: {a: a in apps for a in O.APPS})
    out = await O.now()
    assert asked == [{"op": "now", "apps": [a for a in O.APPS if a in apps]}], "one child for every program that runs"
    names, fresh = office.names, office.fresh
    want = {
        "excel": {"open": True, "workbook": names["excel"], "sheet": "Sheet1", "selection": "B4:B9", "cell": "B4",
                  "unsaved": fresh, "others": 0},
        "word": {"open": True, "document": names["word"], "words": 6, "unsaved": fresh, "others": 1},
        "powerpoint": {"open": True, "presentation": names["powerpoint"], "slide": 2, "unsaved": fresh, "others": 0},
    }
    # A file never saved has a name and no folder: it is named all the same.
    assert out == {a: (want[a] if a in apps else {"open": False}) for a in O.APPS}, out


# --------------------------------- one program's fault stays that program's --


def _gone() -> dict:
    raise RuntimeError("it went away")


def _busy() -> dict:
    exc = Exception("Call was rejected by callee.")
    exc.hresult = -2147418111  # type: ignore[attr-defined]  # RPC_E_CALL_REJECTED: a dialog box is open
    raise exc


@pytest.mark.parametrize(("failing", "program"), [("word", "Word"), ("powerpoint", "PowerPoint")])
def test_a_program_that_fails_is_named_and_the_others_still_answer(office, monkeypatch, failing, program):
    monkeypatch.setattr(W, f"_{failing}_now", _gone)
    out = _answer({"op": "now", "apps": ALL})
    assert out["ok"] is True, out
    for other in {"word", "powerpoint"} - {failing}:
        assert out[other]["open"] is True, out
    assert out["excel"]["ok"] is True and out["excel"]["active"]["workbook"] == "Book1", out
    words = out[failing]["error"]
    assert out[failing]["ok"] is False and words.startswith(f"{program} ") and "RuntimeError" in words, out[failing]
    if failing == "powerpoint":
        assert "Word" not in words, "never Word's name for PowerPoint"


def test_a_busy_program_is_said_in_its_own_words(office, monkeypatch):
    monkeypatch.setattr(W, "_powerpoint_now", _busy)
    out = _answer({"op": "now", "apps": ["word", "powerpoint"]})
    assert out["ok"] is True and out["word"]["open"] is True, out
    assert out["powerpoint"] == {"ok": False, "code": "busy", "error": W.PPT_BUSY_WORDS}, out["powerpoint"]
    assert office.slept == [0.4, 0.8], "asked three times, through the injected clock"
    monkeypatch.setattr(W, "_powerpoint_now", lambda: {"ok": True, "open": False})
    monkeypatch.setattr(W, "_word_now", _busy)
    out = _answer({"op": "now", "apps": ["word", "powerpoint"]})
    assert out["word"] == {"ok": False, "code": "busy", "error": W.BUSY_WORDS} and out["powerpoint"]["ok"] is True, out


def test_a_fault_outside_one_programs_read_never_takes_the_others(office, monkeypatch):
    """A part that raises before its own guard (here Excel's) leaves Word and
    PowerPoint answering, and its words name that program, never Word."""

    def broken() -> dict:
        raise TypeError("_excel_now() missing 1 required positional argument")

    monkeypatch.setattr(W, "_excel_now", broken)
    out = _answer({"op": "now", "apps": ALL})
    assert out["ok"] is True, out
    assert out["word"]["open"] is True and out["powerpoint"]["open"] is True, out
    assert out["excel"]["ok"] is False and "Excel" in out["excel"]["error"] and "Word" not in out["excel"]["error"], out["excel"]


async def test_in_front_still_offers_word_and_excel_when_powerpoint_fails(office, monkeypatch):
    monkeypatch.setattr(W, "_powerpoint_now", _gone)
    _child_in_process(monkeypatch)
    monkeypatch.setattr(O, "apps_running", lambda: {a: True for a in O.APPS})
    out = await O.now()
    assert out["excel"]["open"] is True and out["excel"]["workbook"] == "Book1", out
    assert out["word"]["open"] is True and out["word"]["document"] == "Document1", out
    assert out["powerpoint"]["open"] is False and out["powerpoint"]["busy"].startswith("PowerPoint "), out


# ------------------------- the layer that finds the documents open in Word --
#
# The user's own words: only a newly opened file that was never saved is
# missing. ``_docs`` reached a Word that ``GetActiveObject`` did not return
# only through a SAVED document's name in Windows' table of running objects
# (``_rot_documents`` keeps only names with a Word ending), and listed only
# that document: a never-saved Document1 in the same Word was not seen, and
# the saved document behind it was named as the one in front. Here the real
# ``_docs``, ``_rot_documents`` and ``_word_now`` run; only the COM bridge
# (``_com``) and the window order (``_z_order``) are stand-ins.

#: How Windows' table of running objects names a running Word (Word's class).
WORD_CLASS_ENTRY = "!{000209FF-0000-0000-C000-000000000046}"
FRESH_HWND, SAVED_HWND = 11, 12


class _Word:
    """A running Word: its documents (in Word's own list order, which is not
    the order on screen), the one it has in front, and itself as its own
    ``Application``, as Word answers them."""

    Name = "Microsoft Word"

    def __init__(self, docs: list, active: "FakeDoc | None") -> None:
        self.Documents, self.active, self.ProtectedViewWindows = docs, active, []
        for doc in docs:
            doc.Application = self

    @property
    def Application(self) -> "_Word":  # noqa: N802
        return self

    @property
    def ActiveDocument(self) -> FakeDoc:  # noqa: N802
        if self.active is None:
            raise RuntimeError("This command is not available because no document is open.")
        return self.active


class _Entry:
    """One name in Windows' table of running objects, and what it names."""

    def __init__(self, name: str, obj: object) -> None:
        self.name, self.obj = name, obj

    def GetDisplayName(self, ctx: object, other: object) -> str:  # noqa: N802
        return self.name


class _Table(list):
    def GetObject(self, entry: _Entry) -> SimpleNamespace:  # noqa: N802
        return SimpleNamespace(QueryInterface=lambda iid: entry.obj)


def _fresh_and_saved() -> "tuple[FakeDoc, FakeDoc]":
    fresh = FakeDoc(TEXT, "Document1")
    fresh.Name, fresh.Saved = "Document1", False
    fresh.ActiveWindow = SimpleNamespace(Hwnd=FRESH_HWND, Selection=fresh.Range(17, 51))  # 6 words
    saved = FakeDoc(TEXT, os.path.join(FOLDER, "Notes.docx"))
    saved.Name = "Notes.docx"
    saved.ActiveWindow = SimpleNamespace(Hwnd=SAVED_HWND, Selection=saved.Range(0, 0))
    return fresh, saved


def _word_reached(how: str) -> "tuple[object, _Table, int]":
    """(what ``GetActiveObject("Word.Application")`` answers, the table of
    running objects, how many documents are open behind Document1). In each,
    the user's Word has a never-saved Document1 in front."""
    fresh, saved = _fresh_and_saved()
    hidden = _Word([], None)  # a Word another program started, with no document
    if how == "not-registered":
        # Word has not put itself in the table (it does so once it first loses
        # focus); its saved document is there by its file.
        _Word([saved, fresh], fresh)
        return RuntimeError("Operation unavailable"), _Table([_Entry(saved.FullName, saved)]), 1
    if how == "another-word-answers":
        mine = _Word([saved, fresh], fresh)
        table = _Table([_Entry(WORD_CLASS_ENTRY, hidden), _Entry(saved.FullName, saved), _Entry(WORD_CLASS_ENTRY, mine)])
        return hidden, table, 1
    # "only-the-new-document": no saved document at all, and the Word that
    # answers first is not the user's.
    mine = _Word([fresh], fresh)
    return hidden, _Table([_Entry(WORD_CLASS_ENTRY, hidden), _Entry(WORD_CLASS_ENTRY, mine)]), 0


@pytest.mark.parametrize("order", ["window-order-known", "no-window-order"])
@pytest.mark.parametrize("how", ["not-registered", "another-word-answers", "only-the-new-document"])
async def test_a_never_saved_document_in_front_is_offered_however_word_is_reached(monkeypatch, how, order):
    first, table, behind = _word_reached(how)

    def get_active(prog: str) -> object:
        assert prog == "Word.Application", prog
        if isinstance(first, Exception):
            raise first
        return first

    pythoncom = SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None,
                                GetRunningObjectTable=lambda: table, CreateBindCtx=lambda n: None, IID_IDispatch=None)
    monkeypatch.setattr(W, "_com", lambda: (pythoncom, SimpleNamespace(Dispatch=lambda o: o, GetActiveObject=get_active)))
    monkeypatch.setattr(W, "_z_order", lambda: {FRESH_HWND: 0, SAVED_HWND: 1} if order == "window-order-known" else {})
    monkeypatch.setattr(W, "time", SimpleNamespace(sleep=lambda s: pytest.fail("a busy retry was waited for")))
    monkeypatch.setattr("iron_jarvis.core.fs_policy.fs_read_ok", lambda p: (True, ""))

    out = _answer({"op": "now", "apps": ["word"]})
    assert out["word"] == {"ok": True, "open": True, "document": "Document1", "path": "Document1", "others": behind,
                           "protected_view": [], "unsaved": True, "words": 6}, out
    _child_in_process(monkeypatch)
    monkeypatch.setattr(O, "apps_running", lambda: {a: a == "word" for a in O.APPS})
    line = await O.now()
    # A name and no folder: offered on the In front line, never the saved one behind it.
    assert line["word"] == {"open": True, "document": "Document1", "words": 6, "unsaved": True, "others": behind}, line
