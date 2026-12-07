"""Next leaps 35-b: which words arm acting in a program's window.

``autoselect.wants_desktop_act`` decides it, and the shared arming
(``chat_turn._resolve_armed_tools``, used by both chat lanes) arms the
readers and the four acting tools together when it says yes. An acting word
needs a program's window, a control and a program, or the name of a program
Jarvis already asked about; a website, a tab, Office files, code and the
phone are other tools' work, and reading words arm the readers only.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.tools.autoselect import wants_desktop_act

ACTS = ["desktop_press", "desktop_type", "desktop_choose", "desktop_key"]


@pytest.mark.parametrize(
    "text",
    [
        "Press the Export button in the Notes window",
        "Click Save in the Paint dialog",
        "type 42 in the amount box of the Calculator window",
        "choose March in the month list of the Notes program",
    ],
)
def test_acting_words_about_a_program_window_arm_acting(text: str) -> None:
    assert wants_desktop_act(text) is True


def test_a_program_jarvis_already_asked_about_is_enough() -> None:
    assert wants_desktop_act("export last month's report in Notes", ["Notes"]) is True
    assert wants_desktop_act("export last month's report in Notes", []) is False
    # A name inside another word is not that program.
    assert wants_desktop_act("export the footnotes", ["Notes"]) is False


@pytest.mark.parametrize(
    "text",
    [
        "What does the Notes window say?",
        "Click the Buy button on the checkout page",
        "Press Submit on the form in Chrome",
        "type the totals in the Excel workbook",
        "Write a program that presses a button",
        "Write a program that will press the Save button",
        "Build me an app that types in a box",
        "Save the PDF on my desktop.",
    ],
)
def test_other_words_do_not(text: str) -> None:
    assert wants_desktop_act(text, ["Notes"]) is False


@pytest.fixture(scope="module")
def d(tmp_path_factory: pytest.TempPathFactory) -> Any:
    home = tmp_path_factory.mktemp("arming35b") / "home"
    return SimpleNamespace(platform=create_app(str(home)).state.platform)


def _armed(d: Any, text: str) -> list[str]:
    body = ChatBody(messages=[{"role": "user", "content": text}], auto_tools=True)
    return list(CT._resolve_armed_tools(d, body)[0])


def test_the_shared_arming_arms_reading_and_acting_together(d: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_client, "available", lambda: True)
    armed = _armed(d, "Press the Export button in the Notes window")
    assert {"desktop_windows", "desktop_look", *ACTS} <= set(armed), armed
    reading = _armed(d, "What does the Notes window say?")
    assert {"desktop_windows", "desktop_look"} <= set(reading)
    assert not set(ACTS) & set(reading), reading
    # A PC that cannot read windows arms none of it.
    monkeypatch.setattr(desktop_client, "available", lambda: False)
    assert not {"desktop_look", *ACTS} & set(_armed(d, "Press the Export button in the Notes window"))
