"""H-33 part E: a Linux release run that cannot build never takes the place
of a waiting run that would.

GitHub keeps ONE waiting run per concurrency group, and a run that joins the
group replaces the one waiting. With one fixed group ("linux-release"), a run
that then built nothing (a failed Release run, a Release dry run tried on a
branch, a dry run of this workflow) cancelled the waiting run that would have
built, and that version never got its Linux files. The group is now keyed by
the trigger: only a run that may build shares "linux-release"; any other gets
a group of its own.

This reads ``.github/workflows/linux-release.yml`` (line endings normalised,
as CI's Windows runners check out with CRLF) and EVALUATES its group for each
trigger with a small reader of GitHub's expression language (the operators
the group uses: ``&&``, ``||``, ``!``, ``==``, parentheses, strings and
``format``), so a change to the group's logic is read, not its spelling.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows" / "linux-release.yml"
CI_RULES = ROOT / "docs" / "rules" / "ci.md"
SHARED = "linux-release"


def _doc() -> dict:
    return yaml.safe_load(WF.read_text(encoding="utf-8").replace("\r\n", "\n"))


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


def _release_run(conclusion: str, event: str, branch: str = "master") -> dict[str, Any]:
    return {"github": {"event_name": "workflow_run", "run_id": 4242,
                       "event": {"workflow_run": {"conclusion": conclusion, "event": event,
                                                  "head_branch": branch}}},
            "inputs": {}}


def _by_hand(dry_run: bool) -> dict[str, Any]:
    return {"github": {"event_name": "workflow_dispatch", "run_id": 4242, "event": {}},
            "inputs": {"version": "1.739.1", "dry_run": dry_run}}


@pytest.mark.parametrize("ctx, why", [
    (_release_run("success", "push"), "a Release run of a push to master"),
    (_release_run("success", "push", branch="v1.739.1"), "a Release run of a version tag pushed by hand"),
    (_release_run("success", "workflow_dispatch"), "Release run by hand on master (dry_run off publishes)"),
    (_by_hand(False), "this workflow run by hand to publish"),
])
def test_a_run_that_may_publish_waits_in_the_one_queue(ctx, why):
    assert _group(ctx) == SHARED, why


@pytest.mark.parametrize("ctx, why", [
    (_release_run("failure", "push"), "a failed Release run builds nothing"),
    (_release_run("cancelled", "push"), "a cancelled Release run builds nothing"),
    (_release_run("success", "workflow_dispatch", branch="lane/W"), "a Release dry run tried on a branch"),
])
def test_a_run_that_cannot_build_never_takes_the_waiting_place(ctx, why):
    group = _group(ctx)
    assert group == "linux-release-alone-4242", (why, group)


def test_a_dry_run_by_hand_waits_only_behind_another_dry_run():
    group = _group(_by_hand(True))
    assert group == "linux-release-dry-run", group


def _gate() -> dict:
    steps = _doc()["jobs"]["plan"]["steps"]
    return next(s for s in steps if s.get("id") == "gate")


def test_the_plan_builds_nothing_for_a_run_that_did_not_wait_in_the_queue():
    """The group and the plan test the same facts: a Release run that ran by
    hand on a branch gets a group of its own, so its plan must never build
    (two Linux runs could otherwise publish one version at once). The check
    comes before the first question to GitHub."""
    gate = _gate()
    assert gate["env"]["RUN_EVENT"] == "${{ github.event.workflow_run.event }}"
    assert gate["env"]["RUN_BRANCH"] == "${{ github.event.workflow_run.head_branch }}"
    code = [ln.strip() for ln in str(gate["run"]).splitlines() if not ln.strip().startswith("#")]
    check = 'if [ "$RUN_EVENT" != "push" ] && [ "$RUN_BRANCH" != "master" ]; then'
    assert check in code, "the plan's own branch check"
    at = code.index(check)
    assert code[at + 1].endswith("exit 0") and "nothing to build" in code[at + 1], code[at + 1]
    first_ask = next(i for i, ln in enumerate(code) if re.search(r"\bgh (release|api)\b", ln))
    assert at < first_ask
    # Inside the workflow_run branch of the gate, after its success check.
    assert code.index('if [ "$EVENT" = "workflow_run" ]; then') < code.index(
        'if [ "$RUN_CONCLUSION" != "success" ]; then') < at


def test_the_queue_never_cancels_the_run_in_progress():
    assert _doc()["concurrency"]["cancel-in-progress"] is False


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
    assert "linux-release-alone-" in text and "hand-pushed tag" in text.casefold(), "docs/rules/ci.md names the queue rule"
