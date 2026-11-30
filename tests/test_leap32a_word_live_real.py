"""Live Word, against the REAL Word on this PC (idea 32, phase 32-a).

Skipped unless ``IJ_LIVE_WORD=1`` (and Windows with Word): GitHub's runners
have no Word. It starts its OWN hidden Word, makes its own scratch document in
a temporary folder, names that document by full path in every request (and
asks the look for it ``only``), so a document the user has open is never read
or touched. At the end it closes only its own document, and quits only the
Word it started, and only while that Word holds nothing else.

Every check reads the document back through this test's own handle to Word,
never through the worker's answer alone. The run names the Word build it ran on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="Word on Windows only"),
    pytest.mark.skipif(os.environ.get("IJ_LIVE_WORD") != "1", reason="set IJ_LIVE_WORD=1 to drive the real Word"),
    pytest.mark.timeout(300),
]


def ask(request: dict, timeout: float = 90) -> dict:
    r = subprocess.run(
        [sys.executable, "-m", "iron_jarvis.office_worker"],
        input=json.dumps(request).encode("utf-8"), capture_output=True, timeout=timeout,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-2000:]
    return json.loads(r.stdout.decode("utf-8"))


_MINE: list = [set()]


@pytest.fixture(scope="module")
def word():
    import psutil
    import pythoncom
    import win32com.client as wc

    def pids() -> set:
        return {p.pid for p in psutil.process_iter(["name"]) if str(p.info.get("name") or "").lower() == "winword.exe"}

    pythoncom.CoInitialize()
    before = pids()
    app = wc.DispatchEx("Word.Application")
    app.Visible = False
    app.DisplayAlerts = 0
    _MINE[0] = pids() - before  # type: ignore[attr-defined]
    print(f"\nWord build: {app.Build}")
    try:
        yield app
    finally:
        try:
            if int(app.Documents.Count) == 0:
                app.Quit(0)
            else:  # something else opened in this Word: hand it to the user, never discard it
                app.Visible = True
        except Exception:  # noqa: BLE001
            pass


PARAS = [
    ("Quarterly letter", "Heading 1"),
    ("We are writing to tell you about the changes to the schedule for next quarter, which start in March.", "Normal"),
    ("Please send the signed forms back by Friday.", "Normal"),
    ("Kind regards", "Normal"),
]


@pytest.fixture()
def doc(word, tmp_path):
    """A fresh saved document: a heading, three paragraphs (one word of the
    second in bold), a 2 by 2 table, reopened so Windows lists it by its file."""
    d = word.Documents.Add()
    rng = d.Content
    rng.Text = "\r".join(t for t, _s in PARAS)
    for k, (_t, style) in enumerate(PARAS, start=1):
        d.Paragraphs(k).Style = style
    second = d.Paragraphs(2).Range
    second.Words(1).Bold = True  # "We" in bold
    end = d.Content.End - 1
    d.Range(end, end).InsertParagraphAfter()
    t = d.Tables.Add(d.Paragraphs(d.Paragraphs.Count).Range, 2, 2)
    t.Cell(1, 1).Range.Text = "Item"
    t.Cell(1, 2).Range.Text = "Amount"
    t.Cell(2, 1).Range.Text = "Fees"
    t.Cell(2, 2).Range.Text = "120"
    path = tmp_path / "Live Letter.docx"
    d.SaveAs2(str(path), 16)
    d.Close(0)
    d = word.Documents.Open(str(path))
    try:
        yield d, str(path)
    finally:
        try:
            d.Close(0)
        except Exception:  # noqa: BLE001
            pass


def _para(d, k: int):
    r = d.Paragraphs(k).Range
    return r.Text.rstrip("\r"), str(d.Paragraphs(k).Style.NameLocal), r.Start, r.End - 1


def _apply(path: str, ops: list, tmp_path: Path) -> dict:
    undo = tmp_path / f"undo-{time.time_ns()}.jsonl"
    out = ask({"op": "apply", "document": path, "ops": ops, "undo_path": str(undo)})
    out["_undo"] = str(undo)
    return out


def test_the_look_finds_the_document_by_its_place_and_reads_the_selection(doc):
    d, path = doc
    text, _style, start, end = _para(d, 2)
    d.Range(start, end).Select()
    out = ask({"op": "look", "document": path, "only": True})
    assert out["ok"], out
    assert [x["name"] for x in out["documents"]] == ["Live Letter.docx"]
    sel = out["selection"]
    assert sel["start"] == start and sel["end"] == end and sel["text"] == text and sel["track_changes"] is False
    chosen = [p for p in sel["paragraphs"] if p.get("selected")]
    assert [p["text"] for p in chosen] == [text]
    assert any(p.get("style") == "Heading 1" for p in sel["paragraphs"])


def test_a_paragraph_is_rewritten_in_place_and_undo_brings_back_its_look(doc, tmp_path):
    d, path = doc
    on_disk = Path(path).read_bytes()
    text, style, start, end = _para(d, 2)
    count = d.Paragraphs.Count
    out = _apply(path, [{"op": "replace_range", "start": start, "end": end, "expect": text,
                         "text": "The schedule changes in March."}], tmp_path)
    assert out["ok"], out
    assert _para(d, 2)[0] == "The schedule changes in March." and _para(d, 2)[1] == style
    assert d.Paragraphs.Count == count
    assert Path(path).read_bytes() == on_disk, "nothing is saved"
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and back["left"] == [], back
    assert _para(d, 2)[0] == text and _para(d, 2)[1] == style
    assert d.Paragraphs.Count == count, "no paragraph was added by putting it back"
    assert bool(d.Paragraphs(2).Range.Words(1).Bold) is True, "the bold word is bold again"
    assert bool(d.Paragraphs(2).Range.Words(3).Bold) is False
    assert Path(path).read_bytes() == on_disk


def test_a_range_that_changed_is_refused_and_undo_leaves_text_typed_since(doc, tmp_path):
    d, path = doc
    text, _style, start, end = _para(d, 3)
    out = _apply(path, [{"op": "replace_range", "start": start, "end": end, "expect": text + " (old)", "text": "x"}], tmp_path)
    assert not out["ok"] and out["code"] == "changed" and _para(d, 3)[0] == text
    out = _apply(path, [{"op": "replace_range", "start": start, "end": end, "expect": text, "text": "Send the forms by Friday."}], tmp_path)
    assert out["ok"], out
    s2, e2 = _para(d, 3)[2], _para(d, 3)[3]
    d.Range(e2, e2).InsertAfter(" Thanks!")  # the user typed after it
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 0 and back["left"], back
    assert _para(d, 3)[0] == "Send the forms by Friday. Thanks!"
    assert s2 == start


def test_insert_style_and_a_cell_are_all_or_nothing_and_undone_together(doc, tmp_path):
    d, path = doc
    t2, _s2, a2, b2 = _para(d, 2)
    t4, _s4, a4, b4 = _para(d, 4)
    cell = d.Tables(1).Cell(2, 2).Range
    count = d.Paragraphs.Count
    out = _apply(path, [
        {"op": "insert_after", "start": a2, "end": b2, "expect": t2, "text": "A new line after it."},
        {"op": "set_style", "start": a4, "end": b4, "expect": t4, "style": "Heading 2"},
        {"op": "set_cell", "table": 1, "row": 2, "column": 2, "expect": "120", "text": "150"},
    ], tmp_path)
    assert out["ok"], out
    assert d.Paragraphs.Count == count + 1 and _para(d, 3)[0] == "A new line after it."
    assert _para(d, 5)[1] == "Heading 2"
    assert d.Tables(1).Cell(2, 2).Range.Text.rstrip("\r\x07") == "150"
    assert cell is not None
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["left"] == [], back
    assert d.Paragraphs.Count == count and _para(d, 2)[0] == t2 and _para(d, 4)[1] == "Normal"
    assert d.Tables(1).Cell(2, 2).Range.Text.rstrip("\r\x07") == "120"
    # A step that fails puts back the ones made before it.
    out = _apply(path, [
        {"op": "set_cell", "table": 1, "row": 2, "column": 2, "expect": "120", "text": "999"},
        {"op": "set_cell", "table": 1, "row": 9, "column": 9, "expect": "", "text": "x"},
    ], tmp_path)
    assert not out["ok"] and d.Tables(1).Cell(2, 2).Range.Text.rstrip("\r\x07") == "120", out


def test_a_new_style_on_bold_red_text_is_undone_with_its_look(doc, tmp_path):
    """Word takes a paragraph's own bold and colour away with a new style;
    Undo brings them back, and says it did only when they read as before."""
    d, path = doc
    text, _style, start, end = _para(d, 3)
    d.Range(start, end).Font.Bold = True
    d.Range(start, end).Font.Color = 255  # red
    count = d.Paragraphs.Count
    out = _apply(path, [{"op": "set_style", "start": start, "end": end, "expect": text, "style": "Heading 2"}], tmp_path)
    assert out["ok"], out
    assert _para(d, 3)[1] == "Heading 2" and int(d.Range(start, end).Font.Bold) == 0, "Word took the bold away"
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and back["left"] == [], back
    body = d.Range(start, end)
    assert _para(d, 3)[0] == text and _para(d, 3)[1] == "Normal"
    assert int(body.Font.Bold) == -1 and int(body.Font.Color) == 255, "bold and red again"
    assert d.Paragraphs.Count == count, "no paragraph was added by putting it back"


def test_undo_never_wipes_a_comment_the_user_added_since(doc, tmp_path):
    """A comment added after the change is kept: a style's kept look is not
    written over it, a rewritten paragraph is left as it is, and Undo says so."""
    d, path = doc
    text, _style, start, end = _para(d, 3)
    d.Range(start, end).Font.Bold = True
    d.Range(start, end).Font.Color = 255  # red
    out = _apply(path, [{"op": "set_style", "start": start, "end": end, "expect": text, "style": "Heading 2"}], tmp_path)
    assert out["ok"], out
    d.Comments.Add(d.Range(start, end), "The user's own note")
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and len(back["left"]) == 1, back
    assert "a comment was added there since" in back["left"][0], back
    assert int(d.Comments.Count) == 1 and _para(d, 3)[1] == "Normal" and _para(d, 3)[0] == text
    d.Comments(1).Delete()
    t3, _s3, a3, b3 = _para(d, 3)
    out = _apply(path, [{"op": "replace_range", "start": a3, "end": b3, "expect": t3, "text": "Send the forms by Friday."}], tmp_path)
    assert out["ok"], out
    t2, _s2, a2, b2 = _para(d, 2)
    _t3, _s3, a3, b3 = _para(d, 3)
    d.Comments.Add(d.Range(a2, a2 + 2), "On another paragraph")
    d.Comments.Add(d.Range(a3, b3), "On the new words")
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 0 and len(back["left"]) == 1, back
    assert "a comment was added to that text since" in back["left"][0], back
    assert int(d.Comments.Count) == 2 and _para(d, 3)[0] == "Send the forms by Friday."


def test_a_style_change_undo_could_not_put_back_is_refused(doc, tmp_path):
    d, path = doc
    text, _style, start, end = _para(d, 3)
    d.Paragraphs(3).Range.ListFormat.ApplyBulletDefault()
    out = _apply(path, [{"op": "set_style", "start": start, "end": end, "expect": text, "style": "Heading 2"}], tmp_path)
    assert not out["ok"] and out["code"] == "list" and _para(d, 3)[1] != "Heading 2", out
    d.Paragraphs(3).Range.ListFormat.RemoveNumbers()
    d.TrackRevisions = True
    t2, _s2, a2, b2 = _para(d, 2)  # "We" is bold: with Track Changes on, Word would not keep that
    out = _apply(path, [{"op": "set_style", "start": a2, "end": b2, "expect": t2, "style": "Heading 2"}], tmp_path)
    assert not out["ok"] and out["code"] == "own_look" and d.Revisions.Count == 0, out


def test_a_new_style_under_track_changes_is_undone_by_rejecting_it(doc, tmp_path):
    d, path = doc
    d.TrackRevisions = True
    text, style, start, end = _para(d, 4)
    out = _apply(path, [{"op": "set_style", "start": start, "end": end, "expect": text, "style": "Heading 2"}], tmp_path)
    assert out["ok"] and _para(d, 4)[1] == "Heading 2" and d.Revisions.Count >= 1, out
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and back["left"] == [], back
    assert _para(d, 4)[1] == style and d.Revisions.Count == 0 and bool(d.TrackRevisions) is True


def test_tracked_changes_follow_the_documents_own_setting_and_undo_removes_them(doc, tmp_path):
    d, path = doc
    d.TrackRevisions = True
    text, _style, start, end = _para(d, 3)
    out = _apply(path, [{"op": "replace_range", "start": start, "end": end, "expect": text, "text": "Forms by Friday."}], tmp_path)
    assert out["ok"] and out["track_changes"] is True, out
    assert d.Revisions.Count >= 1 and bool(d.TrackRevisions) is True, "shown as tracked changes; the switch is untouched"
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["left"] == [], back
    assert d.Revisions.Count == 0 and _para(d, 3)[0] == text and bool(d.TrackRevisions) is True


def test_undo_of_a_tracked_style_keeps_a_tracked_deletion_the_user_made_since(doc, tmp_path):
    """The reviewer's case: a tracked deletion leaves the words in place and the
    look as it was. Undo must keep it, leave the style, and say so."""
    d, path = doc
    d.TrackRevisions = True
    text, _style, start, end = _para(d, 4)
    out = _apply(path, [{"op": "set_style", "start": start, "end": end, "expect": text, "style": "Heading 2"}], tmp_path)
    assert out["ok"] and _para(d, 4)[1] == "Heading 2", out
    made = int(d.Revisions.Count)
    at = start + text.index("regards")
    d.Range(at, at + len("regards")).Delete()  # the user's own tracked deletion
    assert int(d.Revisions.Count) == made + 1 and _para(d, 4)[0] == text
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 0 and len(back["left"]) == 1, back
    assert "another tracked change was made there since" in back["left"][0], back
    assert int(d.Revisions.Count) == made + 1 and _para(d, 4)[1] == "Heading 2" and _para(d, 4)[0] == text


def test_undo_of_tracked_words_keeps_a_tracked_edit_the_user_made_there_since(doc, tmp_path):
    d, path = doc
    d.TrackRevisions = True
    text, _style, start, end = _para(d, 3)
    out = _apply(path, [{"op": "replace_range", "start": start, "end": end, "expect": text, "text": "Forms by Friday."}], tmp_path)
    assert out["ok"], out
    made = int(d.Revisions.Count)
    d.TrackFormatting = True  # this scratch document's own setting
    d.Range(start, start + len("Forms")).Bold = True  # the user's own tracked edit: the words read the same
    now, words = int(d.Revisions.Count), str(d.Content.Text)
    assert now == made + 1, (made, now)
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 0 and len(back["left"]) == 1 and "since" in back["left"][0], back
    assert int(d.Revisions.Count) == now and str(d.Content.Text) == words, "the user's tracked edit is kept"


def test_a_field_is_refused_in_words(doc, tmp_path):
    d, path = doc
    a, b = _para(d, 4)[2], _para(d, 4)[3]
    d.Fields.Add(d.Range(b, b), 33)  # a PAGE field after "Kind regards"
    text, _s, start, end = _para(d, 4)
    out = _apply(path, [{"op": "replace_range", "start": start, "end": end, "expect": text, "text": "Best"}], tmp_path)
    assert not out["ok"] and out["code"] == "field" and a == start, out


def test_now_says_names_only(doc):
    """Only while the Word this test started is the only one: otherwise the
    front-most document could be the user's own."""
    import psutil

    others = [p for p in psutil.process_iter(["name"]) if str(p.info.get("name") or "").lower() == "winword.exe" and p.pid not in _MINE[0]]
    if others:
        pytest.skip("another Word is running on this PC; its document is not looked at")
    out = ask({"op": "now", "apps": ["word"]})
    word = out["word"]
    assert out["ok"] and word["open"] and word["document"] == "Live Letter.docx", out
    assert set(word) <= {"ok", "open", "document", "path", "others", "protected_view", "unsaved", "words", "running"}


def test_one_tracked_style_over_two_paragraphs_is_undone_whole_and_said_so(doc, tmp_path):
    """Word records a new style over two paragraphs as ONE tracked change:
    Undo rejects it once, both paragraphs are back, and it says so."""
    d, path = doc
    d.TrackRevisions = True
    t3, s3, a3, _b3 = _para(d, 3)
    t4, s4, _a4, b4 = _para(d, 4)
    out = _apply(path, [{"op": "set_style", "start": a3, "end": b4, "expect": f"{t3}\r{t4}", "style": "Heading 2"}], tmp_path)
    assert out["ok"] and _para(d, 3)[1] == _para(d, 4)[1] == "Heading 2", out
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and back["left"] == [], back
    assert _para(d, 3)[1] == s3 and _para(d, 4)[1] == s4 and d.Revisions.Count == 0
    out = _apply(path, [{"op": "set_style", "start": a3, "end": b4, "expect": f"{t3}\r{t4}", "style": "Heading 2"}], tmp_path)
    assert out["ok"], out
    d.Revisions.AcceptAll()  # the user accepted it in Word
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 0 and len(back["left"]) == 1, back
    assert "accepted or rejected in Word since" in back["left"][0], back
    assert _para(d, 3)[1] == _para(d, 4)[1] == "Heading 2"


def test_a_new_style_word_did_not_track_is_put_back_by_undo(doc, tmp_path):
    """Track Changes on and Track formatting off (this scratch document's own
    setting): Word records no tracked change for a new style, so Undo writes
    the old style back itself, and says "back" only when it is."""
    d, path = doc
    d.TrackRevisions = True
    d.TrackFormatting = False
    t3, s3, a3, b3 = _para(d, 3)
    out = _apply(path, [{"op": "set_style", "start": a3, "end": b3, "expect": t3, "style": "Heading 2"}], tmp_path)
    assert out["ok"] and _para(d, 3)[1] == "Heading 2" and int(d.Revisions.Count) == 0, out
    back = ask({"op": "restore", "undo_path": out["_undo"]})
    assert back["ok"] and back["restored"] == 1 and back["left"] == [], back
    assert _para(d, 3)[1] == s3 and _para(d, 3)[0] == t3 and int(d.Revisions.Count) == 0
