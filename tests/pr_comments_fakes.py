"""Shared doubles for the 26-a and 26-b tests (``harness/pr_comments``): a
FAKE ``gh`` on PATH that answers ``gh api`` from a state file (never the real
GitHub) — 26-b: also ``gh pr view`` (the push gate) and a reply's ``-X POST``,
whose words it keeps byte for byte from stdin — GitHub-shaped items, and
(26-b) a scripted model that answers one review comment per turn. Not a test
module."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from iron_jarvis.harness import branches as B

PR_URL = "https://github.com/acme/proj/pull/7"
PR_API = "repos/acme/proj/pulls/7"
#: A key-shaped value, built at run time (never written as one value).
KEYISH = "ghp_" + "Q" * 36

FAKE_GH = r'''
import json, os, sys
path = os.environ["IJ_FAKE_GH_STATE"]
with open(path, encoding="utf-8") as fh:
    st = json.load(fh)
args = sys.argv[1:]
st.setdefault("calls", []).append(args)
def save():
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(st, fh)
save()
if args[:2] == ["pr", "view"]:
    # 26-b: the push gate reads the pull request; its head is the bare
    # remote's branch (a folder on this PC, never GitHub).
    import subprocess
    sha = ""
    if st.get("bare"):
        r = subprocess.run(["git", "--git-dir", st["bare"], "rev-parse", "refs/heads/" + st["branch"]],
                           capture_output=True, text=True)
        sha = r.stdout.strip()
    print(json.dumps({"url": st.get("url", "https://github.com/acme/proj/pull/7"), "number": 7,
                      "headRepository": {"name": "proj"}, "headRepositoryOwner": {"login": "acme"},
                      "state": st.get("pr_state", "OPEN"), "headRefName": st.get("branch", ""),
                      "headRefOid": sha, "baseRefName": "main", "statusCheckRollup": []}))
    sys.exit(0)
if args[:1] == ["api"] and "-X" in args:
    # 26-b: a WRITE (a reply). The words come on stdin ("-F body=@-"): kept
    # byte for byte, with the argv they came with.
    rest = [a for a in args[1:] if a not in ("-X", "POST", "-F", "body=@-")]
    if rest[:1] == ["--hostname"]:
        rest = rest[2:]
    route = rest[0] if rest else ""
    body = sys.stdin.buffer.read().decode("utf-8") if "body=@-" in args else ""
    st.setdefault("posted", []).append({"route": route, "body": body, "argv": args})
    save()
    if route in st.get("fail_post", []):
        sys.stderr.write("HTTP 422: Unprocessable Entity")
        sys.exit(1)
    print(json.dumps({"id": 900000 + len(st["posted"])}))
    sys.exit(0)
if args[:1] == ["api"]:
    rest = [a for a in args[1:] if a != "--paginate"]
    if rest[:1] == ["--hostname"]:
        rest = rest[2:]
    route = (rest[0] if rest else "").split("?")[0]
    if st.get("fail"):
        sys.stderr.write("HTTP 502: Bad Gateway")
        sys.exit(1)
    answers = st.get("answers", {})
    if route in answers:
        out = answers[route]
        if st.get("old_pages") and isinstance(out, list):
            # an older gh: one array per page, back to back
            sys.stdout.write("".join(json.dumps(out[i:i + 2]) for i in range(0, len(out), 2)))
        else:
            sys.stdout.write(json.dumps(out))
        sys.exit(0)
    sys.stderr.write("HTTP 404: Not Found")
    sys.exit(1)
sys.exit(2)
'''


class FakeGh:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.state = folder / "state.json"
        self.state.write_text(json.dumps({}), encoding="utf-8")
        script = folder / "fake_gh.py"
        script.write_text(FAKE_GH, encoding="utf-8")
        if sys.platform == "win32":
            (folder / "gh.cmd").write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        else:
            launcher = folder / "gh"
            launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
            launcher.chmod(0o755)

    def set(self, **values: Any) -> None:
        st = json.loads(self.state.read_text(encoding="utf-8"))
        st.update(values)
        self.state.write_text(json.dumps(st), encoding="utf-8")

    def read(self) -> dict:
        return json.loads(self.state.read_text(encoding="utf-8"))

    def calls(self, *head: str) -> list[list[str]]:
        return [c for c in self.read().get("calls", []) if c[: len(head)] == list(head)]

    def writes(self) -> list[list[str]]:
        """26-b: every call that would CHANGE something on GitHub."""
        return [c for c in self.read().get("calls", []) if "-X" in c or c[:2] in (["pr", "create"],
                                                                                   ["pr", "comment"])]

    def posted(self) -> list[dict]:
        return list(self.read().get("posted", []))

    def answer(self, *, pr: "dict | None" = None, comments: "list | None" = None, reviews: "list | None" = None,
               api: str = PR_API) -> None:
        self.set(answers={api: pr if pr is not None else {"state": "open", "merged_at": None},
                          f"{api}/comments": comments or [], f"{api}/reviews": reviews or []})


def install(tmp_path: Path, monkeypatch) -> FakeGh:
    gh = FakeGh(tmp_path / "fakegh")
    monkeypatch.setenv("IJ_FAKE_GH_STATE", str(gh.state))
    monkeypatch.setenv("PATH", str(gh.folder) + os.pathsep + os.environ["PATH"])
    B.forget_gh_state()
    return gh


def line_comment(cid: int, *, login: str = "sam", assoc: str = "MEMBER", path: str = "app.py", line: "int | None" = 1,
                 body: str = "Rename x.", created: str = "2026-11-20T10:00:00Z", user_type: str = "User",
                 **over: Any) -> dict:
    item = {
        "id": cid, "user": {"login": login, "type": user_type}, "author_association": assoc, "path": path,
        "line": line, "original_line": line or 5, "side": "RIGHT", "body": body,
        "diff_hunk": "@@ -1,2 +1,2 @@\n-x = 1\n+x = 2", "created_at": created,
        "html_url": f"https://github.com/acme/proj/pull/7#discussion_r{cid}",
    }
    item.update(over)
    return item


def review(rid: int, *, login: str = "alex", assoc: str = "OWNER", body: str = "Please add a test.",
           state: str = "CHANGES_REQUESTED", submitted: str = "2026-11-20T11:00:00Z") -> dict:
    return {"id": rid, "user": {"login": login, "type": "User"}, "author_association": assoc, "body": body,
            "state": state, "submitted_at": submitted,
            "html_url": f"https://github.com/acme/proj/pull/7#pullrequestreview-{rid}"}


# --------------------------------------------------------------------------- #
# 26-b: a model that answers ONE review comment per turn
# --------------------------------------------------------------------------- #


def _text(m: Any) -> str:
    c = getattr(m, "content", "")
    return c if isinstance(c, str) else json.dumps(c, default=str)


class AnswerModel:
    """The scripted model of an Answer these run. A turn's newest user message
    holds ONE fenced comment ("Review comment N:"); the model answers it by
    writing ``files[N]`` (each a ``{path: text}`` map; none = no change),
    then says two lines, the last its reason. Every turn's model input is
    kept (``sent``) so a test reads what the model was really given."""

    def __init__(self, files: "dict[int, dict[str, str]]") -> None:
        import re

        self.files = files
        self.rx = re.compile(r"(?m)^Review comment (\d+):")
        self.sent: list[str] = []
        self.done: set[int] = set()

    def _move(self, messages: list, tools: list) -> Any:
        from iron_jarvis.providers.adapters.base import ToolCall

        asks = [(i, _text(m)) for i, m in enumerate(messages)
                if getattr(m, "role", "") == "user" and self.rx.search(_text(m))]
        if not tools or not asks:
            return "Done."
        at, last = asks[-1]
        n = int(self.rx.findall(last)[-1])
        if at == len(messages) - 1:
            self.sent.append(last)
            calls = [ToolCall(id=f"w{n}{k}", name="Write", arguments={"file_path": path, "content": text})
                     for k, (path, text) in enumerate(sorted(self.files.get(n, {}).items()))]
            if calls:
                return calls
        return f"I looked at review comment {n}.\nChanged what comment {n} asked for, because it was right."

    async def stream(self, *, provider=None, model=None, system="", messages=(), tools=None, **kw):
        from iron_jarvis.providers.adapters.base import LLMResponse

        move = self._move(list(messages), list(tools or []))
        if isinstance(move, str):
            yield {"type": "text", "text": move}
            resp = LLMResponse(text=move, usage={"input_tokens": 3, "output_tokens": 1})
        else:
            resp = LLMResponse(text="", tool_calls=list(move), usage={"input_tokens": 3, "output_tokens": 1})
        yield {"type": "final", "response": resp, "provider": "anthropic", "model": "claude-sonnet-4-5"}

    async def complete(self, *, provider=None, model=None, system="", messages=(), tools=None, **kw):
        from iron_jarvis.providers.adapters.base import LLMResponse
        from iron_jarvis.providers.router import RouteResult

        move = self._move(list(messages), list(tools or []))
        if isinstance(move, str):
            return RouteResult(LLMResponse(text=move, usage={"input_tokens": 3, "output_tokens": 1}),
                               provider or "anthropic", model or "")
        return RouteResult(LLMResponse(text="", tool_calls=list(move), usage={"input_tokens": 3, "output_tokens": 1}),
                           provider or "anthropic", model or "")


async def pr_world(app, tmp_path: Path, fake: FakeGh) -> dict:
    """A session on its own branch with an open pull request: the repository's
    remote says github.com when fetched, but every push lands in a local BARE
    repository (nothing leaves this PC). Returns ``{sid, wt, branch, bare,
    base}`` (``base`` = the branch's tip on the remote before anything)."""
    from iron_jarvis.harness import sessions as S
    from tests.test_build_git_v1375 import git, make_repo, new_branch_session
    from tests.test_build_sessions_v1367 import setup_of

    repo = make_repo(tmp_path / "proj")
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", "https://github.com/acme/proj.git", cwd=repo)
    git("remote", "set-url", "--push", "origin", str(bare), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    view = await new_branch_session(app, repo)
    sid, wt, branch = view["id"], Path(view["git"]["worktree"]), view["git"]["branch"]
    git("push", "-q", "origin", f"{branch}:{branch}", cwd=wt)
    facts = setup_of(app, sid)["git"]
    S.update(app.state.platform.engine, sid, setup={"git": {
        **facts, "pr_url": PR_URL, "pr_number": "7", "pushed_at": "2026-11-20T09:00:00", "remote": "origin"}})
    fake.set(bare=str(bare), branch=branch)
    base = git("--git-dir", str(bare), "rev-parse", f"refs/heads/{branch}", cwd=bare)
    return {"sid": sid, "wt": wt, "branch": branch, "bare": bare, "base": base}
