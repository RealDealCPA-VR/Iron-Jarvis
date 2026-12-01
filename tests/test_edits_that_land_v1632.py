"""v1.632.0: edits that land.

A real-model run (2026-11-30: a local model, 614 edits) had 38 refused. 18
were a block of several lines retyped from memory that differed from the file
somewhere in the middle; 4 matched exactly one place once indentation was
ignored. Two changes inside the existing edit tools:

* A SPAN EDIT names a block by its first and last line (``start``, ``end``)
  and retypes nothing between them (``textedit.apply_span_edit``).
* An ``old`` that matches exactly ONE place when only spacing differs is
  applied there, at the file's indentation, and the answer says so
  (``textedit.apply_request``).

The engine's rule is kept: one place or none.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from iron_jarvis.harness import edit_memory as EM
from iron_jarvis.harness import textedit as T
from iron_jarvis.harness.tools import MultiEditTool
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.builtins import NO_EDIT_TARGET, EditFileTool, ReadFileTool

SRC = (
    "def f():\n"
    "    a = 1\n"
    "    b = 2\n"
    "    return a + b\n"
    "\n"
    "def g():\n"
    "    a = 1\n"
    "    return a\n"
)


def _ctx(ws: Path, session: str = "s1") -> ToolContext:
    return ToolContext(workspace=ws, session_id=session, agent_run_id="r",
                       config=None, event_bus=None, engine=None)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _fresh_memory():
    EM.forget_all()
    yield
    EM.forget_all()


# --------------------------------------------------------------------------- #
# the span edit
# --------------------------------------------------------------------------- #


def test_a_block_is_replaced_by_its_first_and_last_line():
    text, first, last = T.apply_span_edit(SRC, "b = 2", "return a + b", "    return 3")
    assert (first, last) == (3, 4)
    assert text == "def f():\n    a = 1\n    return 3\n\ndef g():\n    a = 1\n    return a\n"
    # The lines between are never retyped, and their spacing never matters.
    text, first, last = T.apply_span_edit(SRC, "   def f():  ", "return a + b", "def f():\n    return 0\n")
    assert (first, last) == (1, 4) and text.startswith("def f():\n    return 0\n\ndef g():")


def test_one_line_and_no_lines():
    # No `end`: the `start` line alone.
    text, first, last = T.apply_span_edit(SRC, "b = 2", "", "    b = 5")
    assert (first, last) == (3, 3) and "    b = 5\n    return a + b" in text
    # An empty `new` removes the block.
    text, _f, _l = T.apply_span_edit(SRC, "b = 2", "b = 2", "")
    assert text == SRC.replace("    b = 2\n", "")
    # A trailing newline in `new` adds no blank line.
    assert T.apply_span_edit(SRC, "b = 2", "", "    b = 5\n")[0] == T.apply_span_edit(SRC, "b = 2", "", "    b = 5")[0]


def test_of_several_starts_that_reach_one_end_the_innermost_is_the_block():
    # "a = 1" is on lines 2 and 7; "return a" only on 8: the block is 7-8.
    text, first, last = T.apply_span_edit(SRC, "a = 1", "return a", "    return 9")
    assert (first, last) == (7, 8) and text.endswith("def g():\n    return 9\n")
    assert "    b = 2\n    return a + b" in text  # f() was not touched


def test_two_blocks_are_refused_with_their_lines_and_near_line_picks_one():
    twice = SRC + "\ndef h():\n    a = 1\n    return a\n"
    with pytest.raises(T.EditError) as err:
        T.apply_span_edit(twice, "a = 1", "return a", "    pass", where="m.py")
    assert "match 2 blocks in m.py (lines 7-8, lines 11-12)" in str(err.value) and "near_line" in str(err.value)
    text, first, last = T.apply_span_edit(twice, "a = 1", "return a", "    pass", near_line=11)
    assert (first, last) == (11, 12) and text.endswith("def h():\n    pass\n")
    # A `near_line` exactly between two blocks picks neither.
    with pytest.raises(T.EditError):
        T.apply_span_edit("x\ny\n-\n-\n-\n-\nx\ny\n", "x", "y", "z", near_line=4)


def test_what_is_refused_says_what_the_file_holds():
    with pytest.raises(T.EditError) as err:
        T.apply_span_edit(SRC, "b = 3", "return a + b", "x", where="m.py")
    assert "`start` line was not found in m.py" in str(err.value) and "3|     b = 2" in str(err.value)
    with pytest.raises(T.EditError) as err:
        T.apply_span_edit(SRC, "def f():", "return nothing", "x", where="m.py")
    assert "`end` line was not found in m.py" in str(err.value) and "1| def f():" in str(err.value)
    with pytest.raises(T.EditError) as err:
        T.apply_span_edit(SRC, SRC, "return a", "x")
    assert f"at most {T.MAX_ANCHOR_LINES} lines each" in str(err.value) and "use `old`" in str(err.value)
    with pytest.raises(T.EditError) as err:
        T.apply_span_edit(SRC, "b = 2", "return a + b", "    b = 2\n    return a + b")
    assert "nothing to change" in str(err.value)
    with pytest.raises(T.EditError):
        T.apply_span_edit(SRC, "   ", "x", "y")


def test_the_first_and_last_line_may_be_a_few_lines_each():
    """v1.636.0, read off a real run: asked for the block's last line, a local
    model gave its last TWO in 7 of its first 9 span edits, and every one was
    refused for it. A few lines at either end name the block just as well."""
    text, first, last = T.apply_span_edit(SRC, "def f():\n    a = 1", "    b = 2\n    return a + b", "def f():\n    return 3")
    assert (first, last) == (1, 4) and text.startswith("def f():\n    return 3\n\ndef g():")
    # Two lines of `end` tell two blocks apart that one line would not.
    twice = "x = 1\nlog()\ndone()\n\nx = 1\nsave()\ndone()\n"
    text, first, last = T.apply_span_edit(twice, "x = 1", "save()\ndone()", "y = 2")
    assert (first, last) == (5, 7) and text == "x = 1\nlog()\ndone()\n\ny = 2\n"
    # ...and two lines of start do the same from the top.
    assert T.apply_span_edit(twice, "x = 1\nsave()", "done()", "y = 2")[1:] == (5, 7)
    # Blank lines around an anchor are not part of it; spacing still is not compared.
    assert T.apply_span_edit(SRC, "\n  def g():\n", "\n return a \n\n", "pass")[1:] == (6, 8)
    # An `end` that overlaps `start` but does not end before it is one block.
    assert T.apply_span_edit(SRC, "a = 1\nb = 2", "b = 2", "    c = 3")[1:] == (2, 3)
    # An `end` that would end before `start` does is not that block's end.
    assert T.apply_span_edit("a\nb\nc\nb\n", "a\nb\nc", "b", "z")[1:] == (1, 4)


def test_an_end_too_far_below_is_not_reached():
    far = "start\n" + "x\n" * (T.MAX_SPAN_LINES + 5) + "end\n"
    with pytest.raises(T.EditError) as err:
        T.apply_span_edit(far, "start", "end", "y")
    assert f"within {T.MAX_SPAN_LINES} lines" in str(err.value)


# --------------------------------------------------------------------------- #
# an `old` that differs only in spacing
# --------------------------------------------------------------------------- #


def test_old_written_one_level_too_deep_is_applied_at_the_files_indentation():
    done = T.apply_request(SRC, T.EditRequest(
        old="        b = 2\n        return a + b",
        new="        b = 5\n        if b:\n            return a * b"), where="m.py")
    assert done.text == SRC.replace("    b = 2\n    return a + b", "    b = 5\n    if b:\n        return a * b")
    assert done.note.startswith("`old` matched lines 3-4 once the spacing") and "indentation" in done.note


def test_old_written_with_no_indentation_gets_the_files():
    done = T.apply_request(SRC, T.EditRequest(old="b = 2\nreturn a + b", new="b = 5\nif b:\n    return a * b"))
    assert done.text == SRC.replace("    b = 2\n    return a + b", "    b = 5\n    if b:\n        return a * b")


def test_blank_lines_that_only_frame_old_are_not_added_twice():
    done = T.apply_request(SRC, T.EditRequest(old="\n        b = 2\n", new="\n        b = 5\n"))
    assert done.text == SRC.replace("    b = 2", "    b = 5")


def test_an_exact_edit_says_nothing_and_changes_exactly_what_it_did():
    done = T.apply_request(SRC, T.EditRequest(old="    b = 2\n", new="    b = 3\n"))
    assert done.note == "" and done.count == 1 and done.text == SRC.replace("b = 2", "b = 3")
    assert done.text == T.apply_exact_edit(SRC, "    b = 2\n", "    b = 3\n")[0]


def test_what_is_still_refused():
    # Two places match once spacing is ignored: never a guess.
    with pytest.raises(T.EditError) as err:
        T.apply_request(SRC, T.EditRequest(old="        a = 1", new="        a = 7"))
    assert "matches 2 places" in str(err.value)
    # `new` cannot be moved exactly (a line shallower than the move takes away).
    with pytest.raises(T.EditError):
        T.apply_request(SRC, T.EditRequest(old="        b = 2", new="  b = 5"))
    # replace_all is never loosened; nor is text that is simply not there.
    with pytest.raises(T.EditError):
        T.apply_request(SRC, T.EditRequest(old="        b = 2", new="        b = 5", replace_all=True))
    with pytest.raises(T.EditError):
        T.apply_request(SRC, T.EditRequest(old="c = 9", new="c = 8"))
    # Naming a block both ways is refused.
    with pytest.raises(T.EditError) as err:
        T.apply_request(SRC, T.EditRequest(old="b = 2", start="b = 2", new="x"))
    assert "not both" in str(err.value)


# --------------------------------------------------------------------------- #
# the tools
# --------------------------------------------------------------------------- #


def _file(tmp_path: Path) -> Path:
    path = tmp_path / "m.py"
    path.write_bytes(SRC.encode())
    return path


def test_edit_file_replaces_a_block_the_session_has_read_and_says_which_lines(tmp_path):
    path, ctx = _file(tmp_path), _ctx(tmp_path)
    _run(ReadFileTool().execute({"path": "m.py"}, ctx))
    res = _run(EditFileTool().execute(
        {"path": "m.py", "start": "b = 2", "end": "return a + b", "new": "    return 3"}, ctx))
    assert res.ok and res.output.startswith("edited m.py (lines 3-4 replaced)")
    assert res.data["matched"] == "span"
    assert path.read_text(encoding="utf-8") == SRC.replace("    b = 2\n    return a + b", "    return 3")


def test_a_block_edit_is_not_made_on_a_file_the_session_has_not_read_or_that_changed(tmp_path):
    path, ctx = _file(tmp_path), _ctx(tmp_path)
    args = {"path": "m.py", "start": "b = 2", "end": "return a + b", "new": "    return 3"}
    res = _run(EditFileTool().execute(args, ctx))
    assert not res.ok and res.error == EM.SPAN_NOT_READ.format(name="m.py") and res.data["stale"] is True
    assert path.read_bytes() == SRC.encode()
    _run(ReadFileTool().execute({"path": "m.py"}, ctx))
    path.write_bytes(SRC.replace("b = 2", "b = 22  # someone else").encode())
    res = _run(EditFileTool().execute({**args, "start": "a = 1", "end": "return a + b"}, ctx))
    assert not res.ok and res.error == EM.SPAN_CHANGED.format(name="m.py")
    # An exact `old` edit needs no such guard: it compares every character.
    res = _run(EditFileTool().execute({"path": "m.py", "old": "def g():", "new": "def h():"}, ctx))
    assert res.ok and res.output.startswith("edited m.py") and "matched" not in res.data


def test_edit_file_applies_a_spacing_only_match_and_tells_the_model(tmp_path):
    path, ctx = _file(tmp_path), _ctx(tmp_path)
    res = _run(EditFileTool().execute(
        {"path": "m.py", "old": "        b = 2", "new": "        b = 5"}, ctx))
    assert res.ok and res.data["matched"] == "spacing"
    assert res.output.startswith("edited m.py. `old` matched line 3 once the spacing")
    assert path.read_text(encoding="utf-8") == SRC.replace("    b = 2", "    b = 5")


def test_a_call_that_names_no_text_is_refused_in_words(tmp_path):
    _file(tmp_path)
    res = _run(EditFileTool().execute({"path": "m.py", "new": "x"}, _ctx(tmp_path)))
    assert not res.ok and res.error == NO_EDIT_TARGET
    spec = EditFileTool().input_schema
    assert spec["required"] == ["path", "new"] and {"start", "end", "near_line"} <= set(spec["properties"])


def test_multi_edit_mixes_the_two_and_stays_all_or_nothing(tmp_path):
    path, ctx = _file(tmp_path), _ctx(tmp_path)
    _run(ReadFileTool().execute({"path": "m.py"}, ctx))
    res = _run(MultiEditTool().execute({"path": "m.py", "edits": [
        {"old": "def g():", "new": "def h():"},
        {"start": "b = 2", "end": "return a + b", "new": "    return 3"},
        {"old": "        a = 1\n        return a", "new": "        return 1"},
    ]}, ctx))
    assert res.ok, res.error
    assert path.read_text(encoding="utf-8") == "def f():\n    a = 1\n    return 3\n\ndef h():\n    return 1\n"
    assert "edit 2: lines 3-4 replaced" in res.output and "edit 3: `old` matched lines 6-7" in res.output
    # One edit that cannot be made: nothing is changed.
    before = path.read_bytes()
    res = _run(MultiEditTool().execute({"path": "m.py", "edits": [
        {"old": "def h():", "new": "def k():"},
        {"start": "no such line", "end": "return 1", "new": "x"},
    ]}, ctx))
    assert not res.ok and res.error.startswith("edit 2 of 2: `start` line was not found")
    assert "Nothing was changed" in res.error and path.read_bytes() == before
    # A block edit in the list needs the session's view to be current too.
    res = _run(MultiEditTool().execute({"path": "m.py", "edits": [
        {"start": "def h():", "new": "def k():"}]}, _ctx(tmp_path, "another")))
    assert not res.ok and res.error == EM.SPAN_NOT_READ.format(name="m.py")
    res = _run(MultiEditTool().execute({"path": "m.py", "edits": [{"new": "x"}]}, ctx))
    assert not res.ok and "edit 1 must be an object" in res.error


@pytest.mark.parametrize("args", [
    {"start": "b = 2", "end": "return a + b", "new": "    return 3"},        # a block
    {"old": "        b = 2", "new": "        b = 5"},                        # spacing only
], ids=["block", "spacing"])
def test_the_undo_puts_back_the_exact_bytes(tmp_path, args):
    from types import SimpleNamespace

    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    ctx = ToolContext(workspace=ws, session_id="s1", agent_run_id="r",
                      config=SimpleNamespace(home=home), event_bus=None, engine=None)
    path = ws / "m.py"
    path.write_bytes(SRC.encode())
    _run(ReadFileTool().execute({"path": "m.py"}, ctx))
    tool = EditFileTool()
    call = {"path": "m.py", **args}
    undo = _run(tool.capture_undo(call, ctx))
    assert undo is not None and undo["kind"] == "file_restore"
    assert _run(tool.execute(call, ctx)).ok and path.read_bytes() != SRC.encode()
    back = _run(tool.revert(undo, ctx))
    assert back.ok, back.error
    assert path.read_bytes() == SRC.encode()
    # A block edit that cannot be made journals nothing.
    assert _run(tool.capture_undo({"path": "m.py", "start": "nope", "new": "x"}, ctx)) is None


def test_line_endings_are_kept(tmp_path):
    path = tmp_path / "w.py"
    path.write_bytes(SRC.replace("\n", "\r\n").encode())
    ctx = _ctx(tmp_path)
    _run(ReadFileTool().execute({"path": "w.py"}, ctx))
    res = _run(EditFileTool().execute({"path": "w.py", "start": "b = 2", "new": "    b = 5"}, ctx))
    assert res.ok
    assert path.read_bytes() == SRC.replace("b = 2", "b = 5").replace("\n", "\r\n").encode()


def test_the_local_model_is_told_about_it():
    from iron_jarvis.harness.dialects import GENERIC, dialect_hints

    hint = dialect_hints(GENERIC, ["read_file", "edit_file"], ["read_file", "edit_file"])
    assert "give edit_file start and end" in hint
    assert "`start` and `end`" in EditFileTool().description and "{start, end, new}" in MultiEditTool().description
