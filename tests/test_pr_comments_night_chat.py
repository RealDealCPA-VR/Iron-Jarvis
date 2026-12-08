"""26-d (R4.34): "Answer review comments overnight" from CHAT.

The folder's switch is the same chat tool as its issues switch
(``night_issues_set`` with ``comments``, ``settings/records_build``): through
the Tonight switch's own checks (``routes/night_comments.set_switch``),
asking first on a card that names what it spends and that nothing is pushed,
with an Undo that puts back what the folder had and refuses over a newer
change. The Tonight list's tool names the folders where it is on. A fake
``gh`` on PATH; never the real GitHub.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import github_issues as GI
from iron_jarvis.harness import pr_comments_night as PN
from iron_jarvis.settings import records_build as RB
from tests.test_build_git_v1375 import git, make_repo, no_real_gh
from tests.test_chat_approvals_v1187 import _drive_stream
from tests.test_github_issue_queue import FakeGh
from tests.test_records_build_v14380 import _undo
from tests.test_records_projects_v14350 import _lanes
from tests.test_settings_chat_tools_v1321 import _body
from tests.test_settings_records_v1321 import _app, _card

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

REQUESTS = [
    "answer review comments overnight in D:\\code\\shop",
    "stop answering PR comments while I sleep in this repo",
    "turn on answering pull request comments at night for my shop folder",
    "work on the review comments overnight",
]
QUESTIONS = ["are review comments answered overnight in my shop folder?"]
NEAR_MISSES = [
    "I left review comments last night",
    "the comments section of the blog was busy overnight",
]


@pytest.fixture(scope="module")
def d(tmp_path_factory):
    app = create_app(str(tmp_path_factory.mktemp("comments-chat") / "home"))
    return SimpleNamespace(platform=app.state.platform)


def test_a_request_offers_the_switch_and_a_question_only_the_list(d):
    bad = []
    for text in REQUESTS:
        armed, ask = _lanes(d, text)
        if "night_issues_set" not in set(ask) | set(armed):
            bad.append(("request", text))
    for text in QUESTIONS:
        armed, ask = _lanes(d, text)
        seen = set(ask) | set(armed)
        if "night_issues_set" in seen or "night_task_list" not in seen:
            bad.append(("question", text, sorted(seen & {"night_issues_set", "night_task_list"})))
    for text in NEAR_MISSES:
        armed, ask = _lanes(d, text)
        if "night_issues_set" in set(ask) | set(armed):
            bad.append(("near miss", text))
    assert bad == []


def test_the_pattern_is_linear():
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(
        """
        from iron_jarvis.settings.records_build import build_tools_for
        N = 40_000
        for c in ("review comments" + " " * N + "x", "overnight " * 8000 + "x", "pr comments " * 8000,
                  "review " * 8000 + "comments", "overnight" + " x" * N + " review comments"):
            build_tools_for(c)
        print("ok")
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == "ok", out.stderr


@pytest.fixture()
def gh_repo(tmp_path, monkeypatch):
    no_real_gh(monkeypatch)
    gh = FakeGh(tmp_path / "fakegh")
    monkeypatch.setenv("IJ_FAKE_GH_STATE", str(gh.state))
    monkeypatch.setenv("PATH", str(gh.folder) + os.pathsep + os.environ["PATH"])
    B.forget_gh_state()
    GI.forget_logins()
    gh.set(login="vee")
    repo = make_repo(tmp_path / "shop")
    git("remote", "add", "origin", "https://github.com/acme/proj.git", cwd=repo)
    yield gh, repo
    B.forget_gh_state()
    GI.forget_logins()


async def _approve_seeing(app, asked: list[dict]):
    from tests.test_chat_approvals_v1187 import _asgi_post

    async def approve(data):
        asked.append(dict(data))
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    return approve


@pytest.mark.asyncio
async def test_on_from_chat_says_what_it_spends_and_undo_turns_it_off(tmp_path, gh_repo):
    gh, repo = gh_repo
    app = _app(tmp_path / "home", [("night_issues_set", {"folder": str(repo), "comments": True})])
    p = app.state.platform
    asked: list[dict] = []
    frames = await _drive_stream(app, _body(f"answer review comments overnight in {repo}"),
                                 await _approve_seeing(app, asked))
    assert [a["tool"] for a in asked] == ["night_issues_set"], "turning it on asks first"
    note = asked[0].get("cost_note") or ""
    assert "Answer review comments overnight in" in note and "Nothing is pushed or posted" in note, note
    assert "people with write access" in note and "wait for your tick" in note
    # 26-d review: the card's number is the one a session's runs are held to
    # in one night, all of them together (``PN.begin``).
    assert PN.MAX_PER_NIGHT == 20 and f"at most {PN.MAX_PER_NIGHT} a night per session" in note, note
    assert PN.get_switch(p.engine, str(repo)) is True
    assert GI.get_watch(p.engine, str(repo))["on"] is False, "the issues switch is not touched"
    card = _card(frames, PN.SWITCH_WORDS)
    assert card["old"].startswith("off") and card["new"].startswith("on")
    # The Tonight list's tool names the folder.
    listed = next(t for t in RB.build_record_tools(p) if t.name == "night_task_list")
    res = await listed.execute({}, None)
    assert "answered overnight" in res.output and str(repo) in res.output, res.output
    out = await _undo(app, card)
    assert "put back" in out["output"], out
    assert PN.get_switch(p.engine, str(repo)) is False
    assert gh.writes() == []


@pytest.mark.asyncio
async def test_undo_leaves_a_newer_change_and_says_when_it_is_already_back(tmp_path, gh_repo):
    _gh, repo = gh_repo
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    name = RB.COMMENTS_NAME + str(repo)
    PN.set_switch(p.engine, str(repo), False)
    # Already back as it was: nothing changes.
    said = await asyncio.to_thread(RB.restore_kind, p, "night_issues", name, {"comments": False},
                                   {"after": {"comments": True}})
    assert "already back" in said and PN.get_switch(p.engine, str(repo)) is False
    # A newer change: chat's change left it ON (it was on already), and the
    # user turned it OFF since — Undo leaves the user's change, in words.
    from iron_jarvis.settings import records as R

    with pytest.raises(R.RecordError) as refused:
        await asyncio.to_thread(RB.restore_kind, p, "night_issues", name, {"comments": True},
                                {"after": {"comments": True}})
    assert "changed again" in str(refused.value) and "Undo leaves it" in str(refused.value)
    assert PN.get_switch(p.engine, str(repo)) is False


@pytest.mark.asyncio
async def test_undo_never_overwrites_a_press_that_lands_after_its_read(tmp_path, gh_repo, monkeypatch):
    """26-d review: the switch is compared and written under one lock: a
    press that lands between Undo's read and its write is never overwritten
    (Undo says so instead of "put back")."""
    from iron_jarvis.settings import records as R

    _gh, repo = gh_repo
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    name = RB.COMMENTS_NAME + str(repo)
    # Chat's change turned it ON (it was off).
    PN.set_switch(p.engine, str(repo), True)
    real = RB.snap_night_issues

    def read_then_press(platform, folder):
        got = real(platform, folder)
        if folder == name:
            PN.set_switch(p.engine, str(repo), False)  # the user's own press, right after Undo's read
        return got

    monkeypatch.setattr(RB, "snap_night_issues", read_then_press)
    with pytest.raises(R.RecordError) as refused:
        await asyncio.to_thread(RB.restore_kind, p, "night_issues", name, {"comments": False},
                                {"after": {"comments": True}})
    assert "changed again" in str(refused.value), refused.value
    assert PN.get_switch(p.engine, str(repo)) is False
    with pytest.raises(PN.SwitchChanged):
        PN.set_switch(p.engine, str(repo), True, expect=True)
    assert PN.get_switch(p.engine, str(repo)) is False


@pytest.mark.asyncio
async def test_the_switch_refuses_in_words(tmp_path, gh_repo):
    _gh, repo = gh_repo
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    tool = next(t for t in RB.build_record_tools(p) if t.name == "night_issues_set")
    both = await tool.execute({"folder": str(repo), "comments": True, "on": True}, None)
    assert not both.ok and "one switch at a time" in both.error
    plain = make_repo(tmp_path / "plain")
    res = await tool.execute({"folder": str(plain), "comments": True}, None)
    assert not res.ok and res.error == PN.NO_GITHUB_REMOTE, res.error
    assert PN.get_switch(p.engine, str(plain)) is False
    res = await tool.execute({"comments": True}, SimpleNamespace(project_id=None))
    assert not res.ok and "will not guess" in res.error
