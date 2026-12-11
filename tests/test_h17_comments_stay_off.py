"""H-17 (pins 26-d's stored default): "Answer review comments overnight"
stays OFF until the user turns it on, also for a folder whose watch record was
made by the OTHER switch ("Queue issues labelled jarvis").

26-d's record (``github_issues.GithubWatchRecord.answer_comments``) defaults
to False, and the issues switch makes the record when it is turned on first.
With that default flipped to True, 70 tests stayed green: none made the
record the way a user does and looked at the comments switch. This test does,
through the real routes, a real git repository whose remote SAYS github.com
and a FAKE ``gh`` (26-c's harness): nothing reaches GitHub.
"""

from __future__ import annotations

from iron_jarvis.harness import github_issues as GI
from iron_jarvis.harness import pr_comments_night as PN
from tests.test_build_sessions_v1367 import asgi, asgi_get
from tests.test_github_issue_queue import _switch, _watch, pytestmark, world  # noqa: F401


async def test_turning_on_queue_issues_leaves_answer_review_comments_off(world):
    app, gh, repo, _clock = world
    engine = app.state.platform.engine
    got = (await _switch(app, repo))["folder"]  # the user turns on "Queue issues labelled jarvis"
    assert got["on"] is True and got["comments"] is False, got
    assert _watch(app, repo).answer_comments is False
    # Every reader of the switch says off: Tonight's list, the night pass's
    # list of folders, the chat tool's read.
    status, listing = await asgi_get(app, "/build/night")
    assert status == 200
    (folder,) = listing["issues"]["folders"]
    assert folder["on"] is True and folder["comments"] is False, folder
    assert PN.switched_on(engine) == {}
    assert PN.get_switch(engine, str(repo)) is False
    # Turned off and on again: still off.
    await _switch(app, repo, on=False)
    await _switch(app, repo, on=True)
    assert GI.get_watch(engine, str(repo))["comments"] is False
    # Only the user's own press turns it on.
    status, view = await asgi(app, "POST", "/build/night/comments", {"folder": str(repo), "on": True})
    assert status == 200, view
    assert GI.get_watch(engine, str(repo))["comments"] is True
    assert len(PN.switched_on(engine)) == 1
    assert gh.writes() == [], "nothing was written to GitHub"
