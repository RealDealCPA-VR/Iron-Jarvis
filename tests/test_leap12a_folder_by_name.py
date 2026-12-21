"""12-a (build-out plan R2.5): coding work from the phone starts only in a
folder the user has USED in Iron Jarvis — a coding session's folder (by its
display name or its own name, ignoring case), a project's root, an earlier
night task's folder. Anything else is refused in words that name the user's
folders; a typed path counts only when it is one of them; two folders of one
name always ask which (a numbered pick), and the pick leads to the card.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.comm.prompts import CODE_FOLDER_KIND, CODE_START_KIND
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Project
from iron_jarvis.harness import night as N
from iron_jarvis.harness import phone_code as PC
from tests._fakes.phone_code import ME, prompts, rig, tasks, text, used_repo
from tests._fakes.phone_files import run

pytestmark = pytest.mark.usefixtures("no_network")


def _who(platform, poll) -> PC.Asking:
    tid = poll.thread_store.resolve("tg", str(ME), "Val").id
    return PC.Asking(channel="tg", sender_id=str(ME), thread_id=tid, reply_to=str(ME),
                     store=poll.prompt_store)


def test_a_used_folder_is_found_by_its_display_name_or_its_own_name(platform, tmp_path):
    repo = used_repo(platform, tmp_path / "code" / "site-2026", name="Website")
    engine = platform.engine
    for said in ("website", "WEBSITE", "the website folder", "my Website repo", "site-2026", "“website”"):
        found = PC.find_folder(engine, said)
        assert [f["path"] for f in found] == [str(repo)], said
    assert found[0]["name"] == "Website"


def test_an_unused_folder_is_refused_in_words_naming_the_users_folders(platform, tmp_path):
    used_repo(platform, tmp_path / "code" / "website")
    used_repo(platform, tmp_path / "code" / "shop")
    elsewhere = tmp_path / "never" / "blog"
    elsewhere.mkdir(parents=True)
    engine = platform.engine
    assert PC.find_folder(engine, "blog") == []
    words = PC.none_words(engine)
    assert words.startswith("I only start coding work in folders you have used in Iron Jarvis. Yours: ")
    assert "website" in words and "shop" in words and "blog" not in words


def test_a_typed_path_counts_only_when_it_is_a_used_folder(platform, tmp_path):
    repo = used_repo(platform, tmp_path / "code" / "website")
    stranger = tmp_path / "secret" / "vault"
    stranger.mkdir(parents=True)
    engine = platform.engine
    assert [f["path"] for f in PC.find_folder(engine, str(repo))] == [str(repo)]
    assert PC.find_folder(engine, str(stranger)) == []
    assert PC.find_folder(engine, r"\\server\share\website") == []  # never resolved


def test_a_typed_network_path_is_never_matched_even_when_it_is_a_used_folder(platform):
    # A project whose root is a network share: typing that path finds nothing
    # (a network spelling is never resolved nor matched).
    share = r"\\server\share\site"
    with session_scope(platform.engine) as db:
        db.add(Project(name="Shared site", root=share))
        db.commit()
    assert [f["path"] for f in PC.used_folders(platform.engine)] == [share]
    assert PC.find_folder(platform.engine, share) == []


def test_a_request_longer_than_the_phone_can_start_is_refused_and_asks_nothing(platform, tmp_path):
    used_repo(platform, tmp_path / "code" / "website")
    used_repo(platform, tmp_path / "code" / "shop")
    used_repo(platform, tmp_path / "clients" / "shop")
    poll, _fake = rig(platform)
    who = _who(platform, poll)
    too_long = "x" * (PC.MAX_PHONE_WORDS + 1)
    for folder in ("website", "shop"):  # one folder: the card; two of one name: the pick
        card = asyncio.run(PC.from_words(platform, who, folder, too_long))
        assert not card.ok and card.words == PC.TOO_LONG, folder
    assert prompts(platform) == []
    assert asyncio.run(PC.from_words(platform, who, "website", "x" * PC.MAX_PHONE_WORDS)).ok


def test_project_roots_and_earlier_night_tasks_count_and_an_archived_project_does_not(platform, tmp_path):
    root = tmp_path / "clients" / "acme"
    root.mkdir(parents=True)
    old = tmp_path / "old" / "legacy"
    old.mkdir(parents=True)
    night_folder = tmp_path / "jobs" / "api"
    night_folder.mkdir(parents=True)
    with session_scope(platform.engine) as db:
        db.add(Project(name="Acme Books", root=str(root)))
        db.add(Project(name="Legacy", root=str(old), status="archived"))
        db.commit()
    N.add_task(platform.engine, folder=str(night_folder), words="tidy")
    engine = platform.engine
    assert [f["path"] for f in PC.find_folder(engine, "acme books")] == [str(root)]
    assert [f["path"] for f in PC.find_folder(engine, "api")] == [str(night_folder)]
    assert PC.find_folder(engine, "legacy") == []


def test_no_folders_at_all_says_where_to_start(platform):
    assert PC.none_words(platform.engine) == PC.NO_FOLDERS


def test_two_folders_of_one_name_always_ask_which_and_the_pick_gets_the_card(platform, tmp_path):
    a = used_repo(platform, tmp_path / "code" / "website")
    b = used_repo(platform, tmp_path / "clients" / "website")
    poll, fake = rig(platform)
    fake.updates = [text(1, "/code website: fix the broken contact form")]
    res = run(poll)
    assert res[0]["status"] == "code_card" and res[0]["kind"] == CODE_FOLDER_KIND
    pick = fake.texts[-1]
    assert "More than one folder is called website. Which one?" in pick
    # Newest use first; each named by the last two parts of its path.
    assert "1. website (clients/website)" in pick and "2. website (code/website)" in pick
    assert "Reply with its number." in pick
    assert prompts(platform, CODE_START_KIND) == []  # no card yet
    # "1" picks clients/website; its card names that folder.
    fake.updates = [text(2, "1")]
    res = run(poll)
    assert res[0]["status"] == "code_card" and res[0]["kind"] == CODE_START_KIND
    card = fake.texts[-1]
    assert card.startswith("Iron Jarvis: Start coding work in website (clients/website) now?"), card
    ref = PC.read_ref(prompts(platform, CODE_START_KIND)[0])
    assert ref["path"] == str(b) and ref["path"] != str(a)
    assert ref["words"] == "fix the broken contact form"
    assert tasks(platform) == []  # still nothing started


def test_the_chat_tool_finds_folders_the_same_way(platform, tmp_path):
    used_repo(platform, tmp_path / "code" / "website")
    poll, _fake = rig(platform)
    who = _who(platform, poll)

    async def go(folder):
        return await PC.from_words(platform, who, folder, "fix the broken contact form")

    refused = asyncio.run(go("blog"))
    assert not refused.ok and "Yours: website" in refused.words
    card = asyncio.run(go("the website folder"))
    assert card.ok and card.kind == CODE_START_KIND


def test_build_code_hosted_session_folders_appear_in_used_folders_newest_first(platform, tmp_path):
    """P0-7: folders opened in Build › Code (HostedSessionRecord) appear in
    used_folders() immediately — resolving branch worktrees to their picked
    checkout, deduplicating, skipping folderless/council sessions, and
    preserving recency ordering alongside Chat › Code sessions."""
    import json
    from datetime import datetime, timedelta, timezone

    from iron_jarvis.hosted.models import HostedSessionRecord

    chat_folder = used_repo(platform, tmp_path / "code" / "older-chat")
    hosted_direct = tmp_path / "code" / "build-direct"
    hosted_direct.mkdir(parents=True)
    hosted_checkout = tmp_path / "code" / "build-branched"
    hosted_checkout.mkdir(parents=True)
    hosted_worktree = tmp_path / "worktrees" / "build-branched-wt"
    hosted_worktree.mkdir(parents=True)
    scratch = tmp_path / "uploads" / "scratch-nofolder"
    scratch.mkdir(parents=True)
    council_copy = tmp_path / "council" / "attempt-1"
    council_copy.mkdir(parents=True)

    now = datetime.now(timezone.utc)
    with session_scope(platform.engine) as db:
        db.add(HostedSessionRecord(
            harness="claude-code",
            folder=str(hosted_direct),
            updated_at=now + timedelta(minutes=2),
        ))
        db.add(HostedSessionRecord(
            harness="codex",
            folder=str(hosted_worktree),
            git_json=json.dumps({
                "branch": "ij/feat-1",
                "base": "main",
                "repo": str(hosted_checkout),
                "worktree": str(hosted_worktree),
                "checkout": str(hosted_checkout),
            }),
            updated_at=now + timedelta(minutes=5),
        ))
        # Duplicate of hosted_direct with older timestamp: must not duplicate.
        db.add(HostedSessionRecord(
            harness="claude-code",
            folder=str(hosted_direct),
            updated_at=now - timedelta(hours=1),
        ))
        # Folderless and council attempt sessions must be skipped.
        db.add(HostedSessionRecord(
            harness="claude-code",
            folder=str(scratch),
            no_folder=True,
            updated_at=now + timedelta(minutes=10),
        ))
        db.add(HostedSessionRecord(
            harness="codex",
            folder=str(council_copy),
            council_of="thread1:turn1",
            updated_at=now + timedelta(minutes=11),
        ))
        db.commit()

    folders = PC.used_folders(platform.engine)
    paths = [f["path"] for f in folders]
    assert paths == [str(hosted_checkout), str(hosted_direct), str(chat_folder)]
    assert str(hosted_worktree) not in paths
    assert str(scratch) not in paths
    assert str(council_copy) not in paths
    assert [f["path"] for f in PC.find_folder(platform.engine, "build-direct")] == [str(hosted_direct)]
    assert [f["path"] for f in PC.find_folder(platform.engine, "build-branched")] == [str(hosted_checkout)]
