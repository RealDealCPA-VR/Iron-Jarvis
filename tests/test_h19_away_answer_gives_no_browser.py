"""H-19, item 2: the Jarvis browser is given to a goal, a schedule or a rule
on the PC, and so is the ANSWER to the card that gives it.

Before H-19 the look that refuses turning a record's use of the Jarvis
browser on (``browser/unattended.away_refusal``) read only the turn's own
marks (``from_phone``, ``pc_started``), never who answered the call's card.
So a chat started on the PC whose ``goal_start {browser: "jarvis"}`` card (a
"priced" card, which a freshly signed-in phone may answer) was answered
Allow on a paired phone made the goal with the Jarvis browser.

Now a call whose card was answered away from the PC (``phone/context
.card_answered_away``: a paired phone's Allow, a destination's reply) is
REFUSED in true words (``unattended.ANSWERED_AWAY_REFUSAL``) and nothing is
made; the same Allow pressed on the PC still makes it.

Driven through the REAL ``/chat/stream`` lane, the real card route (the
phone's press made inside ``phone/context.as_phone``, a fresh sign-in) and
the real tools; only the model and the browsers' far ends are stand-ins.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlmodel import select

from iron_jarvis.browser import unattended as U
from iron_jarvis.core.db import session_scope

from .test_approvals_office_v1247 import _drive_stream
from .test_leap07a_review3 import _app, _body, _stream, _tool_text
from .test_leap07c_phone_site_yes import _pc_presses, _phone_presses

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]


def _calls(tag: str) -> dict[str, dict]:
    return {
        "goal_start": {"text": f"Keep my inbox at zero {tag}", "budget": 1, "browser": "jarvis",
                       "rehearse_first": False},
        "schedule_create": {"name": f"chat-made-{tag}", "cron": "0 7 * * *", "kind": "task",
                            "task": "Look at my inbox", "browser": "jarvis"},
        "reflex_create": {"name": f"Look {tag}", "source": "webhook", "match": f"look-{tag}",
                          "action": "session", "task_template": "Look at my inbox", "browser": "jarvis"},
    }


def _made(platform, name: str, tag: str) -> bool:
    """Whether the record the call asked for exists, with the Jarvis browser."""
    if name == "goal_start":
        from iron_jarvis.goals.models import GoalContractRecord

        with session_scope(platform.engine) as db:
            return any(g.browser == "jarvis" and tag in f"{g.name} {g.contract_text}"
                       for g in db.exec(select(GoalContractRecord)))
    if name == "schedule_create":
        rec = platform.scheduler.get(f"chat-made-{tag}")
        return rec is not None and rec.decoded_payload().get("browser") == "jarvis"
    return any(r.name == f"Look {tag}" and r.browser == "jarvis" for r in platform.reflex.list())


#: What the person says for each (a schedule and a rule ask first on their
#: card when the words arm them: ``records.ASK_FIRST_CREATE_TOOLS`` and the
#: record tiers; ``goal_start``'s own check asks on a "priced" card).
WORDS = {
    "schedule_create": "every morning at 7, look at my inbox on mail.example in the Jarvis browser "
                       "and tell me what is new",
    "reflex_create": "add a rule: when the look webhook fires, look at my inbox in the Jarvis browser",
}


def _words_body(words: str, turn_id: str) -> dict:
    return {"messages": [{"role": "user", "content": words}], "tools": [], "auto_tools": True,
            "turn_id": turn_id, "approval_mode": "approve_for_me"}


async def _turn(app, platform, name: str, args: dict, decide, turn_id: str) -> str:
    seen: list = []
    platform.router.stream = _stream([(name, dict(args))], seen)
    body = _words_body(WORDS[name], turn_id) if name in WORDS else _body(turn_id, [name])
    await asyncio.wait_for(_drive_stream(app, body, decide), 90)
    return _tool_text(seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["goal_start", "schedule_create", "reflex_create"])
async def test_an_allow_pressed_on_the_phone_gives_no_record_the_jarvis_browser(tmp_path, name):
    """The chat is the PC's (driven outside the phone's mark); only the press
    on the call's card is made on the phone. The card is shown and the
    phone's Allow is taken (a fresh sign-in may answer it), then the write
    refuses in ``ANSWERED_AWAY_REFUSAL`` and nothing is made. MUTATION (red):
    drop the ``card_answered_away()`` branch in ``unattended.away_refusal``
    -> the record is made with the Jarvis browser."""
    app, platform, _host = _app(tmp_path)
    cards: list[dict] = []
    presses: list = []
    try:
        text = await _turn(app, platform, name, _calls("away")[name],
                           _phone_presses(app, platform, cards, presses), f"t-h19-away-{name}")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert [c["tool"] for c in cards] == [name], [c.get("tool") for c in cards]
    assert presses and presses[0][0] == 200, presses
    assert U.ANSWERED_AWAY_REFUSAL in text, text
    assert not _made(platform, name, "away")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["goal_start", "schedule_create", "reflex_create"])
async def test_the_same_allow_on_the_pc_still_gives_it(tmp_path, name):
    """The control: the same card answered Allow on the PC makes the record
    with the Jarvis browser."""
    app, platform, _host = _app(tmp_path)
    cards: list[dict] = []
    try:
        text = await _turn(app, platform, name, _calls("pc")[name], _pc_presses(app, platform, cards),
                           f"t-h19-pc-{name}")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert [c["tool"] for c in cards] == [name], [c.get("tool") for c in cards]
    assert U.ANSWERED_AWAY_REFUSAL not in text
    assert _made(platform, name, "pc"), text
