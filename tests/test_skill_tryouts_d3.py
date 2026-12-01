"""The skill tryouts plan, release D3: MOVE TAUGHT WORK OFF CLAUDE
(``docs/TEACH-FROM-OTHER-TOOLS-PLAN-2026-12-01.md``).

Through the same real app as release D1 (``tests/test_skill_tryouts_d1``):
the real settings writer, teach routes, night review and its budget,
orchestrator, both chat lanes and Improvements. The model is scripted.
The owner's case: move a Claude Code chat's work to their Codex plan
("Move taught work to" = ``codex-cli:gpt-5``, connected). Pinned, each with
the way it would fail:

* DONE WHEN: with "Move taught work to" set, a taught skill is tried on THAT
  model (its steps counted against the night's limit, its judging on the
  chat's own subscription), the card says "with gpt-5", the offer after the
  skill is added says "Use gpt-5 for the skill …?", and Yes moves a task and
  a chat message of that kind to it;
* the setting is reachable through the one settings writer and refuses a
  value that is not service:model, in words;
* a named model that is not connected is not used (the owner's own model,
  or the chat's subscription, as in D1);
* Local only work is never tried on, or moved to, a model off the owner's
  network; a model the owner did NOT name never gets work moved to it.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from iron_jarvis.improve import budget as B
from iron_jarvis.improve import night_review as NR
from iron_jarvis.skills import own_model as OM
from iron_jarvis.skills import tryout as T
from tests.test_intel_10_checked_drafts import IN_WINDOW
from tests.test_next_leaps_19a_repeats import WORDS
from tests.test_skill_tryouts_a import (  # noqa: F401 - the fixture
    MATCH,
    _proposal,
    _skill_lines,
    _tryout_sessions,
    desk,
)
from tests.test_skill_tryouts_c import OWN, _items, _with, own  # noqa: F401 - the fixture
from tests.test_skill_tryouts_d1 import _pass, _session, _teach, claude  # noqa: F401 - the fixture

pytestmark = pytest.mark.usefixtures("no_network")

MOVE = ("codex-cli", "gpt-5")


@pytest.fixture
def codex_plan(desk, monkeypatch):
    """The owner's Codex plan, connected (a plan: never billed per use)."""
    mgr = desk.platform.providers
    real = mgr.available
    monkeypatch.setattr(mgr, "available", lambda p, *a, **k: True if p == MOVE[0] else real(p, *a, **k))
    monkeypatch.setattr(B, "_pays", lambda platform, p, m: False)
    return MOVE


def _set(desk, value: str):
    return desk.client.put("/settings", json={"values": {"taught_model": value}})


# --------------------------------------------------------------------------- #
# DONE WHEN
# --------------------------------------------------------------------------- #
def test_taught_work_moves_to_the_model_you_named(desk, claude, codex_plan):
    router = _with(desk, [MATCH] * 3)
    assert _set(desk, "codex-cli:gpt-5").status_code == 200
    assert desk.platform.config.taught_model == "codex-cli:gpt-5"
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    prop = _proposal(desk)
    sessions = _tryout_sessions(desk)
    assert [(s.provider, s.model) for s in sessions] == [MOVE] * 3
    # Off the owner's network: never marked Local only, and its steps COUNT.
    assert all(not json.loads(s.options_json).get("local_only") for s in sessions)
    night = NR.night_of(desk.platform.config, IN_WINDOW)
    assert B.requests_tonight(desk.home, night) == len(router.calls)
    # Judged on the chat's own subscription (T2).
    assert all(c["provider"] == "claude-cli" for c in router.calls if c["kind"] == "judge")
    assert ("Tried 3 times on a copy of your files with gpt-5. It did the job the way you did, 3 of 3."
            in _skill_lines(desk))
    # Once added: the offer names the model (not "your own model").
    assert desk.client.post(f"/skills/proposals/{prop.id}/approve", json={}).status_code == 200
    (offer,) = _items(desk, "own_model")
    assert offer["title"].startswith("Use gpt-5 for the skill") and "Move taught work to" in offer["why"]
    assert "free" not in offer["why"]
    res = desk.client.request(offer["accept"]["method"], offer["accept"]["path"], json=offer["accept"]["body"])
    assert res.status_code == 200, res.text
    # A task of that kind moves to it; a Local only one does not.
    sess = asyncio.run(desk.platform.orchestrator.create_session(WORDS))
    assert (sess.provider, sess.model) == MOVE
    assert OM.preferred(desk.platform, WORDS, local_only=True) is None
    # A chat message of that kind, in a chat that names no model, too.
    router.chatting = True
    before = len(router.calls)
    r = desk.client.post("/chat", json={"messages": [{"role": "user", "content": WORDS}], "auto_tools": False})
    assert r.status_code == 200, r.text[:300]
    assert router.calls[before]["provider"] == MOVE[0]


def test_the_setting_refuses_a_value_that_is_not_service_model(desk):
    res = _set(desk, "gpt-5")
    assert res.status_code == 400 and "service:model" in res.text
    assert desk.platform.config.taught_model == ""
    assert _set(desk, "").status_code == 200


# --------------------------------------------------------------------------- #
# never a model that is not connected, never Local only work off the network
# --------------------------------------------------------------------------- #
def test_a_named_model_that_is_not_connected_is_not_used(desk, claude, own):
    _with(desk, [MATCH] * 3)
    desk.platform.config.taught_model = "codex-cli:gpt-5"  # not connected in this test
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    assert [(s.provider, s.model) for s in _tryout_sessions(desk)] == [OWN] * 3


def test_local_only_work_is_never_tried_on_a_model_off_the_network(desk, codex_plan):
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    got = OM.target(desk.platform, not_this=("claude-cli", ""))
    assert got is not None and (got["provider"], got["model"]) == MOVE and got["local"] is False
    # The same work, kept Local only: the named model is off the network.
    assert OM.target(desk.platform, not_this=("claude-cli", ""), local_only=True) is None


def test_work_never_moves_to_a_model_the_owner_did_not_name(desk, claude, codex_plan):
    _with(desk, [MATCH] * 3)
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    prop = _proposal(desk)
    desk.client.post(f"/skills/proposals/{prop.id}/approve", json={})
    (offer,) = _items(desk, "own_model")
    desk.client.request(offer["accept"]["method"], offer["accept"]["path"], json=offer["accept"]["body"])
    assert OM.preferred(desk.platform, WORDS) is not None
    # The owner changes their mind in Settings: the skill's choice no longer
    # moves anything off the network.
    desk.platform.config.taught_model = ""
    assert OM.preferred(desk.platform, WORDS) is None
    sess = asyncio.run(desk.platform.orchestrator.create_session(WORDS))
    assert sess.provider != MOVE[0]
    assert T  # noqa: B018


def test_a_local_only_chat_never_moves_to_a_model_off_the_network(desk, claude, codex_plan):
    from types import SimpleNamespace

    from iron_jarvis.daemon import chat_turn as CT

    _with(desk, [MATCH] * 3)
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    prop = _proposal(desk)
    desk.client.post(f"/skills/proposals/{prop.id}/approve", json={})
    (offer,) = _items(desk, "own_model")
    desk.client.request(offer["accept"]["method"], offer["accept"]["path"], json=offer["accept"]["body"])

    def body(local_only):
        return SimpleNamespace(messages=[SimpleNamespace(role="user", content=WORDS)], skill="", provider="",
                               model="", account="", local_only=local_only)

    assert asyncio.run(CT.own_model_turn(desk.d, body(False), None)) is not None
    assert asyncio.run(CT.own_model_turn(desk.d, body(True), None)) is None


# --------------------------------------------------------------------------- #
# the independent review's findings
# --------------------------------------------------------------------------- #
def test_clearing_the_setting_mid_tryout_drops_the_named_model_s_tries(desk, claude, codex_plan):
    _with(desk, [MATCH] * 6)
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    desk.platform.config.night_review_requests = 5  # night 1 fits one try on gpt-5
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    first = T.load(_proposal(desk).tryout_json)
    assert first["on"]["model"] == "gpt-5" and len(first["attempts"]) == 1
    desk.platform.config.taught_model = ""  # the owner changes their mind
    desk.platform.config.night_review_requests = 20
    _pass(desk, days=1)
    tryout = T.load(_proposal(desk).tryout_json)
    assert "on" not in tryout and T.counts(tryout) == (3, 3)
    later = sorted(_tryout_sessions(desk), key=lambda s: s.created_at)[1:]
    assert [s.provider for s in later] == ["claude-cli"] * 3
    assert "gpt-5" not in " ".join(_skill_lines(desk))


def test_a_named_model_the_budget_refuses_still_leaves_your_own_model(desk, claude, own, monkeypatch):
    mgr = desk.platform.providers
    real = mgr.available
    monkeypatch.setattr(mgr, "available", lambda p, *a, **k: True if p in (MOVE[0], OWN[0]) else real(p, *a, **k))
    monkeypatch.setattr(B, "_pays", lambda platform, p, m: p == MOVE[0])  # billed per use
    _with(desk, [MATCH] * 3)
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    assert [(s.provider, s.model) for s in _tryout_sessions(desk)] == [OWN] * 3


def test_yes_is_refused_once_the_named_model_is_no_longer_chosen(desk, claude, codex_plan):
    _with(desk, [MATCH] * 3)
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    prop = _proposal(desk)
    desk.client.post(f"/skills/proposals/{prop.id}/approve", json={})
    (offer,) = _items(desk, "own_model")
    desk.platform.config.taught_model = "ollama:qwen3:8b"
    res = desk.client.request(offer["accept"]["method"], offer["accept"]["path"], json=offer["accept"]["body"])
    assert res.status_code == 409 and "no longer the model" in res.text


def test_the_service_name_is_kept_in_lower_case(desk):
    assert _set(desk, "Codex-CLI:gpt-5").status_code == 200
    assert desk.platform.config.taught_model == "codex-cli:gpt-5"


def test_the_offer_s_count_is_only_the_named_model_s_own_tries(desk, claude, codex_plan, monkeypatch):
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import Session

    paid = {"now": True}
    monkeypatch.setattr(B, "_pays", lambda platform, p, m: p == MOVE[0] and paid["now"])
    _with(desk, [MATCH] * 6)
    desk.platform.config.taught_model = "codex-cli:gpt-5"
    desk.platform.config.night_review_requests = 5  # night 1: one try, on the chat's own model
    _session(claude, desk)
    _teach(desk)
    _pass(desk)
    assert len(T.load(_proposal(desk).tryout_json)["attempts"]) == 1
    paid["now"] = False  # night 2: the named model may be used
    desk.platform.config.night_review_requests = 20
    _pass(desk, days=1)
    tryout = T.load(_proposal(desk).tryout_json)
    ids = [a["session"] for a in tryout["own"]["attempts"]]
    with session_scope(desk.engine) as db:
        providers = [db.get(Session, i).provider for i in ids]
    assert providers == [MOVE[0]] * 3, "the count mixes tries of two models"
