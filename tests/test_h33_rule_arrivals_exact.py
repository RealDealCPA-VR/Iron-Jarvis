"""H-33 part D2 (31-c's validator): a file rule's run reads the files whose
arrival started it EXACTLY as the watcher named them.

Before, the rule's door split the start's one-per-line ``path`` text and
stripped each line, so on Linux (where a name may end in a space or hold a
line break) "report.pdf " became "report.pdf", another file that did not
arrive, and "a<line break>b.pdf" became two names, neither the file. Now the
start carries the list itself (``reflex/router.ARRIVALS_KEY``), and two
places are compared without stripping (``files_move.arrival_key``).

Pure: names only; no file is made (Windows cannot make such names).
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from iron_jarvis.documents.files_move import arrival_key
from iron_jarvis.reflex import router as R

FOLDER = "C:\\Intake" if os.name == "nt" else "/srv/Intake"
SORTER = SimpleNamespace(source="file", task_template="Sort each new file into its folder: {path}")


@pytest.mark.parametrize("names", [
    ["report.pdf "],
    ["a\nb.pdf"],
    [" leading.pdf", "plain.pdf", "two\r\nlines.pdf"],
])
def test_a_runs_arrivals_are_the_files_exactly_as_they_arrived(names):
    paths = [os.path.join(FOLDER, n) for n in names]
    options = R.file_rule_options(SORTER, R.file_context(paths, rule_id="r1"))
    assert options[R.RULE_FILES_OPTION] == paths
    assert options[R.RULE_SORTS_OPTION] is True


def test_a_start_made_before_h33_still_reads_its_lines():
    """A context with no list (made before H-33): its lines, as before."""
    ctx = {"path": f"{FOLDER}{os.sep}a.pdf\n{FOLDER}{os.sep}b.pdf\n"}
    assert R.file_rule_options(SORTER, ctx)[R.RULE_FILES_OPTION] == [
        f"{FOLDER}{os.sep}a.pdf", f"{FOLDER}{os.sep}b.pdf"]


def test_only_the_files_one_start_names_whole_are_its_arrivals():
    """The list holds the same files the ``path`` text names whole."""
    long = [os.path.join(FOLDER, f"{i:03d}-" + "x" * 300 + ".pdf") for i in range(30)]
    ctx = R.file_context(long, rule_id="r1")
    arrivals = R.file_rule_options(SORTER, ctx)[R.RULE_FILES_OPTION]
    assert arrivals == ctx["path"].split("\n") and 0 < len(arrivals) < len(long)


@pytest.mark.skipif(os.name == "nt", reason="Windows' own reading of a path drops a trailing space")
def test_a_name_ending_in_a_space_is_another_file_than_the_one_without():
    assert arrival_key("/srv/Intake/report.pdf ") != arrival_key("/srv/Intake/report.pdf")
    assert arrival_key("   ") == ""
