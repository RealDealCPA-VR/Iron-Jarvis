"""H-11 (fixes 41-d and H-10): the Send card of a coding session names what
travels, and what travels is what it names.

The owner, 2026-12-07: "Yes, name them". Both cards name the uncommitted
changes: the page's card (``GET /peers/{name}/hand-over``, on this PC only:
the phone's door refuses every ``/peers`` path) and the chat's ask card,
whose words only count them (they reach the model, the ledger and a phone)
while its names are read by the card's id from ``GET /peers/asks/{id}/names``.

Through the REAL code and REAL git on scratch repositories (41-c's
two-computer harness where a desk is needed):

  N1 the card's names ARE the patch's files, read from the same pack; the
     desk ends with exactly those files changed, new and deleted;
  N2 what "git status" shows and what travels: a new file git status hides
     (``status.showUntrackedFiles=no``) is named and travels; a file whose
     only change is its line endings (``core.autocrlf``) is listed by git
     status and neither named nor sent; a submodule's changes stay here,
     by name; a file's executable mark (``core.fileMode``);
  N3 a filter whose clean step fails is refused by name before anything
     leaves, read from git's exit status in any language;
  N4 no ``GIT_...`` variable of this PC's environment changes what travels;
  N5 Send refuses a session that changed after its card was read;
  N6 the chat's card names no file in its words; its names are on this
     PC's screen only;
  N7 the chat card's "no uncommitted changes"; a worktree session's index;
  N8 a Send refused in chat counts its files (the page's card names them),
     and a chat card that named nothing never sends (review round 4);
  N9 an H-11 check never takes the place of a refusal said before H-11:
     the other computer's five, the size caps, H-10's (review round 5).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.agents import hand_over as HO
from iron_jarvis.agents import hand_over_code as HC
from iron_jarvis.harness import sessions as S
from tests.test_next_leaps_41c_hand_over import (  # noqa: F401 — fixtures
    A_HOST,
    B_HOST,
    _client,
    _fresh,
    _hand_overs_sent,
    _pair,
    _settled,
    _two,
    lan,
)
from tests.test_next_leaps_41d_hand_over_code import _DeskModel, _build_threads, _g, _repo, _session

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _patch_list(repo: Path, patch: Path) -> list[tuple[str, str]]:
    """The test's OWN reading of a patch's files, independent of
    ``hand_over_code``: the paths from ``git apply --numstat -z``, new and
    deleted from ``git apply --summary``."""
    if not patch.read_bytes():
        return []
    fields = _g(repo, "apply", "--numstat", "-z", str(patch)).split("\0")
    paths = [f.split("\t", 2)[2] for f in fields if f.count("\t") == 2 and f.split("\t", 2)[2]]
    how: dict[str, str] = {}
    for line in _g(repo, "apply", "--summary", str(patch)).splitlines():
        words = line.strip().split(" ", 3)
        if len(words) == 4 and words[0] in ("create", "delete") and words[1] == "mode":
            how[words[3]] = "new" if words[0] == "create" else "deleted"
    return [(p, how.get(p, "")) for p in paths]


def _card_list(view: dict[str, Any]) -> list[tuple[str, str]]:
    return [(f["path"], f["how"]) for f in view["code"]["files"]]


def _more_repo(tmp_path: Path) -> Path:
    """41-d's scratch repository plus a moved file and a new file in a
    folder whose name has a space and letters outside ASCII."""
    repo = _repo(tmp_path)
    (repo / "moved.txt").write_text("this file moves\n" * 4, encoding="utf-8", newline="\n")
    _g(repo, "add", "moved.txt")
    # Only that file: the user's staged change stays staged.
    _g(repo, "commit", "-q", "-m", "A file that moves", "--", "moved.txt")
    (repo / "moved.txt").rename(repo / "there.txt")
    (repo / "Noël plans").mkdir()
    (repo / "Noël plans" / "menu ü.md").write_text("soup\n", encoding="utf-8", newline="\n")
    return repo


# --------------------------------------------------------------------------- #
# N1 — the names are the patch's files
# --------------------------------------------------------------------------- #


def test_the_cards_names_are_the_files_of_the_patch_read_from_the_same_pack(tmp_path):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "laptop"))
    repo = _more_repo(tmp_path)
    tid = _session(app, repo)
    pkg = HO.build_package(app.state.platform.engine, tid, app.state.platform.config.home)
    try:
        assert pkg.refusal == "", pkg.refusal
        view = pkg.view()
        patch = Path(next(f.path for f in pkg.files if f.name == HC.PATCH_NAME))
        # The card's list and the patch it was read from, file for file and
        # in order: the same pack, the same moment.
        assert _card_list(view) == _patch_list(repo, patch)
        assert view["code"]["changes"] == len(view["code"]["files"]) == 7
        assert sorted(_card_list(view)) == [
            ("NOTES.md", "new"), ("Noël plans/menu ü.md", "new"), ("index.html", ""), ("moved.txt", "deleted"),
            ("old.txt", "deleted"), ("staged.txt", ""), ("there.txt", "new"),
        ]
        assert view["code"]["more"] == 0 and view["code"]["submodule_note"] == ""
        assert len(view["code"]["seen"]) == 32
        # The names never go on the wire: the code facts that travel hold none.
        assert not {"files", "more", "seen", "submodules", "submodule_note"} & set(pkg.code), pkg.code
        said = json.dumps(pkg.code, ensure_ascii=False)
        assert "there.txt" not in said and "menu ü.md" not in said, said
    finally:
        HO._drop_scratch(pkg)


def _marked_changes(repo: Path) -> None:
    """tool.sh committed as not executable, then marked executable, and
    fresh.sh new and executable: each staged with its mark (where Windows,
    which keeps no mark in its folders, holds one), and marked in the folder
    too where the folder keeps one."""
    (repo / "tool.sh").write_text("#!/bin/sh\necho tool\n", encoding="utf-8", newline="\n")
    _g(repo, "add", "tool.sh")
    _g(repo, "commit", "-q", "-m", "A script", "--", "tool.sh")
    (repo / "fresh.sh").write_text("#!/bin/sh\necho fresh\n", encoding="utf-8", newline="\n")
    _g(repo, "add", "fresh.sh")
    _g(repo, "update-index", "--chmod=+x", "tool.sh", "fresh.sh")
    if os.name != "nt":
        for name in ("tool.sh", "fresh.sh"):
            (repo / name).chmod((repo / name).stat().st_mode | stat.S_IXUSR)


def _committed_modes(work: Path, *names: str) -> dict[str, str]:
    """Each file's mode in a commit made in ``work`` of everything there
    (``add -A``): what the desk's own later commits carry."""
    _g(work, "add", "-A")
    _g(work, "commit", "-q", "-m", "Carried on")
    out = _g(work, "ls-tree", "-z", "HEAD", "--", *names)
    return {e.split("\t", 1)[1]: e.split(" ", 1)[0] for e in out.split("\0") if "\t" in e}


async def test_the_desk_ends_with_exactly_the_files_the_card_named(tmp_path, lan):
    """H-11 review: with a change of a file's executable mark and a new
    executable file among them. On a desk whose folders keep no mark
    (Windows), ``git apply`` put neither mark in place and git status there
    showed no change to tool.sh; the desk's commits then carried neither."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _more_repo(tmp_path)
    _marked_changes(repo)
    tid = _session(a, repo)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        assert view["refusal"] == "", view
        named = _card_list(view)
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid, "seen": view["code"]["seen"]})
        assert r.status_code == 200, r.text
        (sent,) = _hand_overs_sent(net)
        assert "files" not in sent["code"] and "seen" not in sent["code"], sent["code"]
        await _settled(b)
        (dsess,) = _build_threads(b)
        work = Path(S.folder_of(dsess))
        status = _g(work, "status", "--porcelain", "-z", "-uall").split("\0")
        arrived = {}
        for entry in filter(None, status):
            code, path = entry[:2], entry[3:]
            # " A": a new file marked to be added, which is where a desk whose
            # folders keep no executable mark keeps a new file's.
            arrived[path] = "new" if code in ("??", " A") else "deleted" if code == " D" else ""
        assert ("tool.sh", "") in named and ("fresh.sh", "new") in named, named
        assert arrived == dict(named), (arrived, named)
        assert _committed_modes(work, "tool.sh", "fresh.sh") == {"tool.sh": "100755", "fresh.sh": "100755"}


# --------------------------------------------------------------------------- #
# N2 — what git status shows, and what travels
# --------------------------------------------------------------------------- #


def test_a_new_file_git_status_hides_is_named_and_travels(tmp_path):
    repo = _repo(tmp_path)
    _g(repo, "config", "status.showUntrackedFiles", "no")
    assert "NOTES.md" not in _g(repo, "status", "--porcelain"), "git status hides it"
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert ("NOTES.md", HC.NEW) in got.files, got.files
    assert _patch_list(repo, Path(got.patch)) == got.files
    assert b"Remember to bring envelopes." in Path(got.patch).read_bytes()


def test_a_file_whose_only_change_is_its_line_endings_is_listed_by_git_status_but_never_named_or_sent(tmp_path):
    repo = tmp_path / "crlf"
    repo.mkdir()
    _g(repo, "init", "-q", "-b", "main")
    (repo / "notes.txt").write_bytes(b"one\ntwo\n")
    (repo / "edited.txt").write_bytes(b"first\n")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "-m", "LF files")
    _g(repo, "config", "core.autocrlf", "true")
    # The same words with Windows line endings: git would store it unchanged.
    (repo / "notes.txt").write_bytes(b"one\r\ntwo\r\n")
    (repo / "edited.txt").write_bytes(b"first\r\nsecond\r\n")
    assert " M notes.txt" in _g(repo, "status", "--porcelain"), "git status lists it"
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert got.files == [("edited.txt", "")], got.files
    assert b"notes.txt" not in Path(got.patch).read_bytes()


def test_the_users_own_whitespace_check_never_refuses_a_session_or_hides_a_name(tmp_path):
    """H-11 review: git reads the user's ``apply.whitespace`` (the
    repository's config or their own ``~/.gitconfig``) even when it only
    lists a patch's files, and with ``error`` it stops at a line that ends in
    spaces. The card's names are read with ``--whitespace=nowarn``, as the
    check that the patch applies and the desk's own apply are: such a session
    packs, is named, and its spaces travel as they are."""
    repo = tmp_path / "spaces"
    repo.mkdir()
    _g(repo, "init", "-q", "-b", "main")
    (repo / "notes.txt").write_bytes(b"one\n")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "-m", "notes")
    _g(repo, "config", "apply.whitespace", "error")
    (repo / "notes.txt").write_bytes(b"one\ntwo   \n")
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert got.files == [("notes.txt", "")] and got.changes == 1, got.files
    assert b"+two   \n" in Path(got.patch).read_bytes()


def _submodule_repo(tmp_path: Path) -> Path:
    inner = tmp_path / "inner"
    inner.mkdir()
    _g(inner, "init", "-q", "-b", "main")
    (inner / "lib.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    _g(inner, "add", "-A")
    _g(inner, "commit", "-q", "-m", "lib")
    repo = _repo(tmp_path)
    _g(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "vendor/lib")
    _g(repo, "commit", "-q", "-m", "A submodule")
    # Its own uncommitted edit AND a commit of its own the outer repository
    # does not point at yet (a moved pointer).
    sub = repo / "vendor" / "lib"
    (sub / "lib.py").write_text("x = 2\n", encoding="utf-8", newline="\n")
    (sub / "new.py").write_text("y = 1\n", encoding="utf-8", newline="\n")
    _g(sub, "add", "new.py")
    _g(sub, "commit", "-q", "-m", "moved")
    return repo


def test_a_submodules_changes_stay_on_this_computer_and_the_card_says_so_by_name(tmp_path):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.peers.hand_over_tool import card_words

    app = create_app(str(tmp_path / "laptop"))
    repo = _submodule_repo(tmp_path)
    assert "vendor/lib" in _g(repo, "status", "--porcelain")
    tid = _session(app, repo)
    pkg = HO.build_package(app.state.platform.engine, tid, app.state.platform.config.home)
    try:
        assert pkg.refusal == "", pkg.refusal
        view = pkg.view()
        assert view["code"]["submodule_note"] == (
            "The repository inside this session's folder at vendor/lib (a submodule) does not go: its files and "
            "their changes stay on this computer.")
        assert view["code"]["submodules"] == 1
        assert all(not p.startswith("vendor/lib") for p, _h in _card_list(view)), view["code"]["files"]
        patch = Path(next(f.path for f in pkg.files if f.name == HC.PATCH_NAME)).read_bytes()
        assert b"vendor/lib" not in patch and b"Subproject" not in patch
        # The chat card's words count it and never name it.
        words = card_words("desk", {**view, "peer": "desk"})
        assert ("1 repository inside this session's folder (a submodule) does not go: its files and their changes "
                "stay on this computer") in words
        assert "vendor/lib" not in words
    finally:
        HO._drop_scratch(pkg)
    assert HC.submodule_words(["a", "b", "c", "d"]) == (
        "The repositories inside this session's folder at a, b, c and 1 more (submodules) do not go: their files "
        "and their changes stay on this computer.")


def _executable_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "modes"
    repo.mkdir()
    _g(repo, "init", "-q", "-b", "main")
    (repo / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8", newline="\n")
    (repo / "tool.sh").write_text("#!/bin/sh\necho tool\n", encoding="utf-8", newline="\n")
    _g(repo, "add", "-A")
    _g(repo, "update-index", "--chmod=+x", "run.sh")
    _g(repo, "commit", "-q", "-m", "scripts")
    if os.name != "nt":
        (repo / "run.sh").chmod((repo / "run.sh").stat().st_mode | stat.S_IXUSR)
    return repo


def test_a_file_committed_as_executable_keeps_its_mark_whatever_core_filemode_says(tmp_path):
    """On Windows, which keeps no executable mark in its folders, git with
    ``core.fileMode=true`` (a repository made elsewhere) reads every
    executable file as changed to not executable: the patch took the mark
    away on the other computer and the card counted each such file."""
    repo = _executable_repo(tmp_path)
    _g(repo, "config", "core.fileMode", "true")
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert got.files == [] and got.changes == 0, got.files
    assert Path(got.patch).read_bytes() == b""


def test_a_change_of_a_files_executable_mark_is_named_and_travels(tmp_path):
    repo = _executable_repo(tmp_path)
    _g(repo, "update-index", "--chmod=+x", "tool.sh")
    if os.name != "nt":
        (repo / "tool.sh").chmod((repo / "tool.sh").stat().st_mode | stat.S_IXUSR)
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert got.files == [("tool.sh", "")], got.files
    assert b"new mode 100755" in Path(got.patch).read_bytes()


def test_a_desk_whose_folders_keep_no_executable_mark_takes_each_mark_that_arrives(tmp_path):
    """H-11 review: a desk whose git reads no mark from its folders
    (``core.fileMode=false``: Windows, set here on any system) took the
    patch's mode lines without a word: ``git apply`` with no index puts no
    mark anywhere git reads one there. Each mark is recorded in the copy's
    index: a file marked executable, one whose mark was taken away, and a
    new executable file (kept as a new file marked to be added), one the
    sent ``.gitignore`` covers too (added with ``git add -f`` there). A new
    file with no mark is left untracked, as every other new file is."""
    repo = _executable_repo(tmp_path)  # run.sh committed executable, tool.sh not
    _g(repo, "update-index", "--chmod=+x", "tool.sh")
    _g(repo, "update-index", "--chmod=-x", "run.sh")
    (repo / ".gitignore").write_text("kept.sh\n", encoding="utf-8", newline="\n")
    for name in ("fresh.sh", "kept.sh"):
        (repo / name).write_text("#!/bin/sh\necho fresh\n", encoding="utf-8", newline="\n")
        _g(repo, "add", "-f", name)
        _g(repo, "update-index", "--chmod=+x", name)
    (repo / "plain.txt").write_text("not a script\n", encoding="utf-8", newline="\n")
    if os.name != "nt":
        for name in ("tool.sh", "fresh.sh", "kept.sh"):
            (repo / name).chmod((repo / name).stat().st_mode | stat.S_IXUSR)
        (repo / "run.sh").chmod((repo / "run.sh").stat().st_mode & ~(stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert sorted(got.files) == [(".gitignore", "new"), ("fresh.sh", "new"), ("kept.sh", "new"),
                                 ("plain.txt", "new"), ("run.sh", ""), ("tool.sh", "")]
    staged = tmp_path / "arrived"
    staged.mkdir()
    shutil.copy(got.bundle, staged / "0.part")
    shutil.copy(got.patch, staged / "1.part")
    repo2 = HC.unpack(tmp_path / "desk-home", "laptop", "modes", staged,
                      {"head": got.head, "branch": "main", "subdir": ""}).repo
    _g(repo2, "config", "core.fileMode", "false")
    HC.apply_changes(str(repo2), staged / "1.part")
    status = dict((e[3:], e[:2]) for e in _g(repo2, "status", "--porcelain", "-z", "-uall").split("\0") if e)
    assert status == {"tool.sh": "M ", "run.sh": "M ", "fresh.sh": " A", "kept.sh": " A", "plain.txt": "??",
                      ".gitignore": "??"}, status
    assert _committed_modes(repo2, "tool.sh", "run.sh", "fresh.sh", "kept.sh", "plain.txt") == {
        "tool.sh": "100755", "run.sh": "100644", "fresh.sh": "100755", "kept.sh": "100755", "plain.txt": "100644"}


# --------------------------------------------------------------------------- #
# N3 — a filter whose clean step fails
# --------------------------------------------------------------------------- #


def _failing_filter_repo(tmp_path: Path) -> Path:
    repo = _repo(tmp_path)
    (repo / ".gitattributes").write_text("*.vault filter=vault\n", encoding="utf-8", newline="\n")
    _g(repo, "add", ".gitattributes")
    _g(repo, "commit", "-q", "-m", "attributes")
    script = tmp_path / "clean_fails.py"
    script.write_text("import sys\nsys.stdin.buffer.read()\nsys.exit(1)\n", encoding="utf-8")
    py = sys.executable.replace("\\", "/")
    _g(repo, "config", "filter.vault.clean", f'"{py}" "{script.as_posix()}"')
    # NOT required: git itself would store the plain text.
    assert _g(repo, "config", "--get-regexp", "filter.vault").count("required") == 0
    (repo / "keys.vault").write_text("PLAIN WORDS NEVER TO LEAVE\n", encoding="utf-8", newline="\n")
    return repo


def test_a_filter_whose_clean_step_fails_is_refused_by_name_in_any_language(tmp_path, monkeypatch):
    repo = _failing_filter_repo(tmp_path)
    # git's own messages in another language, and then blanked altogether:
    # the refusal is read from git's exit status, never from its words.
    monkeypatch.setenv("LANGUAGE", "de")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    real = HC._git

    def wordless(*a: Any, **kw: Any) -> Any:
        import dataclasses

        res = real(*a, **kw)
        return dataclasses.replace(res, err="", out="" if not res.ok else res.out)

    monkeypatch.setattr(HC, "_git", wordless)
    got = HC.pack(str(repo), tmp_path / "scratch")
    # H-11 review round 5: the pack goes on without the file (so the
    # refusals said before H-11 come first) and names it for the refusal.
    assert isinstance(got, HC.Packed) and got.unclean == ["keys.vault"], got
    assert HC.filter_failed_words(got.unclean) == (
        "The git filter of keys.vault could not turn it into what git stores, so nothing was sent: it would have "
        "gone as it is in your folder. Check that filter, then send it again.")
    # Its plain text is never made, not even in this PC's scratch folder.
    assert "keys.vault" not in [p for p, _how in got.files], got.files
    assert b"PLAIN WORDS" not in Path(got.patch).read_bytes()


async def test_a_session_whose_filter_fails_sends_nothing(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    tid = _session(a, _failing_filter_repo(tmp_path))
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        assert view["refusal"] == HC.filter_failed_words(["keys.vault"]), view
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid})
        assert r.status_code >= 400 and r.json()["detail"] == HC.filter_failed_words(["keys.vault"]), r.text
    assert _hand_overs_sent(net) == []
    assert all(b"PLAIN WORDS" not in (c["body"] or b"") for c in net.calls)


# --------------------------------------------------------------------------- #
# N4 — this PC's GIT_... variables
# --------------------------------------------------------------------------- #

#: Each can change what git emits whatever a call's flags say (H-11 item 4):
#: the patch's form, the config, the attributes, which repository, index,
#: objects or history are read, and which files a path names.
_GIT_VARIABLES = {
    "GIT_DIFF_OPTS": "-u0",
    "GIT_EXTERNAL_DIFF": "false",
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "diff.noprefix",
    "GIT_CONFIG_VALUE_0": "true",
    "GIT_CONFIG_KEY_1": "core.autocrlf",
    "GIT_CONFIG_VALUE_1": "true",
    "GIT_CONFIG_PARAMETERS": "'diff.context'='0'",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_ICASE_PATHSPECS": "1",
    "GIT_GLOB_PATHSPECS": "1",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_PAGER": "false",
    "GIT_NAMESPACE": "elsewhere",
    "GIT_REPLACE_REF_BASE": "refs/elsewhere/",
}


def test_no_git_variable_of_this_pcs_environment_changes_what_travels(tmp_path, monkeypatch):
    repo = _more_repo(tmp_path)
    plain = HC.pack(str(repo), tmp_path / "plain")
    assert isinstance(plain, HC.Packed), plain
    plain_patch = Path(plain.patch).read_bytes()
    other = _repo(tmp_path / "other", "other")
    attrs = tmp_path / "attrs"
    attrs.write_text("* filter=elsewhere\n", encoding="utf-8")
    env = {
        **_GIT_VARIABLES,
        # Which repository, index and objects: another one's.
        "GIT_DIR": str(other / ".git"),
        "GIT_WORK_TREE": str(other),
        "GIT_INDEX_FILE": str(other / ".git" / "index"),
        "GIT_COMMON_DIR": str(other / ".git"),
        "GIT_OBJECT_DIRECTORY": str(tmp_path / "no-objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(other / ".git" / "objects"),
        "GIT_CONFIG_GLOBAL": str(attrs),
        "GIT_ATTR_SOURCE": "HEAD~0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    seen: list[dict[str, str]] = []
    from iron_jarvis.git import integration

    real = integration.run_git

    def spy(args, cwd, **kw):
        seen.append(dict(kw.get("env") or {}))
        return real(args, cwd, **kw)

    monkeypatch.setattr(integration, "run_git", spy)
    got = HC.pack(str(repo), tmp_path / "with-vars")
    assert isinstance(got, HC.Packed), got
    assert Path(got.patch).read_bytes() == plain_patch
    assert (got.files, got.head, got.commits, got.branch, got.seen()) == (
        plain.files, plain.head, plain.commits, plain.branch, plain.seen())
    # Every git call's environment: none of this PC's GIT_ variables, only
    # the hand-over's own.
    assert seen
    own = {"GIT_TERMINAL_PROMPT", "GIT_NO_REPLACE_OBJECTS", "GIT_INDEX_FILE"}
    for e in seen:
        extra = {k for k in e if k.upper().startswith("GIT_")} - own
        assert not extra, extra
        assert e.get("GIT_INDEX_FILE", "") != env["GIT_INDEX_FILE"]


# --------------------------------------------------------------------------- #
# N5 — the card and what goes agree
# --------------------------------------------------------------------------- #


async def test_send_refuses_a_session_that_changed_after_its_card_was_read(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _repo(tmp_path)
    tid = _session(a, repo)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        # A file appears after the card was read: the card did not name it.
        (repo / "later.txt").write_text("written after the card\n", encoding="utf-8", newline="\n")
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid, "seen": view["code"]["seen"]})
        assert r.status_code == 409 and r.json()["detail"] == HC.CHANGED_SINCE, r.text
        assert _hand_overs_sent(net) == []
        # Read again, it names the file, and Send sends.
        again = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        assert ("later.txt", "new") in _card_list(again)
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid, "seen": again["code"]["seen"]})
        assert r.status_code == 200, r.text
        await _settled(b)
    assert len(_hand_overs_sent(net)) == 1
    assert HC.CHANGED_SINCE == ("This coding session's branch or its list of uncommitted changes changed after the "
                                "card was read, so nothing was sent. Look at the card again, then send it.")


async def test_the_chat_cards_send_goes_only_with_what_its_card_named(tmp_path, lan):
    """H-11 review: the chat's ask card keeps its mark to its own run
    (``SendToComputerTool._seen``). A file written after the card was read is
    refused with ``CHANGED_SINCE`` and nothing is sent; asked again, the new
    card names it, and that card's Send sends."""
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _repo(tmp_path)
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        card = await tool.spend_check({"computer": "desk"}, ctx)
        assert "and 4 uncommitted changes (" in card.words, card.words
        assert "later.txt" not in json.dumps(card.pc_detail)
        (repo / "later.txt").write_text("written after the card\n", encoding="utf-8", newline="\n")
        out = await tool.execute({"computer": "desk"}, ctx)
        assert out.ok is False and out.error == HC.CHANGED_SINCE, out
        assert _hand_overs_sent(net) == [] and not any(c["method"] == "PUT" for c in net.calls)
        again = await tool.spend_check({"computer": "desk"}, ctx)
        assert "and 5 uncommitted changes (" in again.words, again.words
        assert {"path": "later.txt", "how": "new"} in again.pc_detail["files"], again.pc_detail
        out = await tool.execute({"computer": "desk"}, ctx)
        assert out.ok is True and out.output == HC.sent_line("desk"), out
        await _settled(b)
    assert len(_hand_overs_sent(net)) == 1


# --------------------------------------------------------------------------- #
# N6 — the chat's card: counted in its words, named on this PC's screen
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("local_only", [False, True])
async def test_the_chat_card_counts_the_changes_and_names_them_only_on_this_pcs_screen(
    tmp_path, lan, monkeypatch, local_only
):
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool
    from iron_jarvis.phone import allowed
    from iron_jarvis.tools.base import hold_pc_detail

    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    tid = _session(a, _repo(tmp_path))
    if local_only:
        S.update(a.state.platform.engine, tid, setup={"local_only": True})
    tool = SendToComputerTool(a.state.platform)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        # The page's card (the menu's Send, the session not replying).
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        assert view["refusal"] == "", view
        # The chat's card, asked from the session's own running reply.
        monkeypatch.setattr(HC, "session_running", lambda thread_id: thread_id == tid)
        check = await tool.spend_check({"computer": "desk"}, SimpleNamespace(thread_id=tid))
        # The words go wherever a card's words go: they count, never name.
        assert "and 4 uncommitted changes (" in check.words, check.words
        assert ". The uncommitted changes are named on this card on your PC" in check.words, check.words
        for name in ("index.html", "NOTES.md", "old.txt", "staged.txt"):
            assert name not in check.words, name
        assert ("Local only" in check.words) is local_only
        # The names: the patch's list, for this PC's own screen.
        assert check.pc_detail == {"files": view["code"]["files"], "more": 0, "submodule_note": ""}
        hold_pc_detail("ap_h11", check.pc_detail)
        got = await ca.get("/peers/asks/ap_h11/names")
        assert got.status_code == 200 and got.json() == check.pc_detail, got.text
        assert (await ca.get("/peers/asks/ap_none/names")).status_code == 404
    # The phone's door refuses the path that names them.
    refused = allowed.refusal_for("GET", "/peers/asks/{ask_id}/names")
    assert refused is not None and refused.key == "computers"


def test_the_stream_lane_keeps_the_names_off_the_card_and_holds_them_under_its_id(tmp_path, monkeypatch):
    """Through the stream lane: the card's frame carries the words (a count),
    never the names; the names are held under the card's id for this PC's
    page; the tool did not run (the card was denied)."""
    import iron_jarvis.daemon.routes.chat as chat_routes
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.providers.adapters.base import ToolCall
    from iron_jarvis.tools.base import SpendCheck, ToolResult, pc_detail_of
    from tests.test_generate_media_tool_v1346 import _body, _cards, _script, _stream

    app = create_app(str(tmp_path))
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    tool = app.state.platform.registry.get("send_to_computer")
    detail = {"files": [{"path": "notes/plan secret.md", "how": "new"}], "more": 0, "submodule_note": ""}
    words = "Send this coding session to desk: the branch main with 1 commit and 1 uncommitted change"
    ran: list[dict] = []

    async def spend_check(args, ctx):
        return SpendCheck(ask=True, words=words, once_only=True, reason="address", attended_only=True,
                          dont_ask_skips=True, pc_detail=detail)

    async def execute(args, ctx):
        ran.append(dict(args))
        return ToolResult(ok=True, output="sent")

    monkeypatch.setattr(tool, "spend_check", spend_check)
    monkeypatch.setattr(tool, "execute", execute)
    _script(app, [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})])
    frames = _stream(app, _body("send this session to my desk"), answer="deny")
    (card,) = _cards(frames)
    assert card["tool"] == "send_to_computer"
    assert words in (card.get("cost_note") or "") + (card.get("why") or ""), card
    assert "plan secret" not in json.dumps(frames), "the names never ride a frame"
    assert pc_detail_of(card["id"]) == detail
    assert ran == []


# --------------------------------------------------------------------------- #
# N7 — "no uncommitted changes"; a worktree session's own index
# --------------------------------------------------------------------------- #


async def test_a_session_with_no_uncommitted_changes_says_so_on_the_chat_card(tmp_path, lan, monkeypatch):
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool

    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    repo = tmp_path / "work" / "clean"
    repo.mkdir(parents=True)
    _g(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("Seed swap\n", encoding="utf-8", newline="\n")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "-m", "First")
    tid = _session(a, repo)
    monkeypatch.setattr(HC, "session_running", lambda thread_id: thread_id == tid)
    tool = SendToComputerTool(a.state.platform)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        check = await tool.spend_check({"computer": "desk"}, SimpleNamespace(thread_id=tid))
    assert check.words.startswith(
        "Send this coding session to desk: the branch main with 1 commit and no uncommitted changes (under 0.1 MB)"
    ), check.words
    assert "named on this card" not in check.words
    assert check.pc_detail is None


def test_a_worktree_sessions_own_index_is_read_never_the_main_checkouts(tmp_path):
    """A session on a branch works in a git worktree, whose index is its own
    (``rev-parse --git-path index``). What the user told git there (a file
    to leave alone) holds in the patch: read from the main checkout's index,
    that file's local edit went."""
    repo = _repo(tmp_path)
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "-m", "Everything")
    wt = tmp_path / "wt"
    _g(repo, "worktree", "add", "-q", "-b", "ij/session", str(wt))
    assert (wt / ".git").is_file(), "a worktree's .git is a file"
    own = HC._users_index(wt)
    assert own is not None and own.resolve() == (repo / ".git" / "worktrees" / "wt" / "index").resolve()
    (wt / "index.html").write_text("a local setting\n", encoding="utf-8", newline="\n")
    _g(wt, "update-index", "--skip-worktree", "index.html")
    (wt / "README.md").write_text("new here\n", encoding="utf-8", newline="\n")
    got = HC.pack(str(wt), tmp_path / "scratch")
    assert isinstance(got, HC.Packed), got
    assert got.files == [("README.md", "new")], got.files
    assert got.branch == "ij/session"


# --------------------------------------------------------------------------- #
# N8 — a Send refused in chat (H-11 review round 4)
# --------------------------------------------------------------------------- #

#: Where a refused Send's files are named, said in the words that can leave
#: this PC (the literal words: the vocabulary rule applies).
_NAMED_ON_PC_ONE = "The file is named on your PC: open the session's ⋯ menu there and choose Send."
_NAMED_ON_PC_MANY = "The files are named on your PC: open the session's ⋯ menu there and choose Send."


def test_a_refusal_that_names_files_counts_them_in_the_words_that_leave_this_pc():
    filt = HC.filter_failed_words(["a.vault", "b.vault"])
    assert filt.startswith("The git filter of a.vault, b.vault could not"), filt
    assert HC.words_off_pc(filt) == (
        "The git filter of 2 files could not turn them into what git stores, so nothing was sent: they would have "
        f"gone as they are in your folder. {_NAMED_ON_PC_MANY} Check that filter, then send it again.")
    assert HC.words_off_pc(HC.filter_failed_words(["a.vault"])) == (
        "The git filter of 1 file could not turn it into what git stores, so nothing was sent: it would have gone "
        f"as it is in your folder. {_NAMED_ON_PC_ONE} Check that filter, then send it again.")
    wont = HC.wont_apply_words(["a.txt", "b.txt", "c.txt", "d.txt"])
    assert wont.startswith("The uncommitted changes to a.txt, b.txt, c.txt and 1 more would not"), wont
    assert HC.words_off_pc(wont) == (
        "The uncommitted changes to 4 files would not go into place on the other computer as git stores them, so "
        f"nothing was sent. {_NAMED_ON_PC_MANY} Commit them, then send it again.")
    # Words that name no file are the same everywhere.
    for words in (HC.wont_apply_words([]), HC.CHANGED_SINCE, HC.NOT_PACKED, ""):
        assert HC.words_off_pc(words) == words


@pytest.mark.parametrize("kind", ["filter", "wont_apply"])
async def test_a_send_refused_in_chat_counts_its_files_and_only_this_pcs_card_names_them(
    tmp_path, lan, monkeypatch, kind
):
    """The chat tool's answer is read by the model, kept in the ledger and
    shown in a frame of the turn, which a paired phone can follow: a refusal
    that names files (a filter that fails; H-10's changes the other computer
    could not put in place) COUNTS them there and says where they are named.
    The page's card (``/peers``, which the phone's door refuses) names them."""
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool
    from tests.test_next_leaps_41d_hand_over_code import _vault_repo

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    if kind == "filter":
        repo, names = _failing_filter_repo(tmp_path), ["keys.vault"]
        named = HC.filter_failed_words(names)
        said = ("The git filter of 1 file could not turn it into what git stores, so nothing was sent: it would have "
                f"gone as it is in your folder. {_NAMED_ON_PC_ONE} Check that filter, then send it again.")
    else:
        # The patch's form before H-10 (a textconv driver's plain text): the
        # other computer could not put it in place.
        monkeypatch.setattr(HC, "_PATCH_FORM", tuple(f for f in HC._PATCH_FORM if f != "--no-textconv"))
        repo, names = _vault_repo(tmp_path, "text"), ["notes/garden.vault"]
        named = HC.wont_apply_words(names)
        said = ("The uncommitted changes to 1 file would not go into place on the other computer as git stores "
                f"them, so nothing was sent. {_NAMED_ON_PC_ONE} Commit them, then send it again.")
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        card = await tool.spend_check({"computer": "desk"}, ctx)
        out = await tool.execute({"computer": "desk"}, ctx)
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
    # This PC's own card names them.
    assert view["refusal"] == named and names[0] in named, view
    # The chat's answer counts them and says where they are named.
    assert out.ok is False and out.error == said, out
    for name in names:
        assert name not in out.error and name not in card.words and name not in json.dumps(card.pc_detail)
    assert _hand_overs_sent(net) == []


def test_a_send_refused_in_chat_names_no_file_in_any_frame_of_the_stream_lane(tmp_path, monkeypatch):
    """Through the stream lane, with the REAL tool and a real refusal (a
    filter that fails): no frame of the turn names the file; the step's
    output counts it."""
    import iron_jarvis.daemon.routes.chat as chat_routes
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_generate_media_tool_v1346 import _body, _cards, _finished, _script, _stream

    app = create_app(str(tmp_path / "laptop"))
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    # A desk that takes hand-overs (H-11 review round 5: the filter's
    # refusal comes after the other computer's, so with no desk this turn
    # was told "No paired computer has that name.").
    _a_desk_that_takes_hand_overs(app)
    tid = _session(app, _failing_filter_repo(tmp_path))
    _script(app, [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})])
    frames = _stream(app, _body("send this session to my desk", thread_id=tid), answer="once")
    (card,) = _cards(frames)
    assert card["tool"] == "send_to_computer"
    (step,) = _finished(frames, "send_to_computer")
    assert step["ok"] is False and step["output"].startswith("The git filter of 1 file could not"), step
    assert _NAMED_ON_PC_ONE in step["output"], step
    assert "keys.vault" not in json.dumps(frames, ensure_ascii=False), "no frame names the file"


async def test_a_chat_card_that_named_nothing_never_sends_what_it_did_not_name(tmp_path, lan, monkeypatch):
    """H-11 review round 4 (a reviewer's note): a card whose look was refused
    (a filter that fails) or could not be read names nothing. Were the
    session to clear while it waits (the filter mended), its Send went with
    changes no card named. It is refused in words, nothing is sent, and the
    next card names them and its Send sends."""
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _failing_filter_repo(tmp_path)
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    not_named = ("This coding session's card did not say what would go, so nothing was sent. Look at the card "
                 "again, then send it.")
    assert HC.NOT_NAMED == not_named
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        card = await tool.spend_check({"computer": "desk"}, ctx)
        assert card.pc_detail is None and "uncommitted" not in card.words, card
        # The filter is mended while the card waits.
        (tmp_path / "clean_fails.py").write_text(
            "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())\n", encoding="utf-8")
        out = await tool.execute({"computer": "desk"}, ctx)
        assert out.ok is False and out.error == not_named, out
        assert _hand_overs_sent(net) == [] and not any(c["method"] == "PUT" for c in net.calls)
        # A card whose look could not be read names nothing either.
        real = HO.preview

        async def unreadable(*args: Any, **kw: Any) -> Any:
            raise RuntimeError("the card could not be read")

        monkeypatch.setattr(HO, "preview", unreadable)
        card = await tool.spend_check({"computer": "desk"}, ctx)
        assert card.words == "Send this chat to desk" and card.pc_detail is None, card
        monkeypatch.setattr(HO, "preview", real)
        out = await tool.execute({"computer": "desk"}, ctx)
        assert out.ok is False and out.error == not_named, out
        assert _hand_overs_sent(net) == []
        # Read again, the card names the file, and its Send sends.
        again = await tool.spend_check({"computer": "desk"}, ctx)
        assert {"path": "keys.vault", "how": "new"} in again.pc_detail["files"], again.pc_detail
        out = await tool.execute({"computer": "desk"}, ctx)
        assert out.ok is True and out.output == HC.sent_line("desk"), out
        await _settled(b)
    assert len(_hand_overs_sent(net)) == 1


# --------------------------------------------------------------------------- #
# N9 — an H-11 check never takes the place of a refusal said before H-11
#      (H-11 review round 5)
# --------------------------------------------------------------------------- #

#: The other computer's refusals, in the words and with the status master
#: (v1.705.0, before H-11) gave each. Literal: the vocabulary rule applies,
#: and a change of these words is a change this test must see.
_THEIR_REFUSALS: dict[str, tuple[int, str]] = {
    "unknown": (404, "No paired computer has that name."),
    "switch_off": (403, "desk does not let this computer hand it a whole chat. On desk, open Settings › "
                        "Connections › Your other computers and turn on “Hand me a whole chat” for this computer, "
                        "then press Check here."),
    "local_only": (409, "This chat is Local only, and desk is not on your own network, so it was not sent. "
                        "Nothing left this computer."),
    "ask_open": (409, "This chat is waiting for your answer. Answer it first, then send the chat to desk."),
    "already": (409, "This chat is already with desk. Its result comes back here."),
}


def _their_refusal(app: Any, tid: str, why: str) -> None:
    """Make the other computer (or this chat's state with it) refuse
    ``why``; "unknown" and "switch_off" need nothing here (the name sent to,
    the pairing)."""
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.peers import ask_back as AB
    from iron_jarvis.peers.models import HandOverRecord, PeerRecord

    engine = app.state.platform.engine
    if why == "local_only":
        S.update(engine, tid, setup={"local_only": True})
        with session_scope(engine) as db:
            peer = db.exec(select(PeerRecord).where(PeerRecord.name == "desk")).one()
            peer.address = "http://203.0.113.7:8787"
            db.add(peer)
            db.commit()
    elif why == "ask_open":
        with session_scope(engine) as db:
            row = db.get(ChatThreadRecord, tid)
            lines = json.loads(row.messages_json or "[]")
            lines.append({"role": "assistant", "content": "Which list?", "panelWho": "remote:desk",
                          AB.LINE_KEY: {"id": "q1", "peer": "desk", "session": "s1", "state": AB.OPEN,
                                        "until": "2026-12-05T10:00:00+00:00"}})
            row.messages_json = json.dumps(lines)
            db.add(row)
            db.commit()
    elif why == "already":
        with session_scope(engine) as db:
            db.add(HandOverRecord(direction=HO.OUT, peer_name="desk", chat_id=tid, title="Sent before",
                                  state=HO.WORKING))
            db.commit()


def _break_a_filter(tmp_path: Path, repo: Path) -> None:
    """A new file whose git filter's clean step fails (``required`` unset),
    in a repository that already packs; only ``.gitattributes`` is
    committed (the user's staged change stays staged)."""
    (repo / ".gitattributes").write_text("*.vault filter=vault\n", encoding="utf-8", newline="\n")
    _g(repo, "add", ".gitattributes")
    _g(repo, "commit", "-q", "-m", "attributes", "--", ".gitattributes")
    script = tmp_path / "clean_breaks.py"
    script.write_text("import sys\nsys.stdin.buffer.read()\nsys.exit(1)\n", encoding="utf-8")
    _g(repo, "config", "filter.vault.clean", f'"{sys.executable.replace(chr(92), "/")}" "{script.as_posix()}"')
    (repo / "keys.vault").write_text("PLAIN WORDS NEVER TO LEAVE\n", encoding="utf-8", newline="\n")
    probe = HC.pack(str(repo), tmp_path / "probe-filter")
    HC.drop_scratch(tmp_path / "probe-filter")
    assert isinstance(probe, HC.Packed) and probe.unclean == ["keys.vault"], probe


def _a_desk_that_takes_hand_overs(app: Any) -> None:
    """A pairing named "desk" on the user's network whose last answer lets
    this computer hand it a whole chat (no second app: nothing is sent)."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.peers import allows as A
    from iron_jarvis.peers.models import PeerRecord

    with session_scope(app.state.platform.engine) as db:
        db.add(PeerRecord(name="desk", address="http://10.0.0.2:8787",
                          they_allow_json=json.dumps({"allows": [A.HAND_OVER], "at": "2026-12-01T00:00:00+00:00"})))
        db.commit()


@pytest.mark.parametrize("why", sorted(_THEIR_REFUSALS))
async def test_a_coding_session_hears_the_other_computers_refusal_never_an_h11_check_in_its_place(
    tmp_path, lan, why
):
    """The reviewer's probe (round 5): sent from chat, a coding session's
    card is refused by the other computer, so it names nothing (``UNNAMED``)
    and its Send was told ``NOT_NAMED`` instead of the real reason, on every
    try. Through the REAL tool on 41-c's two apps, each of the other
    computer's refusals is said in master's words: from chat on a first and a
    second try (the ``UNNAMED`` mark), from the page with a mark the session
    no longer has (``CHANGED_SINCE``), and, once a git filter fails, from
    both doors (the filter's refusal). Nothing is sent."""
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool

    status, said = _THEIR_REFUSALS[why]
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    repo = _repo(tmp_path)
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    to = "nowhere" if why == "unknown" else "desk"
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, hand_over=why != "switch_off")
        _their_refusal(a, tid, why)
        for _try in range(2):
            card = await tool.spend_check({"computer": to}, ctx)
            assert card.words == f"Send this chat to {to}" and card.pc_detail is None, card
            out = await tool.execute({"computer": to}, ctx)
            assert out.ok is False and out.error == said, (why, _try, out)
        r = await ca.post(f"/peers/{to}/hand-over", json={"thread_id": tid, "seen": "0" * 32})
        assert r.status_code == status and r.json()["detail"] == said, r.text
        _break_a_filter(tmp_path, repo)
        view = (await ca.get(f"/peers/{to}/hand-over", params={"thread_id": tid})).json()
        assert view["refusal"] == said, view
        r = await ca.post(f"/peers/{to}/hand-over", json={"thread_id": tid})
        assert r.status_code == status and r.json()["detail"] == said, r.text
        await tool.spend_check({"computer": to}, ctx)
        out = await tool.execute({"computer": to}, ctx)
        assert out.ok is False and out.error == said, (why, "filter", out)
    assert _hand_overs_sent(net) == [] and not any(c["method"] == "PUT" for c in net.calls)
    assert all(b"PLAIN WORDS" not in (c["body"] or b"") for c in net.calls)


#: master's size refusal for a coding session begins so (its sizes follow).
_TOO_BIG = "This coding session's branch with its history is "


async def test_the_size_cap_is_said_before_every_h11_check(tmp_path, lan, monkeypatch):
    """The size caps (D-41.3) refused a coding session before H-11; they
    still come first: before the chat card's ``UNNAMED`` mark, a page mark
    the session no longer has, and a git filter that fails (the pack goes on
    without that file, so the caps are read; their size of the changes is
    read without it)."""
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool

    monkeypatch.setattr(HO, "TOTAL_BYTES", 1)
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    repo = _repo(tmp_path)
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        said = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()["refusal"]
        assert said.startswith(_TOO_BIG) and said.endswith(" Nothing was sent."), said
        for _try in range(2):
            card = await tool.spend_check({"computer": "desk"}, ctx)
            assert card.words == "Send this chat to desk", card
            out = await tool.execute({"computer": "desk"}, ctx)
            assert out.ok is False and out.error == said, out
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid, "seen": "0" * 32})
        assert r.status_code == 409 and r.json()["detail"] == said, r.text
        _break_a_filter(tmp_path, repo)
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        assert view["refusal"].startswith(_TOO_BIG), view
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid})
        assert r.status_code == 409 and r.json()["detail"].startswith(_TOO_BIG), r.text
        await tool.spend_check({"computer": "desk"}, ctx)
        out = await tool.execute({"computer": "desk"}, ctx)
        assert out.ok is False and out.error.startswith(_TOO_BIG), out
    assert _hand_overs_sent(net) == []


def test_a_filter_that_fails_never_hides_changes_the_other_computer_could_not_put_in_place(tmp_path, monkeypatch):
    """H-10's refusal (changes the other computer could not put in place)
    was said before H-11 for a session whose filter also failed (its plain
    text travelled in the patch then). It still is, in master's words: the
    pack goes on without the file whose filter failed. The patch's form
    before H-10 is put back (a textconv driver's plain text), the only way
    known to make H-10's check refuse, and a second filter cannot clean a
    new file."""
    from tests.test_next_leaps_41d_hand_over_code import _vault_repo

    monkeypatch.setattr(HC, "_PATCH_FORM", tuple(f for f in HC._PATCH_FORM if f != "--no-textconv"))
    repo = _vault_repo(tmp_path, "text")
    (repo / ".gitattributes").write_text("*.vault filter=vault diff=vault\n*.broken filter=broken\n",
                                         encoding="utf-8", newline="\n")
    script = tmp_path / "clean_breaks.py"
    script.write_text("import sys\nsys.stdin.buffer.read()\nsys.exit(1)\n", encoding="utf-8")
    _g(repo, "config", "filter.broken.clean", f'"{sys.executable.replace(chr(92), "/")}" "{script.as_posix()}"')
    (repo / "keys.broken").write_text("PLAIN WORDS NEVER TO LEAVE\n", encoding="utf-8", newline="\n")
    got = HC.pack(str(repo), tmp_path / "scratch")
    assert got == ("The uncommitted changes to notes/garden.vault would not go into place on the other computer "
                   "as git stores them, so nothing was sent. Commit them, then send it again."), got
