"""Watch and steer coding work from the phone (next leaps 11-b): Push and Open
a pull request pressed on a paired phone, through its door.

The real door (``phone/door.PhoneDoor``) in front of a real ``create_app``,
from a Tailscale address (``test_leap11a_phone_door_auth.py``'s stand-in for
the network), against a test repository whose push address is a local bare
repository and a FAKE ``gh`` on PATH (``test_build_git_v1375``): never the
real GitHub, nothing leaves this PC.

  G1 Push and Open a pull request go through the door, as the night row and
     the Branch view press them (GET the branch, then POST with its prefill);
     the branch really lands in the bare repository and the pull request is
     opened with the session's own prefill.
  G2 the press names the phone: the session's record keeps it ("Pushed,
     pressed on Pocket." on the Branch view and on the night's row) and the
     activity record has one ``phone.pressed`` row for each press, with the
     phone's name and the session; never a key.
  G3 the same press made on the PC names no phone, and empties the name the
     phone left (the record says what the NEWEST press of that kind was).
  G4 Merge from the phone goes through the door too (the page keeps its
     confirm press) and is named the same way; a refused press adds no row.
  G5 the coding view opens on the phone (``/chat?view=code`` is a page it
     may load).
  G6 (review) a phone signed in more than a day ago may not press Push, Open
     a pull request, Merge, a night's Merge all or its Undo, or Push and
     reply (D-11.2: a lost phone must not approve a push): 403 in words,
     nothing reaches the remote, no name kept, no row. The PC still may, and
     the same phone may again once it is signed in again. Every such route
     the door lets through is in ``presses.FRESH_ROUTES`` and asks first.
  G7 (review) a night's Merge all pressed on the phone gets its activity
     row (its success is a 202 answer, not a dict); a refused one none.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
import shutil
import textwrap
from contextlib import aclosing
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import branches as B
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import census as C
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import presses as P
from iron_jarvis.phone.door import PhoneDoor
from tests.test_build_git_v1375 import CLAUDE, FakeGh, git, install_fake_gh, make_repo, no_real_gh

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

INSTALL = "install-word-for-the-phone-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
ORIGIN = f"http://{PC}:8789"
SAME = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def _no_real_gh(monkeypatch):
    no_real_gh(monkeypatch)
    yield
    B.forget_gh_state()


@pytest.fixture()
def fake_gh(tmp_path, monkeypatch) -> FakeGh:
    return install_fake_gh(tmp_path, monkeypatch)


@pytest.fixture
def now() -> list:
    """The phone store's clock (G6 moves it two days on)."""
    return [utcnow()]


@pytest.fixture
def setup(tmp_path, monkeypatch, now):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    store = D.PhoneDevices(platform.engine, clock=lambda: now[0])
    monkeypatch.setitem(D._STORES, platform.engine, store)
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    return app, door


def phone_client(door: PhoneDoor) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False)


def pc_client(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                             headers={"Authorization": f"Bearer {INSTALL}"}, timeout=60)


async def paired(door: PhoneDoor, name: str = "Pocket") -> httpx.AsyncClient:
    c = phone_client(door)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": name}, headers=SAME)
    assert r.status_code == 303, r.text
    return c


def _github_remote(tmp_path: Path, repo: Path) -> Path:
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", "https://github.com/acme/proj.git", cwd=repo)
    git("remote", "set-url", "--push", "origin", str(bare), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return bare


async def _committed_session(app, tmp_path: Path) -> tuple[str, Path, str, Path]:
    """A Chat › Code session on its own branch with one commit, made on the
    PC: ``(thread id, worktree, branch, bare remote)``."""
    repo = make_repo(tmp_path / "proj")
    bare = _github_remote(tmp_path, repo)
    async with pc_client(app) as pc:
        made = await pc.post("/build/sessions", json={"folder": str(repo), "provider": CLAUDE[0],
                                                       "model": CLAUDE[1]})
        assert made.status_code == 201, made.text
        view = made.json()
        sid, wt = view["id"], Path(view["git"]["worktree"])
        (wt / "app.py").write_bytes(b"x = 2\n")
        done = await pc.post(f"/build/sessions/{sid}/git/commit", json={"message": "Make x two"})
        assert done.status_code == 200, done.text
    return sid, wt, view["git"]["branch"], bare


def _facts(app, sid: str) -> dict:
    from iron_jarvis.harness import sessions as S

    row = S.get_row(app.state.platform.engine, sid)
    return json.loads(row.setup_json or "{}").get("git") or {}


def _pressed_rows(app) -> list[dict]:
    return [dict(e.payload) for e in app.state.platform.event_bus.history if e.type == "phone.pressed"]


async def test_push_and_open_a_pull_request_go_through_the_door_and_name_the_phone(setup, tmp_path, fake_gh):
    app, door = setup
    sid, wt, branch, bare = await _committed_session(app, tmp_path)
    c = await paired(door)
    async with aclosing(c):
        st = await c.get(f"/api/build/sessions/{sid}/git")
        assert st.status_code == 200, st.text
        pushed = await c.post(f"/api/build/sessions/{sid}/git/push", headers=SAME)
        assert pushed.status_code == 200, pushed.text
        assert git("rev-parse", f"refs/heads/{branch}", cwd=bare) == git("rev-parse", "HEAD", cwd=wt)
        draft = (await c.get(f"/api/build/sessions/{sid}/git")).json()["pr_draft"]
        pr = await c.post(f"/api/build/sessions/{sid}/git/pr", json=draft, headers=SAME)
        assert pr.status_code == 200, pr.text
        assert pr.json()["url"] == "https://github.com/acme/proj/pull/7"
        seen = fake_gh.read()
        assert (seen["title"], seen["base"], seen["head"]) == ("Make x two", "main", branch)
        # G2: the session's record and what the screens show.
        kept = _facts(app, sid)
        assert kept["pushed_on"] == "Pocket" and kept["pr_on"] == "Pocket"
        lines = ["Pushed, pressed on Pocket.", "Pull request opened, pressed on Pocket."]
        after = (await c.get(f"/api/build/sessions/{sid}/git")).json()
        assert after["pressed"] == lines
        nights = await c.get("/api/build/night/summaries")
        assert nights.status_code == 200
    # a night's row reads the same record (routes/night._session_facts)
    from iron_jarvis.daemon.routes.night import _session_facts

    assert _session_facts(app.state.platform.engine, [sid])[sid]["pressed"] == lines
    # the activity record: one row per press, the phone named, never a key
    rows = _pressed_rows(app)
    assert [(r["action"], r["name"], r["thread_id"], r["branch"]) for r in rows] == [
        ("push", "Pocket", sid, branch), ("pull_request", "Pocket", sid, branch),
    ]
    assert rows[1]["url"] == "https://github.com/acme/proj/pull/7"
    assert INSTALL not in json.dumps(rows)


async def test_the_same_press_on_the_pc_names_no_phone_and_empties_the_phones_name(setup, tmp_path, fake_gh):
    app, door = setup
    sid, wt, _branch, _bare = await _committed_session(app, tmp_path)
    c = await paired(door)
    async with aclosing(c):
        assert (await c.post(f"/api/build/sessions/{sid}/git/push", headers=SAME)).status_code == 200
    assert _facts(app, sid)["pushed_on"] == "Pocket"
    (wt / "app.py").write_bytes(b"x = 3\n")
    async with pc_client(app) as pc:
        assert (await pc.post(f"/build/sessions/{sid}/git/commit", json={"message": "three"})).status_code == 200
        again = await pc.post(f"/build/sessions/{sid}/git/push")
        assert again.status_code == 200, again.text
        st = (await pc.get(f"/build/sessions/{sid}/git")).json()
    assert "pushed_on" not in _facts(app, sid)
    assert st["pressed"] == []
    assert [r["action"] for r in _pressed_rows(app)] == ["push"]


async def test_merge_from_the_phone_is_named_and_a_refused_press_adds_no_row(setup, tmp_path):
    app, door = setup
    sid, _wt, branch, _bare = await _committed_session(app, tmp_path)
    c = await paired(door)
    async with aclosing(c):
        # no gh installed: Open a pull request is refused in words, no row
        refused = await c.post(f"/api/build/sessions/{sid}/git/pr", json={"title": "t", "body": ""},
                               headers=SAME)
        assert refused.status_code == 409, refused.text
        assert _pressed_rows(app) == []
        merged = await c.post(f"/api/build/sessions/{sid}/git/merge", headers=SAME)
        assert merged.status_code == 200, merged.text
    assert _facts(app, sid)["merged_on"] == "Pocket"
    assert [(r["action"], r["branch"]) for r in _pressed_rows(app)] == [("merge", branch)]


def test_the_lines_the_screens_show_come_from_the_record_only():
    assert P.pressed_lines({"pushed_on": "Pocket", "merged_on": "Tablet"}) == [
        "Pushed, pressed on Pocket.", "Merged, pressed on Tablet.",
    ]
    assert P.pressed_lines({}) == [] and P.pressed_lines(None) == []
    # a press made on the PC empties the field; nothing is kept for the others
    assert P.facts_for("push") == {"pushed_on": ""}
    assert P.facts_for("commit") == {}
    # the record keeps the names (``branches.GIT_KEYS``)
    assert {"pushed_on", "pr_on", "merged_on"} <= set(B.GIT_KEYS)


async def test_the_coding_view_opens_on_the_phone(setup):
    _app, door = setup
    assert A.page_allowed("/chat", {"view": ["code"]})
    c = await paired(door)
    async with aclosing(c):
        r = await c.get("/chat?view=code")
        # the dashboard is not running in this test: the door tried to load
        # the page (502) instead of answering "Open this on your PC"
        assert A.ON_YOUR_PC not in r.text and r.status_code in (200, 502, 503), r.text


# --------------------------------------------------------------------------- #
# G6 a phone signed in more than a day ago does not push, open or merge
# --------------------------------------------------------------------------- #


async def test_a_phone_signed_in_over_a_day_ago_cannot_push_open_a_pull_request_or_merge(
        setup, tmp_path, fake_gh, now):
    app, door = setup
    sid, wt, branch, bare = await _committed_session(app, tmp_path)
    c = await paired(door)
    now[0] += timedelta(days=2)
    words = P.stale_words("Pocket")
    async with aclosing(c):
        for path, body in (("push", None), ("pr", {"title": "t", "body": ""}), ("merge", None)):
            r = await c.post(f"/api/build/sessions/{sid}/git/{path}", json=body, headers=SAME)
            assert r.status_code == 403, (path, r.text)
            assert r.json()["detail"] == words
        # nothing reached the remote, GitHub or the main folder; nothing named, no row
        assert git("for-each-ref", "--format=%(refname)", "refs/heads/", cwd=bare) == "refs/heads/main"
        assert "title" not in fake_gh.read()
        kept = _facts(app, sid)
        assert not ({"pushed_on", "pr_on", "merged_on", "pushed_at", "merged_at"} & set(kept))
        assert _pressed_rows(app) == []
        # the PC still may
        async with pc_client(app) as pc:
            assert (await pc.post(f"/build/sessions/{sid}/git/push")).status_code == 200
        assert git("rev-parse", f"refs/heads/{branch}", cwd=bare) == git("rev-parse", "HEAD", cwd=wt)
        # signed in again (a new code typed on the same phone): it may again
        code, _ = door.codes.make()
        again = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=SAME)
        assert again.status_code == 303, again.text
        merged = await c.post(f"/api/build/sessions/{sid}/git/merge", headers=SAME)
        assert merged.status_code == 200, merged.text
    assert _facts(app, sid)["merged_on"] == "Pocket"
    assert [r["action"] for r in _pressed_rows(app)] == ["merge"]


def _route_path(template: str) -> str:
    return re.sub(r"\{[^}]+\}", "made-up-id", template)


@pytest.mark.parametrize("route", sorted(P.FRESH_ROUTES), ids=lambda r: r[1])
async def test_every_push_or_merge_door_asks_first_on_a_stale_phone(setup, now, route):
    """Each route in ``FRESH_ROUTES`` refuses a stale phone BEFORE it reads
    anything (a made-up session is a 403 in words, not a 404), and a phone
    signed in under a day goes past that question (whatever the route then
    says about a made-up session, it is not those words)."""
    app, door = setup
    method, template = route
    words = P.stale_words("Pocket")
    c = await paired(door)
    async with aclosing(c):
        fresh = await c.request(method, "/api" + _route_path(template), json={}, headers=SAME)
        assert words not in fresh.text, fresh.text
        now[0] += timedelta(days=2)
        stale = await c.request(method, "/api" + _route_path(template), json={}, headers=SAME)
        assert stale.status_code == 403, stale.text
        assert stale.json()["detail"] == words
    assert _pressed_rows(app) == []
    # the PC is never asked
    async with pc_client(app) as pc:
        r = await pc.request(method, _route_path(template), json={})
        assert words not in r.text and r.status_code != 403, r.text


#: A route of the kind: it pushes, opens a pull request or merges.
_KIND_PATH = re.compile(r"/git/(push|pr|merge)$|/land$|/land/\{[^}]+\}/undo$|/pr-comments/send$")
_KIND_CALL = re.compile(r"\bB\.push\(|\bB\.merge\(|create_pr\(|folder_push\(|folder_pr\(|\bL\.undo\(|"
                        r"\bawait land\(|\bawait undo\(|push_fix\(|"
                        # 25-c: a merge started through 25-a's own start
                        # (``routes/merge_any.start`` → ``start_landing``).
                        r"\bstart_landing\(|\bawait start\(")


def test_every_push_or_merge_route_the_door_lets_through_is_held_to_the_day(setup):
    """Closes the kind: every route the phone's door lets through that
    pushes, opens a pull request or merges (by its address, or by what its
    handler calls) is in ``FRESH_ROUTES``, and each of those asks
    ``presses.refusal`` first."""
    app, _door = setup
    found: dict[tuple[str, str], str] = {}
    for r in app.routes:
        path = getattr(r, "path", "")
        for m in getattr(r, "methods", None) or ():
            if m == "GET" or (m, path) not in C.ALLOWED:
                continue
            src = inspect.getsource(r.endpoint)
            if _KIND_PATH.search(path) or _KIND_CALL.search(src):
                found[(m, path)] = src
    assert set(found) == set(P.FRESH_ROUTES), sorted(set(found) ^ set(P.FRESH_ROUTES))
    for key, src in found.items():
        fn = ast.parse(textwrap.dedent(src)).body[0]
        first = next(st for st in fn.body if not isinstance(st, ast.ImportFrom)
                     and not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant)))
        # ``if (no := refusal("<press>")) is not None: return no``, before anything else
        assert isinstance(first, ast.If), (key, ast.unparse(first))
        call = first.test.left.value if isinstance(first.test, ast.Compare) else None
        assert isinstance(call, ast.Call) and ast.unparse(call.func) in ("refusal", "P.refusal"), (key, ast.unparse(first))
        assert [a.value for a in call.args] == [P.FRESH_ROUTES[key]], (key, ast.unparse(first))
        assert isinstance(first.body[0], ast.Return), key


def test_the_press_question_is_the_phones_only_and_fails_closed():
    from iron_jarvis.phone.context import as_phone

    assert P.waits("push") == ""  # on the PC
    with as_phone("ph1", "Pocket", True):
        assert P.waits("push") == ""
    with as_phone("ph1", "Pocket", False):
        assert P.waits("push") == P.stale_words("Pocket")
        assert P.waits("commit") == "" and P.waits("discard") == ""
        assert all(P.waits(a) for a in P.FRESH_PRESSES)
    assert set(P.FRESH_ROUTES.values()) == set(P.FRESH_PRESSES)


# --------------------------------------------------------------------------- #
# G7 a night's Merge all pressed on the phone gets its row
# --------------------------------------------------------------------------- #


async def test_merge_all_pressed_on_the_phone_gets_its_row_and_a_refused_one_none(setup, monkeypatch):
    from fastapi.responses import JSONResponse

    from iron_jarvis.daemon.routes import night_land as NL

    app, door = setup
    answers = [JSONResponse(status_code=409, content={"detail": "Nothing is ready to merge."}),
               JSONResponse(status_code=202, content={"merge": {"id": "land_x"}})]

    async def fake_land(d, night, preview_id):
        return answers.pop(0)

    monkeypatch.setattr(NL, "land", fake_land)
    c = await paired(door)
    async with aclosing(c):
        refused = await c.post("/api/build/night/summaries/2026-11-21/land", json={"preview_id": "lp_1"},
                               headers=SAME)
        assert refused.status_code == 409, refused.text
        assert _pressed_rows(app) == []
        started = await c.post("/api/build/night/summaries/2026-11-21/land", json={"preview_id": "lp_1"},
                               headers=SAME)
        assert started.status_code == 202, started.text
    rows = _pressed_rows(app)
    assert [(r["action"], r["name"], r["where"]) for r in rows] == [("merge_all", "Pocket", "night")]
    # pressed on the PC: no row
    answers.append(JSONResponse(status_code=202, content={"merge": {"id": "land_y"}}))
    async with pc_client(app) as pc:
        r = await pc.post("/build/night/summaries/2026-11-21/land", json={"preview_id": "lp_1"})
        assert r.status_code == 202, r.text
    assert len(_pressed_rows(app)) == 1


async def test_the_undo_of_merge_all_pressed_on_the_phone_gets_its_row_and_a_refused_one_none(setup, monkeypatch):
    """Review round 2: the night's Undo publishes ``phone.pressed`` for an Undo
    that went through on a phone (a dict answer), none for a refusal, none
    for the same Undo pressed on the PC."""
    from fastapi.responses import JSONResponse

    from iron_jarvis.daemon.routes import night_land as NL

    app, door = setup
    answers: list = [JSONResponse(status_code=409, content={"detail": "This merge is still running."}),
                     {"undone": True, "how": "revert"}]

    async def fake_undo(d, record_id, how):
        return answers.pop(0)

    monkeypatch.setattr(NL, "undo", fake_undo)
    c = await paired(door)
    async with aclosing(c):
        refused = await c.post("/api/build/night/land/land_x/undo", json={"how": "revert"}, headers=SAME)
        assert refused.status_code == 409, refused.text
        assert _pressed_rows(app) == []
        done = await c.post("/api/build/night/land/land_x/undo", json={"how": "revert"}, headers=SAME)
        assert done.status_code == 200, done.text
    rows = _pressed_rows(app)
    assert [(r["action"], r["press"], r["name"], r["where"]) for r in rows] == [
        ("merge_all_undo", "Undo of Merge all", "Pocket", "night")]
    answers.append({"undone": True, "how": "revert"})
    async with pc_client(app) as pc:
        r = await pc.post("/build/night/land/land_y/undo", json={"how": "revert"})
        assert r.status_code == 200, r.text
    assert len(_pressed_rows(app)) == 1


async def test_build_code_presses_on_the_phone_are_named_in_the_record_and_get_a_row(
        setup, tmp_path, fake_gh, monkeypatch):
    """Review round 2: Build › Code's Push and Merge pressed on a paired phone
    (``routes/build_app_git._pressed``) keep the phone's name in the
    session's git record and publish one ``phone.pressed`` row each, with
    ``where: build_code`` and the branch; a refused press adds none; the same
    press on the PC adds none."""
    from iron_jarvis.hosted import service as HS
    from iron_jarvis.hosted import store as HSTORE

    from ._build_app_helpers_v1409 import stop_all
    from .test_build_app_history_v1418 import fake_tool

    app, door = setup
    repo = make_repo(tmp_path / "proj")
    bare = _github_remote(tmp_path, repo)
    git("update-ref", "refs/remotes/origin/main", "refs/heads/main", cwd=repo)
    fake_tool(HS.service_for(app.state.platform), monkeypatch)
    try:
        async with pc_client(app) as pc:
            made = await pc.post("/build/app/sessions", json={"harness": "codex", "folder": str(repo),
                                                              "branch": True})
            assert made.status_code == 201, made.text
            sid, branch, wt = made.json()["id"], made.json()["git"]["branch"], Path(made.json()["folder"])
            (wt / "app.py").write_bytes(b"x = 3\n")
            done = await pc.post(f"/build/app/sessions/{sid}/git/commit", json={"message": "Make x three"})
            assert done.status_code == 200, done.text
        assert _pressed_rows(app) == []
        c = await paired(door)
        async with aclosing(c):
            missing = await c.post("/api/build/app/sessions/no_such_session/git/push", headers=SAME)
            assert missing.status_code == 404, missing.text
            assert _pressed_rows(app) == []
            pushed = await c.post(f"/api/build/app/sessions/{sid}/git/push", headers=SAME)
            assert pushed.status_code == 200, pushed.text
            merged = await c.post(f"/api/build/app/sessions/{sid}/git/merge", headers=SAME)
            assert merged.status_code == 200, merged.text
        assert git("rev-parse", f"refs/heads/{branch}", cwd=bare) == git("rev-parse", "HEAD", cwd=wt)
        facts = json.loads(HSTORE.get(app.state.platform.engine, sid).git_json or "{}")
        assert (facts.get("pushed_on"), facts.get("merged_on")) == ("Pocket", "Pocket")
        rows = _pressed_rows(app)
        assert [(r["action"], r["name"], r["where"], r["thread_id"], r["branch"]) for r in rows] == [
            ("push", "Pocket", "build_code", sid, branch), ("merge", "Pocket", "build_code", sid, branch)]
        assert INSTALL not in json.dumps(rows)
        # the same press on the PC: no row, and the phone's name is emptied
        (wt / "app.py").write_bytes(b"x = 4\n")
        async with pc_client(app) as pc:
            assert (await pc.post(f"/build/app/sessions/{sid}/git/commit",
                                  json={"message": "Make x four"})).status_code == 200
            again = await pc.post(f"/build/app/sessions/{sid}/git/push")
            assert again.status_code == 200, again.text
        facts = json.loads(HSTORE.get(app.state.platform.engine, sid).git_json or "{}")
        assert facts.get("pushed_on") == ""
        assert len(_pressed_rows(app)) == 2
    finally:
        await stop_all(app)


def test_every_sentence_this_phase_shows_is_in_the_vocabulary():
    """Review round 2 (G8): the words 11-b puts on screen are in VOCABULARY.md
    in the same release: the press refusal whole, the pressed-on lines, and
    the cards' lead words. CRLF-safe (CI's Windows checkout)."""
    root = Path(__file__).resolve().parents[1]
    vocab = (root / "VOCABULARY.md").read_bytes().decode("utf-8").replace("\r\n", "\n")
    assert P.stale_words("Pocket") in vocab
    for _key, words in P.NOTED.values():
        assert words.format(name="Pocket") in vocab, words
    assert A.card_stale_words("Pocket").split(":")[0] in vocab
    assert A.CARD_PC_ONLY.split(":")[0] in vocab
