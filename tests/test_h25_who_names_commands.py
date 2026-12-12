"""H-25 item 4: WHO can name a command that runs later, unattended — the
folder's page command (a night task's picture) and the check after each reply
— and what each sees first, as it is TODAY. This release changes none of it
(what "Don't ask" and a paired phone may do is the owner's call); these tests
pin today's answer so a change to it is seen, and ``docs/rules/build.md``'s
H-25 entry names each one.

* The ONE helper both chat lanes and the agent runtime ask
  (``tools/base.spend_checks_for``) gives each a card with the exact command
  in every posture but "Don't ask", where the card is dropped and the command
  is kept with no card.
* The lane that cannot show a card (the POST lane) refuses that card's call in
  words (``chat_turn.spend_not_asked_invoke_kwargs``).
* A paired phone's chat may run both (``phone/allowed.PHONE_SAFE_RECORD_TOOLS``).
* A command no card can show exactly gets no card in ANY posture and is
  refused (``test_h25_commands_shown_exactly``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings import records_build as RB
from iron_jarvis.tools.base import spend_checks_for

POSTURES = ["always_ask", "approve_for_me", "accept_edits", "auto"]


@pytest.fixture
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


def _calls(folder: str, command: str) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(name="build_defaults_set", arguments={
            "folder": folder, "view": "page", "page_address": "http://localhost:5173/", "page_start": command}),
        SimpleNamespace(name="build_checks_set", arguments={"folder": folder, "run": True, "command": command}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("posture", POSTURES)
async def test_every_posture_but_dont_ask_shows_the_exact_command_on_a_card(app, tmp_path, posture):
    folder = tmp_path / "shop"
    folder.mkdir()
    calls = _calls(str(folder), "npm run dev")
    got = await spend_checks_for(app.state.platform.registry, calls, None, approval_mode=posture)
    page, checks = (got.get(id(c)) for c in calls)
    assert page is not None and page.ask and page.words == RB.page_start_words("npm run dev", str(folder))
    assert checks is not None and checks.ask and checks.words == RB.chat_checks_words("npm run dev", str(folder))


@pytest.mark.asyncio
async def test_dont_ask_drops_the_card_so_the_command_is_kept_with_none(app, tmp_path):
    folder = tmp_path / "shop"
    folder.mkdir()
    calls = _calls(str(folder), "npm run dev")
    got = await spend_checks_for(app.state.platform.registry, calls, None, approval_mode="yolo")
    assert got == {}, "under Don't ask the call runs with no card (today's answer: the owner's call)"


@pytest.mark.asyncio
@pytest.mark.parametrize("posture", [*POSTURES, "yolo"])
async def test_a_command_no_card_can_show_gets_no_card_in_any_posture(app, tmp_path, posture):
    folder = tmp_path / "shop"
    folder.mkdir()
    calls = _calls(str(folder), "npm run dev `id`")
    got = await spend_checks_for(app.state.platform.registry, calls, None, approval_mode=posture)
    for c in calls:
        verdict = got.get(id(c))
        assert verdict is not None and verdict.ask is False, (posture, c.name)  # refused by the tool itself


@pytest.mark.asyncio
async def test_the_lane_that_cannot_show_a_card_refuses_the_call_in_words(app, tmp_path):
    from iron_jarvis.daemon.chat_turn import spend_not_asked_invoke_kwargs

    folder = tmp_path / "shop"
    folder.mkdir()
    calls = _calls(str(folder), "npm run dev")
    got = await spend_checks_for(app.state.platform.registry, calls, None, approval_mode="approve_for_me")
    for c in calls:
        refused = spend_not_asked_invoke_kwargs(got[id(c)])
        assert refused and "npm run dev" in refused["deny_reason"], c.name


def test_a_paired_phones_chat_may_name_both_today():
    from iron_jarvis.phone.allowed import PHONE_SAFE_RECORD_TOOLS

    assert {"build_defaults_set", "build_checks_set"} <= PHONE_SAFE_RECORD_TOOLS


@pytest.mark.asyncio
async def test_the_start_box_route_names_neither_command(app, tmp_path):
    """The defaults route (the start box) keeps neither the page nor the check
    command: the page is refused in its words, the check view is not one of
    its views, and nothing is kept."""
    from iron_jarvis.daemon.routes import build_folder_defaults as BFD
    from iron_jarvis.harness import folder_defaults as FD

    from ._build_app_helpers_v1409 import client

    folder = tmp_path / "shop"
    folder.mkdir()
    url = "/build/folders/defaults"
    async with client(app) as c:
        page = await c.put(url, json={"folder": str(folder), "view": "page",
                                      "defaults": {"address": "http://localhost:5173/", "start": "npm run dev"}})
        checks = await c.put(url, json={"folder": str(folder), "view": "checks",
                                        "defaults": {"command": "npm test", "confirmed_at": "2026-12-12T10:00:00Z",
                                                     "source": "chat"}})
    assert page.status_code == 400 and page.json()["detail"] == BFD.PAGE_IN_CHAT
    assert checks.status_code in (400, 422), checks.text
    engine = app.state.platform.engine
    assert FD.read_page(engine, str(folder)) is None and FD.read_checks(engine, str(folder)) is None
