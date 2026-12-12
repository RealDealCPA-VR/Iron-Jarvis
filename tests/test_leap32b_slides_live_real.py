"""Live PowerPoint, against the REAL PowerPoint on this PC (idea 32, phase 32-b).

Skipped unless ``IJ_LIVE_POWERPOINT=1`` (and Windows with PowerPoint):
GitHub's runners have no PowerPoint. PowerPoint runs ONCE per user, so this
test refuses to run at all while PowerPoint is already open (the user's decks
would share it). It starts its OWN PowerPoint, makes its own scratch deck in a
temporary folder without a window, names that deck by full path in every
request, and at the end closes only its own deck and quits PowerPoint only
while nothing else is open in it.

Every check reads the deck back through this test's own handle to
PowerPoint, never through the worker's answer alone. The run names the
PowerPoint build it ran on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="PowerPoint on Windows only"),
    pytest.mark.skipif(os.environ.get("IJ_LIVE_POWERPOINT") != "1", reason="set IJ_LIVE_POWERPOINT=1 to drive the real PowerPoint"),
    pytest.mark.timeout(300),
]


def ask(request: dict, timeout: float = 90) -> dict:
    r = subprocess.run(
        [sys.executable, "-m", "iron_jarvis.office_worker"],
        input=json.dumps({"app": "powerpoint", **request}).encode("utf-8"), capture_output=True, timeout=timeout,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-2000:]
    return json.loads(r.stdout.decode("utf-8"))


def _running() -> bool:
    import psutil

    return any(str(p.info.get("name") or "").lower() == "powerpnt.exe" for p in psutil.process_iter(["name"]))


@pytest.fixture(scope="module")
def powerpoint():
    if _running():
        pytest.skip("PowerPoint is open on this PC: it runs once per user, so this test never shares it")
    import pythoncom
    import win32com.client as wc

    pythoncom.CoInitialize()
    app = wc.DispatchEx("PowerPoint.Application")
    print(f"\nPowerPoint build: {app.Build} {app.Version}")
    try:
        yield app
    finally:
        try:
            if int(app.Presentations.Count) == 0:
                app.Quit()
        except Exception:  # noqa: BLE001
            pass


def _layout(pres, name: str):
    return next(cl for cl in pres.SlideMaster.CustomLayouts if str(cl.Name) == name)


@pytest.fixture()
def deck(powerpoint, tmp_path):
    """A fresh saved deck with no window: a title slide; a "Plan" slide whose
    body has two paragraphs (the first word bold, the second paragraph one
    level in) and speaker notes; a "Thanks" slide."""
    pres = powerpoint.Presentations.Add(0)
    one = pres.Slides.AddSlide(1, _layout(pres, "Title Slide"))
    one.Shapes(1).TextFrame.TextRange.Text = "Quarterly plan"
    two = pres.Slides.AddSlide(2, _layout(pres, "Title and Content"))
    two.Shapes(1).TextFrame.TextRange.Text = "Plan"
    body = two.Shapes(2).TextFrame.TextRange
    body.Text = "Grow the list\rKeep costs flat"
    body.Paragraphs(2).IndentLevel = 2
    body.Characters(1, 4).Font.Bold = -1
    two.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text = "Talk about the plan"
    three = pres.Slides.AddSlide(3, _layout(pres, "Title Only"))
    three.Shapes(1).TextFrame.TextRange.Text = "Thanks"
    path = tmp_path / "Live Deck.pptx"
    pres.SaveAs(str(path))
    pres.Close()
    pres = powerpoint.Presentations.Open(str(path), 0, 0, 0)
    try:
        yield pres, str(path)
    finally:
        try:
            pres.Close()
        except Exception:  # noqa: BLE001
            pass


def _runs(tr) -> list:
    return [(str(tr.Runs(k).Text), int(tr.Runs(k).Font.Bold), float(tr.Runs(k).Font.Size)) for k in range(1, int(tr.Runs().Count) + 1)]


def _body(pres):
    return pres.Slides(2).Shapes(2).TextFrame.TextRange


def _ids(pres) -> list:
    return [int(s.SlideID) for s in pres.Slides]


_N = iter(range(1, 10**9))


def _apply(path: str, ops: list, tmp_path: Path, **kw) -> dict:
    undo = tmp_path / f"undo-{next(_N)}.jsonl"
    out = ask({"op": "apply", "presentation": path, "ops": ops, "undo_path": str(undo), **kw})
    out["_undo"] = str(undo)
    return out


def test_the_look_finds_the_deck_by_its_place_and_reads_its_slides(deck):
    pres, path = deck
    out = ask({"op": "look", "presentation": path, "slide": 2})
    assert out["ok"], out
    d = out["deck"]
    assert d["presentation"] == "Live Deck.pptx" and [s["title"] for s in d["slides"]] == ["Quarterly plan", "Plan", "Thanks"]
    two = d["slides"][1]
    assert two["shapes"][1]["text"] == "Grow the list\nKeep costs flat" and two["notes"] == "Talk about the plan"
    assert "Title and Content" in d["layouts"]


def test_a_shapes_words_change_with_its_first_runs_look_and_come_back_with_theirs(deck, tmp_path):
    """DONE WHEN: a shape's text in a real open deck is changed and restored
    with its formatting."""
    pres, path = deck
    on_disk = Path(path).read_bytes()
    was_runs, was_levels = _runs(_body(pres)), [int(_body(pres).Paragraphs(k).IndentLevel) for k in (1, 2)]
    assert was_runs[0][1] == -1 and len(was_runs) >= 2
    out = _apply(path, [{"op": "set_text", "slide": 2, "shape": 2, "expect": "Grow the list\nKeep costs flat",
                         "text": "Grow the list by a third\nCut costs"}], tmp_path)
    assert out["ok"], out
    body = _body(pres)
    assert str(body.Text) == "Grow the list by a third\rCut costs"
    assert {r[1] for r in _runs(body)} == {-1}, "every new word takes the first run's look (bold)"
    assert Path(path).read_bytes() == on_disk, "nothing is saved"
    assert str(pres.FullName) == path
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and back["left"] == [], back
    body = _body(pres)
    assert str(body.Text) == "Grow the list\rKeep costs flat"
    assert _runs(body) == was_runs, "each run's words, bold and size are back"
    assert [int(body.Paragraphs(k).IndentLevel) for k in (1, 2)] == was_levels
    assert Path(path).read_bytes() == on_disk


def test_words_typed_since_are_left_alone_by_undo(deck, tmp_path):
    pres, path = deck
    out = _apply(path, [{"op": "set_text", "slide": 3, "shape": 1, "expect": "Thanks", "text": "Thank you"}], tmp_path)
    assert out["ok"], out
    pres.Slides(3).Shapes(1).TextFrame.TextRange.Text = "Thank you all"  # the user typed there since
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 0 and back["left"], back
    assert str(pres.Slides(3).Shapes(1).TextFrame.TextRange.Text) == "Thank you all"


def test_notes_a_copy_a_new_slide_and_a_move_are_undone_together(deck, tmp_path):
    pres, path = deck
    ids = _ids(pres)
    out = _apply(path, [
        {"op": "set_notes", "slide": 2, "expect": "Talk about the plan", "text": "Two minutes on the plan"},
        {"op": "duplicate_slide", "slide": 2, "expect": "Plan"},
        {"op": "add_slide", "slide": 3, "expect": "Thanks", "layout": "Title Only"},
        {"op": "move_slide", "slide": 1, "expect": "Quarterly plan", "to": 2},
    ], tmp_path)
    assert out["ok"], out
    assert int(pres.Slides.Count) == 5
    notes = pres.Slides.FindBySlideID(ids[1]).NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text
    assert str(notes) == "Two minutes on the plan"
    on_disk = Path(path).read_bytes()
    copy = tmp_path / "before undo.pptx"
    back = ask({"op": "restore", "undo_path": out["_undo"], "copy_path": str(copy)})
    assert back["ok"] and back["left"] == [], back
    assert _ids(pres) == ids
    notes = pres.Slides(2).NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text
    assert str(notes) == "Talk about the plan"
    # The deck as it was before Undo (five slides) was copied before a slide went.
    assert back["copy"] == str(copy) and copy.stat().st_size > 1000 and str(pres.FullName) == path
    assert Path(path).read_bytes() == on_disk, "the deck itself is never saved"


def test_a_copy_whose_look_was_changed_since_is_left_by_undo(deck, tmp_path):
    """The copy's words stay as they were; its title is made bold and it
    moves a little. Undo puts the notes back and leaves the copy."""
    pres, path = deck
    ids = _ids(pres)
    out = _apply(path, [{"op": "set_notes", "slide": 2, "expect": "Talk about the plan", "text": "Two minutes"},
                        {"op": "duplicate_slide", "slide": 2, "expect": "Plan"}], tmp_path)
    assert out["ok"], out
    copy = pres.Slides(3)
    assert int(copy.SlideID) not in ids
    copy.Shapes(1).TextFrame.TextRange.Font.Bold = -1
    copy.Shapes(2).Left = float(copy.Shapes(2).Left) + 12
    back = ask({"op": "restore", "undo_path": out["_undo"], "copy_path": str(tmp_path / "before undo.pptx")})
    assert back["ok"] and back["restored"] == 1, back
    assert back["left"] == ["step 2: the slide it added was changed since, so it was left in the deck"], back
    assert int(pres.Slides.Count) == 4 and int(pres.Slides(3).SlideID) == int(copy.SlideID)
    notes = pres.Slides.FindBySlideID(ids[1]).NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text
    assert str(notes) == "Talk about the plan"


def test_a_copy_given_a_link_or_another_animation_since_is_left_and_one_holding_a_picture_stays(deck, tmp_path):
    """Review round 2: a link put on the copy's words, or its animation
    changed, keeps the copy; a copy holding a picture is never taken away
    (PowerPoint gives no fingerprint of the image)."""
    from PIL import Image

    pres, path = deck
    two = pres.Slides(2)
    two.TimeLine.MainSequence.AddEffect(two.Shapes(1), 10)  # msoAnimEffectFade on the title
    for change in ("link", "animation"):
        out = _apply(path, [{"op": "duplicate_slide", "slide": 2, "expect": "Plan"}], tmp_path)
        assert out["ok"], out
        copy = pres.Slides(3)
        if change == "link":
            copy.Shapes(1).TextFrame.TextRange.Characters(1, 4).ActionSettings(1).Hyperlink.Address = "https://example.com/"
        else:
            copy.TimeLine.MainSequence.Item(1).EffectType = 1  # msoAnimEffectAppear
        back = ask({"op": "restore", "undo_path": out["_undo"], "copy_path": str(tmp_path / f"{change}.pptx")})
        assert back["ok"] and back["restored"] == 0, (change, back)
        assert back["left"] == ["step 1: the slide it added was changed since, so it was left in the deck"], (change, back)
        assert int(pres.Slides.Count) == 4 and not (tmp_path / f"{change}.pptx").exists()
        copy.Delete()
    png = tmp_path / "dot.png"
    Image.new("RGB", (8, 8), (200, 0, 0)).save(png)
    pres.Slides(3).Shapes.AddPicture(str(png), 0, -1, 10, 10)
    out = _apply(path, [{"op": "duplicate_slide", "slide": 3, "expect": "Thanks"}], tmp_path)
    assert out["ok"], out
    back = ask({"op": "restore", "undo_path": out["_undo"], "copy_path": str(tmp_path / "picture.pptx")})
    assert back["ok"] and back["restored"] == 0 and "holds a picture" in back["left"][0], back
    assert int(pres.Slides.Count) == 4


def test_a_removal_keeps_a_copy_first_and_leaves_the_decks_place_alone(deck, tmp_path):
    pres, path = deck
    copy = tmp_path / "copies" / "Live Deck.pptx"
    copy.parent.mkdir()
    out = _apply(path, [{"op": "delete_slide", "slide": 3, "id": _ids(pres)[2], "expect": "Thanks"}], tmp_path, copy_path=str(copy))
    assert out["ok"], out
    assert int(pres.Slides.Count) == 2 and copy.is_file() and copy.stat().st_size > 1000
    assert str(pres.FullName) == path, "SaveCopyAs leaves the deck's own place and name alone"
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["restored"] == 0 and "cannot be put back by Undo" in back["left"][0] and str(copy) in back["left"][0]
    assert int(pres.Slides.Count) == 2


def test_a_mixed_call_with_a_removal_is_refused_before_anything_changes(deck, tmp_path):
    pres, path = deck
    out = _apply(path, [{"op": "set_notes", "slide": 2, "expect": "Talk about the plan", "text": "x"},
                        {"op": "delete_slide", "slide": 3, "id": _ids(pres)[2], "expect": "Thanks"}], tmp_path,
                       copy_path=str(tmp_path / "c.pptx"))
    assert not out["ok"] and out["code"] == "bad_step" and int(pres.Slides.Count) == 3
    assert not (tmp_path / "c.pptx").exists()
