"""Next leaps 34-a review: the canvas's versions are reachable from a plain chat.

"Put back version 1 of plan.md" used to find `restore_document_version` in the
lookup and then join nothing: neither version tool was in any tier chat can
bring (`join.joinable()`), so only an agent run's roster held them. These tests
go through the lookup's own answer and the one join both chat lanes call, not
through the registry.
"""

from __future__ import annotations

import pytest

from iron_jarvis.capability_search import join as J
from iron_jarvis.capability_search.tool import answer
from iron_jarvis.tools import autoselect
from iron_jarvis.agents import runtime
from tests.test_capability_join_held_v1484 import _join, app  # noqa: F401 — the fixture

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]


def _found(platform, query):
    _text, data = answer(platform, query, 5)
    return list(data.get("matches") or [])


def test_put_back_version_1_brings_the_restore_and_the_list_of_versions(app):  # noqa: F811
    p = app.state.platform
    rows = _found(p, "put back version 1 of plan.md / restore an earlier document version / go back to the old version")
    tools = [r.get("tool") for r in rows if r.get("kind") == "tool"]
    assert "restore_document_version" in tools[:3], tools
    joined, state = _join(app, rows, turn="turn-34a-chat-1")
    assert "restore_document_version" in joined, joined
    # The list rides right after the writer and takes no place of its own.
    i = joined.index("restore_document_version")
    assert joined[i + 1] == "document_versions", joined
    # A writer a lookup found is never granted: it joins asking first.
    assert "restore_document_version" in state["ask_armed"], state["ask_armed"]
    assert "document_versions" in state["armed"], state["armed"]
    assert state["overrides"]["restore_document_version"] == "ask", state["overrides"]
    assert state["overrides"]["document_versions"] == "allow", state["overrides"]


def test_what_versions_are_there_brings_the_reader_alone(app):  # noqa: F811
    rows = _found(app.state.platform, "what versions of plan.md are there / list document versions / earlier versions")
    joined, _state = _join(app, rows, turn="turn-34a-chat-2")
    assert "document_versions" in joined, joined


def test_the_users_own_words_arm_the_restore_and_a_question_arms_nothing():
    pick = lambda t: autoselect.select_auto_tools(t, cap=99)  # noqa: E731
    for asked in ("put back version 1 of the report", "please restore version 2 of plan.md",
                  "go back to the earlier version of this document"):
        got = pick(asked)
        assert "restore_document_version" in got and "document_versions" in got, (asked, got)
    for not_asked in ("why did you restore version 1 of the report?",
                      "do not put back version 1 of the report",
                      "restore version 2 of the workflow", "restore the report"):
        assert "restore_document_version" not in pick(not_asked), not_asked


def test_the_restore_is_a_writer_everywhere_a_writer_is_gated():
    # Chat can bring both; the restore is gated where docx_edit is: the
    # imperative-position gate and the agent side's write tier (a read-only
    # REVIEWER never gains it off its task text).
    can = J.joinable()
    assert {"document_versions", "restore_document_version"} <= can
    assert "restore_document_version" in autoselect._CHANGE_TOOLS
    assert "restore_document_version" in runtime._WRITE_TIER
    assert "document_versions" not in runtime._WRITE_TIER
