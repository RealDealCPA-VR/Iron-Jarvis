"""The Plug-ins page's read (plug-in plan P1a, ``docs/PACKS-PLAN-2026-12-19.md``).

``GET /plugins`` lists what the user added from OUTSIDE Iron Jarvis, from the
ONE read (``kits/inventory.collect`` through ``kits/plugged.plugged_in``).
Every test seeds the REAL stores of a scratch install through their own
doors (the P0 test's seed) and reads the REAL route of the app factory.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.kits import inventory as I
from iron_jarvis.kits import plugged as P
from iron_jarvis.skills.loader import save_skill
from tests.test_kits_inventory_p0 import PLANTED, _seed

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


@pytest.fixture()
def app(tmp_path, monkeypatch):
    # Another coding tool's skill folders on the PC running the test are not
    # this scratch install's (they would count as skills from elsewhere).
    from iron_jarvis.skills import framework

    monkeypatch.setattr(framework, "external_skill_roots", lambda: [])
    return create_app(str(tmp_path / "home"))


@pytest.fixture()
def seeded(app):
    platform = app.state.platform
    _seed(platform)
    # A skill that came from somewhere else (a GitHub folder): one count,
    # never a row of its own.
    from pathlib import Path

    save_skill(Path(platform.config.home) / "skills", "Borrowed steps", "From GitHub", "Body.", created_by="github")
    platform.skills.repopulate(Path(platform.config.home))
    # Programs at the two answers the seed lacks (it has "act" and "off"),
    # and one whose saved answer the Programs store does not know.
    from sqlmodel import Session

    from iron_jarvis.desktop.programs import DesktopApp

    with Session(platform.engine) as db:
        db.add(DesktopApp(program_path="c:/apps/viewer/viewer.exe", name="Viewer", access="read"))
        db.add(DesktopApp(program_path="c:/apps/odd/odd.exe", name="Odd", access="maybe"))
        db.commit()
    return app


def _get(app) -> dict:
    res = TestClient(app).get("/plugins")
    assert res.status_code == 200, res.text
    return res.json()


def _rows(body: dict) -> dict[tuple[str, str], dict]:
    return {(r["kind"], r["id"]): r for r in body["plugins"]}


def test_it_lists_only_what_was_added_from_outside(seeded):
    body = _get(seeded)
    rows = _rows(body)
    assert body["unreadable"] == []
    assert [r["kind"] for r in body["plugins"]] == sorted(
        (r["kind"] for r in body["plugins"]), key=P.LISTED_KINDS.index
    ), "the page's order: extensions, web services, memory bases, programs"
    assert set(rows) == {
        ("extension", "ledger"), ("extension", "resting_ext"), ("extension", "office"),
        ("web_service", next(i for k, i in rows if k == "web_service")),
        ("memory_base", "customers"),
        ("program", "c:/apps/ledger/ledger.exe"), ("program", "c:/apps/notes/notes.exe"),
        ("program", "c:/apps/viewer/viewer.exe"), ("program", "c:/apps/odd/odd.exe"),
    }
    assert [r["name"] for r in body["plugins"] if r["kind"] == "web_service"] == ["Rates"]
    # Made here, or shipped as an example: never a row.
    names = {r["name"] for r in body["plugins"]}
    for made_here in ("closer", "resting", "month-end", "count_pages", "Close the month", "Borrowed steps"):
        assert made_here not in names, made_here
    # The skills from elsewhere are ONE count with the Skills page.
    assert body["skills_elsewhere"] == 1 and body["skills_place"] == "/skills"
    # A locked extension is still listed (its own page decides what it allows).
    assert rows[("extension", "office")]["origin"] == "came_with_app"
    assert rows[("extension", "resting_ext")]["on"] is False and rows[("extension", "ledger")]["on"] is True
    # A program the user said No to is listed, off; one never named is told by
    # its file's name, never its folder.
    notes = rows[("program", "c:/apps/notes/notes.exe")]
    assert notes["on"] is False and notes["name"] == "notes.exe"
    assert rows[("program", "c:/apps/ledger/ledger.exe")]["name"] == "Ledger"
    # Only a program carries an answer.
    assert {r["access"] for r in body["plugins"] if r["kind"] != "program"} == {None}
    # Names only: nothing planted in an address, command, argument,
    # instruction or publisher reaches the answer.
    assert PLANTED not in str(body)


def test_a_program_says_its_real_answer_as_the_programs_page_reads_it(seeded):
    rows = _rows(_get(seeded))
    answers = {i: (r["access"], r["on"]) for (k, i), r in rows.items() if k == "program"}
    assert answers == {
        "c:/apps/ledger/ledger.exe": ("act", True),
        "c:/apps/viewer/viewer.exe": ("read", True),
        "c:/apps/notes/notes.exe": ("off", False),
        # An answer the store does not know reads off, as on the Programs
        # page (the inventory alone would call it on).
        "c:/apps/odd/odd.exe": ("off", False),
    }
    # The same answers the Programs page's own read gives.
    store = {r["program_path"]: r["access"] for r in seeded.state.platform.desktop_programs.all()}
    assert {i: a for i, (a, _on) in answers.items()} == store


def test_the_example_web_service_counts_once_the_user_set_it_up(app):
    client = TestClient(app)
    # Pressing Enable alone saves nothing for it: still not set up.
    assert client.post("/integrations/rest_api/enable", json={"enabled": True}).status_code == 200
    assert [r for r in _get(app)["plugins"] if r["kind"] == "web_service"] == []
    # Saved settings make it the user's, as the Connections page reads it.
    app.state.platform.integrations.configure("rest_api", {"base_url": "https://example.com/api"})
    (row,) = [r for r in _get(app)["plugins"] if r["kind"] == "web_service"]
    assert row["id"] == "rest_api" and row["origin"] == "came_with_app"
    assert row["on"] is True and row["switch"] is True
    # Its switch is the same door.
    assert client.post("/integrations/rest_api/enable", json={"enabled": False}).status_code == 200
    (row,) = [r for r in _get(app)["plugins"] if r["kind"] == "web_service"]
    assert row["on"] is False


@pytest.mark.parametrize("kind,where", [
    ("program", ("desktop_programs", "all")),
    ("web_service", ("integrations", "list_status")),
])
def test_a_second_read_that_fails_names_its_kind_and_shows_none_of_it(seeded, monkeypatch, kind, where):
    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(getattr(seeded.state.platform, where[0]), where[1], boom)
    body = _get(seeded)
    assert body["unreadable"] == [{"kind": kind, "reason": "RuntimeError"}]
    assert kind not in {r["kind"] for r in body["plugins"]}
    assert kind not in {k["kind"] for k in body["kinds"]}
    assert {"extension", "memory_base"} <= {r["kind"] for r in body["plugins"]}


def test_a_switch_only_where_the_kind_already_has_an_on_off_door(seeded):
    rows = _get(seeded)["plugins"]
    for r in rows:
        assert r["switch"] is (r["kind"] in ("extension", "web_service")), r
        assert r["place"] == P.PLACE[r["kind"]], r
    assert {r["kind"] for r in rows if not r["switch"]} == {"memory_base", "program"}


def test_each_switch_is_its_kinds_own_door_and_the_page_reads_the_change(seeded):
    client = TestClient(seeded)
    body = _get(seeded)
    service = next(r for r in body["plugins"] if r["kind"] == "web_service")
    assert service["on"] is True
    # The extension's own door (the Tools page's switch).
    res = client.patch("/mcp/servers/ledger", json={"enabled": False})
    assert res.status_code == 200, res.text
    # The web service's own door (the Connections page's switch).
    res = client.post(f"/integrations/{service['id']}/enable", json={"enabled": False})
    assert res.status_code == 200, res.text
    rows = _rows(_get(seeded))
    assert rows[("extension", "ledger")]["on"] is False
    assert rows[("web_service", service["id"])]["on"] is False


def test_a_new_install_has_nothing_plugged_in(app):
    body = _get(app)
    # The example web service Iron Jarvis ships was not added from outside.
    assert body["plugins"] == [] and body["skills_elsewhere"] == 0 and body["unreadable"] == []
    assert {k["kind"] for k in body["kinds"]} == {*P.LISTED_KINDS, "skill"}


@pytest.mark.parametrize("broken", ["memory_base", "extension", "skill"])
def test_a_store_that_fails_is_named_never_shown_empty(seeded, monkeypatch, broken):
    def boom(_platform):
        raise RuntimeError("secret-shaped detail that must not leave")

    monkeypatch.setitem(I.READERS, broken, boom)
    body = _get(seeded)
    assert body["unreadable"] == [{"kind": broken, "reason": "RuntimeError"}]
    assert broken not in {k["kind"] for k in body["kinds"]}
    assert "must not leave" not in str(body)
    kinds = {r["kind"] for r in body["plugins"]}
    assert broken not in kinds
    # One store failing hides no other.
    assert kinds | {broken} >= {"extension", "web_service", "memory_base", "program"}


def test_a_store_the_page_does_not_list_is_not_named_unreadable(seeded, monkeypatch):
    def boom(_platform):
        raise RuntimeError("x")

    monkeypatch.setitem(I.READERS, "agent", boom)
    assert _get(seeded)["unreadable"] == []


def test_the_read_runs_off_the_event_loop(seeded, monkeypatch):
    seen: list[bool] = []
    real = P.collect

    def watch(platform):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        return real(platform)

    monkeypatch.setattr(P, "collect", watch)
    _get(seeded)
    assert seen == [False], "the inventory is BLOCKING: it must run in a worker thread"


def test_a_program_name_never_carries_its_folder():
    assert P.program_name("", "C:\\Program Files\\Ledger\\ledger.exe") == "ledger.exe"
    assert P.program_name("c:/x/notes.exe", "c:/x/notes.exe") == "notes.exe"
    assert P.program_name("Ledger", "c:/x/ledger.exe") == "Ledger"
