"""What have I plugged in, from chat (plug-in plan P1a): ``plugin_list``.

The answer comes from the SAME read as the Plug-ins page
(``kits/plugged.plugged_in``). These tests seed the REAL stores of a scratch
install (the P0 seed), build the REAL registry, and drive BOTH chat lanes
with a scripted model, so "what have I plugged in?" is proven to bring the
tool, run it and get a true answer.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from iron_jarvis.capability_search import join as J
from iron_jarvis.core.trust import REMOTE_RUN_DENY, remote_run_keeps
from iron_jarvis.daemon import doors as D
from iron_jarvis.kits import inventory as I
from iron_jarvis.settings import records as R
from iron_jarvis.settings import records_plugins as RP
from iron_jarvis.skills.loader import save_skill
from iron_jarvis.tools.base import Reversibility, RiskClass
from tests.test_kits_inventory_p0 import PLANTED, _seed
from tests.test_script_power_lanes_v1473 import Model, _body, _call, _post, _stream

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.skills import framework

    # Another coding tool's skill folders on the test's PC are not this
    # scratch install's.
    monkeypatch.setattr(framework, "external_skill_roots", lambda: [])
    app = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    return app, ws


def _seeded(app):
    platform = app.state.platform
    _seed(platform)
    home = Path(platform.config.home)
    save_skill(home / "skills", "Borrowed steps", "From GitHub", "Body.", created_by="github")
    platform.skills.repopulate(home)
    # A program at the third answer (the seed has "act" and "off").
    from sqlmodel import Session

    from iron_jarvis.desktop.programs import DesktopApp

    with Session(platform.engine) as db:
        db.add(DesktopApp(program_path="c:/apps/viewer/viewer.exe", name="Viewer", access="read"))
        db.commit()
    return platform


# --------------------------------------------------------------------------- #
# how it is registered
# --------------------------------------------------------------------------- #
def test_it_is_a_read_only_tool_chat_can_bring(desk):
    app, _ws = desk
    tool = app.state.platform.registry.get(RP.NAME)
    assert tool is not None, "the real registry holds plugin_list"
    assert tool.reversibility == Reversibility.READONLY and tool.risk_class == RiskClass.READ
    assert tool.returns_untrusted_content is True
    assert app.state.platform.config.permissions.get(RP.NAME) == "allow"
    assert RP.NAME in J.joinable(), "a lookup can bring it (OWN_PLACE)"
    assert D._CATALOG[RP.NAME] == {"href": "/plugins", "label": "Open Plug-ins"}
    # Its answer names this computer's things: never told to a run another
    # computer's task started (beside coding_record, memory_used).
    assert RP.NAME in REMOTE_RUN_DENY and not remote_run_keeps(RP.NAME)


ARMS = [
    "what have I plugged in?",
    "which plugins do I have",
    "what plug-ins are on",
    "turn off a plug-in",
    "show my plugins",
    "what have I plugged into Jarvis",
    "what did I add to Jarvis",
    "is my ledger plugin on?",
]
QUIET = [
    "plug in these numbers into the budget sheet",
    "I plugged in my laptop and it froze",
    "is the printer plugged in?",
    "write me a webpack plugin",
    "how do I install the pytest-cov plugin",
    "what did I add to the spreadsheet yesterday?",
    "what have I installed with pip?",
    "what did I connect the router to",
    "summarise this document",
]


@pytest.mark.parametrize("text", ARMS)
def test_its_words_bring_it_and_a_question_keeps_it(text):
    assert RP.plugin_tools_for(text) == [RP.NAME], text
    assert RP.NAME in R.record_tools_for(text), text


@pytest.mark.parametrize("text", QUIET)
def test_other_words_do_not(text):
    assert RP.plugin_tools_for(text) == [], text
    assert RP.NAME not in R.record_tools_for(text), text


def test_its_lookup_phrasings_ask_about_plug_ins_not_one_page_of_them():
    from iron_jarvis.capability_search.phrasings import PHRASINGS

    said = PHRASINGS[RP.NAME]
    assert len(said) == 8
    # "which programs can Jarvis use" is the Programs page's question (its
    # answer is three words, not on or off): never this tool's.
    assert not any("program" in s for s in said), said


def test_the_programs_words_are_the_programs_pages_own():
    src = (ROOT / "dashboard" / "components" / "settings" / "DesktopPrograms.tsx").read_text(encoding="utf-8")
    body = src.split("export function accessWords(", 1)[1].split("\n}", 1)[0]
    assert re.findall(r'access === "(\w+)"\) return "([^"]+)"', body) == [
        ("act", RP.ACCESS_WORDS["act"]), ("read", RP.ACCESS_WORDS["read"]),
    ]
    assert f'return "{RP.ACCESS_WORDS["off"]}";' in body


# --------------------------------------------------------------------------- #
# what it says
# --------------------------------------------------------------------------- #
def test_the_answer_is_the_pages_read_in_names_only(desk):
    app, _ws = desk
    got = RP.report(_seeded(app))
    out = got.output
    assert out.startswith(RP.LEAD)
    for line in (
        "Extensions:", "- ledger: on", "- resting_ext: off", "- office: on, comes with Iron Jarvis",
        "Web services:", "- Rates: on",
        "Memory bases:", "- customers: always searched",
        "Programs on this PC:", "- Ledger: May read and act", "- Viewer: May read", "- notes.exe: Switched off",
        "1 skill came from outside Iron Jarvis (listed on the Skills page).",
        RP.SWITCH_NOTE,
    ):
        assert line in out.splitlines(), (line, out)
    # The page's order.
    assert out.index("Extensions:") < out.index("Web services:") < out.index("Memory bases:") < out.index(
        "Programs on this PC:"
    )
    # Made here: never listed. Names only: no path, command or instruction.
    for absent in ("closer", "month-end", "count_pages", "Close the month", "c:/apps", PLANTED):
        assert absent not in out, absent
    assert got.data["door"] == "/plugins"
    assert {r["name"] for r in got.data["rows"]} == {
        "ledger", "resting_ext", "office", "Rates", "customers", "Ledger", "Viewer", "notes.exe",
    }
    assert "set up by" not in out


def test_nothing_plugged_in_says_so(desk):
    app, _ws = desk
    got = RP.report(app.state.platform)
    assert got.output.splitlines() == [RP.LEAD, RP.NOTHING]
    assert got.data["rows"] == [] and got.data["unreadable"] == []


def test_a_store_that_fails_is_said_never_answered_as_none(desk, monkeypatch):
    app, _ws = desk
    platform = _seeded(app)

    def boom(_platform):
        raise RuntimeError("detail that must not leave")

    monkeypatch.setitem(I.READERS, "extension", boom)
    out = RP.report(platform).output
    assert "Could not be read just now, so not listed (that is not the same as none): extensions." in out
    assert "Extensions:" not in out and "- Rates: on" in out
    assert "must not leave" not in out and RP.NOTHING not in out
    # Everything unreadable: still not "nothing".
    for kind in ("web_service", "memory_base", "program", "skill"):
        monkeypatch.setitem(I.READERS, kind, boom)
    out = RP.report(platform).output
    assert RP.NOTHING not in out and "Could not be read just now" in out


# --------------------------------------------------------------------------- #
# through both chat lanes
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_what_have_i_plugged_in_gets_a_true_answer_in_both_lanes(desk, lane):
    app, ws = desk
    _seeded(app)
    model = Model([_call(1, RP.NAME), "Here is what you plugged in."])
    body = _body(ws, "what have I plugged in?")
    if lane == "stream":
        _frames, cards, done = await _stream(app, body, model)
        assert cards == [], "a read asks nothing"
    else:
        done = await _post(app, body, model)
    assert RP.NAME in model.offered[0], model.offered[0]
    said = "\n".join(model.tool_texts[1])
    assert "- ledger: on" in said and "- customers: always searched" in said, said
    assert PLANTED not in said
    assert {"href": "/plugins", "label": "Open Plug-ins"} in done["doors"], done["doors"]
