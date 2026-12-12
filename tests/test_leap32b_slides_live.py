"""Live PowerPoint (idea 32, phase 32-b): the open deck, slide by slide.

GitHub's runners have no PowerPoint, so PowerPoint is a stand-in here, at two
depths, as for Word (tests/test_leap32a_word_live.py):

* the child's own logic (``office_worker``) runs against a small stand-in deck
  (``FakePres``): a shape's words change and keep its first run's look, Undo
  writes every run and paragraph back, only while the place still holds what
  the change left; structure is reversed by exact inverses; a removal is a
  call of its own, a copy is saved first, and it is never called undoable;
  nothing is ever saved;
* the daemon's tools (``documents/office_live``) run against a stand-in child:
  what is read, what is carded, the Undo record, the change card, the arming
  words, both chat lanes and the chat's Undo.

The real PowerPoint is driven by ``tests/test_leap32b_slides_live_real.py``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis import office_worker as W
from iron_jarvis.core.approvals import flush_interrupt_notes
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.daemon.routes import undo as undo_routes
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.documents import office_live as O
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools.autoselect import wants_live_slides
from iron_jarvis.tools.base import ToolContext
from tests._fakes.sent import with_beside

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "iron_jarvis"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


# ------------------------------------------------------------- pure checks --


def test_the_steps_are_checked_before_powerpoint_is_asked():
    with pytest.raises(W.Refusal, match="at least one step"):
        W.check_slide_steps([])
    with pytest.raises(W.Refusal, match="at most 30"):
        W.check_slide_steps([{"op": "set_notes", "slide": 1, "expect": "", "text": "x"}] * 31)
    with pytest.raises(W.Refusal, match="step 1 has no known 'op'"):
        W.check_slide_steps([{"op": "save"}])
    with pytest.raises(W.Refusal, match="needs 'expect'"):
        W.check_slide_steps([{"op": "set_text", "slide": 1, "shape": 1, "text": "x"}])
    with pytest.raises(W.Refusal, match="needs 'slide'"):
        W.check_slide_steps([{"op": "duplicate_slide", "slide": 0, "expect": ""}])
    with pytest.raises(W.Refusal, match="needs 'layout'"):
        W.check_slide_steps([{"op": "add_slide", "slide": 1, "expect": "", "layout": " "}])
    assert W.check_slide_steps([{"op": "add_slide", "slide": 0, "layout": "Blank"}])[0]["expect"] == "", \
        "a new slide at the start goes after no slide, so it expects nothing"
    with pytest.raises(W.Refusal) as err:
        W.check_slide_steps([{"op": "set_notes", "slide": 1, "expect": "", "text": "x"},
                             {"op": "delete_slide", "slide": 2, "id": 257, "expect": "Plan"}])
    assert err.value.code == "bad_step" and "a change of its own" in err.value.words
    assert set(O.SLIDE_EDIT_OPS) == set(W.SLIDE_OPS) and set(O.REMOVE_OPS) == set(W.REMOVE_OPS), \
        "the tool offers exactly the steps the child knows"
    assert O.is_removal([{"op": "delete_slide"}]) and not O.is_removal([{"op": "set_text"}]) and not O.is_removal("x")


def test_the_child_refuses_a_program_it_does_not_know():
    assert W.answer({"op": "look", "app": "keynote"})["code"] == "bad_request"
    assert W._app_of({"op": "look", "app": "powerpoint"}) == "powerpoint" and W._app_of({"op": "look"}) == "word"


def test_an_undo_goes_to_the_program_its_record_names(tmp_path):
    rec = tmp_path / "u.jsonl"
    rec.write_text(json.dumps({"head": {"app": "powerpoint", "document": "Deck.pptx"}}) + "\n", encoding="utf-8")
    assert W._app_of({"op": "restore", "undo_path": str(rec)}) == "powerpoint" and O._record_app(str(rec)) == "powerpoint"
    rec.write_text(json.dumps({"head": {"document": "Letter.docx"}}) + "\n", encoding="utf-8")
    assert W._app_of({"op": "restore", "undo_path": str(rec)}) == "word" and O._record_app(str(rec)) == "word", \
        "a record from before PowerPoint was worked in is Word's"
    assert O._record_app(str(tmp_path / "gone.jsonl")) == "word"


# ------------------------------------------- the child's logic, on a stand-in --

PLAIN = {"Name": "Calibri", "Size": 20, "Bold": 0, "Italic": 0, "Underline": 0, "Shadow": 0, "Emboss": 0,
         "BaselineOffset": 0, "rgb": 0, "theme": 0, "bright": 0}
BOLD_RED = dict(PLAIN, Bold=-1, rgb=255)
PARA = {"IndentLevel": 1, "Alignment": 1, "SpaceBefore": 0, "SpaceAfter": 0, "SpaceWithin": 1, "BVisible": 0, "BType": 0}
MIXED = -2  # msoTriStateMixed


class _Font:
    """A text's font, as PowerPoint gives it: one value when every character
    shares it, "mixed" when not; setting it sets every character."""

    _MAP = {"Name": "Name", "Size": "Size", "Bold": "Bold", "Italic": "Italic", "Underline": "Underline",
            "Shadow": "Shadow", "Emboss": "Emboss", "BaselineOffset": "BaselineOffset"}

    def __init__(self, tr: "TR") -> None:
        object.__setattr__(self, "tr", tr)

    def _get(self, key: str):
        vals = {json.dumps(self.tr.chars.fonts[i][key]) for i in self.tr.span()}
        return json.loads(vals.pop()) if len(vals) == 1 else MIXED

    def __getattr__(self, name: str):
        if name in self._MAP:
            return self._get(name)
        if name == "Color":
            return _Color(self)
        raise AttributeError(name)

    def __setattr__(self, name: str, v) -> None:
        if name not in self._MAP:
            raise AttributeError(name)
        if isinstance(v, float):
            raise TypeError("PowerPoint is given a whole number")  # the child sends what it read back as one
        for i in self.tr.span():
            self.tr.chars.fonts[i][name] = v


class _Color:
    def __init__(self, font: _Font) -> None:
        object.__setattr__(self, "font", font)

    def __getattr__(self, name: str):
        f = self.font
        if name == "Type":
            return 2 if f._get("theme") else 1
        return f._get({"RGB": "rgb", "ObjectThemeColor": "theme", "Brightness": "bright"}[name])

    def __setattr__(self, name: str, v) -> None:
        key = {"RGB": "rgb", "ObjectThemeColor": "theme", "Brightness": "bright"}[name]
        for i in self.font.tr.span():
            self.font.tr.chars.fonts[i][key] = v
            if key == "rgb":
                self.font.tr.chars.fonts[i]["theme"] = 0


class _PF:
    """A paragraph format over every paragraph a text touches."""

    def __init__(self, tr: "TR") -> None:
        object.__setattr__(self, "tr", tr)

    def __getattr__(self, name: str):
        if name == "Bullet":
            return _Bullet(self.tr)
        vals = {self.tr.chars.paras[k][name] for k in self.tr.para_ids()}
        return vals.pop() if len(vals) == 1 else MIXED

    def __setattr__(self, name: str, v) -> None:
        if self.tr.chars.stuck_paras:
            return
        for k in self.tr.para_ids():
            self.tr.chars.paras[k][name] = v


class _Bullet:
    def __init__(self, tr: "TR") -> None:
        object.__setattr__(self, "tr", tr)

    def __getattr__(self, name: str):
        key = {"Visible": "BVisible", "Type": "BType"}[name]
        vals = {self.tr.chars.paras[k][key] for k in self.tr.para_ids()}
        return vals.pop() if len(vals) == 1 else MIXED

    def __setattr__(self, name: str, v) -> None:
        key = {"Visible": "BVisible", "Type": "BType"}[name]
        if self.tr.chars.stuck_paras:
            return
        for k in self.tr.para_ids():
            self.tr.chars.paras[k][key] = v


class Chars:
    """The words of one shape: each character's font, each paragraph's look,
    which characters hold a link."""

    def __init__(self, text: str, fonts: "list[dict] | None" = None, paras: "list[dict] | None" = None) -> None:
        self.text = text
        self.fonts = fonts or [dict(PLAIN) for _ in text]
        self.paras = paras or [dict(PARA) for _ in text.split("\r")]
        self.links = [False] * len(text)
        self.refuse = False
        self.on_write = None  # called before the words change (to read the undo record then)
        self.stuck_paras = False  # PowerPoint takes no paragraph look (level, alignment, bullets, spacing)

    def set_whole(self, v: str) -> None:
        """As PowerPoint does when a shape's whole text is set: every new
        character takes the first character's font, except that a NEW
        paragraph after the first takes the master's plain font; every
        paragraph takes the first paragraph's look; links go."""
        if self.refuse:
            raise RuntimeError("PowerPoint refused")
        if self.on_write:
            self.on_write()
        first = dict(self.fonts[0]) if self.fonts else dict(PLAIN)
        fonts, para = [], 0
        for ch in v:
            fonts.append(dict(first) if para == 0 else dict(PLAIN))
            if ch == "\r":
                para += 1
        self.text, self.fonts = v, fonts
        self.paras = [dict(self.paras[0] if self.paras else PARA) for _ in v.split("\r")]
        self.links = [False] * len(v)


class TR:
    """A TextRange: the whole of a shape's words (``whole``) or a part
    (1-based ``Start``, ``Length``, as PowerPoint counts)."""

    def __init__(self, chars: Chars, start0: int = 0, length: "int | None" = None) -> None:
        self.chars, self.start0, self._length = chars, start0, length

    @property
    def Length(self) -> int:  # noqa: N802
        return len(self.chars.text) - self.start0 if self._length is None else self._length

    @property
    def Start(self) -> int:  # noqa: N802
        return self.start0 + 1

    def span(self) -> range:
        return range(self.start0, self.start0 + self.Length)

    def para_ids(self) -> "list[int]":
        bounds, a = [], 0
        for k, part in enumerate(self.chars.text.split("\r")):
            b = a + len(part) + 1
            if a < max(self.start0 + self.Length, self.start0 + 1) and self.start0 < b:
                bounds.append(k)
            a = b
        return bounds or [0]

    @property
    def Text(self) -> str:  # noqa: N802
        return self.chars.text[self.start0:self.start0 + self.Length]

    @Text.setter
    def Text(self, v: str) -> None:  # noqa: N802
        assert self._length is None and self.start0 == 0, "the child writes a shape's whole text"
        self.chars.set_whole(v)

    @property
    def Font(self) -> _Font:  # noqa: N802
        return _Font(self)

    @property
    def ParagraphFormat(self) -> _PF:  # noqa: N802
        return _PF(self)

    @property
    def IndentLevel(self) -> int:  # noqa: N802
        vals = {self.chars.paras[k]["IndentLevel"] for k in self.para_ids()}
        return vals.pop() if len(vals) == 1 else MIXED

    @IndentLevel.setter
    def IndentLevel(self, v: int) -> None:  # noqa: N802
        if self.chars.stuck_paras:
            return
        for k in self.para_ids():
            self.chars.paras[k]["IndentLevel"] = v

    def ActionSettings(self, which: int):  # noqa: N802
        return SimpleNamespace(Action=7 if any(self.chars.links[i] for i in self.span()) else 0)

    def Characters(self, start: int, length: int) -> "TR":  # noqa: N802
        return TR(self.chars, start - 1, length)

    def _runs(self) -> "list[tuple[int, int]]":
        out: list[list[int]] = []
        for i in self.span():
            if out and self.chars.fonts[i] == self.chars.fonts[out[-1][0]]:
                out[-1][1] += 1
            else:
                out.append([i, 1])
        return [(a, n) for a, n in out]

    def _paras(self) -> "list[tuple[int, int]]":
        out, a = [], 0
        parts = self.chars.text.split("\r")
        for k, part in enumerate(parts):
            n = len(part) + (1 if k < len(parts) - 1 else 0)
            if n:
                out.append((a, n))
            a += n
        return out

    def Runs(self, k: "int | None" = None):  # noqa: N802
        runs = self._runs()
        if k is None:
            return SimpleNamespace(Count=len(runs))
        a, n = runs[k - 1]
        return TR(self.chars, a, n)

    def Paragraphs(self, k: "int | None" = None):  # noqa: N802
        paras = self._paras()
        if k is None:
            return SimpleNamespace(Count=len(paras))
        a, n = paras[k - 1]
        return TR(self.chars, a, n)


def _color(rgb: int = 0) -> SimpleNamespace:
    return SimpleNamespace(Type=1, RGB=rgb, ObjectThemeColor=0, Brightness=0.0)


def _fill(rgb: int = 16777215) -> SimpleNamespace:
    return SimpleNamespace(Visible=-1, Type=1, Transparency=0.0, ForeColor=_color(rgb), BackColor=_color())


class _Coll(list):
    @property
    def Count(self) -> int:  # noqa: N802
        return len(self)

    def __call__(self, k: int):
        return self[k - 1]

    def Item(self, k: int):  # noqa: N802
        return self[k - 1]


def _fill_like(fill) -> SimpleNamespace:
    """A copy of a fill, its kind (a picture fill stays one) and a gradient's
    stops kept."""
    out = _fill(fill.ForeColor.RGB)
    out.Type = fill.Type
    if hasattr(fill, "GradientStops"):
        out.GradientStops = _Coll(SimpleNamespace(Position=s.Position, Transparency=s.Transparency, Color=_color(s.Color.RGB))
                                  for s in fill.GradientStops)
    return out


def _gradient(*rgbs: int) -> SimpleNamespace:
    """A gradient fill (msoFillGradient) through these colours."""
    out = _fill(rgbs[0])
    out.Type = 3
    out.GradientStops = _Coll(SimpleNamespace(Position=k / max(len(rgbs) - 1, 1), Transparency=0.0, Color=_color(c))
                              for k, c in enumerate(rgbs))
    return out


class FakeTable:
    """A 2 x 2 table: each cell a shape with words."""

    def __init__(self, words: "list[str] | None" = None) -> None:
        words = words or ["Region", "Sales", "North", "12"]
        self.cells = [FakeShape(0, "cell", w) for w in words]
        self.Rows = _Coll(SimpleNamespace(Height=20.0) for _ in range(2))
        self.Columns = _Coll(SimpleNamespace(Width=100.0) for _ in range(2))

    def Cell(self, r: int, c: int):  # noqa: N802
        return SimpleNamespace(Shape=self.cells[(r - 1) * 2 + (c - 1)])

    def copy(self) -> "FakeTable":
        out = FakeTable([sh.chars.text for sh in self.cells])
        for mine, theirs in zip(out.cells, self.cells):
            mine.Fill = _fill_like(theirs.Fill)
        return out


def _effect(shape: "FakeShape", kind: int = 10) -> SimpleNamespace:
    """One animation on a shape (msoAnimEffect 10 = fade), started on a click."""
    return SimpleNamespace(EffectType=kind, Exit=0, Paragraph=0, Shape=shape,
                           Timing=SimpleNamespace(TriggerType=1, TriggerDelayTime=0.0, Duration=0.5, RepeatCount=1),
                           EffectParameters=SimpleNamespace(Direction=4))


class _TimeLine:
    """A slide's animations: the ones that run in turn (MainSequence) and
    the ones a click on a shape starts (InteractiveSequences)."""

    def __init__(self, main: "list | None" = None) -> None:
        self.MainSequence = _Coll(main or [])
        self.InteractiveSequences = _Coll()

    def copy(self, shapes: "list[FakeShape]") -> "_TimeLine":
        by_id = {s.Id: s for s in shapes}
        return _TimeLine([SimpleNamespace(**dict(vars(e), Shape=by_id[e.Shape.Id], Timing=SimpleNamespace(**vars(e.Timing)),
                                                 EffectParameters=SimpleNamespace(**vars(e.EffectParameters))))
                          for e in self.MainSequence])


class FakeShape:
    def __init__(self, sid: int, name: str, text: "str | None" = None, *, ph: int = 0, kind: int = 17,
                 chars: "Chars | None" = None) -> None:
        self.Id, self.Name = sid, name
        self.Type = 14 if ph else kind
        self.PlaceholderFormat = SimpleNamespace(Type=ph)
        self.chars = chars if chars is not None else (Chars(text) if text is not None else None)
        self.HasTextFrame = -1 if self.chars is not None else 0
        self.HasTable = -1 if kind == 19 else 0
        self.HasChart = -1 if kind == 3 else 0
        self.HasSmartArt = 0
        self.Table = FakeTable() if kind == 19 else None
        self.Left, self.Top, self.Width, self.Height = 40.0, 30.0 + 50 * sid, 600.0, 80.0
        self.Rotation, self.HorizontalFlip, self.VerticalFlip, self.Visible, self.ZOrderPosition = 0.0, 0, 0, -1, sid
        self.AutoShapeType = 1  # msoShapeRectangle
        self.Adjustments = _Coll()
        self.Fill = _fill()
        self.Line = SimpleNamespace(Visible=0, Weight=0.75, DashStyle=1, Style=1, Transparency=0.0, ForeColor=_color())

    @property
    def TextFrame(self):  # noqa: N802
        if self.chars is None:
            raise RuntimeError("This shape has no text frame.")
        return SimpleNamespace(TextRange=TR(self.chars))

    def copy(self) -> "FakeShape":
        c = Chars(self.chars.text, [dict(f) for f in self.chars.fonts], [dict(p) for p in self.chars.paras]) if self.chars else None
        out = FakeShape(self.Id, self.Name, ph=self.PlaceholderFormat.Type, kind=self.Type, chars=c)
        out.Type, out.HasTextFrame, out.HasTable, out.HasChart = self.Type, self.HasTextFrame, self.HasTable, self.HasChart
        out.HasSmartArt = self.HasSmartArt
        out.PlaceholderFormat = SimpleNamespace(**vars(self.PlaceholderFormat))
        out.Table = self.Table.copy() if self.Table is not None else None
        out.Left, out.Top, out.Width, out.Height, out.ZOrderPosition = self.Left, self.Top, self.Width, self.Height, self.ZOrderPosition
        out.AutoShapeType, out.Adjustments = self.AutoShapeType, _Coll(self.Adjustments)
        out.Fill = _fill_like(self.Fill)
        return out


class _Shapes(list):
    @property
    def Count(self) -> int:  # noqa: N802
        return len(self)

    def __call__(self, k: int):
        return self[k - 1]


class FakeSlide:
    def __init__(self, pres: "FakePres", sid: int, shapes: "list[FakeShape]", notes: "str | None" = "",
                 layout: str = "Title and Content") -> None:
        self.pres, self.SlideID, self.shapes, self.layout = pres, sid, _Shapes(shapes), layout
        self.notes = FakeShape(9000 + sid, "Notes Placeholder 2", notes, ph=2) if notes is not None else None
        self.SlideShowTransition = SimpleNamespace(Hidden=0)
        self.FollowMasterBackground = -1
        self.Background = SimpleNamespace(Fill=_fill())
        self.TimeLine = _TimeLine()
        self.Comments = _Coll()

    @property
    def SlideIndex(self) -> int:  # noqa: N802
        return self.pres.slides.index(self) + 1

    @property
    def Shapes(self) -> _Shapes:  # noqa: N802
        return self.shapes

    @property
    def NotesPage(self):  # noqa: N802
        return SimpleNamespace(Shapes=SimpleNamespace(Placeholders=[self.notes] if self.notes else []))

    @property
    def CustomLayout(self):  # noqa: N802
        return self.pres.layout(self.layout)

    def Duplicate(self):  # noqa: N802
        new = FakeSlide(self.pres, self.pres.next_id(), [s.copy() for s in self.shapes],
                        self.notes.chars.text if self.notes else None, self.layout)
        new.FollowMasterBackground, new.Background = self.FollowMasterBackground, SimpleNamespace(Fill=_fill_like(self.Background.Fill))
        new.TimeLine = self.TimeLine.copy(new.shapes)
        new.Comments = _Coll(SimpleNamespace(**vars(c)) for c in self.Comments)
        self.pres.slides.insert(self.SlideIndex, new)
        return lambda k: new

    def MoveTo(self, at: int) -> None:  # noqa: N802
        if self.pres.refuse_moves:
            raise RuntimeError("PowerPoint refused")
        self.pres.slides.remove(self)
        self.pres.slides.insert(at - 1, self)

    def Delete(self) -> None:  # noqa: N802
        self.pres.events.append(("delete", self.SlideID))
        self.pres.slides.remove(self)


class _Slides:
    def __init__(self, pres: "FakePres") -> None:
        self.pres = pres

    @property
    def Count(self) -> int:  # noqa: N802
        return len(self.pres.slides)

    def __call__(self, k: int) -> FakeSlide:
        return self.pres.slides[k - 1]

    def __iter__(self):
        return iter(list(self.pres.slides))

    def FindBySlideID(self, sid: int) -> FakeSlide:  # noqa: N802
        for s in self.pres.slides:
            if s.SlideID == sid:
                return s
        raise RuntimeError("Item not found")

    def AddSlide(self, at: int, layout) -> FakeSlide:  # noqa: N802
        sid = self.pres.next_id()
        new = FakeSlide(self.pres, sid, [FakeShape(2, "Title 1", "", ph=1), FakeShape(3, "Content Placeholder 2", "", ph=7)],
                        "", layout.Name)
        self.pres.slides.insert(at - 1, new)
        return new


LAYOUTS = ("Title Slide", "Title and Content", "Two Content", "Blank")


class FakePres:
    def __init__(self, full_name: str = r"C:\Work\Deck.pptx") -> None:
        self.FullName, self.Name = full_name, full_name.replace("\\", "/").rsplit("/", 1)[-1]
        self.ReadOnly, self.Final, self.Saved, self.AutoSaveOn = 0, False, -1, 0
        self.events: list[tuple] = []
        self.copies: list[str] = []
        self.refuse_moves = self.refuse_copy = False
        self.copy_lands = "yes"  # "no": SaveCopyAs returns without writing; "empty": writes an empty file
        self._id = 300
        design = SimpleNamespace()
        self._layouts = [SimpleNamespace(Name=n, Design=design) for n in LAYOUTS]
        design.SlideMaster = SimpleNamespace(CustomLayouts=self._layouts)
        self.SlideMaster = design.SlideMaster
        self._design = design
        self.Windows = SimpleNamespace(Count=0)
        title = Chars("Quarterly plan")
        body = Chars("Grow the list\rKeep costs flat")
        body.paras[1].update(IndentLevel=2, BVisible=-1, BType=1)
        # "Grow the list": "Grow" is bold and red, the rest plain.
        for i in range(4):
            body.fonts[i] = dict(BOLD_RED)
        self.slides = [
            FakeSlide(self, 256, [FakeShape(2, "Title 1", ph=1, chars=title)], "Say hello", "Title Slide"),
            FakeSlide(self, 257, [FakeShape(2, "Title 1", "Plan", ph=1), FakeShape(3, "Content Placeholder 2", ph=7, chars=body),
                                  FakeShape(4, "Slide Number Placeholder 3", "2", ph=13), FakeShape(5, "Table 4", kind=19)],
                      "Talk about the plan"),
            FakeSlide(self, 258, [FakeShape(2, "Title 1", "Thanks", ph=1)], None),
        ]
        # "Plan" fades its title in on a click, holds one comment, and its
        # body is filled with a gradient from red to white.
        plan = self.slides[1]
        plan.TimeLine = _TimeLine([_effect(plan.shapes[0])])
        plan.Comments = _Coll([SimpleNamespace(Author="Sam", Text="Check the numbers", Replies=_Coll())])
        plan.shapes[1].Fill = _gradient(255, 16777215)

    def next_id(self) -> int:
        self._id += 1
        return self._id

    def layout(self, name: str):
        return next(cl for cl in self._layouts if cl.Name == name)

    def Designs(self, k: int):  # noqa: N802
        return self._design

    @property
    def Slides(self) -> _Slides:  # noqa: N802
        return _Slides(self)

    def SaveCopyAs(self, path: str) -> None:  # noqa: N802
        self.events.append(("copy", path))
        if self.refuse_copy:
            raise RuntimeError("the disk is full")
        if self.copy_lands == "no":
            return
        Path(path).write_text("" if self.copy_lands == "empty" else "a copy of the deck", encoding="utf-8")
        self.copies.append(path)

    def Save(self, *a):  # noqa: N802
        raise AssertionError("the deck was saved")

    SaveAs = Close = Save

    # -- for the tests --
    def ids(self) -> "list[int]":
        return [s.SlideID for s in self.slides]

    def shape(self, slide: int, k: int) -> FakeShape:
        return self.slides[slide - 1].shapes[k - 1]


class _App:
    @property
    def ActiveWindow(self):  # noqa: N802
        raise RuntimeError("no window")


@pytest.fixture()
def deck(monkeypatch):
    p = FakePres()
    monkeypatch.setattr(W, "_ppt", lambda: (_App(), [p], []))
    return p


_N = iter(range(1, 10**9))


def _apply(tmp_path: Path, ops: list, **kw) -> dict:
    # A counter, never the clock: two changes a moment apart get two records.
    undo = tmp_path / f"u{next(_N)}.jsonl"
    out = W.op_slides_apply({"op": "apply", "app": "powerpoint", "presentation": "", "ops": ops, "undo_path": str(undo), **kw})
    out["_undo"] = str(undo)
    return out


def _restore(undo: str, copy: "str | None" = None) -> dict:
    """An Undo as the daemon asks for it: with a fresh place for the copy of
    the deck kept before a slide is taken away (``copy`` names another)."""
    at = f"{undo}.before-undo-{next(_N)}.pptx" if copy is None else copy
    return W.op_slides_restore({"op": "restore", "app": "powerpoint", "undo_path": undo, "copy_path": at})


BODY_OLD = "Grow the list\nKeep costs flat"
SET_BODY = {"op": "set_text", "slide": 2, "shape": 2, "expect": BODY_OLD, "text": "Grow the list by a third\nCut costs"}


def _look(chars: Chars) -> tuple:
    return chars.text, [dict(f) for f in chars.fonts], [dict(p) for p in chars.paras]


def test_the_look_lists_slides_and_shows_the_one_in_front_with_its_words_and_notes(deck):
    out = W.op_slides_look({"op": "look", "app": "powerpoint", "slide": 2})
    assert out["ok"] and out["powerpoint_open"] and out["presentations"][0]["name"] == "Deck.pptx"
    d = out["deck"]
    assert [s["title"] for s in d["slides"]] == ["Quarterly plan", "Plan", "Thanks"] and d["shown"] == 2
    two = d["slides"][1]
    assert [(s["shape"], s["name"], s["kind"]) for s in two["shapes"]] == [
        (1, "Title 1", "title"), (2, "Content Placeholder 2", "content"), (3, "Slide Number Placeholder 3", "slide number"),
        (4, "Table 4", "table")]
    assert two["shapes"][1]["text"] == BODY_OLD and two["shapes"][1]["looks"] == 2 and not two["shapes"][3]["has_text"]
    assert two["notes"] == "Talk about the plan" and "shapes" not in d["slides"][0], "only the slide asked for is shown in full"
    assert d["layouts"] == list(LAYOUTS) and d["selection"]["no_window"]
    text = O.render_slides_look(out)
    assert "* [2] Plan (Title and Content; id 257)" in text and "[4] Table 4 (table): no words Jarvis can change" in text
    assert "'id' is the slide's id from this list (delete_slide needs it" in text
    assert "Speaker notes of slide 2:" in text and "Talk about the plan" in text and "Slide 3" not in text
    # With a window: the slide in front and the selected words.
    win = SimpleNamespace(Presentation=deck, View=SimpleNamespace(Slide=deck.slides[0]),
                          Selection=SimpleNamespace(Type=3, SlideRange=[deck.slides[0]], ShapeRange=[deck.shape(1, 1)],
                                                    TextRange=SimpleNamespace(Text="Quarterly")))
    app = SimpleNamespace(ActiveWindow=win)
    W._ppt.__globals__  # noqa: B018 - the patched lookup stays in place
    sel = W._selection_in(app, deck)
    assert sel == {"slide": 1, "kind": "text", "slides": [1], "shapes": ["Title 1"], "text": "Quarterly"}


def test_a_slide_past_the_listed_ones_is_shown_with_its_words_notes_and_id(deck, tmp_path):
    """A deck of 205 slides: 200 are listed, and slide 203 asked for is shown
    in full all the same, so it can be changed and removed by its id."""
    for k in range(4, 206):
        deck.slides.append(FakeSlide(deck, 1000 + k, [FakeShape(2, "Title 1", f"Part {k}", ph=1)], f"Say part {k}"))
    out = W.op_slides_look({"op": "look", "app": "powerpoint", "slide": 203})
    d = out["deck"]
    assert d["shown"] == 203 and d["slides_count"] == 205 and len(d["slides"]) == W.SLIDES_LISTED + 1
    far = d["slides"][-1]
    assert far["slide"] == 203 and far["id"] == 1203 and far["shapes"][0]["text"] == "Part 203" and far["notes"] == "Say part 203"
    text = O.render_slides_look(out)
    assert "* [203] Part 203 (Title and Content; id 1203)" in text and "Speaker notes of slide 203:" in text
    assert "... and 4 more slide(s) not listed: ask for one by its number to see it with its id" in text
    removal = _apply(tmp_path, [{"op": "delete_slide", "slide": 203, "id": 1203, "expect": "Part 203"}],
                     copy_path=str(tmp_path / "c.pptx"))
    assert removal["ok"] and 1203 not in deck.ids() and len(deck.slides) == 204


def test_new_words_keep_the_first_runs_look_and_undo_writes_every_run_back(deck, tmp_path):
    body = deck.shape(2, 2).chars
    was = _look(body)
    out = _apply(tmp_path, [SET_BODY])
    assert out["ok"] and body.text == "Grow the list by a third\rCut costs"
    assert all(f == BOLD_RED for f in body.fonts), "every new word takes the first run's look (bold, red)"
    assert out["changes"] == [{"where": "slide 2, Content Placeholder 2", "before": BODY_OLD, "after": "Grow the list by a third\nCut costs"}]
    assert out["texts"] == 1 and out["saved"] is True and out["copy"] == ""
    back = _restore(out["_undo"])
    assert back["restored"] == 1 and back["left"] == [], back
    assert _look(body) == was, "the words, each run's font and each paragraph's level and bullets are back"
    assert back["copy"] == "" and not any(e[0] == "copy" for e in deck.events), "no slide was taken away, so no copy is made"


def test_undo_leaves_words_that_were_given_a_link_since(deck, tmp_path):
    """Only a link differs (words, fonts and paragraphs as the change left
    them): writing the old words back would take the user's link away."""
    body = deck.shape(2, 2).chars
    out = _apply(tmp_path, [SET_BODY])
    body.links[0] = True  # the user linked the first word since
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "changed again since" in back["left"][0], back
    assert body.text == "Grow the list by a third\rCut costs" and body.links[0]


def test_words_that_are_not_what_was_read_are_refused_and_nothing_changes(deck, tmp_path):
    was = _look(deck.shape(2, 2).chars)
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [dict(SET_BODY, expect="Grow the list")])
    assert err.value.code == "changed" and "Look again" in err.value.words and _look(deck.shape(2, 2).chars) == was
    with pytest.raises(W.Refusal) as err:
        W.op_slides_plan({"op": "plan", "ops": [dict(SET_BODY, slide=9)]})
    assert err.value.code == "changed" and "no slide 9" in err.value.words
    with pytest.raises(W.Refusal) as err:
        W.op_slides_plan({"op": "plan", "ops": [dict(SET_BODY, shape="Nothing here")]})
    assert err.value.code == "changed"


def test_undo_leaves_words_changed_since_and_words_restyled_since(deck, tmp_path):
    body = deck.shape(2, 2).chars
    out = _apply(tmp_path, [SET_BODY])
    body.set_whole(body.text.replace("Cut", "Halve"))  # the user wrote there since
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "changed again since" in back["left"][0] and "Halve" in body.text
    out = _apply(tmp_path, [dict(SET_BODY, expect=body.text.replace("\r", "\n"), text="Short")])
    body.fonts[0]["Italic"] = -1  # the user made it italic since: only the look changed
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "changed again since" in back["left"][0] and body.text == "Short"


def test_undo_leaves_a_paragraph_restyled_since_and_says_when_a_paragraph_look_did_not_come_back(deck, tmp_path):
    """Only a paragraph's look differs (words and fonts as the change left
    them): Undo leaves it. And when PowerPoint does not take a paragraph's
    look back, Undo says the look did not all come back."""
    body = deck.shape(2, 2).chars
    out = _apply(tmp_path, [SET_BODY])
    body.paras[1]["IndentLevel"] = 2  # the user indented the second paragraph since
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "changed again since" in back["left"][0], back
    assert body.paras[1]["IndentLevel"] == 2 and body.text == "Grow the list by a third\rCut costs"
    body.paras[1]["IndentLevel"] = 1  # as the change left it again
    body.stuck_paras = True  # PowerPoint takes no paragraph look now
    back = _restore(out["_undo"])
    assert back["restored"] == 1 and body.text == "Grow the list\rKeep costs flat", back
    assert len(back["left"]) == 1 and "not all of their look (its paragraphs' level, alignment, bullets or spacing)" in back["left"][0]


def test_speaker_notes_change_and_come_back(deck, tmp_path):
    out = _apply(tmp_path, [{"op": "set_notes", "slide": 2, "expect": "Talk about the plan", "text": "Two minutes on the plan"}])
    assert out["ok"] and deck.slides[1].notes.chars.text == "Two minutes on the plan"
    assert out["steps"][0]["summary"].startswith("slide 2, speaker notes:")
    assert _restore(out["_undo"])["restored"] == 1 and deck.slides[1].notes.chars.text == "Talk about the plan"
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "set_notes", "slide": 3, "expect": "", "text": "x"}])
    assert err.value.code == "no_notes"


def test_a_copied_slide_lands_right_after_and_undo_takes_it_away_only_while_unchanged(deck, tmp_path):
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 2, "expect": "Plan"}])
    assert out["ok"] and len(deck.slides) == 4 and deck.slides[2].shapes[0].chars.text == "Plan"
    assert "it is slide 3 now" in out["steps"][0]["summary"]
    assert _restore(out["_undo"])["restored"] == 1 and deck.ids() == [256, 257, 258]
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 2, "expect": "Plan"}])
    deck.slides[2].shapes[0].chars.text = "Plan B"  # the user wrote on the copy since
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "changed since, so it was left in the deck" in back["left"][0] and len(deck.slides) == 4


#: What the user may change on a copy after the change, its words left as
#: they were: each one keeps the copy (and the user's work) in the deck.
CHANGED_ON_THE_COPY = {
    "its title's font and colour": lambda copy: [f.update(Bold=-1, rgb=255) for f in copy.shapes[0].chars.fonts],
    "a shape's place": lambda copy: setattr(copy.shapes[1], "Left", 120.0),
    "a shape's size": lambda copy: setattr(copy.shapes[1], "Height", 200.0),
    "a shape's fill": lambda copy: setattr(copy.shapes[1].Fill.ForeColor, "RGB", 65280),
    "a shape's shadow": lambda copy: setattr(copy.shapes[1], "Shadow", SimpleNamespace(Visible=-1, OffsetX=3.0, OffsetY=3.0)),
    "the slide's background": lambda copy: setattr(copy, "FollowMasterBackground", 0),
    "a paragraph's level": lambda copy: copy.shapes[1].chars.paras[0].update(IndentLevel=3),
    "a table cell's words": lambda copy: setattr(copy.shapes[3].Table.cells[3].chars, "text", "13"),
    "its notes' look": lambda copy: [f.update(Italic=-1) for f in copy.notes.chars.fonts],
    # Round 2 of the review: each of these was NOT read, so Undo took the
    # copy away with the user's change on it.
    "a link put on its title's words": lambda copy: copy.shapes[0].chars.links.__setitem__(0, True),
    "an animation's effect": lambda copy: setattr(copy.TimeLine.MainSequence[0], "EffectType", 3),
    "an animation's timing": lambda copy: setattr(copy.TimeLine.MainSequence[0].Timing, "Duration", 2.0),
    "an animation's shape": lambda copy: setattr(copy.TimeLine.MainSequence[0], "Shape", copy.shapes[1]),
    "an animation started by a click on a shape": lambda copy: copy.TimeLine.InteractiveSequences.append(
        _Coll([_effect(copy.shapes[1])])),
    "a comment's words": lambda copy: setattr(copy.Comments[0], "Text", "Check the numbers again"),
    "a reply to a comment": lambda copy: setattr(copy.Comments[0], "Replies", _Coll(["Done"])),
    "a shape's form": lambda copy: setattr(copy.shapes[1], "AutoShapeType", 5),
    "a shape's corner": lambda copy: copy.shapes[1].Adjustments.append(0.3),
    "a gradient stop's colour": lambda copy: setattr(copy.shapes[1].Fill.GradientStops[1].Color, "RGB", 65280),
    # Read since round 1; named here so every part the Handbook lists has a case.
    "a shape's outline": lambda copy: setattr(copy.shapes[1].Line, "Weight", 3.0),
    "its transition": lambda copy: setattr(copy.SlideShowTransition, "EntryEffect", 3),
}


@pytest.mark.parametrize("what", list(CHANGED_ON_THE_COPY))
def test_undo_leaves_a_copied_slide_whose_look_was_changed_since(deck, tmp_path, what):
    out = _apply(tmp_path, [{"op": "set_notes", "slide": 2, "expect": "Talk about the plan", "text": "Two minutes"},
                            {"op": "duplicate_slide", "slide": 2, "expect": "Plan"}])
    assert out["ok"], out
    copy = deck.slides[2]
    assert copy.SlideID not in (256, 257, 258) and copy.shapes[0].chars.text == "Plan"
    CHANGED_ON_THE_COPY[what](copy)
    back = _restore(out["_undo"])
    assert copy in deck.slides, f"the copy stays after the user changed {what} on it"
    assert back["restored"] == 1 and deck.slides[1].notes.chars.text == "Talk about the plan", back
    assert back["left"] == ["step 2: the slide it added was changed since, so it was left in the deck"], back


def test_undo_never_takes_away_a_copied_slide_holding_what_jarvis_cannot_check(deck, tmp_path):
    """A chart's content cannot be read in full, nor words with more
    formatted parts than Undo keeps: a copy holding one stays, said so."""
    deck.slides[2].shapes.append(FakeShape(6, "Chart 5", kind=3))
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 3, "expect": "Thanks"}])
    assert out["ok"] and len(deck.slides) == 4, out
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and len(deck.slides) == 4, back
    assert "holds a chart, which Jarvis cannot check for changes made since, so it was left in the deck" in back["left"][0]
    deck.slides[3:] = []
    deck.slides[2].shapes[1:] = []
    many = deck.slides[2].shapes[0].chars
    many.text = "ab" * (W.RUNS_MAX + 1)
    many.fonts = [dict(PLAIN, Bold=-1 if i % 2 else 0) for i in range(len(many.text))]
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 3, "expect": many.text}])
    assert out["ok"] and len(deck.slides) == 4, out
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and len(deck.slides) == 4 and "more differently formatted parts" in back["left"][0], back


def _picture_placeholder(contained: int) -> FakeShape:
    shape = FakeShape(6, "Content Placeholder 5", ph=7)
    shape.PlaceholderFormat.ContainedType = contained
    return shape


def _with_cell_picture(slide: FakeSlide) -> None:
    table = FakeShape(6, "Table 5", kind=19)
    table.Table.cells[0].Fill.Type = 6
    slide.shapes.append(table)


def _smartart(slide: FakeSlide) -> None:
    shape = FakeShape(6, "Diagram 5")
    shape.HasSmartArt = -1
    slide.shapes.append(shape)


#: What PowerPoint gives no fingerprint of: a swapped picture of the same
#: size and place (Change Picture keeps both) could not be told apart, so a
#: copy holding one stays, said so. Each picture case was read as
#: "unchanged" before review round 2. The objects after them were never read.
HOLDS_A_PICTURE = {
    "SmartArt": (_smartart, "SmartArt"),
    "an embedded object": (lambda s: s.shapes.append(FakeShape(6, "Object 5", kind=7)), "an embedded object"),
    "a video": (lambda s: s.shapes.append(FakeShape(6, "Video 5", kind=16)), "a video or sound"),
    "a picture": (lambda s: s.shapes.append(FakeShape(6, "Picture 5", kind=13)), "a picture"),
    "an SVG picture": (lambda s: s.shapes.append(FakeShape(6, "Graphic 5", kind=28)), "a picture"),
    "a linked picture": (lambda s: s.shapes.append(FakeShape(6, "Picture 5", kind=11)), "a picture"),
    "a placeholder holding a picture": (lambda s: s.shapes.append(_picture_placeholder(13)), "a picture"),
    "a placeholder holding a video": (lambda s: s.shapes.append(_picture_placeholder(16)), "a video or sound"),
    "a shape filled with a picture": (lambda s: setattr(s.shapes[0].Fill, "Type", 6), "a picture fill"),
    "a shape filled with a texture": (lambda s: setattr(s.shapes[0].Fill, "Type", 4), "a picture fill"),
    "a table cell filled with a picture": (_with_cell_picture, "a picture fill"),
    "its own picture background": (lambda s: (setattr(s, "FollowMasterBackground", 0), setattr(s.Background.Fill, "Type", 6)),
                                   "a picture fill"),
}


@pytest.mark.parametrize("what", list(HOLDS_A_PICTURE))
def test_undo_never_takes_away_a_copied_slide_holding_a_picture_or_an_object(deck, tmp_path, what):
    put, words = HOLDS_A_PICTURE[what]
    put(deck.slides[2])
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 3, "expect": "Thanks"}])
    assert out["ok"] and len(deck.slides) == 4, out
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and len(deck.slides) == 4, back
    assert f"holds {words}, which Jarvis cannot check for changes made since, so it was left in the deck" in back["left"][0], back
    assert not any(e[0] == "copy" for e in deck.events), "nothing was taken away, so no copy"


def test_a_copy_that_shows_the_masters_picture_background_is_still_taken_away(deck, tmp_path):
    """A slide that follows its master's background (a picture, often) has
    no background of its own to check: Undo takes the copy away."""
    deck.slides[2].Background.Fill.Type = 6  # what PowerPoint shows: the master's picture
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 3, "expect": "Thanks"}])
    back = _restore(out["_undo"])
    assert back["restored"] == 1 and back["left"] == [] and deck.ids() == [256, 257, 258], back


def test_undo_keeps_a_copy_of_the_deck_before_it_takes_a_slide_away(deck, tmp_path):
    """Whatever of the user's the print does not read (strikethrough, a
    freeform's points) is in that copy. One copy per Undo, saved BEFORE the
    first slide goes; never without one, never over a file already there."""
    ops = [{"op": "duplicate_slide", "slide": 2, "expect": "Plan"}, {"op": "add_slide", "slide": 3, "expect": "Thanks", "layout": "Blank"}]
    out = _apply(tmp_path, ops)
    assert out["ok"] and len(deck.slides) == 5, out
    deck.events.clear()
    copy = tmp_path / "before undo.pptx"
    back = _restore(out["_undo"], str(copy))
    assert back["restored"] == 2 and back["left"] == [] and back["copy"] == str(copy) and copy.is_file(), back
    assert [e[0] for e in deck.events] == ["copy", "delete", "delete"] and deck.ids() == [256, 257, 258]
    assert deck.Saved == -1 and deck.FullName == r"C:\Work\Deck.pptx", "a copy leaves the deck's own place and Saved flag alone"
    for why, setup in (("there was no place to keep a copy of the deck first", lambda: ""),
                       ("a copy of the deck could not be kept first", lambda: setattr(deck, "refuse_copy", True) or None),
                       ("a copy of the deck could not be kept first", lambda: setattr(deck, "copy_lands", "empty") or None),
                       ("a copy of the deck could not be kept first",
                        lambda: (tmp_path / "taken.pptx").write_text("an earlier copy", encoding="utf-8") and str(tmp_path / "taken.pptx"))):
        deck.refuse_copy, deck.copy_lands = False, "yes"
        out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 2, "expect": "Plan"}])
        deck.events.clear()
        at = setup()
        back = _restore(out["_undo"], at) if at is not None else _restore(out["_undo"])
        assert back["restored"] == 0 and len(deck.slides) == 4, (why, back)
        assert back["left"] == [f"step 1: {why}, so the slide it added was left in the deck"], (why, back)
        assert not any(e[0] == "delete" for e in deck.events), "never taken away without the copy"
        deck.slides[2:3] = []
    assert (tmp_path / "taken.pptx").read_text(encoding="utf-8") == "an earlier copy", "never written over"


def test_a_new_slide_takes_a_layout_the_deck_has_and_undo_removes_it(deck, tmp_path):
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "add_slide", "slide": 1, "expect": "Quarterly plan", "layout": "Comparison"}])
    assert err.value.code == "no_layout" and "Title Slide, Title and Content, Two Content, Blank" in err.value.words
    assert len(deck.slides) == 3
    out = _apply(tmp_path, [{"op": "add_slide", "slide": 1, "expect": "Quarterly plan", "layout": "two content"}])
    assert out["ok"] and deck.slides[1].layout == "Two Content" and len(deck.slides) == 4
    out0 = _apply(tmp_path, [{"op": "add_slide", "slide": 0, "layout": "Blank"}])
    assert deck.slides[0].layout == "Blank" and len(deck.slides) == 5
    assert _restore(out0["_undo"])["restored"] == 1 and _restore(out["_undo"])["restored"] == 1
    assert deck.ids() == [256, 257, 258]


def test_a_moved_slide_goes_back_only_while_the_order_is_as_the_change_left_it(deck, tmp_path):
    out = _apply(tmp_path, [{"op": "move_slide", "slide": 1, "expect": "Quarterly plan", "to": 3}])
    assert out["ok"] and deck.ids() == [257, 258, 256]
    assert _restore(out["_undo"])["restored"] == 1 and deck.ids() == [256, 257, 258]
    out = _apply(tmp_path, [{"op": "move_slide", "slide": 1, "expect": "Quarterly plan", "to": 3}])
    deck.slides[0].MoveTo(2)  # the user moved slides since
    was = deck.ids()
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "left where it is" in back["left"][0] and deck.ids() == was
    with pytest.raises(W.Refusal, match="at place 1 already"):
        _apply(tmp_path, [{"op": "move_slide", "slide": 1, "expect": deck.slides[0].shapes[0].chars.text, "to": 1}])


def test_a_second_move_is_judged_by_the_deck_as_the_first_move_left_it(deck, tmp_path):
    """"Thanks" to the start, then "Plan" (place 2 when read, place 3 after the
    first move) to place 2: never refused as "already there"."""
    out = _apply(tmp_path, [{"op": "move_slide", "slide": 3, "expect": "Thanks", "to": 1},
                            {"op": "move_slide", "slide": 2, "expect": "Plan", "to": 2}])
    assert out["ok"], out
    assert deck.ids() == [258, 257, 256]
    assert _restore(out["_undo"])["restored"] == 2 and deck.ids() == [256, 257, 258]


def test_a_reorder_spelled_as_three_moves_is_planned_and_made_alike(deck, tmp_path):
    """C, A, B as three moves: after the first, A and B are at their places
    already. The plan accepts it, so the apply must make it, not refuse it."""
    ops = [{"op": "move_slide", "slide": 3, "expect": "Thanks", "to": 1},
           {"op": "move_slide", "slide": 1, "expect": "Quarterly plan", "to": 2},
           {"op": "move_slide", "slide": 2, "expect": "Plan", "to": 3}]
    assert W.op_slides_plan({"op": "plan", "ops": ops})["ok"]
    out = _apply(tmp_path, ops)
    assert out["ok"], out
    assert deck.ids() == [258, 256, 257] and len(out["steps"]) == 3
    back = _restore(out["_undo"])
    assert back["left"] == [] and deck.ids() == [256, 257, 258], back


def test_steps_find_their_slides_by_what_was_read_even_after_an_earlier_step_moved_them(deck, tmp_path):
    # Slide 1 moves to the end first: "slide 3" in the next step is still the
    # slide that was third when the deck was read ("Thanks"), not the one that
    # is third after the move.
    out = _apply(tmp_path, [{"op": "move_slide", "slide": 1, "expect": "Quarterly plan", "to": 3},
                            {"op": "set_text", "slide": 3, "shape": 1, "expect": "Thanks", "text": "Thank you"}])
    assert out["ok"] and deck.ids() == [257, 258, 256] and deck.shape(2, 1).chars.text == "Thank you"
    assert deck.shape(3, 1).chars.text == "Quarterly plan", "never written on the slide that moved into place 3"
    back = _restore(out["_undo"])
    assert back["restored"] == 2 and deck.ids() == [256, 257, 258] and deck.shape(3, 1).chars.text == "Thanks"


def test_a_removal_names_its_slide_by_id_and_a_step_whose_slide_has_another_id_is_refused(deck, tmp_path):
    copy = tmp_path / "c.pptx"
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "expect": "Thanks"}], copy_path=str(copy))
    assert err.value.code == "bad_step" and "needs 'id'" in err.value.words and deck.ids() == [256, 257, 258] and not copy.exists()
    # The look showed slide 3 with no title (id 258); then the user added a
    # slide with no title before it. Number and title both match the new one.
    deck.slides[2].shapes[0].chars.text = ""
    deck.slides.insert(2, FakeSlide(deck, deck.next_id(), [FakeShape(2, "Title 1", "", ph=1)], ""))
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "id": 258, "expect": ""}], copy_path=str(copy))
    assert err.value.code == "changed" and "id 258" in err.value.words, err.value.words
    assert len(deck.slides) == 4 and 258 in deck.ids() and not copy.exists(), "the slide now at place 3 is never removed"
    for op in ({"op": "move_slide", "slide": 3, "id": 258, "expect": "", "to": 1},
               {"op": "duplicate_slide", "slide": 3, "id": 258, "expect": ""},
               {"op": "add_slide", "slide": 3, "id": 258, "expect": "", "layout": "Blank"},
               {"op": "set_text", "slide": 3, "id": 258, "shape": 1, "expect": "", "text": "x"},
               {"op": "set_notes", "slide": 3, "id": 258, "expect": "", "text": "x"}):
        with pytest.raises(W.Refusal) as err:
            W.op_slides_plan({"op": "plan", "ops": [op]})
        assert err.value.code == "changed", op
    out = _apply(tmp_path, [{"op": "delete_slide", "slide": 4, "id": 258, "expect": ""}], copy_path=str(copy))
    assert out["ok"] and 258 not in deck.ids() and len(deck.slides) == 3


def test_two_steps_on_the_same_words_are_refused(deck, tmp_path):
    with pytest.raises(W.Refusal, match="steps 1 and 2 change the same text"):
        _apply(tmp_path, [SET_BODY, dict(SET_BODY, text="again")])


def test_a_change_is_all_or_nothing(deck, tmp_path):
    body = deck.shape(2, 2).chars
    was, order = _look(body), deck.ids()
    deck.refuse_moves = True
    out = _apply(tmp_path, [SET_BODY, {"op": "move_slide", "slide": 3, "expect": "Thanks", "to": 1}])
    assert out["ok"] is False and out["unchanged"] and "The 1 step(s) before it were put back" in out["error"], out
    assert _look(body) == was and deck.ids() == order
    # A slide the same call copied a moment before is taken away again with
    # no copy of the deck: nothing of the user's can be on it yet.
    out = _apply(tmp_path, [{"op": "duplicate_slide", "slide": 2, "expect": "Plan"},
                            {"op": "move_slide", "slide": 3, "expect": "Thanks", "to": 1}])
    assert out["ok"] is False and out["unchanged"] and deck.ids() == order, out
    assert [e[0] for e in deck.events] == ["delete"]


def test_read_only_and_final_decks_are_refused_in_words(deck, tmp_path):
    deck.ReadOnly = -1
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [SET_BODY])
    assert err.value.code == "read_only"
    deck.ReadOnly, deck.Final = 0, True
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [SET_BODY])
    assert err.value.code == "final" and "Edit Anyway" in err.value.words


def test_words_powerpoint_fills_in_a_link_and_a_table_are_refused(deck, tmp_path):
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "set_text", "slide": 2, "shape": 3, "expect": "2", "text": "3"}])
    assert err.value.code == "filled_in" and "a slide number" in err.value.words
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "set_text", "slide": 2, "shape": "Table 4", "expect": "", "text": "x"}])
    assert err.value.code == "no_text"
    deck.shape(2, 2).chars.links[6] = True
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [SET_BODY])
    assert err.value.code == "link" and deck.shape(2, 2).chars.text.startswith("Grow the list\r")


def test_the_undo_record_is_written_before_the_words_change(deck, tmp_path):
    undo = tmp_path / "u.jsonl"
    body = deck.shape(2, 2).chars
    seen: list[list[str]] = []
    body.on_write = lambda: seen.append(undo.read_text(encoding="utf-8").splitlines())
    W.op_slides_apply({"op": "apply", "presentation": "", "ops": [SET_BODY], "undo_path": str(undo)})
    (lines,) = seen
    assert json.loads(lines[0])["head"]["app"] == "powerpoint" and json.loads(lines[1])["inverse"]["kind"] == "text"
    assert len(lines) == 2, "the step's own row is there before PowerPoint is asked to change the words"


def test_a_removal_saves_a_copy_first_and_is_never_called_undoable(deck, tmp_path):
    copy = tmp_path / "copies" / "Deck.pptx"
    copy.parent.mkdir()
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}])
    assert err.value.code == "no_copy" and len(deck.slides) == 3, "never removed without a place for the copy"
    deck.refuse_copy = True
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}], copy_path=str(copy))
    assert err.value.code == "no_copy" and len(deck.slides) == 3 and ("delete", 258) not in deck.events
    deck.refuse_copy = False
    out = _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}], copy_path=str(copy))
    assert out["ok"] and deck.ids() == [256, 257] and out["copy"] == str(copy) and copy.is_file()
    assert deck.events[-2:] == [("copy", str(copy)), ("delete", 258)], "the copy is saved BEFORE the slide goes"
    assert out["removed"] == [{"slide": 3, "title": "Thanks"}]
    back = _restore(out["_undo"])
    assert back["restored"] == 0 and "cannot be put back by Undo" in back["left"][0] and str(copy) in back["left"][0]
    assert deck.Saved == -1, "a copy leaves the deck's own Saved flag alone"


@pytest.mark.parametrize("lands", ["no", "empty"])
def test_a_removal_whose_copy_did_not_land_removes_nothing(deck, tmp_path, lands):
    copy = tmp_path / "c.pptx"
    deck.copy_lands = lands  # PowerPoint answered, but wrote no copy (or an empty file)
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}], copy_path=str(copy))
    assert err.value.code == "no_copy" and deck.ids() == [256, 257, 258]
    assert ("copy", str(copy)) in deck.events and not any(e[0] == "delete" for e in deck.events)


def test_a_removal_never_writes_its_copy_over_a_file_already_there(deck, tmp_path):
    copy = tmp_path / "c.pptx"
    copy.write_text("an earlier copy", encoding="utf-8")
    with pytest.raises(W.Refusal) as err:
        _apply(tmp_path, [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}], copy_path=str(copy))
    assert err.value.code == "no_copy" and deck.ids() == [256, 257, 258]
    assert copy.read_text(encoding="utf-8") == "an earlier copy" and deck.events == []


def test_a_deck_in_protected_view_is_refused_in_powerpoints_words(monkeypatch):
    p = FakePres()
    monkeypatch.setattr(W, "_ppt", lambda: (_App(), [p], ["Locked.pptx"]))
    with pytest.raises(W.Refusal) as err:
        W.op_slides_plan({"op": "plan", "presentation": "Locked.pptx", "ops": [SET_BODY]})
    assert err.value.code == "protected_view" and "Press Enable Editing in PowerPoint first" in err.value.words
    monkeypatch.setattr(W, "_ppt", lambda: (_App(), [], ["Locked.pptx"]))
    with pytest.raises(W.Refusal) as err:
        W.op_slides_plan({"op": "plan", "ops": [SET_BODY]})
    assert err.value.code == "protected_view" and "The only presentation open in PowerPoint" in err.value.words
    look = W.op_slides_look({"op": "look"})
    assert look["protected_view"] == ["Locked.pptx"] and "Protected View" in O.render_slides_look(look)


def test_undo_writes_only_into_the_deck_open_from_the_recorded_place(monkeypatch, tmp_path):
    import sys

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(W, "_com", lambda: (SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None), None))
    mine, other = FakePres(r"C:\Work\Deck.pptx"), FakePres(r"C:\Other\Deck.pptx")
    open_now = [mine, other]
    monkeypatch.setattr(W, "_ppt", lambda: (_App(), list(open_now), []))
    undo = tmp_path / "u.jsonl"
    out = W.op_slides_apply({"op": "apply", "presentation": mine.FullName, "undo_path": str(undo),
                             "ops": [{"op": "set_text", "slide": 3, "shape": 1, "expect": "Thanks", "text": "Bye"}]})
    assert out["ok"] and mine.shape(3, 1).chars.text == "Bye" and other.shape(3, 1).chars.text == "Thanks"
    other.shape(3, 1).chars.text = "Bye"
    open_now.remove(mine)
    answer = W.answer({"op": "restore", "undo_path": str(undo)})
    assert answer["ok"] is False and answer["code"] == "no_such_document", answer
    assert other.shape(3, 1).chars.text == "Bye", "never put back into another deck with the same name"


#: A deck in a folder Jarvis may not read, spelled as an absolute path on the
#: computer running the test (the folder judge only weighs an absolute path).
PRIVATE_DECK = str(Path(os.path.abspath(os.sep)) / "Private" / "Deck.pptx")


# --------------------------------------------- the daemon's tools, stand-in child --


class FakeChild:
    """Answers the child's PowerPoint requests from a script and remembers them."""

    def __init__(self) -> None:
        self.asked: list[dict] = []
        deck = {"presentation": "Deck.pptx", "path": "", "slides_count": 2, "shown": 2,
                "selection": {"slide": 2, "kind": "none"}, "layouts": ["Title Slide", "Blank"],
                "slides": [{"slide": 1, "id": 256, "title": "Quarterly plan", "layout": "Title Slide"},
                           {"slide": 2, "id": 257, "title": "Plan", "layout": "Title and Content",
                            "shapes": [{"shape": 1, "id": 2, "name": "Title 1", "kind": "title", "text": "Plan", "has_text": True},
                                       {"shape": 2, "id": 3, "name": "Content Placeholder 2", "kind": "content",
                                        "text": "Grow the list", "has_text": True, "looks": 2}],
                            "notes": "Talk about the plan"}]}
        self.look = {"ok": True, "powerpoint_open": True, "protected_view": [],
                     "presentations": [{"name": "Deck.pptx", "path": "", "saved": False, "active": True, "slides": 2}], "deck": deck}
        self.plan = {"ok": True, "presentation": "Deck.pptx", "path": "", "texts": 1, "removes": 0,
                     "steps": [{"n": 1, "op": "set_text", "summary": "slide 2, Content Placeholder 2"}]}
        self.apply = {"ok": True, "presentation": "Deck.pptx", "path": "", "texts": 1, "saved": False, "removed": [], "copy": "",
                      "steps": [{"n": 1, "op": "set_text", "summary": "slide 2, Content Placeholder 2"}],
                      "changes": [{"where": "slide 2, Content Placeholder 2", "before": "Grow the list", "after": "Grow the list by a third"}]}
        self.restore = {"ok": True, "document": "Deck.pptx", "restored": 1, "left": [], "steps": 1}

    def __call__(self, request: dict, timeout: float) -> dict:
        self.asked.append(request)
        if request["op"] == "apply" and request.get("undo_path"):
            Path(request["undo_path"]).write_text(json.dumps({"head": {"app": "powerpoint", "document": "Deck.pptx", "path": ""}}) + "\n",
                                                  encoding="utf-8")
        return json.loads(json.dumps(getattr(self, request["op"])))

    def ops(self) -> list[str]:
        return [r["op"] for r in self.asked]


@pytest.fixture()
def child(monkeypatch):
    fake = FakeChild()
    monkeypatch.setattr(O, "_ask_worker", fake)
    return fake


def _ctx(home: Path) -> ToolContext:
    return ToolContext(workspace=home / "ws", session_id="chat", agent_run_id="r",
                       config=SimpleNamespace(home=home), event_bus=None, engine=None)


EDIT = {"ops": [{"op": "set_text", "slide": 2, "shape": 2, "expect": "Grow the list", "text": "Grow the list by a third"}]}
REMOVE = {"ops": [{"op": "delete_slide", "slide": 2, "id": 257, "expect": "Plan"}]}


def _j(x):
    return json.loads(json.dumps(x))


async def _look_first(tmp_path: Path) -> None:
    """H-23: a change lands only on the deck a look read in the chat."""
    assert (await O.SlidesLiveLookTool().execute({}, _ctx(tmp_path))).ok


async def test_the_look_says_the_slides_and_the_words_and_reads_nothing_it_may_not(child, tmp_path, monkeypatch):
    tool = O.SlidesLiveLookTool()
    res = await tool.execute({"slide": 2}, _ctx(tmp_path))
    assert res.ok and tool.returns_untrusted_content and tool.reversibility.value == "readonly"
    assert child.asked[-1] == {"op": "look", "app": "powerpoint", "slide": 2}
    assert "* [2] Plan (Title and Content; id 257)" in res.output and "Grow the list" in res.output and "Talk about the plan" in res.output
    assert "2 looks: set_text gives the new words the look of its first run" in res.output
    child.look = {"ok": True, "powerpoint_open": False, "presentations": [], "protected_view": []}
    assert "PowerPoint is not open" in (await tool.execute({}, _ctx(tmp_path))).output
    child.look = FakeChild().look
    child.look["presentations"][0]["path"] = child.look["deck"]["path"] = PRIVATE_DECK
    monkeypatch.setattr("iron_jarvis.core.fs_policy.fs_read_ok", lambda p: (("Private" not in str(p)), "That folder isn't one Jarvis may read."))
    res = await tool.execute({}, _ctx(tmp_path))
    assert res.ok and "Grow the list" not in res.output and "not one Jarvis may read" in res.output and "Plan" not in res.output
    child.plan["path"] = PRIVATE_DECK
    res = await O.SlidesLiveEditTool().execute(_j(EDIT), _ctx(tmp_path))
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD) and "apply" not in child.ops()


async def test_a_change_lists_before_and_after_keeps_an_undo_record_and_is_never_saved(child, tmp_path):
    await _look_first(tmp_path)
    tool = O.SlidesLiveEditTool()
    args = _j(EDIT)
    undo = await tool.capture_undo(args, _ctx(tmp_path))
    res = await tool.execute(args, _ctx(tmp_path))
    assert res.ok and child.ops() == ["look", "plan", "apply"] and all(r["app"] == "powerpoint" for r in child.asked)
    assert "It is NOT saved: the user saves it in PowerPoint." in res.output and "undo this whole call from the chat" in res.output
    assert "Grow the list -> Grow the list by a third" in res.output and "CANNOT" not in res.output
    card = res.data["slides_change"]
    assert card["title"] == "PowerPoint changed" and card["label"] == "Deck.pptx" and card["new"] == "words changed in 1 shape"
    assert undo["kind"] == O.UNDO_KIND and json.loads(undo["pre_inline"])["change_id"] == card["change_id"]
    assert child.asked[-1]["undo_path"] == undo["pre_ref"] and Path(undo["pre_ref"]).parent == tmp_path / "office-live" / "undo"
    assert child.asked[-1]["copy_path"] == "", "a change that removes nothing saves no copy"
    assert not any("save" in json.dumps(r).lower() for r in child.asked)
    assert [c["title"] for c in CT.config_cards_from_result("slides_live_edit", res)] == ["PowerPoint changed"]
    assert CT.config_cards_from_result("word_live_edit", res) == [], "each tool's card is its own"


async def test_a_removal_asks_every_time_keeps_a_copy_and_has_no_undo(child, tmp_path):
    child.look["deck"]["path"] = r"C:\Work\Deck.pptx"
    await _look_first(tmp_path)
    tool = O.SlidesLiveEditTool()
    child.plan = dict(child.plan, presentation="Deck.pptx", path=r"C:\Work\Deck.pptx", texts=0, removes=1)
    check = await tool.spend_check(_j(REMOVE), _ctx(tmp_path))
    assert check.ask and check.once_only and check.irreversible and not check.dont_ask_skips
    assert check.words == "In Deck.pptx, open in PowerPoint: this removes slide 2. This cannot be undone; a copy of the deck as it is now is kept first."
    # Decided by the steps: asked even when PowerPoint did not answer the plan.
    child.plan = {"ok": False, "code": "busy", "error": "PowerPoint is busy"}
    tool._plans.clear()
    check = await tool.spend_check(_j(REMOVE), _ctx(tmp_path))
    assert check.ask and check.once_only and "removes slide 2" in check.words
    child.plan = dict(FakeChild().plan, path=r"C:\Work\Deck.pptx", removes=1, texts=0)
    tool._plans.clear()
    # H-23 review 1: as every lane runs it, ONE arguments object from the
    # check to the change (a removal no check carded is refused).
    args = _j(REMOVE)
    assert (await tool.spend_check(args, _ctx(tmp_path))).once_only
    assert await tool.capture_undo(args, _ctx(tmp_path)) is None, "no Undo button anywhere promises one"
    child.apply = dict(child.apply, steps=[{"n": 1, "op": "delete_slide", "summary": "slide 2 removed"}], texts=0,
                       removed=[{"slide": 2, "title": "Plan"}], changes=[{"where": "slide 2 removed", "before": "Plan", "after": ""}])
    res = await tool.execute(args, _ctx(tmp_path))
    copy = child.asked[-1]["copy_path"]
    assert Path(copy).parent == tmp_path / "office-live" / "copies" and copy.endswith(" Deck.pptx")
    assert copy not in O._COPIES_HELD, "the place is let go once the removal has answered"
    child.apply["copy"] = copy
    assert res.ok and "THE REMOVAL CANNOT BE UNDONE" in res.output and "slides_change" not in res.data
    assert "undo this whole call" not in res.output
    assert CT.config_cards_from_result("slides_live_edit", res) == []
    assert O._deck_copy_name("Presentation1") == "Presentation1.pptx" and O._deck_copy_name("a.PPTM") == "a.PPTM"
    Path(copy).write_text("the first copy", encoding="utf-8")
    second = O._free_copy_path(Path(copy).parent, Path(copy).name.split(" Deck")[0], "Deck.pptx")
    assert second != copy and second.endswith(" Deck (2).pptx"), "a second removal that second never writes over the first copy"


async def test_a_call_refused_for_its_steps_gets_no_removal_card(child, tmp_path, monkeypatch):
    await _look_first(tmp_path)
    tool = O.SlidesLiveEditTool()
    mixed = {"ops": [EDIT["ops"][0], REMOVE["ops"][0]]}
    child.plan = {"ok": False, "code": "bad_step", "error": "removing a slide is a change of its own"}
    assert await tool.spend_check(_j(mixed), _ctx(tmp_path)) is None, "no card for a removal that will never happen"
    res = await tool.execute(_j(mixed), _ctx(tmp_path))
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD) and "apply" not in child.ops()
    # Nor for a removal in a deck open from a folder Jarvis may not read.
    monkeypatch.setattr("iron_jarvis.core.fs_policy.fs_read_ok", lambda p: (("Private" not in str(p)), "That folder isn't one Jarvis may read."))
    child.plan = dict(FakeChild().plan, path=PRIVATE_DECK, texts=0, removes=1)
    tool._plans.clear()
    assert await tool.spend_check(_j(REMOVE), _ctx(tmp_path)) is None
    res = await tool.execute(_j(REMOVE), _ctx(tmp_path))
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD) and "one Jarvis may read" in res.error
    assert "apply" not in child.ops()


def test_two_removals_at_once_never_get_the_same_place_for_their_copy(tmp_path):
    first = O._free_copy_path(tmp_path, "2026-01-01 000000", "Deck.pptx")
    second = O._free_copy_path(tmp_path, "2026-01-01 000000", "Deck.pptx")
    assert first != second and not Path(first).exists(), "the first place is held, though no copy is written there yet"
    O._release_copy_path(first)
    O._release_copy_path(second)
    again = O._free_copy_path(tmp_path, "2026-01-01 000000", "Deck.pptx")
    assert again == first, "a place is free again once its removal has answered"
    O._release_copy_path(again)


async def test_more_than_three_shapes_of_words_is_carded_even_when_edits_are_allowed(child, tmp_path):
    await _look_first(tmp_path)
    tool = O.SlidesLiveEditTool()
    assert await tool.spend_check(_j(EDIT), _ctx(tmp_path)) is None
    child.plan = dict(child.plan, texts=3)
    tool._plans.clear()
    assert await tool.spend_check(_j(EDIT), _ctx(tmp_path)) is None
    child.plan = dict(child.plan, texts=4)
    tool._plans.clear()
    check = await tool.spend_check(_j(EDIT), _ctx(tmp_path))
    assert check.ask and check.dont_ask_skips and not check.irreversible and not check.once_only
    assert check.words == "In Deck.pptx, open in PowerPoint: this changes the words of 4 shapes or notes. It can be undone from the chat."


async def test_a_refused_change_leads_with_nothing_was_changed(child, tmp_path):
    await _look_first(tmp_path)
    child.plan = {"ok": False, "code": "changed", "error": "step 1 (set_text): that is not what was read any more"}
    res = await O.SlidesLiveEditTool().execute(_j(EDIT), _ctx(tmp_path))
    assert not res.ok and res.error.startswith("NOTHING WAS CHANGED in the deck. step 1") and "apply" not in child.ops()
    child.plan = FakeChild().plan
    child.apply = {"ok": False, "code": "partly_done", "partly": True, "error": "x The 1 step(s) before it were made and could not all be put back: y"}
    res = await O.SlidesLiveEditTool().execute(_j(EDIT), _ctx(tmp_path))
    assert not res.ok and "NOTHING WAS CHANGED" not in res.error, "never said when something did change"


async def test_the_change_lands_on_the_deck_the_look_read(child, tmp_path):
    """H-23 (was: the deck the card named): the plan and the change name the
    deck the LOOK read, by its place, and that the look read the one in
    front; PowerPoint answering for another deck is never followed by a
    change."""
    child.look["deck"]["path"] = r"C:\Work\Deck.pptx"
    await _look_first(tmp_path)
    tool = O.SlidesLiveEditTool()
    child.plan = dict(child.plan, path=r"C:\Work\Deck.pptx", texts=4)
    args = _j(EDIT)
    await tool.spend_check(args, _ctx(tmp_path))
    child.plan = dict(child.plan, path=r"C:\Work\Other.pptx", presentation="Other.pptx")
    tool._plans.clear()
    res = await tool.execute(args, _ctx(tmp_path))
    plans = [r for r in child.asked if r["op"] == "plan"]
    assert plans[-1]["presentation"] == r"C:\Work\Deck.pptx"
    assert plans[-1]["looked"] == {"path": r"C:\Work\Deck.pptx", "name": "Deck.pptx", "front": True}
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD) and "apply" not in child.ops()


async def test_a_stopped_change_is_put_back_and_one_stopped_before_it_began_changed_nothing(child, tmp_path, monkeypatch):
    def stopped(request, timeout):
        child.asked.append(request)
        if request["op"] == "apply":
            return {"ok": False, "code": "no_answer", "error": O.PPT_NO_ANSWER, "timed_out": True}
        return _j(getattr(child, request["op"]))

    await _look_first(tmp_path)
    monkeypatch.setattr(O, "_ask_worker", stopped)
    res = await O.SlidesLiveEditTool().execute(_j(EDIT), _ctx(tmp_path))
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD) and "restore" not in child.ops()

    def stopped_midway(request, timeout):
        child.asked.append(request)
        if request["op"] == "apply":
            Path(request["undo_path"]).write_text(json.dumps({"head": {"app": "powerpoint"}}) + "\n", encoding="utf-8")
            return {"ok": False, "code": "no_answer", "error": O.PPT_NO_ANSWER, "timed_out": True}
        return _j(getattr(child, request["op"]))

    monkeypatch.setattr(O, "_ask_worker", stopped_midway)
    res = await O.SlidesLiveEditTool().execute(_j(EDIT), _ctx(tmp_path))
    assert not res.ok and "stopped part-way" in res.error and child.ops()[-1] == "restore"
    assert child.asked[-1]["forgiving"] is True and child.asked[-1]["app"] == "powerpoint"


async def test_undo_asks_powerpoint_and_says_what_was_left_alone(child, tmp_path):
    f = O.live_dir(tmp_path, "undo") / "u.jsonl"
    f.write_text(json.dumps({"head": {"app": "powerpoint", "document": "Deck.pptx"}}) + "\n", encoding="utf-8")
    assert await O.restore({"pre_ref": str(f)}) == ("Deck.pptx is back to how it was before that change.", True)
    assert child.asked[-1]["app"] == "powerpoint" and child.asked[-1]["op"] == "restore"
    child.restore = {"ok": True, "document": "Deck.pptx", "restored": 0, "left": ["step 1: those words were changed again since"]}
    words, ok = await O.restore({"pre_ref": str(f)})
    assert not ok and words.startswith("Nothing in Deck.pptx was put back: step 1")
    child.restore = {"ok": False, "code": "no_answer", "error": ""}
    assert (await O.restore({"pre_ref": str(f)}))[0] == O.PPT_NO_ANSWER


async def test_a_powerpoint_undo_gets_a_place_for_the_copy_and_names_the_copy_kept(child, tmp_path):
    """Each Undo of a deck is given its own place in office-live/copies (held
    under the copies' lock until it answers); the answer names the copy when
    one was saved. A Word Undo is given none."""
    f = O.live_dir(tmp_path, "undo") / "u.jsonl"
    f.write_text(json.dumps({"head": {"app": "powerpoint", "document": "Deck.pptx"}}) + "\n", encoding="utf-8")
    await O.restore({"pre_ref": str(f)})
    at = child.asked[-1]["copy_path"]
    assert Path(at).parent == tmp_path / "office-live" / "copies" and at.endswith(" Deck.pptx") and not Path(at).exists()
    assert at not in O._COPIES_HELD, "the place is let go once the Undo has answered"
    child.restore = dict(child.restore, copy=at)
    words, ok = await O.restore({"pre_ref": str(f)})
    assert ok and words == f"Deck.pptx is back to how it was before that change. A copy of the deck from before this Undo is kept at {at}."
    child.restore = {"ok": True, "document": "Deck.pptx", "restored": 0, "copy": at,
                     "left": ["step 1: the slide it added was changed since, so it was left in the deck"]}
    words, ok = await O.restore({"pre_ref": str(f)})
    assert not ok and words.endswith(f"A copy of the deck from before this Undo is kept at {at}.")
    word = O.live_dir(tmp_path, "undo") / "w.jsonl"
    word.write_text(json.dumps({"head": {"document": "Letter.docx"}}) + "\n", encoding="utf-8")
    child.restore = FakeChild().restore
    await O.restore({"pre_ref": str(word)})
    assert child.asked[-1]["app"] == "word" and "copy_path" not in child.asked[-1]


def test_the_note_for_each_program_is_decided_by_what_ran():
    O._TURNS.clear()
    O._SLIDE_TURNS.clear()
    ctx = SimpleNamespace(turn_id="p-1")
    O.note_turn(ctx, False, turns=O._SLIDE_TURNS)
    assert O.unchanged_note("p-1", []) == O.SLIDES_UNCHANGED_NOTE and "open deck" in O.SLIDES_UNCHANGED_NOTE
    assert O.unchanged_note("p-1", ["slides_live_edit"]) == ""
    O.note_turn(ctx, False)
    assert O.unchanged_note("p-1", []) == O.UNCHANGED_NOTE + O.SLIDES_UNCHANGED_NOTE
    O.note_turn(ctx, True, turns=O._SLIDE_TURNS)
    assert O.unchanged_note("p-1", []) == O.UNCHANGED_NOTE


def test_kept_copies_are_swept_after_two_weeks_and_left_out_of_backups(tmp_path):
    import tarfile

    from iron_jarvis.maintenance import create_backup

    copies, undo = O.live_dir(tmp_path, "copies"), O.live_dir(tmp_path, "undo")
    for folder, name, days in ((copies, "old.pptx", 15), (copies, "new.pptx", 13), (undo, "u.jsonl", 20)):
        (folder / name).write_text("x")
        at = time.time() - days * 86400
        os.utime(folder / name, (at, at))
    O.sweep(tmp_path)
    assert [p.name for p in copies.iterdir()] == ["new.pptx"] and [p.name for p in undo.iterdir()] == ["u.jsonl"]
    (tmp_path / "config.toml").write_text("")
    out, _size = create_backup(tmp_path, tmp_path.parent / "backup32b.tar.gz")
    with tarfile.open(out) as tar:
        assert not any("office-live" in n for n in tar.getnames())


def test_the_suite_never_starts_the_child_for_powerpoint(monkeypatch):
    import importlib
    import sys

    from iron_jarvis.core import procs

    monkeypatch.setattr(procs, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the child was started")))
    assert os.environ.get(O.OFF_ENV) == "off" and os.environ.get(O.SEEN_ENV) == "0"
    if os.name == "nt":
        out = O._ask_worker({"op": "look", "app": "powerpoint"}, 1)
        assert out["code"] == "off" and "PowerPoint deck" in out["error"]
    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")
    doctor._LIVE_SLIDES_OK.clear()
    row = doctor.check_live_powerpoint()
    assert row["name"] == "live_powerpoint" and row["ok"] and row["level"] == "recommended"
    monkeypatch.setattr(sys, "platform", "linux")
    assert O._ask_worker({"op": "look", "app": "powerpoint"}, 1) == {"ok": False, "code": "not_windows", "error": O.PPT_NOT_WINDOWS}
    assert O.slides_seen() is False


# ---------------------------------------------------------------- arming --

LIVE = [
    "tighten the words on the slide I have open in PowerPoint", "in my open PowerPoint, fix the title",
    "change the deck I have open", "what is in the presentation that is open in PowerPoint",
]
ONLY_WHILE_OPEN = [
    "tighten the words on this slide", "add a slide after this one like it, but add another slide here",
    "rewrite the speaker notes", "move slide 4 to the end", "make my deck shorter", "remove this slide",
]
NEVER = [
    "the slide in the playground is fun", "write me a new presentation about birds", "summarize deck.pptx",
    "convert these notes to a PowerPoint", "Q3 revenue was up", "make me a slide deck on rivers",
    # Slide talk that is about a NAMED file or a NEW deck: the file tools' work.
    "summarize slide 3 of deck.pptx", "make me a new presentation and add a slide about birds",
    "convert my deck to a PowerPoint file",
]


@pytest.mark.parametrize("text", LIVE)
def test_an_open_deck_said_outright_arms_the_look(text):
    assert wants_live_slides(text, False) and wants_live_slides(text, True)


@pytest.mark.parametrize("text", ONLY_WHILE_OPEN)
def test_slide_talk_means_the_open_deck_only_while_powerpoint_runs(text):
    assert wants_live_slides(text, True) and not wants_live_slides(text, False)
    assert not wants_live_slides(text, True, has_files=True), "a file sent with the message is what a file tool reads"


@pytest.mark.parametrize("text", NEVER)
def test_ordinary_talk_a_new_deck_and_a_named_file_arm_nothing(text):
    assert not wants_live_slides(text, True) and not wants_live_slides(text, False)


def test_the_arming_words_are_linear_on_a_long_message():
    start = time.perf_counter()
    for text in ("open " * 20_000, "this slide " * 9_000, "slide " * 20_000, "deck i have " * 7_000, "make me a " * 9_000):
        wants_live_slides(text, True)
    assert time.perf_counter() - start < 2.0


@pytest.fixture(scope="module")
def d(tmp_path_factory):
    return SimpleNamespace(platform=build_platform(str(tmp_path_factory.mktemp("slides") / "home")))


def _armed(d, text, **kw):
    body = ChatBody(messages=[ChatMessageBody(role="user", content=text)], **kw)
    return list(CT._resolve_armed_tools(d, body)[0])


def test_chat_arms_the_look_and_never_grants_the_change_tool(d, monkeypatch):
    assert "slides_live_look" in _armed(d, "fix the title of the deck I have open", auto_tools=True)
    assert "slides_live_look" not in _armed(d, "tighten the words on this slide", auto_tools=True), "PowerPoint is not running here"
    monkeypatch.setenv(O.SEEN_ENV, "powerpoint")
    armed = _armed(d, "tighten the words on this slide", auto_tools=True)
    assert "slides_live_look" in armed and "slides_live_edit" not in armed
    sent = str(Path(os.path.abspath(os.sep)) / "work" / "photo.png")
    assert "slides_live_look" not in _armed(d, "tighten the words on this slide", auto_tools=True, attachments=[sent]), \
        "a file sent with the message is what a file tool reads"
    assert "slides_live_look" not in _armed(d, "tighten the words on this slide", auto_tools=False)
    perms = d.platform.permissions
    assert perms.mode_for("slides_live_look").value == "allow" and perms.mode_for("slides_live_edit").value == "ask"


# ------------------------------------------------------ through the chat lanes --

CLAUDE = ("anthropic", "claude-sonnet-4-5")


def _frames(chunks):
    out = []
    for chunk in chunks:
        for block in chunk.split("\n\n"):
            event, data = "", []
            for line in block.splitlines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
            if event:
                out.append((event, json.loads("".join(data)) if data else {}))
    return out


class Model:
    def __init__(self, moves):
        self.moves, self.tools_seen, self.systems = list(moves), [], []

    async def stream(self, *, system, messages, tools, provider=None, model=None, **kw):
        self.tools_seen.append([t["name"] for t in tools or []])
        self.systems.append(with_beside(system, messages))
        move = self.moves.pop(0) if (self.moves and tools) else "Done."
        if isinstance(move, str):
            resp = LLMResponse(text=move, usage={"input_tokens": 3, "output_tokens": 1})
            yield {"type": "text", "text": move}
        else:
            resp = LLMResponse(text="", tool_calls=list(move), usage={"input_tokens": 3, "output_tokens": 1})
        yield {"type": "final", "response": resp, "provider": CLAUDE[0], "model": CLAUDE[1]}

    async def complete(self, *, system, messages, tools, provider=None, model=None, **kw):
        self.tools_seen.append([t["name"] for t in tools or []])
        move = self.moves.pop(0) if (self.moves and tools) else "Done."
        if isinstance(move, str):
            return RouteResult(LLMResponse(text=move, usage={}), *CLAUDE)
        return RouteResult(LLMResponse(text="", tool_calls=list(move), usage={}), *CLAUDE)


@pytest.fixture()
def lane(tmp_path, monkeypatch, child):
    platform = build_platform(str(tmp_path / "home"))
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    monkeypatch.setenv(O.SEEN_ENV, "powerpoint")

    def wire(moves):
        model = Model(moves)
        monkeypatch.setattr(platform.router, "stream", model.stream)
        monkeypatch.setattr(platform.router, "complete", model.complete)
        return model

    return SimpleNamespace(platform=platform, wire=wire, child=child)


def _body(text="tighten the words on this slide", **kw):
    return ChatBody(messages=[ChatMessageBody(role="user", content=text)], provider=CLAUDE[0], model=CLAUDE[1],
                    auto_tools=True, **kw)


async def _stream(platform, body, answer="once"):
    approvals = chat_routes._approvals(SimpleNamespace(platform=platform))
    gen = await stream_chat_turn(platform, BUILTIN_PERSONAS, body)
    frames = []
    async for chunk in gen:
        for event, data in _frames([chunk]):
            frames.append((event, data))
            if event == "approval" and answer:
                assert approvals.resolve(str(data["id"]), answer)
    await flush_interrupt_notes()
    done = [x for e, x in frames if e == "done"]
    assert done, frames[-4:]
    return {"done": done[0], "cards": [x for e, x in frames if e == "approval"]}


def _calls(edit=EDIT):
    return [ToolCall(id="l1", name="slides_live_look", arguments={})], \
           [ToolCall(id="e1", name="slides_live_edit", arguments=_j(edit))]


async def test_the_stream_lane_looks_freely_asks_before_a_change_and_its_undo_reaches_powerpoint(lane):
    look, edit = _calls()
    model = lane.wire([look, edit, "The words are tighter now."])
    out = await _stream(lane.platform, _body(), answer="once")
    assert "slides_live_look" in model.tools_seen[0] and "slides_live_edit" in model.tools_seen[0]
    assert [c["tool"] for c in out["cards"]] == ["slides_live_edit"], "looking needs no card; a change asks"
    assert out["cards"][0].get("reversible") is True
    assert lane.child.ops() == ["look", "plan", "apply"]
    cards = out["done"]["config_cards"]
    assert len(cards) == 1 and cards[0]["title"] == "PowerPoint changed" and cards[0]["label"] == "Deck.pptx"
    with session_scope(lane.platform.engine) as db:
        row = db.exec(select(UndoJournal).where(UndoJournal.kind == O.UNDO_KIND)).one()
        action, ref = row.action_id, row.pre_ref
        assert cards[0]["change_id"] in (row.pre_inline or "")
        inv = db.get(ToolInvocation, action)
        assert inv.tool == "slides_live_edit" and inv.ok
    done = await undo_routes.perform_undo(SimpleNamespace(platform=lane.platform), action)
    assert "back to how it was" in json.dumps(done)
    asked = dict(lane.child.asked[-1])
    at = asked.pop("copy_path")
    assert asked == {"op": "restore", "app": "powerpoint", "undo_path": ref, "forgiving": False}
    assert Path(at).parent == Path(ref).parent.parent / "copies", "the Undo is given a place for the copy of the deck"


async def test_the_stream_lane_cards_a_removal_as_one_that_cannot_be_undone_and_lists_no_undo(lane):
    look, gone = _calls(REMOVE)
    lane.child.plan = dict(lane.child.plan, texts=0, removes=1)
    lane.child.apply = dict(lane.child.apply, texts=0, removed=[{"slide": 2, "title": "Plan"}],
                            steps=[{"n": 1, "op": "delete_slide", "summary": "slide 2 removed"}])
    lane.wire([look, gone, "Slide 2 is gone; a copy was kept."])
    out = await _stream(lane.platform, _body("remove this slide"))
    card = out["cards"][0]
    assert card.get("reversible") is False and card.get("once_only") is True, card
    assert lane.child.ops() == ["look", "plan", "apply"] and lane.child.asked[-1]["copy_path"]
    assert out["done"]["config_cards"] == []
    with session_scope(lane.platform.engine) as db:
        assert db.exec(select(UndoJournal).where(UndoJournal.kind == O.UNDO_KIND)).all() == []


async def test_the_stream_lane_never_offers_the_change_without_the_look(lane):
    model = lane.wire(["Paris."])
    await _stream(lane.platform, _body("what is the capital of France?"))
    assert model.tools_seen, "the model was asked"
    assert all("slides_live_edit" not in seen and "slides_live_look" not in seen for seen in model.tools_seen), model.tools_seen
    assert lane.child.ops() == []


async def test_a_declined_change_never_reaches_powerpoint(lane):
    look, edit = _calls()
    lane.wire([look, edit, "I left it as it was."])
    out = await _stream(lane.platform, _body(), answer="deny")
    assert len(out["cards"]) == 1 and "apply" not in lane.child.ops() and out["done"]["config_cards"] == []


async def test_the_post_lane_can_look_but_is_never_shown_the_change_tool(lane):
    from iron_jarvis.daemon.chat_turn import run_chat_turn

    look, _edit = _calls()
    model = lane.wire([look, "Slide 2 says Plan."])
    out = await run_chat_turn(lane.platform, BUILTIN_PERSONAS, _body("what is on this slide?"))
    assert lane.child.ops() == ["look"] and "Plan" in out["reply"]
    assert all("slides_live_edit" not in seen for seen in model.tools_seen)


async def test_a_reply_that_claims_a_change_powerpoint_refused_gets_the_note(lane):
    look, edit = _calls()
    lane.child.plan = {"ok": False, "code": "link", "error": "step 1 (set_text): those words hold a link."}
    lane.wire([look, edit, "Done! The slide is tighter now."])
    out = await _stream(lane.platform, _body(turn_id="p-stream-1"))
    assert out["done"]["reply"].endswith(O.SLIDES_UNCHANGED_NOTE) and out["done"]["config_cards"] == []


def test_a_reply_about_the_changed_deck_is_not_called_a_false_claim():
    reply = "I updated Deck.pptx: slide 2 is tighter now."
    assert CT._claimed_write_note(reply, ["slides_live_edit"]) == ""
    assert CT._may_have_changed_files(["slides_live_edit"]) and not CT._may_have_changed_files(["slides_live_look"])


def test_the_doors_name_the_powerpoint_tools():
    """Every door a built-in tool passes, for both PowerPoint tools."""
    from iron_jarvis.agents.mission import ASK_WORDS, _RUN_TOOL_WORDS
    from iron_jarvis.capability_search.phrasings import PHRASINGS
    from iron_jarvis.detections.ledger import FILE_WRITE_TOOLS
    from iron_jarvis.tools import rehearsal, tool_script

    assert "slides_live_edit" in FILE_WRITE_TOOLS and "slides_live_look" not in FILE_WRITE_TOOLS
    assert "slides_live_look" in CT._READS_ONLY_TOOLS and "slides_live_edit" not in CT._READS_ONLY_TOOLS
    assert "slides_live_edit" in rehearsal._CHANGES and "slides_live_look" in tool_script.NOT_FROM_A_SCRIPT
    assert ASK_WORDS["slides_live_edit"] == "change a deck that is open in PowerPoint"
    assert set(_RUN_TOOL_WORDS) >= {"slides_live_look", "slides_live_edit"}
    assert len(PHRASINGS["slides_live_edit"]) == 8 and len(PHRASINGS["slides_live_look"]) == 8
    assert "a deck that is open in PowerPoint" in _text(SRC / "daemon" / "page_doors.py")
    for words in (_text(ROOT / "dashboard" / "lib" / "toolWords.ts"), _text(ROOT / "desktop" / "main.js")):
        assert 'slides_live_edit: "change a deck that is open in PowerPoint"' in words
    assert 'slides_live_edit: "make {n} changes in a deck that is open in PowerPoint"' in _text(ROOT / "desktop" / "main.js")
    lane = _text(SRC / "daemon" / "routes" / "chat.py")
    assert 'ask_armed.append("slides_live_edit")' in lane, "the stream lane offers the change beside the look"
    assert 'ask_armed.append("slides_live_edit")' not in _text(SRC / "daemon" / "chat_turn.py"), "the POST lane never does"
