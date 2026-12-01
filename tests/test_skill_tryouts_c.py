"""The skill tryouts plan, release C: YOUR OWN MODEL CAN DO THIS.

Through the same real app as releases A and B (``tests/test_skill_tryouts_a``):
the real night review, budget, skill learner, orchestrator, runtime, registry,
the Improvements route, the undo route and both chat lanes. The model is
scripted (it records which provider each call went to); the owner's own model
is "ollama qwen3:8b on this PC", made connected by standing in for the local
ladder and the network check (no server runs). Pinned, each with the way it
would fail:

* DONE WHEN: a draft that did the job 3 of 3 is tried three more times on
  the owner's own model (Local only, its steps not counted against the
  night's limit, each judged on the work's own model); the card says "Your
  own model (qwen3:8b on this PC) did it 3 of 3."; once the skill is added,
  Improvements offers "Yes, use it" / "Not now"; Yes records the model in
  the skill, with Undo; then a task and a chat message the skill fits run on
  that model; Undo puts it back;
* at 2 of 3 there is no offer;
* work that already ran on the owner's own model is not tried again there;
* an own model that does not answer makes no offer and blames nothing;
* "Not now" is final for that skill.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session
from iron_jarvis.improve import budget as B
from iron_jarvis.improve import night_review as NR
from iron_jarvis.providers import egress
from iron_jarvis.providers import local as L
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.skills import own_model as OM
from iron_jarvis.skills import tryout as T
from iron_jarvis.skills.loader import read_skill_md
from tests.test_intel_10_checked_drafts import IN_WINDOW
from tests.test_next_leaps_19a_repeats import WORDS
from tests.test_skill_tryouts_a import (  # noqa: F401 - the fixture
    MATCH,
    _chats,
    _proposal,
    _skill_lines,
    _tryout_sessions,
    desk,
)
from tests.test_skill_tryouts_b import MISS, FixRouter

pytestmark = pytest.mark.usefixtures("no_network")

OWN = ("ollama", "qwen3:8b")


@pytest.fixture
def own(desk, monkeypatch):
    """The owner's own model, connected, on this PC."""
    monkeypatch.setattr(L, "local_ladder", lambda mgr, cfg: [{"provider": OWN[0], "model": OWN[1], "size_b": 8}])
    real_stays = egress.stays_on_this_network
    real_place = egress.model_place

    def stays(provider, manager=None, config=None, model=""):
        return True if provider == OWN[0] else real_stays(provider, manager, config, model)

    def place(provider, manager=None, config=None, model=""):
        return egress.PLACE_THIS_PC if provider == OWN[0] else real_place(provider, manager, config, model)

    monkeypatch.setattr(egress, "stays_on_this_network", stays)
    monkeypatch.setattr(egress, "model_place", place)
    mgr = desk.platform.providers
    real_available = mgr.available
    monkeypatch.setattr(mgr, "available", lambda p, *a, **k: True if p == OWN[0] else real_available(p, *a, **k))
    return OWN


class ChatRouter(FixRouter):
    """After the night: every call is a chat reply (recorded, then a plain
    answer with no tool call)."""

    chatting = False

    async def complete(self, **kw):
        if not self.chatting:
            return await super().complete(**kw)
        self.calls.append({"kind": "chat", "provider": kw.get("provider"), "model": kw.get("model")})
        return SimpleNamespace(response=LLMResponse(text="Done.", finish_reason="stop"),
                               provider=kw.get("provider"), model=kw.get("model"))


def _with(desk, verdicts):
    router = ChatRouter(verdicts, [])
    desk.platform.router = router
    desk.router = router
    return router


def _pass(desk, days=0):
    from datetime import timedelta

    return asyncio.run(NR.review_pass(desk.d, now=IN_WINDOW + timedelta(days=days)))


def _items(desk, kind):
    res = desk.client.get("/improvements")
    assert res.status_code == 200
    return [i for i in res.json()["items"] if i["kind"] == kind]


def _add_skill(desk) -> str:
    pid = _proposal(desk).id
    res = desk.client.post(f"/skills/proposals/{pid}/approve", json={})
    assert res.status_code == 200, res.text
    return pid


# --------------------------------------------------------------------------- #
# DONE WHEN
# --------------------------------------------------------------------------- #
def test_your_own_model_did_it_3_of_3_yes_uses_it_and_undo_puts_it_back(desk, own):
    router = _with(desk, [MATCH] * 6)
    _chats(desk)
    _pass(desk)
    prop = _proposal(desk)
    tryout = T.load(prop.tryout_json)
    assert tryout["state"] == T.TRIED and T.own_counts(tryout["own"]) == (3, 3)
    assert ("Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3. "
            "Your own model (qwen3:8b on this PC) did it 3 of 3.") in _skill_lines(desk)
    # Three tries on the work's model, then three on the owner's, Local only.
    sessions = sorted(_tryout_sessions(desk), key=lambda s: s.created_at)
    assert [(s.provider, s.model) for s in sessions] == [("claude-cli", "claude-sonnet-4-6")] * 3 + [OWN] * 3
    assert all(json.loads(s.options_json).get("local_only") is True for s in sessions[3:])
    # Every judging call went to the work's own model; the own model's steps
    # are free and are not counted against the night's limit.
    assert all(c["provider"] == "claude-cli" for c in router.calls if c["kind"] == "judge")
    own_steps = [c for c in router.calls if c["kind"] == "step" and c["provider"] == OWN[0]]
    assert own_steps
    night = NR.night_of(desk.platform.config, IN_WINDOW)
    assert B.requests_tonight(desk.home, night) == len(router.calls) - len(own_steps)
    # No offer while the skill is only a draft, and no Yes before it is added.
    assert _items(desk, "own_model") == []
    early = desk.client.post(f"/skills/proposals/{_proposal(desk).id}/own-model/accept")
    assert early.status_code == 409 and "Add the skill first" in early.text
    assert OM.offered(_proposal(desk)) is not None, "a refused Yes answered the offer"
    pid = _add_skill(desk)
    (offer,) = _items(desk, "own_model")
    assert offer["accept"]["label"] == "Yes, use it" and offer["decline"]["label"] == "Not now"
    assert "qwen3:8b on this PC" in offer["why"] and "3 of 3" in offer["why"]
    # Yes: the skill records the model, one change with Undo.
    res = desk.client.request(offer["accept"]["method"], offer["accept"]["path"], json=offer["accept"]["body"])
    assert res.status_code == 200, res.text
    change_id = res.json()["change_id"]
    skill = desk.platform.skills.get(_proposal(desk).skill_name)
    meta, _body = read_skill_md(skill.dir)
    assert (meta[OM.PROVIDER_KEY], meta[OM.MODEL_KEY]) == OWN
    assert _items(desk, "own_model") == []
    # A TASK the skill fits runs on the owner's model.
    sess = asyncio.run(desk.platform.orchestrator.create_session(WORDS))
    assert (sess.provider, sess.model) == OWN
    assert json.loads(sess.options_json)["own_model"]["skill"] == skill.name
    # A task that names its own model keeps it.
    named = asyncio.run(desk.platform.orchestrator.create_session(WORDS, provider="claude-cli",
                                                                    model="claude-sonnet-4-6"))
    assert named.provider == "claude-cli"
    # A CHAT message of the same task, in a chat that names no model of its
    # own, runs on it too, in both lanes.
    router.chatting = True
    for path in ("/chat", "/chat/stream"):
        before = len(router.calls)
        r = desk.client.post(path, json={"messages": [{"role": "user", "content": WORDS}], "auto_tools": False})
        assert r.status_code == 200, (path, r.text[:300])
        sent = router.calls[before:]
        assert sent and sent[0]["provider"] == OWN[0], (path, sent[:1])
    # The user's own pick for a turn is never switched ("Try again with …",
    # the picker), nor a turn on a chosen account, in either lane.
    for path in ("/chat", "/chat/stream"):
        for extra in ({"provider": "claude-cli", "model": "claude-sonnet-4-6"}, {"model": "claude-sonnet-4-6"}):
            before = len(router.calls)
            desk.client.post(path, json={"messages": [{"role": "user", "content": WORDS}], "auto_tools": False,
                                         **extra})
            assert router.calls[before]["provider"] != OWN[0], (path, extra)
    assert OM.preferred(desk.platform, WORDS) is not None
    # One shared word is not the same task (the repeat rule decides).
    for other in ("can you tell me something about summary please", "what is the capital of peru",
                  "write a summary of this contract for the bank"):
        assert OM.preferred(desk.platform, other) is None, other
    # Undo puts the skill back: the next task keeps its own model.
    assert desk.client.post(f"/undo/{change_id}").status_code == 200
    meta, _body = read_skill_md(skill.dir)
    assert OM.PROVIDER_KEY not in meta and OM.MODEL_KEY not in meta
    again = asyncio.run(desk.platform.orchestrator.create_session(WORDS))
    assert again.provider != OWN[0]
    assert pid


def test_at_2_of_3_there_is_no_offer(desk, own):
    _with(desk, [MATCH] * 3 + [MATCH, MISS, MATCH])
    _chats(desk)
    _pass(desk)
    assert ("Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3. "
            "Your own model (qwen3:8b on this PC) did it 2 of 3.") in _skill_lines(desk)
    _add_skill(desk)
    assert _items(desk, "own_model") == []
    pid = _proposal(desk).id
    assert desk.client.post(f"/skills/proposals/{pid}/own-model/accept").status_code == 409


def test_a_draft_that_missed_is_never_tried_on_your_own_model(desk, own):
    _with(desk, [MISS] * 3)
    _chats(desk)
    _pass(desk)
    assert "own" not in T.load(_proposal(desk).tryout_json)
    assert len(_tryout_sessions(desk)) == 3


def test_work_that_already_ran_on_your_own_model_is_not_tried_there_again(desk, own, monkeypatch):
    _with(desk, [MATCH] * 6)
    real = T.reference_of

    def local_ref(engine, proposal):
        ref = real(engine, proposal)
        if not isinstance(ref, str):
            ref.provider, ref.model = OWN
        return ref

    monkeypatch.setattr(T, "reference_of", local_ref)
    # A second model of the owner's is connected too: still not tried there.
    monkeypatch.setattr(L, "local_ladder", lambda mgr, cfg: [{"provider": OWN[0], "model": OWN[1]},
                                                             {"provider": OWN[0], "model": "llama3:3b"}])
    _chats(desk)
    _pass(desk)
    tryout = T.load(_proposal(desk).tryout_json)
    assert tryout["state"] == T.TRIED and "own" not in tryout


def test_an_own_model_that_does_not_answer_makes_no_offer(desk, own):
    from iron_jarvis.providers.adapters.base import ProviderError

    router = _with(desk, [MATCH] * 6)
    real = router.complete

    async def down(**kw):
        if kw.get("tools") and kw.get("provider") == OWN[0]:
            raise ProviderError("the model server is not connected")
        return await real(**kw)

    router.complete = down
    _chats(desk)
    _pass(desk)
    tryout = T.load(_proposal(desk).tryout_json)
    assert tryout["state"] == T.TRIED and tryout["own"]["state"] == T.NOT_TRIED
    assert ("Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3."
            in _skill_lines(desk))
    _add_skill(desk)
    assert _items(desk, "own_model") == []


def test_not_now_is_final_for_that_skill(desk, own):
    _with(desk, [MATCH] * 6)
    _chats(desk)
    _pass(desk)
    _add_skill(desk)
    (offer,) = _items(desk, "own_model")
    res = desk.client.request(offer["decline"]["method"], offer["decline"]["path"], json=offer["decline"]["body"])
    assert res.status_code == 200
    assert _items(desk, "own_model") == []
    skill = desk.platform.skills.get(_proposal(desk).skill_name)
    meta, _body = read_skill_md(skill.dir)
    assert OM.PROVIDER_KEY not in meta
    with session_scope(desk.engine) as db:
        assert not [s for s in db.exec(select(Session)) if json.loads(s.options_json or "{}").get("own_model")]


def test_a_chosen_model_that_is_not_connected_now_is_never_used(desk, own, monkeypatch):
    _with(desk, [MATCH] * 6)
    _chats(desk)
    _pass(desk)
    _add_skill(desk)
    (offer,) = _items(desk, "own_model")
    desk.client.request(offer["accept"]["method"], offer["accept"]["path"], json=offer["accept"]["body"])
    assert OM.preferred(desk.platform, WORDS)["provider"] == OWN[0]
    mgr = desk.platform.providers
    monkeypatch.setattr(mgr, "available", lambda p, *a, **k: False)
    assert OM.preferred(desk.platform, WORDS) is None
    sess = asyncio.run(desk.platform.orchestrator.create_session(WORDS))
    assert sess.provider != OWN[0]


# --------------------------------------------------------------------------- #
# the independent review's findings
# --------------------------------------------------------------------------- #
def _chosen(desk):
    _with(desk, [MATCH] * 6)
    _chats(desk)
    _pass(desk)
    pid = _add_skill(desk)
    return pid


def test_a_turn_on_a_chosen_account_or_in_a_project_with_a_model_is_never_switched(desk, own):
    from iron_jarvis.daemon import chat_turn as CT

    pid = _chosen(desk)
    OM.choose(desk.platform, pid)

    def body(**kw):
        return SimpleNamespace(messages=[SimpleNamespace(role="user", content=WORDS)], skill="", provider="",
                               model="", account="", **{k: v for k, v in kw.items() if k != "account"}) \
            if "account" not in kw else SimpleNamespace(messages=[SimpleNamespace(role="user", content=WORDS)],
                                                        skill="", provider="", model="", account=kw["account"])

    assert asyncio.run(CT.own_model_turn(desk.d, body(), None)) is not None
    assert asyncio.run(CT.own_model_turn(desk.d, body(account="acct_1"), None)) is None
    proj = SimpleNamespace(default_provider="claude-cli", default_model="")
    assert asyncio.run(CT.own_model_turn(desk.d, body(), None, project=proj)) is None
    assert asyncio.run(CT.own_model_turn(desk.d, body(), None, sidebar=True)) is None
    assert asyncio.run(CT.own_model_turn(desk.d, body(), object())) is None  # a coding session


def test_a_second_yes_is_refused_and_changes_nothing_twice(desk, own):
    from iron_jarvis.core.models import UndoJournal

    pid = _chosen(desk)
    OM.choose(desk.platform, pid)
    skill = desk.platform.skills.get(_proposal(desk).skill_name)
    after_first = (skill.dir / "SKILL.md").read_bytes()
    with pytest.raises(OM.OwnModelRefused, match="already answered"):
        OM.choose(desk.platform, pid)
    assert (skill.dir / "SKILL.md").read_bytes() == after_first
    with session_scope(desk.engine) as db:
        assert len([u for u in db.exec(select(UndoJournal)) if u.tool == "skill_update"]) == 1


def test_own_tries_stop_once_the_draft_is_rejected(desk, own):
    router = _with(desk, [MATCH] * 6)
    real = router.complete
    rejected = {"done": False}

    async def rejecting(**kw):
        if kw.get("tools") and kw.get("provider") == OWN[0] and not rejected["done"]:
            rejected["done"] = True
            desk.platform.skill_learning.reject(_proposal(desk).id)  # the owner, meanwhile
        return await real(**kw)

    router.complete = rejecting
    _chats(desk)
    _pass(desk)
    own_sessions = [s for s in _tryout_sessions(desk) if s.provider == OWN[0]]
    assert len(own_sessions) == 1, "own tries ran on for a rejected draft"


def test_a_yes_made_meanwhile_wins_and_the_file_is_put_back(desk, own, monkeypatch):
    from iron_jarvis.skills import loader
    from iron_jarvis.skills.learning_models import SkillProposalRecord

    pid = _chosen(desk)
    skill = desk.platform.skills.get(_proposal(desk).skill_name)
    before = (skill.dir / "SKILL.md").read_bytes()
    real = loader.update_frontmatter

    def other_press_first(skill_dir, **changes):
        with session_scope(desk.engine) as db:  # another press lands between the read and the write
            row = db.get(SkillProposalRecord, pid)
            t = T.load(row.tryout_json)
            t["own"]["answer"] = OM.NO
            row.tryout_json = json.dumps(t)
            db.add(row)
            db.commit()
        return real(skill_dir, **changes)

    monkeypatch.setattr(loader, "update_frontmatter", other_press_first)
    with pytest.raises(OM.OwnModelRefused, match="already answered"):
        OM.choose(desk.platform, pid)
    assert (skill.dir / "SKILL.md").read_bytes() == before
