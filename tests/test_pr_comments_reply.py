"""26-b (R3.10): Push and reply — ONE press pushes the branch and posts each
reply, exactly as the card shows it; without that press nothing leaves the PC.

Real git (the session's branch, a pull request whose remote says github.com
while every push lands in a local BARE repository), the real app and routes,
real build turns with a scripted model, and a FAKE ``gh`` on PATH that keeps
each reply's words byte for byte from stdin. The real GitHub is never called.

Pinned:

* four comments become four commits after one Answer these, and four posted
  replies after exactly ONE Push and reply; before that press: zero writes
  to GitHub and the remote's branch unchanged;
* what is posted is byte for byte the card's text (edited, with characters
  a batch file would read as syntax, with the model's reason left ticked or
  not), the words on stdin and never in an argument; a reply to a reply goes
  to its thread's first comment;
* no press, no post — proven through the route that would refuse: a
  comment not answered yet, a closed pull request (``push_refusal``), a
  commit no longer on the branch, an empty reply, a run still working each
  refuse with nothing pushed and nothing posted;
* a reply GitHub did not take after the push is named, kept, and never
  tried again without another press;
* a batch-file ``gh`` is still refused an argument cmd.exe would read as
  syntax (``branches._gh_batch_unsafe``), while a reply's words reach it
  safely on stdin.
"""

from __future__ import annotations

import asyncio
import os
import shutil

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import ci_watch as W
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import pr_comments as PC
from tests.pr_comments_fakes import PR_URL, AnswerModel, install, line_comment, pr_world, review
from tests.test_build_git_v1375 import git, no_real_gh
from tests.test_build_sessions_v1367 import asgi, messages_of

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

#: Every character cmd.exe reads as syntax, quotes, a new line and a
#: character outside ASCII: posted exactly, through stdin.
UNSAFE = 'Thanks! 100% "done" ^ & | < > — ok\r\nsecond line'


@pytest.fixture(autouse=True)
def _no_real_gh(monkeypatch):
    no_real_gh(monkeypatch)
    W._ANSWER_RUNS.clear()
    W._SAYING.clear()
    yield
    W._ANSWER_RUNS.clear()
    W._SAYING.clear()
    B.forget_gh_state()


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


def _wire(app, model: AnswerModel) -> AnswerModel:
    app.state.platform.router.stream = model.stream
    app.state.platform.router.complete = model.complete
    return model


def _store(app, sid: str, items: list[dict]) -> list[str]:
    rows, _cut = PC.rows_from(sid, PR_URL, items)
    PC.store(app.state.platform.engine, sid, PR_URL, rows)
    return [r["id"] for r in sorted(rows, key=lambda r: (r["github_created_at"], r["id"]))]


async def _answer_all(app, sid: str, ids: list[str]) -> None:
    status, got = await asgi(app, "POST", f"/build/sessions/{sid}/pr-comments/answer", {"ids": ids})
    assert status == 200, got
    run = W._ANSWER_RUNS.get(sid)
    assert run is not None and run.task is not None
    await asyncio.wait_for(asyncio.shield(run.task), 180.0)
    # The closing line is written in a background task (_say_when_free in
    # W._SETTLING) and answering_run stays True (W._SAYING) until that task
    # completes and its done callback runs. Wait for it so callers checking
    # view["_"]["answering_run"] do not race the background writer.
    pending = [t for t in list(W._SETTLING) if not t.done()]
    if pending:
        await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 30.0)
    for _ in range(100):
        if not W.answer_closing(sid):
            break
        await asyncio.sleep(0.01)


def _remote(w: dict) -> str:
    return git("--git-dir", str(w["bare"]), "rev-parse", f"refs/heads/{w['branch']}", cwd=w["bare"])


def _local(w: dict) -> str:
    return git("rev-parse", f"refs/heads/{w['branch']}", cwd=w["wt"])


async def _view(app, sid: str) -> dict:
    status, view = await asgi(app, "GET", f"/build/sessions/{sid}/pr-comments")
    assert status == 200, view
    return {c["id"]: c for c in view["comments"]} | {"_": view}


async def _send(app, sid: str, replies: list[dict]) -> tuple[int, dict]:
    return await asgi(app, "POST", f"/build/sessions/{sid}/pr-comments/send", {"replies": replies})


async def test_four_comments_four_commits_four_replies_after_exactly_one_press(app, tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch)
    w = await pr_world(app, tmp_path, fake)
    sid = w["sid"]
    ids = _store(app, sid, [
        {**line_comment(101, path="app.py", body="x should be 3."), "_kind": "line"},
        # A reply in 101's thread: GitHub keeps no reply to a reply, so its
        # answer goes to the thread's first comment.
        {**line_comment(102, path="app.py", body="And name it well.", created="2026-11-20T10:01:00Z",
                        in_reply_to_id=101), "_kind": "line"},
        {**line_comment(103, path="util.py", body="Add a helper.", created="2026-11-20T10:02:00Z"), "_kind": "line"},
        {**review(104, body="Please add a test.", submitted="2026-11-20T10:03:00Z"), "_kind": "review"},
    ])
    _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"app.py": "value = 3\n"},
                            3: {"util.py": "def helper():\n    return 1\n"}, 4: {"test_app.py": "def test(): pass\n"}}))
    await _answer_all(app, sid, ids)

    commits = git("rev-list", f"{w['base']}..refs/heads/{w['branch']}", cwd=w["wt"]).split()
    assert len(commits) == 4, commits
    # Before the press: NOTHING left the PC.
    assert _remote(w) == w["base"], "the run pushed"
    assert fake.writes() == [] and fake.posted() == []

    view = await _view(app, sid)
    assert view["_"]["answering_run"] is False and view["_"]["branch"] == w["branch"]
    drafts = {cid: view[cid]["reply_draft"] for cid in ids}
    assert all(t.startswith("Changed in ") for t in drafts.values()), drafts
    # The card's text: the draft, one edited by the user, one with the
    # model's reason left ticked (marked as the model's on the card).
    card = {
        ids[0]: drafts[ids[0]],
        # Spaces before and a new line after are the card's too: never trimmed.
        ids[1]: "  " + UNSAFE + "\n",
        ids[2]: drafts[ids[2]] + "\n\n" + view[ids[2]]["reason"],
        ids[3]: drafts[ids[3]],
    }
    status, got = await _send(app, sid, [{"id": cid, "body": card[cid]} for cid in ids])
    assert status == 200, got
    assert got["pushed"] is True and got["failed"] == [] and got["posted"] == ids

    # The branch is on the remote; four replies, each exactly the card's.
    assert _remote(w) == _local(w)
    posted = fake.posted()
    assert [p["body"] for p in posted] == [card[cid] for cid in ids], "a posted reply differs from the card"
    assert [p["route"] for p in posted] == [
        "repos/acme/proj/pulls/7/comments/101/replies",
        "repos/acme/proj/pulls/7/comments/101/replies",
        "repos/acme/proj/pulls/7/comments/103/replies",
        "repos/acme/proj/issues/7/comments",
    ]
    for p in posted:  # the words never ride an argument
        assert all(UNSAFE not in a and "Changed in" not in a for a in p["argv"]), p["argv"]
        assert p["argv"][-2:] == ["-F", "body=@-"]
    rows = {r["id"]: r for r in PC.get_rows(app.state.platform.engine, sid, ids)}
    assert all(rows[cid]["reply_sent"] == card[cid] and rows[cid]["reply_posted_at"] for cid in ids)
    # Sent once: the same press again posts nothing more.
    status, got = await _send(app, sid, [{"id": ids[0], "body": card[ids[0]]}])
    assert status == 409 and got["detail"] == PC.NOT_READY
    assert len(fake.posted()) == 4


async def test_no_press_no_post_through_the_route_that_would_refuse(app, tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch)
    w = await pr_world(app, tmp_path, fake)
    sid = w["sid"]
    ids = _store(app, sid, [
        {**line_comment(201, path="app.py", body="x should be 3."), "_kind": "line"},
        {**line_comment(202, path="util.py", body="Later.", created="2026-11-20T10:01:00Z"), "_kind": "line"},
    ])
    _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}}))
    await _answer_all(app, sid, ids[:1])
    answered, waiting = ids
    draft = PC.get_rows(app.state.platform.engine, sid, [answered])[0]["reply_draft"]
    route_calls = len(fake.calls())

    def untouched() -> None:
        assert _remote(w) == w["base"], "something was pushed"
        assert fake.writes() == [] and fake.posted() == [], "something was posted"

    # A comment not answered yet has no reply to send.
    status, got = await _send(app, sid, [{"id": answered, "body": draft}, {"id": waiting, "body": "Done."}])
    assert status == 409 and got["detail"] == PC.NOT_READY
    # Nothing ticked, an empty reply, one too long.
    for replies, want in (([], PC.NOTHING_TO_SEND), ([{"id": answered, "body": "  \n"}], PC.EMPTY_REPLY),
                          ([{"id": answered, "body": "x" * (PC.REPLY_CHARS + 1)}], PC.LONG_REPLY)):
        status, got = await _send(app, sid, replies)
        assert status == 400 and got["detail"] == want, (replies, got)
    # Not this session's comment.
    status, got = await _send(app, sid, [{"id": "other:c201", "body": draft}])
    assert status == 404
    assert len(fake.calls()) == route_calls, "a refusal before the gate still called gh"
    untouched()
    # The pull request is closed: push_refusal says no, so nothing is pushed
    # and nothing is posted.
    fake.set(pr_state="CLOSED")
    status, got = await _send(app, sid, [{"id": answered, "body": draft}])
    assert status == 409 and "not open" in got["detail"], got
    untouched()
    fake.set(pr_state="OPEN")
    # The commit a reply names left the branch (the user reset it).
    git("reset", "-q", "--hard", w["base"], cwd=w["wt"])
    status, got = await _send(app, sid, [{"id": answered, "body": draft}])
    assert status == 409 and "not on this session's branch" in got["detail"], got
    untouched()
    # An Answer these run still working refuses too.
    W._ANSWER_RUNS[sid] = W.AnswerRun(ids=[waiting])
    try:
        status, got = await _send(app, sid, [{"id": answered, "body": draft}])
    finally:
        W._ANSWER_RUNS.pop(sid, None)
    assert status == 409 and got["detail"] == PC.STILL_ANSWERING
    untouched()
    row = PC.get_rows(app.state.platform.engine, sid, [answered])[0]
    assert not row["reply_posted_at"] and row["reply_sent"] == ""


async def test_a_reply_github_did_not_take_is_named_and_never_retried_by_itself(app, tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch)
    w = await pr_world(app, tmp_path, fake)
    sid = w["sid"]
    ids = _store(app, sid, [
        {**line_comment(301, path="app.py", body="x should be 3."), "_kind": "line"},
        {**line_comment(302, path="util.py", body="Add a helper.", created="2026-11-20T10:01:00Z"), "_kind": "line"},
    ])
    _wire(app, AnswerModel({1: {"app.py": "x = 3\n"}, 2: {"util.py": "y = 1\n"}}))
    await _answer_all(app, sid, ids)
    fake.set(fail_post=["repos/acme/proj/pulls/7/comments/301/replies"])
    view = await _view(app, sid)
    replies = [{"id": cid, "body": view[cid]["reply_draft"]} for cid in ids]
    status, got = await _send(app, sid, replies)
    assert status == 200, got
    assert got["pushed"] is True and got["posted"] == [ids[1]]
    assert [f["id"] for f in got["failed"]] == [ids[0]] and "GitHub did not take" in got["failed"][0]["words"]
    assert _remote(w) == _local(w)
    tried = [p for p in fake.posted() if p["route"].endswith("/301/replies")]
    assert len(tried) == 1, "a failed reply was tried again by itself"
    view = await _view(app, sid)
    assert view[ids[0]]["reply_error"] and not view[ids[0]]["reply_posted_at"]
    assert view[ids[1]]["reply_posted_at"] and view[ids[1]]["reply_sent"] == replies[1]["body"]
    # Only the user's next press tries it again — and only that one.
    fake.set(fail_post=[])
    status, got = await _send(app, sid, [replies[0]])
    assert status == 200 and got["posted"] == [ids[0]] and got["failed"] == []
    assert len([p for p in fake.posted() if p["route"].endswith("/301/replies")]) == 2
    assert len([p for p in fake.posted() if p["route"].endswith("/302/replies")]) == 1


def test_a_batch_file_gh_refuses_an_unsafe_argument_and_takes_words_on_stdin(tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch)
    exe = B.gh_path()
    assert exe
    if os.name == "nt":
        assert exe.lower().endswith(".cmd"), exe
        with pytest.raises(B.GitRefused) as hit:
            B._gh(["api", "-X", "POST", "repos/acme/proj/issues/7/comments", "-f", f"body={UNSAFE}"], tmp_path)
        assert str(hit.value) == B.GH_BATCH_UNSAFE
        assert fake.posted() == [], "an unsafe argument reached the batch file"
    got = B._gh(["api", "-X", "POST", "repos/acme/proj/issues/7/comments", "-F", "body=@-"], tmp_path,
                input=UNSAFE.encode("utf-8"))
    assert got.ok, got
    assert [p["body"] for p in fake.posted()] == [UNSAFE]
    # The reply's place is checked to digits: nothing a comment says reaches
    # the path.
    ref = PC.pr_ref(PR_URL)
    assert PC.reply_path({"kind": "line", "github_id": "12", "in_reply_to": ""}, ref).endswith("/comments/12/replies")
    assert PC.reply_path({"kind": "line", "github_id": "12&x", "in_reply_to": ""}, ref) == ""
    assert PC.reply_path({"kind": "line", "github_id": "", "in_reply_to": ""}, ref) == ""


async def test_nothing_is_pushed_or_posted_by_answer_these_alone(app, tmp_path, monkeypatch):
    """The run's own record: its closing line says nothing was pushed, and it
    reaches no gh at all — the push and the replies have exactly one door."""
    fake = install(tmp_path, monkeypatch)
    w = await pr_world(app, tmp_path, fake)
    sid = w["sid"]
    ids = _store(app, sid, [{**line_comment(401, path="app.py"), "_kind": "line"}])
    _wire(app, AnswerModel({1: {"app.py": "x = 4\n"}}))
    await _answer_all(app, sid, ids)
    for _ in range(200):
        if any((m.get("prComments") or {}).get("answered") for m in messages_of(app, sid)):
            break
        await asyncio.sleep(0.05)
    closing = [m for m in messages_of(app, sid) if (m.get("prComments") or {}).get("answered")]
    assert closing and "not pushed" in closing[-1]["content"] and "Push and reply" in closing[-1]["content"]
    assert fake.calls() == [] and _remote(w) == w["base"]
