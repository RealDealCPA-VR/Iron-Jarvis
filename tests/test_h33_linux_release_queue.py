"""H-33 part E: a Linux release run that would build nothing never takes the
place of a waiting run that would.

GitHub keeps ONE waiting run per concurrency group, and a run that joins the
group replaces the one waiting. v1.739.0 lost its Linux files that way: H-32's
hand-pushed tag started a second Release run (for v1.738.2), whose Linux run
joined "linux-release", replaced v1.739.0's waiting run, and then built
nothing ("the newest release is not from this Release run").

So the decision is made OUTSIDE the queue. ``linux-release-start.yml`` runs
after every Release run, with no concurrency group at all, and asks
``scripts/linux_release_plan.py start`` whether that run published the newest
release, which does not have its Linux files yet. Only then does it start
``linux-release.yml`` (by workflow_dispatch, dry_run off). ``linux-release.yml``
no longer runs on a Release run's end itself: the only runs in its queue are
ones started to publish.

This reads both workflows (line endings normalised, as CI's Windows runners
check out with CRLF) and EVALUATES the queue's group for each way it can be
started, with a small reader of GitHub's expression language (``&&``, ``||``,
``!``, ``==``, parentheses, strings and ``format``), so a change to the
group's logic is read, not its spelling. The decision itself runs here.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
WF = WORKFLOWS / "linux-release.yml"
START = WORKFLOWS / "linux-release-start.yml"
CI_RULES = ROOT / "docs" / "rules" / "ci.md"
SHARED = "linux-release"

sys.path.insert(0, str(ROOT / "scripts"))
import linux_release_plan as P  # noqa: E402


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").replace("\r\n", "\n"))


def _doc() -> dict:
    return _load(WF)


def _start() -> dict:
    return _load(START)


# --------------------------------------------------------------------------- #
# a reader of GitHub's expressions, enough for the group
# --------------------------------------------------------------------------- #

_TOKEN = re.compile(r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<op>&&|\|\||==|!=|!|\(|\)|,)|(?P<name>[A-Za-z_][\w.-]*))")


def _tokens(text: str) -> list[tuple[str, str]]:
    out, at = [], 0
    text = text.strip()
    while at < len(text):
        m = _TOKEN.match(text, at)
        assert m and m.end() > at, f"cannot read the expression at: {text[at:at + 30]!r}"
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        at = m.end()
        while at < len(text) and text[at].isspace():
            at += 1
    return out


class _Reader:
    """``||`` < ``&&`` < ``==``/``!=`` < ``!`` < a value; ``&&`` and ``||``
    give one of their operands, as GitHub's do."""

    def __init__(self, text: str, ctx: dict[str, Any]) -> None:
        self.toks, self.at, self.ctx = _tokens(text), 0, ctx

    def _peek(self) -> "tuple[str, str] | None":
        return self.toks[self.at] if self.at < len(self.toks) else None

    def _take(self, want: "str | None" = None) -> tuple[str, str]:
        tok = self._peek()
        assert tok is not None and (want is None or tok[1] == want), (want, tok)
        self.at += 1
        return tok

    def value(self) -> Any:
        out = self._or()
        assert self._peek() is None, self.toks[self.at:]
        return out

    def _or(self) -> Any:
        left = self._and()
        while self._peek() == ("op", "||"):
            self._take()
            right = self._and()
            left = left if left else right
        return left

    def _and(self) -> Any:
        left = self._eq()
        while self._peek() == ("op", "&&"):
            self._take()
            right = self._eq()
            left = right if left else left
        return left

    def _eq(self) -> Any:
        left = self._not()
        while self._peek() in (("op", "=="), ("op", "!=")):
            op = self._take()[1]
            right = self._not()
            same = (str(left).casefold() == str(right).casefold()) if isinstance(left, str) and isinstance(
                right, str) else left == right
            left = same if op == "==" else not same
        return left

    def _not(self) -> Any:
        if self._peek() == ("op", "!"):
            self._take()
            return not self._not()
        return self._atom()

    def _atom(self) -> Any:
        kind, text = self._take()
        if kind == "op" and text == "(":
            out = self._or()
            self._take(")")
            return out
        if kind == "str":
            return text[1:-1].replace("''", "'")
        assert kind == "name", text
        if self._peek() == ("op", "("):
            self._take("(")
            args = [self._or()]
            while self._peek() == ("op", ","):
                self._take(",")
                args.append(self._or())
            self._take(")")
            assert text == "format", text
            return re.sub(r"\{(\d+)\}", lambda m: str(args[1 + int(m.group(1))]), str(args[0]))
        if text in ("true", "false"):
            return text == "true"
        here: Any = self.ctx
        for part in text.split("."):
            here = here.get(part) if isinstance(here, dict) else None
        return here


def _group(ctx: dict[str, Any]) -> str:
    raw = str(_doc()["concurrency"]["group"]).strip()
    m = re.fullmatch(r"\$\{\{(.*)\}\}", raw, re.S)
    assert m, raw
    return str(_Reader(m.group(1), ctx).value())


def _started(dry_run: bool) -> dict[str, Any]:
    """linux-release.yml started by workflow_dispatch: by hand, or by the start
    workflow (always dry_run off)."""
    return {"github": {"event_name": "workflow_dispatch", "run_id": 4242, "event": {}},
            "inputs": {"version": "1.739.1", "dry_run": dry_run}}


# --------------------------------------------------------------------------- #
# the queue: only a run started to publish is in it
# --------------------------------------------------------------------------- #


def test_the_end_of_a_release_run_never_puts_a_linux_run_in_the_queue_itself():
    """Before: every Release run's end started a Linux run, which joined the
    queue before its plan could know it would build nothing."""
    on = _doc()[True]  # YAML reads the key "on" as true
    assert set(on) == {"workflow_dispatch"}, on


def test_a_run_started_to_publish_waits_in_the_one_queue_and_a_dry_run_in_its_own():
    assert _group(_started(False)) == SHARED
    assert _group(_started(True)) == "linux-release-dry-run"


def test_the_queue_never_cancels_the_run_in_progress():
    assert _doc()["concurrency"]["cancel-in-progress"] is False


# --------------------------------------------------------------------------- #
# the start: outside every queue
# --------------------------------------------------------------------------- #


def test_the_start_runs_after_every_release_run_and_waits_in_no_queue():
    doc = _start()
    assert doc[True] == {"workflow_run": {"workflows": ["Release"], "types": ["completed"]}}
    assert "concurrency" not in doc, "the start must never wait in, or replace a run in, any queue"
    for name, job in doc["jobs"].items():
        assert "concurrency" not in job, name
        assert isinstance(job.get("timeout-minutes"), int), name
    # It may start a workflow and read the repository; it writes nothing else.
    assert doc["permissions"] == {"contents": "read", "actions": "write"}


def _start_steps() -> list[dict]:
    [job] = _start()["jobs"].values()
    return job["steps"]


def test_the_start_starts_the_linux_release_only_when_the_decision_says_so():
    steps = _start_steps()
    first = steps[0]
    assert first["uses"].startswith("actions/checkout@") and first["with"]["ref"] == "${{ github.sha }}"
    assert first["with"]["sparse-checkout"] == "scripts" and first["with"]["persist-credentials"] is False
    decide = next(s for s in steps if s.get("id") == "decide")
    assert "python3 tooling/scripts/linux_release_plan.py start" in decide["run"]
    for flag, value in (("RUN_CONCLUSION", "conclusion"), ("RUN_SHA", "head_sha"), ("RUN_EVENT", "event"),
                        ("RUN_BRANCH", "head_branch")):
        assert decide["env"][flag] == "${{ github.event.workflow_run.%s }}" % value, flag
    starts = [s for s in steps if "gh workflow run" in str(s.get("run", ""))]
    assert len(starts) == 1, "one place starts the Linux release"
    [go] = starts
    assert go["if"] == "steps.decide.outputs.start == 'true'"
    run = " ".join(str(go["run"]).split())
    assert run.startswith("gh workflow run linux-release.yml "), run
    assert '-f version="$VERSION"' in run and "-f dry_run=false" in run, run
    assert go["env"]["VERSION"] == "${{ steps.decide.outputs.version }}"
    assert steps.index(decide) < steps.index(go)


def _asset(name: str, state: str = "uploaded") -> dict:
    return {"name": name, "state": state, "size": 1, "digest": "sha256:" + "0" * 64}


def _release(*, draft: bool = False, linux: "tuple[str, ...]" = ()) -> dict:
    files = [_asset("latest.yml")] + [_asset(n) for n in linux]
    return {"tag_name": "v1.739.0", "draft": draft, "prerelease": False, "assets": files}


SHA = "a" * 40
OTHER = "b" * 40


def _decide(**over: Any) -> tuple[bool, str]:
    facts: dict[str, Any] = {"conclusion": "success", "event": "push", "branch": "master", "run_sha": SHA,
                             "newest": "1.739.0", "newest_sha": SHA, "release": _release()}
    facts.update(over)
    return P.start_decision(**facts)


@pytest.mark.parametrize("over, why", [
    ({}, "a push to master that published the newest release"),
    ({"branch": "v1.739.0"}, "a version tag pushed by hand whose Release run published it"),
    ({"event": "workflow_dispatch"}, "a Release run by hand on master that published"),
    ({"release": _release(linux=(P.APPIMAGE,))}, "a half-done release: the plan says what to do"),
])
def test_a_release_run_that_published_the_newest_version_starts_its_linux_release(over, why):
    start, words = _decide(**over)
    assert start is True, (why, words)


@pytest.mark.parametrize("over, why", [
    ({"conclusion": "failure"}, "a failed Release run"),
    ({"conclusion": "cancelled"}, "a cancelled Release run"),
    ({"event": "workflow_dispatch", "branch": "lane/W"}, "a Release dry run tried on a branch"),
    ({"branch": "v1.738.2", "newest_sha": OTHER},
     "H-32's case: a hand-pushed tag's Release run, when the newest release is a later one"),
    ({"newest_sha": OTHER}, "a push with no bump: the newest release is an earlier commit's"),
    ({"newest_sha": ""}, "the newest release's commit could not be read"),
    ({"release": _release(linux=P.LINUX_FILES)}, "the version already has its three Linux files"),
    ({"release": _release(draft=True)}, "a draft is not published"),
    ({"release": None}, "no release could be read"),
    ({"newest": ""}, "no published version"),
])
def test_a_release_run_that_would_build_nothing_starts_nothing(over, why):
    start, words = _decide(**over)
    assert start is False, (why, words)
    assert "nothing to build" in words or "no published version" in words, words


def test_the_start_command_writes_its_answer_for_the_next_step(tmp_path):
    rel = tmp_path / "release.json"
    rel.write_text('{"tag_name": "v1.739.0", "draft": false, "assets": []}', encoding="utf-8")
    out = tmp_path / "out.txt"
    common = ["start", "--conclusion", "success", "--event", "push", "--branch", "master", "--run-sha", SHA,
              "--newest", "1.739.0", "--release", str(rel), "--out", str(out)]
    assert P.main(common + ["--newest-sha", SHA]) == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["start=true", "version=1.739.0"]
    out.unlink()
    assert P.main(common + ["--newest-sha", OTHER]) == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["start=false", "version="]
    out.unlink()
    empty = tmp_path / "empty.json"
    empty.write_text("", encoding="utf-8")
    assert P.main([*common[:-4], "--release", str(empty), "--out", str(out), "--newest-sha", SHA]) == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["start=false", "version="]


def test_the_reader_reads_the_operators_as_github_does():
    """Control for the reader itself."""
    ctx = {"a": {"b": "x"}, "t": True, "f": False}
    assert _Reader("a.b == 'X'", ctx).value() is True
    assert _Reader("f && 'no' || 'yes'", ctx).value() == "yes"
    assert _Reader("t && 'one' || 'two'", ctx).value() == "one"
    assert _Reader("!f && !(t && f)", ctx).value() is True
    assert _Reader("format('g-{0}-{1}', a.b, 'y')", ctx).value() == "g-x-y"


def test_the_ci_rules_say_what_a_hand_pushed_tag_does():
    text = CI_RULES.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "linux-release-start.yml" in text and "hand-pushed tag" in text.casefold(), (
        "docs/rules/ci.md names the start and what a hand-pushed tag does")
