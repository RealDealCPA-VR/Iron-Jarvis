"""H-35, part F: a Linux version is never skipped because GitHub's list of
releases has not caught up with the newest one yet.

Linux run 49805246035 (v1.745.0, started by ``linux-release-start.yml`` as
soon as its Release run published it) stopped in its plan step: "The list of
releases did not include v1.745.0 itself, so it was cut short." The release
read by its own tag was there (published, not a draft); the paginated LIST,
read seconds later, did not have it yet. The list is newest first, so a list
cut short loses the OLDEST releases, never the newest: a version newer than
every release listed is a list that has not caught up, and the release read
by its tag stands in for its own row. A version that is OLDER than one listed
and still missing is a list cut short, refused as before.

No test here reaches GitHub: the lists are made up here.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.test_fourth_review_linux_release_v1540 import SCRIPT, P, _jq_lines, _many, _release


def _list_without_the_newest():
    """1.140.0 (the newest) is published; the list read seconds later still
    starts at 1.139.0. Linux files on 1.138.0."""
    every = _many(40, linux_at={3})       # 1.140.0 … 1.101.0; position 3 is 1.138.0
    newest, listed = every[0], every[1:]
    return newest, P.read_releases(_jq_lines(listed))


def test_the_newest_release_missing_from_a_list_that_has_not_caught_up_is_planned():
    newest, releases = _list_without_the_newest()
    assert newest["tag_name"] == "v1.140.0"
    assert not any(r["tag_name"] == "v1.140.0" for r in releases)
    assert P.plan_previous(releases, "1.140.0", branch="1.138.0", release=newest) == ("1.138.0", False)


def test_without_the_release_read_by_its_tag_the_list_is_still_refused():
    _newest, releases = _list_without_the_newest()
    with pytest.raises(P.PlanError, match="did not include v1.140.0"):
        P.plan_previous(releases, "1.140.0", branch="1.138.0")


def test_an_older_version_missing_from_the_list_is_still_a_list_cut_short():
    every = _many(40, linux_at={3})
    older = every[10]                              # 1.130.0
    listed = [r for r in every if r is not older]
    releases = P.read_releases(_jq_lines(listed))
    with pytest.raises(P.PlanError, match="did not include v1.130.0"):
        P.plan_previous(releases, "1.130.0", branch="1.138.0", release=older)


@pytest.mark.parametrize("bad", ["draft", "other tag", "prerelease"])
def test_the_release_read_by_its_tag_stands_in_only_when_it_is_that_published_version(bad):
    newest, releases = _list_without_the_newest()
    if bad == "draft":
        newest = {**newest, "draft": True}
    elif bad == "prerelease":
        newest = {**newest, "prerelease": True}
    else:
        newest = {**newest, "tag_name": "v1.141.0"}
    with pytest.raises(P.PlanError, match="did not include v1.140.0"):
        P.plan_previous(releases, "1.140.0", branch="1.138.0", release=newest)


def test_the_plan_step_itself_builds_the_newest_release_the_list_lacks(tmp_path):
    """The workflow's own command line (``plan --releases --release --version
    --branch --attach --out``), the run 49805246035 shape: publish, a list
    without the version, its release read by its tag."""
    newest, releases = _list_without_the_newest()
    (tmp_path / "releases.jsonl").write_text(
        "\n".join(json.dumps(r) for r in releases) + "\n", encoding="utf-8")
    (tmp_path / "release.json").write_text(json.dumps(newest), encoding="utf-8")
    (tmp_path / "branch.yml").write_text("version: 1.138.0\n", encoding="utf-8")
    out = tmp_path / "out.txt"
    got = subprocess.run(
        [sys.executable, str(SCRIPT), "plan", "--releases", str(tmp_path / "releases.jsonl"),
         "--release", str(tmp_path / "release.json"), "--version", "1.140.0",
         "--branch", str(tmp_path / "branch.yml"), "--attach", "true", "--out", str(out)],
        capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stdout + got.stderr
    said = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines() if "=" in line)
    assert said["build"] == "true" and said["version"] == "1.140.0" and said["previous"] == "1.138.0", said
