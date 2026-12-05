"""R4.31 (phase 27-b of docs/next-leaps/07-coding-github-evidence-scoreboard-
sealed-room.md, idea 27 "Show me it works"): THE CLICK-THROUGH.

When the agent opens, clicks and types its way through a flow in its own
browser, the reply carries "Checked in the browser: N steps": each step's
picture (the JPEG the browser already made for the Browser pane) and what was
done, in Iron Jarvis's own words from the tool call ("Clicked “Save”"),
never the page's text and never what was typed. At most 30 steps keep their
picture; later ones are counted. A helper's steps land on the reply of the
turn it works for. No browser is started for them.

Every action here goes through the REAL page tools (``harness/page_act``,
``harness/page_shot``) and the REAL ``page_browser.AgentBrowsers`` with a
stand-in backend whose JPEG names the page and the action count, so ORDER is
read from the pictures themselves. Whole replies go through the real build
turn route and stream lane with a scripted model.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.harness import evidence as E
from iron_jarvis.harness import page_act as PA
from iron_jarvis.harness import page_browser as PB
from iron_jarvis.harness import page_shot as PS
from iron_jarvis.harness import preview as PV
from tests.test_build_browser_v1376 import CART, DEV, PAGES, FakeBackend

SID = "build:s27b"


class StepBackend(FakeBackend):
    """The v1376 fake browser; its JPEG names where it is and how many
    actions it has made (so each step's picture is its own)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.shots = 0
        self.fail_shot = False

    async def screenshot(self, *, jpeg):
        if not jpeg:
            return await super().screenshot(jpeg=jpeg)
        if self.fail_shot:
            raise RuntimeError("no picture")
        self.shots += 1
        return f"JPEG {self.shots} {self._url}".encode()


@pytest.fixture()
def fake(monkeypatch):
    made: list[StepBackend] = []

    def factory(**kw):
        backend = StepBackend(**kw)
        made.append(backend)
        return backend

    inst = PB.AgentBrowsers(backend_factory=factory)
    inst.made = made  # type: ignore[attr-defined]
    monkeypatch.setattr(PB, "BROWSERS", inst)
    yield inst
    inst.shutdown()


def ctx(tmp_path: Path, session: str = SID) -> Any:
    return SimpleNamespace(session_id=session, turn_id="", workspace=tmp_path,
                           config=SimpleNamespace(home=tmp_path / "home"))


def arm(tmp_path: Path, turn: str = "turn-1", thread: str = SID):
    return E.arm(tmp_path / "home", thread, turn, "", take=False)


async def _flow(tmp_path: Path, session: str = SID) -> list:
    """open, click, type: the three actions of a sign-up check."""
    c = ctx(tmp_path, session)
    token = PV.set_preview(DEV)
    try:
        out = [
            await PA.PageOpenTool().execute({"url": DEV}, c),
            await PA.PageTypeTool().execute({"target": "Email", "text": "someone@example.test", "submit": True}, c),
            await PA.PageClickTool().execute({"target": "Add to cart"}, c),
        ]
    finally:
        PV.reset_preview(token)
    for r in out:
        assert r.ok, r.error
    return out


def _folder(tmp_path: Path, turn: str = "turn-1", thread: str = SID) -> Path:
    folder = E.reply_folder(tmp_path / "home", thread, turn)
    assert folder is not None
    return folder


# --------------------------------------------------------------------------- #
# the steps, in order, with Iron Jarvis's own words
# --------------------------------------------------------------------------- #


async def test_three_actions_give_three_steps_in_order_with_their_words(tmp_path, fake):
    token = arm(tmp_path)
    try:
        await _flow(tmp_path)
        rec = await E.at_end([])
    finally:
        E.reset(token)
    assert rec is not None and rec["kind"] == E.STEPS_KIND and rec["screen"] is False and rec["items"] == []
    steps = rec["steps"]
    assert steps["count"] == 3 and steps["dropped"] == 0 and steps["note"] == ""
    assert [s["n"] for s in steps["items"]] == [1, 2, 3]
    assert [s["words"] for s in steps["items"]] == [
        "Opened localhost:5173",
        "Typed into “Email” and pressed Enter",
        "Clicked “Add to cart”",
    ]
    assert [s["where"] for s in steps["items"]] == ["localhost:5173", "localhost:5173", "localhost:5173/cart"]
    # No browser is started for the steps: the agent's one browser made them.
    assert len(fake.made) == 1
    # Each step's picture is the browser's own JPEG made after THAT action.
    home = tmp_path / "home"
    pics = [E.picture_file(home, SID, "turn-1", f"step-{n:02d}") for n in (1, 2, 3)]
    assert [p.read_bytes() for p in pics] == [
        f"JPEG 1 {DEV}".encode(), f"JPEG 2 {DEV}".encode(), f"JPEG 3 {CART}".encode(),
    ]
    assert all(s["sha"] and len(s["sha"]) == 16 for s in steps["items"])
    # evidence.json names the folder and each picture's file and hash.
    data = json.loads((_folder(tmp_path) / "evidence.json").read_text(encoding="utf-8"))
    assert data["folder"] == str(_folder(tmp_path))
    assert [s["n"] for s in data["steps"]] == [1, 2, 3]
    assert all(Path(s["file"]).is_absolute() and len(s["sha256"]) == 64 for s in data["steps"])


async def test_a_step_never_carries_the_pages_text_or_what_was_typed(tmp_path, fake, monkeypatch):
    # The page's own words for the button are not the call's: the step says
    # the CALL's target, never what the page shows.
    monkeypatch.setitem(PAGES[DEV]["buttons"], "#buy", ("goto", CART))
    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok
        assert (await PA.PageTypeTool().execute({"target": "Notes", "text": "my secret plan for tuesday"}, c)).ok
        assert (await PA.PageClickTool().execute({"css": "#buy"}, c)).ok
        assert (await PA.PageReadTool().execute({}, c)).ok
        rec = await E.at_end([])
    finally:
        PV.reset_preview(ptoken)
        E.reset(token)
    words = [s["words"] for s in rec["steps"]["items"]]
    assert words == ["Opened localhost:5173", "Typed into “Notes”", "Clicked “#buy”", "Read the page"]
    flat = json.dumps(rec) + (_folder(tmp_path) / "evidence.json").read_text(encoding="utf-8")
    assert "secret plan" not in flat
    assert "Your cart" not in flat and "Shop" not in flat  # the page's text


def test_step_words_are_worded_from_the_call():
    assert E.step_words("page_open", {"url": "localhost:5173/signup?token=abc"}) == "Opened localhost:5173/signup"
    assert E.step_words("page_open", {}) == "Opened a page"
    assert E.step_words("page_click", {"target": "Save", "role": "button"}) == "Clicked “Save”"
    assert E.step_words("page_click", {}) == "Clicked"
    assert E.step_words("page_type", {"target": "Email", "text": "x@y.test"}) == "Typed into “Email”"
    assert E.step_words("page_type", {"text": "x"}) == "Typed into a field"
    assert E.step_words("page_screenshot", {}) == "Took a picture of the page"
    assert len(E.step_words("page_click", {"target": "w " * 200})) <= len("Clicked “”") + 80
    assert E.step_words("write_file", {"path": "a.tsx"}) == ""


async def test_the_agents_own_page_picture_is_a_step_too(tmp_path, fake):
    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok
        res = await PS.PageScreenshotTool().execute({}, c)
        assert res.ok, res.error
        rec = await E.at_end([])
    finally:
        PV.reset_preview(ptoken)
        E.reset(token)
    assert [s["words"] for s in rec["steps"]["items"]] == ["Opened localhost:5173", "Took a picture of the page"]


# --------------------------------------------------------------------------- #
# the cap, failures, the end, and who owns a step
# --------------------------------------------------------------------------- #


async def test_step_31_is_dropped_and_counted(tmp_path, fake):
    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok
        for _ in range(E.MAX_STEPS + 2):  # 33 actions in all
            assert (await PA.PageReadTool().execute({}, c)).ok
        rec = await E.at_end([])
    finally:
        PV.reset_preview(ptoken)
        E.reset(token)
    steps = rec["steps"]
    assert len(steps["items"]) == E.MAX_STEPS == 30
    assert steps["count"] == 33 and steps["dropped"] == 3
    assert steps["note"] == E.STEPS_PAST_MANY.format(keep=30, n=3)
    home = tmp_path / "home"
    assert E.picture_file(home, SID, "turn-1", "step-30") is not None
    assert not (_folder(tmp_path) / E.STEPS_DIR / "31.jpg").exists()
    assert sorted(p.name for p in (_folder(tmp_path) / E.STEPS_DIR).iterdir()) == [f"{n:02d}.jpg" for n in range(1, 31)]
    # The route never serves past 30.
    assert E.picture_file(home, SID, "turn-1", "step-31") is None


async def test_a_failed_action_is_no_step_and_a_missing_picture_is_said(tmp_path, fake):
    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok
        bad = await PA.PageClickTool().execute({"target": "Nothing like this"}, c)
        assert bad.ok is False
        fake.made[0].fail_shot = True
        assert (await PA.PageReadTool().execute({}, c)).ok
        rec = await E.at_end([])
    finally:
        PV.reset_preview(ptoken)
        E.reset(token)
    items = rec["steps"]["items"]
    assert [s["words"] for s in items] == ["Opened localhost:5173", "Read the page"]
    assert items[0]["sha"] and items[1]["sha"] == ""  # never a made-up or older picture
    assert rec["steps"]["note"] == E.STEP_NO_PICTURE_ONE
    assert E.picture_file(tmp_path / "home", SID, "turn-1", "step-02") is None


@pytest.mark.parametrize("problem", [OSError("disk full"), E.PictureProblem("the reply could not be named"),
                                     ValueError("anything else")])
async def test_a_picture_the_browser_gave_but_that_could_not_be_kept_is_said_so(tmp_path, fake, monkeypatch,
                                                                              problem):
    """Review of 27-b: the browser DID give a picture; keeping it failed
    (the disk full, the file held, the folder not named, anything). The step
    stays on the record, numbered, with no picture, and the sentence says the
    picture could not be kept: never "the browser gave none"."""
    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok

        def broken(*a, **kw):
            raise problem

        monkeypatch.setattr(E, "_save_step", broken)
        assert (await PA.PageReadTool().execute({}, c)).ok
        rec = await E.at_end([])
    finally:
        PV.reset_preview(ptoken)
        E.reset(token)
    steps = rec["steps"]
    assert [(s["n"], s["words"], bool(s["sha"])) for s in steps["items"]] == [
        (1, "Opened localhost:5173", True), (2, "Read the page", False)]
    assert steps["count"] == 2
    assert steps["note"] == E.STEP_UNKEPT_ONE
    assert "gave none" not in steps["note"]
    assert E.picture_file(tmp_path / "home", SID, "turn-1", "step-02") is None


async def test_steps_with_no_picture_and_unkept_pictures_are_each_said_for_what_they_are(tmp_path, monkeypatch):
    token = arm(tmp_path)
    try:
        real = E._save_step

        def sometimes(home, thread, turn, n, jpeg, item):
            if jpeg == b"bad":
                raise OSError("held")
            return real(home, thread, turn, n, jpeg, item)

        monkeypatch.setattr(E, "_save_step", sometimes)
        for frame in (b"J1", b"", b"bad", b"", b"bad", b"bad", b"J7"):
            await E.add_step("page_read", {}, PB.ActResult(url=DEV, frame=frame, frame_at=1.0), key=SID)
        rec = await E.at_end([])
    finally:
        E.reset(token)
    steps = rec["steps"]
    assert steps["count"] == 7 and [s["n"] for s in steps["items"]] == list(range(1, 8))
    assert [bool(s["sha"]) for s in steps["items"]] == [True, False, False, False, False, False, True]
    assert steps["note"] == " ".join([E.STEP_NO_PICTURE_MANY.format(n=2), E.STEP_UNKEPT_MANY.format(n=3)])
    # Kept on the line through the whitelist, and the internal mark never is.
    saved = E.saved_record(rec)["steps"]
    assert saved["note"] == steps["note"] and all("unkept" not in s for s in saved["items"])
    assert all("unkept" not in s for s in steps["items"])


async def test_a_step_after_the_replys_end_is_not_kept(tmp_path, fake):
    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok
        rec = await E.at_end([])
        assert (await PA.PageReadTool().execute({}, c)).ok  # a helper still going
    finally:
        PV.reset_preview(ptoken)
        E.reset(token)
    assert rec["steps"]["count"] == 1
    assert sorted(p.name for p in (_folder(tmp_path) / E.STEPS_DIR).iterdir()) == ["01.jpg"]


async def test_no_turn_armed_keeps_nothing(tmp_path, fake):
    await _flow(tmp_path)
    assert not (tmp_path / "home" / E.DIRNAME).exists()


async def test_another_sessions_browser_is_never_this_replys_step(tmp_path, fake):
    token = arm(tmp_path)
    try:
        await _flow(tmp_path, session="build:another")
        rec = await E.at_end([])
    finally:
        E.reset(token)
    assert rec is None


async def test_a_helpers_steps_land_on_its_parents_reply(tmp_path, fake):
    from iron_jarvis.harness import helpers as H

    token = arm(tmp_path)
    parent = H.HelperParent(session_id=SID, folder="", provider="anthropic", model="m")
    htoken = H.HELPER_PARENT.set(parent)
    try:
        # The helper's calls run under its own session id; its browser is
        # the session's (browser_key), and so is the reply its steps join.
        await _flow(tmp_path, session="helper-session-9")
    finally:
        H.HELPER_PARENT.reset(htoken)
    try:
        assert (await PA.PageReadTool().execute({}, ctx(tmp_path))).ok  # the parent's own
        rec = await E.at_end([])
    finally:
        E.reset(token)
    assert fake.open_keys() == [SID]
    assert [s["n"] for s in rec["steps"]["items"]] == [1, 2, 3, 4]
    assert rec["steps"]["items"][-1]["words"] == "Read the page"


async def test_steps_in_parallel_keep_one_number_each_and_every_record(tmp_path, monkeypatch):
    """Helpers act at once: each step gets its own number and its own line
    in evidence.json (numbered and written under the turn's step lock; the
    file under its own)."""
    token = arm(tmp_path)
    try:
        st = E.TURN.get()
        gate = threading.Event()
        real = E._save_step
        threads: list[str] = []

        def slow_save(*a, **kw):
            threads.append(threading.current_thread().name)
            gate.wait(5)
            return real(*a, **kw)

        monkeypatch.setattr(E, "_save_step", slow_save)
        results = [PB.ActResult(url=DEV, frame=f"J{i}".encode(), frame_at=1.0) for i in range(8)]
        tasks = [asyncio.ensure_future(E.add_step("page_read", {}, r, key=SID)) for r in results]
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*tasks)
        # Frames are written off the loop.
        assert threads and all(t != threading.main_thread().name for t in threads)
        rec = await E.at_end([])
        assert st.steps_closed
    finally:
        E.reset(token)
    assert [s["n"] for s in rec["steps"]["items"]] == list(range(1, 9))
    data = json.loads((_folder(tmp_path) / "evidence.json").read_text(encoding="utf-8"))
    assert [s["n"] for s in data["steps"]] == list(range(1, 9))
    kept = {E.picture_file(tmp_path / "home", SID, "turn-1", f"step-{n:02d}").read_bytes() for n in range(1, 9)}
    assert kept == {f"J{i}".encode() for i in range(8)}


async def test_the_reply_end_waits_for_a_step_being_written(tmp_path, monkeypatch):
    """The end closes the steps under the same lock a step is numbered and
    written under: a step half written is on the record, never lost."""
    token = arm(tmp_path)
    try:
        gate = threading.Event()
        entered = threading.Event()
        order: list[str] = []
        real = E._save_step
        real_close = E._close_steps

        def slow_save(*a, **kw):
            entered.set()
            gate.wait(5)
            out = real(*a, **kw)
            order.append("step written")
            return out

        async def close(st):
            out = await real_close(st)
            order.append("steps closed")
            return out

        monkeypatch.setattr(E, "_save_step", slow_save)
        monkeypatch.setattr(E, "_close_steps", close)
        step = asyncio.ensure_future(E.add_step("page_read", {}, PB.ActResult(url=DEV, frame=b"J"), key=SID))
        # The step holds its lock and is in its write (an event, not a time).
        assert await asyncio.to_thread(entered.wait, 5)
        end = asyncio.ensure_future(E.at_end([]))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not end.done()  # held by the step being written
        gate.set()
        await step
        rec = await end
    finally:
        E.reset(token)
    # ORDER, not seconds: the end closed the steps only after the write.
    assert order == ["step written", "steps closed"]
    assert rec["steps"]["count"] == 1 and rec["steps"]["items"][0]["sha"]


# --------------------------------------------------------------------------- #
# with the before and after pictures, Show me, the branch, the trash, the keep
# --------------------------------------------------------------------------- #


def test_the_record_is_whitelisted():
    good = {"kind": "steps", "screen": False, "items": [], "note": "",
            "steps": {"count": 2, "dropped": 0, "note": "",
                      "items": [{"n": 1, "words": "Clicked “Save”", "where": "localhost:5173",
                                 "at": "2026-12-04T10:00:00+00:00", "sha": "0123456789abcdef", "extra": "x"},
                                {"n": 1, "words": "dup"}, {"n": 31, "words": "past"}, {"n": True, "words": "b"},
                                "junk", {"n": 2, "words": "Read the page", "sha": "zz<script>"}]}}
    rec = E.saved_record(good)
    assert rec["kind"] == "steps" and rec["screen"] is False
    assert [(s["n"], s["words"], s["sha"]) for s in rec["steps"]["items"]] == [
        (1, "Clicked “Save”", "0123456789abcdef"), (2, "Read the page", "c"),
    ]
    assert "extra" not in rec["steps"]["items"][0]
    assert E.saved_record({"kind": "steps", "screen": False, "steps": {"count": 0, "items": []}}) is None
    assert E.saved_record({"kind": "steps", "screen": False}) is None
    # A steps record never reads as a changed screen (no Show me), and a
    # pictures record keeps its steps.
    assert E.changed_screen(good) is False
    pics = {"kind": "pictures", "screen": True, "items": [], "note": "", "steps": good["steps"]}
    assert E.changed_screen(pics) is True and E.saved_record(pics)["steps"]["count"] == 2
    # A count never says fewer than the steps kept plus those past them.
    assert E.saved_steps({"count": 1, "dropped": 4, "items": [{"n": 1}]})["count"] == 5


async def test_a_screen_change_and_steps_share_one_record_and_one_folder(tmp_path, fake, monkeypatch):
    """A reply that took its before (asked) for a screen write that then did
    not land: the before goes, the steps stay."""
    from iron_jarvis.platform import build_platform
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.permissions import PermissionEngine

    p = build_platform(str(tmp_path / "home"))
    perms = PermissionEngine({**p.config.permissions, "edit_file": "allow"})
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "App.tsx").write_text("<button>old</button>", encoding="utf-8")
    wctx = ToolContext(workspace=ws, session_id=SID, agent_run_id="r-27b", config=p.config,
                       event_bus=p.event_bus, engine=p.engine)
    taken: list[str] = []

    async def fake_take(address, *, limit_s):
        taken.append(address)
        return b"PNG-before", [], "2026-12-04T10:00:00+00:00"

    monkeypatch.setattr(E, "_take", fake_take)
    token = E.arm(p.config.home, SID, "turn-1", DEV, take=True)
    try:
        await _flow(tmp_path)
        res = await p.registry.invoke(
            "edit_file", {"path": "src/App.tsx", "old": "not in the file", "new": "x"}, wctx, perms,
        )
        assert res.ok is False
        folder = E.reply_folder(p.config.home, SID, "turn-1")
        assert (folder / "before.png").exists()
        rec = await E.at_end([])
    finally:
        E.reset(token)
    assert taken == [DEV]
    assert rec["kind"] == E.STEPS_KIND and rec["steps"]["count"] == 3
    assert not (folder / "before.png").exists()
    assert sorted(x.name for x in (folder / E.STEPS_DIR).iterdir()) == ["01.jpg", "02.jpg", "03.jpg"]
    data = json.loads((folder / "evidence.json").read_text(encoding="utf-8"))
    assert data.get("items") == [] and [s["n"] for s in data["steps"]] == [1, 2, 3]


async def test_with_a_screen_change_the_pictures_record_carries_the_steps(tmp_path, fake):
    token = arm(tmp_path)
    try:
        await _flow(tmp_path)
        rec = await E.at_end(["src/App.tsx"])  # the reply's files: a screen file
    finally:
        E.reset(token)
    assert rec["kind"] == E.KIND and rec["screen"] is True and rec["items"] == []
    assert rec["steps"]["count"] == 3
    assert E.saved_record(rec) == rec


async def test_show_me_keeps_the_replys_steps(tmp_path, fake, monkeypatch):
    async def fake_take(address, *, limit_s):
        return b"PNG-after", [], "2026-12-04T10:00:00+00:00"

    monkeypatch.setattr(E, "_take", fake_take)
    token = arm(tmp_path)
    try:
        await _flow(tmp_path)
        mark = await E.at_end(["src/App.tsx"])
    finally:
        E.reset(token)
    rec = await E.take_after_now(tmp_path / "home", SID, "turn-1", DEV, mark)
    assert [i["id"] for i in rec["items"]] == ["after"]
    assert rec["steps"] == mark["steps"]


def test_a_branched_copy_keeps_the_count_never_the_pictures():
    steps = {"count": 2, "dropped": 0, "note": "",
             "items": [{"n": 1, "words": "Opened localhost:5173", "where": "", "at": "", "sha": "ab"},
                       {"n": 2, "words": "Read the page", "where": "", "at": "", "sha": "cd"}]}
    only = {"role": "assistant", "turnId": "t", "evidence": {"kind": "steps", "screen": False, "items": [],
                                                             "note": "", "steps": steps}}
    mark = {"role": "assistant", "turnId": "u", "evidence": {"kind": "pictures", "screen": True, "items": [],
                                                             "note": "", "beforeNote": E.NOT_ASKED_WORDS,
                                                             "steps": steps}}
    a, b = E.copied_lines([only, mark])
    assert a["evidence"] == {"kind": "steps", "screen": False, "items": [], "note": "",
                             "steps": {"count": 2, "dropped": 0, "items": [], "note": E.BRANCHED_WORDS}}
    assert b["evidence"]["beforeNote"] == E.NOT_ASKED_WORDS and b["evidence"]["steps"]["items"] == []
    assert E.saved_record(a["evidence"]) == a["evidence"]


async def test_steps_go_to_the_trash_with_the_session_and_are_kept_with_the_newest_replies(tmp_path, fake):
    home = tmp_path / "home"
    for i in range(E.KEEP_REPLIES + 2):
        token = arm(tmp_path, turn=f"t{i:02d}")
        try:
            assert await E.add_step("page_read", {}, PB.ActResult(url=DEV, frame=b"J"), key=SID) is None
            await E.at_end([])
        finally:
            E.reset(token)
        # the prune orders by evidence.json's time: make each one later
        mark = E.reply_folder(home, SID, f"t{i:02d}") / "evidence.json"
        import os

        os.utime(mark, ns=(i * 10**9 + 10**18, i * 10**9 + 10**18))
    token = arm(tmp_path, turn="t99")
    try:
        await E.add_step("page_read", {}, PB.ActResult(url=DEV, frame=b"J"), key=SID)
        await E.at_end([])
    finally:
        E.reset(token)
    names = sorted(p.name for p in E.session_folder(home, SID).iterdir() if p.is_dir())
    assert len(names) == E.KEEP_REPLIES and "t99" in names and "t00" not in names
    moved = E.trash_session_evidence(home, SID)
    assert moved and (Path(moved) / "t99" / E.STEPS_DIR / "01.jpg").exists()
    assert not E.session_folder(home, SID).exists()


async def test_the_page_tools_answer_the_model_without_the_steps_picture(tmp_path, fake):
    """The steps go to the USER only: no tool result carries a step's
    picture or its words."""
    token = arm(tmp_path)
    try:
        out = await _flow(tmp_path)
    finally:
        E.reset(token)
    for r in out:
        assert not getattr(r, "images", None)
        assert "JPEG" not in (r.output or "") and "JPEG" not in json.dumps(r.data or {})


# --------------------------------------------------------------------------- #
# through the real build turn route and the real stream lane
# --------------------------------------------------------------------------- #


def _calls(*pairs):
    from iron_jarvis.providers.adapters.base import ToolCall

    return [ToolCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(pairs)]


async def _get_with_type(app, path: str) -> tuple[int, str, bytes]:
    from tests.test_build_sessions_v1367 import _scope

    sent = {"done": False}

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    got: dict[str, Any] = {"status": 0, "type": "", "body": []}

    async def send(msg):
        if msg["type"] == "http.response.start":
            got["status"] = msg["status"]
            for k, v in msg.get("headers", []):
                if k.lower() == b"content-type":
                    got["type"] = v.decode()
        elif msg["type"] == "http.response.body":
            got["body"].append(msg.get("body", b""))

    await asyncio.wait_for(app({**_scope(path, b""), "method": "GET", "query_string": b""}, receive, send), 60)
    return got["status"], got["type"], b"".join(got["body"])


async def test_a_checked_flow_is_on_the_reply_and_replays_after_a_restart(tmp_path, monkeypatch, fake):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import Script, asgi, frames_of, messages_of, new_session, open_turn, wire

    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    sid = new_session(app, work)["id"]
    wire(app, Script([
        _calls(("page_open", {"url": DEV})),
        _calls(("page_type", {"target": "Email", "text": "someone@example.test"})),
        _calls(("page_click", {"target": "Add to cart"})),
    ]))
    status, raw = await open_turn(app, sid, {"text": "Check the cart works.", "turn_id": "t-flow",
                                             "preview_url": DEV}, timeout=120.0)
    assert status == 200, raw
    done = [d for e, d in frames_of(raw) if e == "done"]
    assert done, raw[-800:]
    line = [m for m in messages_of(app, sid) if m.get("role") == "assistant" and m.get("turnId") == "t-flow"][-1]
    ev = line["evidence"]
    assert done[-1]["evidence"] == ev
    assert ev["kind"] == E.STEPS_KIND and ev["steps"]["count"] == 3
    assert [s["words"] for s in ev["steps"]["items"]] == [
        "Opened localhost:5173", "Typed into “Email”", "Clicked “Add to cart”",
    ]
    # Show me is not for a reply that changed no screen file.
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/evidence", {"turn_id": "t-flow",
                                                                             "preview_url": DEV})
    assert status == 409 and body["detail"] == "That reply changed no screen file, so there is no picture to take for it."
    # The next day: a new Iron Jarvis on the same home replays it.
    again = create_app(str(tmp_path / "home"))
    status, view = await asgi(again, "GET", f"/build/sessions/{sid}")
    assert status == 200, view
    kept = [m for m in view["messages"] if m.get("turnId") == "t-flow" and m["role"] == "assistant"][-1]
    assert kept["evidence"] == ev
    for n, want in ((1, f"JPEG 1 {DEV}"), (3, f"JPEG 3 {CART}")):
        status, kind, body = await _get_with_type(again, f"/build/sessions/{sid}/evidence/t-flow/step-{n:02d}")
        assert status == 200 and kind == "image/jpeg" and body == want.encode()
    status, kind, body = await _get_with_type(again, f"/build/sessions/{sid}/evidence/t-flow/step-04")
    assert status == 404


def test_a_step_and_a_picture_saved_at_once_both_stay_in_the_record(tmp_path, monkeypatch):
    """evidence.json is read, changed and written under ONE lock: a step
    being saved in one worker while the before picture is saved in another
    never loses either one's row."""
    home = tmp_path / "home"
    real_read = E._read_json
    reading = threading.Event()
    go_on = threading.Event()
    second_read = threading.Event()
    held = {"first": True}

    def slow_read(folder):
        data = real_read(folder)
        if held["first"]:
            held["first"] = False
            reading.set()
            go_on.wait(5)
        else:
            second_read.set()
        return data

    monkeypatch.setattr(E, "_read_json", slow_read)
    item = {"n": 1, "words": "Read the page", "where": "", "at": "", "sha": ""}
    a = threading.Thread(target=E._save_step, args=(home, SID, "turn-1", 1, b"J", item))
    a.start()
    assert reading.wait(5)
    b = threading.Thread(target=E._save, args=(home, SID, "turn-1", "before", b"P", DEV),
                         kwargs={"at": "2026-12-04T10:00:00+00:00"})
    b.start()
    # With the lock the second writer cannot read until the step is written;
    # without it, it reads now (wait for that read, not a fixed time).
    assert not second_read.wait(2)
    go_on.set()
    a.join(5)
    b.join(5)
    data = json.loads((E.reply_folder(home, SID, "turn-1") / "evidence.json").read_text(encoding="utf-8"))
    assert [s["n"] for s in data["steps"]] == [1]
    assert [i["id"] for i in data["items"]] == ["before"]


async def test_a_stopped_action_is_no_step(tmp_path, fake):
    from iron_jarvis.core.turns import TURNS

    token = arm(tmp_path)
    c = ctx(tmp_path)
    ptoken = PV.set_preview(DEV)
    handle = TURNS.register("t-stop-27b")
    try:
        assert (await PA.PageOpenTool().execute({"url": DEV}, c)).ok
        backend = fake.made[0]
        backend.hang = asyncio.Event()  # never set: the click would wait forever
        stopped = SimpleNamespace(session_id=SID, turn_id="t-stop-27b", workspace=tmp_path,
                                  config=SimpleNamespace(home=tmp_path / "home"))
        call = asyncio.ensure_future(PA.PageClickTool().execute({"target": "Add to cart"}, stopped))
        for _ in range(500):
            if backend.active:
                break
            await asyncio.sleep(0.01)
        assert backend.active == 1
        handle.stop()
        res = await asyncio.wait_for(call, 10)
        assert res.ok is False and res.error == PB.STOPPED
        rec = await E.at_end([])
    finally:
        TURNS.release("t-stop-27b", handle)
        PV.reset_preview(ptoken)
        E.reset(token)
    assert [s["words"] for s in rec["steps"]["items"]] == ["Opened localhost:5173"]
