"""ONE read over everything added to this Iron Jarvis (P0 of
``docs/PACKS-PLAN-2026-12-19.md``).

Every test seeds the REAL stores of a scratch install (the skill folder, the
tool and agent registries, the workflow store, the web-service door, the
memory bases' store, the extensions' saved rows) and reads ``iron_jarvis.kits.inventory.collect``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import Session

from iron_jarvis.integrations.hookups import add_hookup
from iron_jarvis.kits import contract as C
from iron_jarvis.desktop.programs import DesktopApp
from iron_jarvis.kits import inventory as I
from iron_jarvis.ltm.sources import CustomSourceStore
from iron_jarvis.skills.loader import save_skill
from iron_jarvis.workflows.store import WorkflowStore

ROOT = Path(__file__).resolve().parents[1]
UNIT_SCHEMA = json.loads(
    (ROOT / "contracts" / "kit" / "v1" / "unit.schema.json").read_text(encoding="utf-8")
)

#: A value planted in every place a careless read could pick it up.
PLANTED = "planted-marker-do-not-list"


def _seed(platform) -> None:
    """One or two of every kind, through the stores' own doors."""
    home = Path(platform.config.home)
    save_skill(home / "skills", "Close the month", "How we close", f"Step one. {PLANTED}", created_by="user")
    save_skill(home / "skills", "Drafted by a run", "A draft", "Body.", created_by="agent")
    platform.skills.repopulate(home)
    platform.tools_registry.register(
        "count_pages", f"Counts pages {PLANTED}", [], ["git", "--version", PLANTED], created_by=""
    )
    platform.tools_registry.register("made_in_a_run", "x", [], ["git", "--version"], created_by="sess_123")
    platform.agents_registry.register("closer", f"You close the month. {PLANTED}", [])
    platform.agents_registry.register("resting", "You rest.", [])
    platform.agents_registry.set_paused("resting", "a day off")
    WorkflowStore(platform.engine).save(
        "month-end", [{"id": "one", "kind": "notify", "message": PLANTED}], description=PLANTED
    )
    add_hookup(platform, name="Rates", base_url=f"https://example.com/{PLANTED}", description=PLANTED)
    CustomSourceStore(platform.engine).add(
        "customers", "http_rag", path=PLANTED, token_secret=PLANTED, endpoint_url=f"https://example.com/{PLANTED}"
    )
    with Session(platform.engine) as db:
        db.add(DesktopApp(program_path="c:/apps/ledger/ledger.exe", name="Ledger", publisher=PLANTED, access="act"))
        db.add(DesktopApp(program_path="c:/apps/notes/notes.exe", name="", publisher=PLANTED, access="off"))
        db.commit()
    platform.config.mcp_servers = [
        {"name": "ledger", "command": "npx", "args": ["-y", PLANTED], "env": {"X": PLANTED}},
        {"name": "resting_ext", "command": "npx", "args": [], "enabled": False},
        {"name": "office", "command": "node", "args": [], "locked": True},
    ]


def _by(found: dict, kind: str) -> dict[str, dict]:
    return {u["id"]: u for u in found["units"] if u["kind"] == kind}


@pytest.fixture()
def seeded(platform):
    _seed(platform)
    return platform


# --------------------------------------------------------------------------- #
# What it lists.
# --------------------------------------------------------------------------- #
def test_one_read_lists_every_kind_that_was_added(seeded):
    found = I.collect(seeded)
    assert found["contract"] == C.CONTRACT and found["unreadable"] == []
    assert [k["kind"] for k in found["kinds"]] == list(C.KINDS)

    skills = _by(found, "skill")
    assert skills["Close the month"]["origin"] == "yours"
    assert skills["Drafted by a run"]["origin"] == "jarvis"
    assert skills["Close the month"]["removable"] is True

    tools = _by(found, "tool")
    assert tools["count_pages"]["origin"] == "yours"
    assert tools["made_in_a_run"]["origin"] == "jarvis"

    agents = _by(found, "agent")
    assert agents["closer"]["on"] is True and agents["resting"]["on"] is False
    assert agents["closer"]["origin"] == "not_recorded"

    assert _by(found, "workflow")["month-end"]["origin"] == "not_recorded"

    services = _by(found, "web_service")
    mine = [u for u in services.values() if u["origin"] == "yours"]
    assert [u["name"] for u in mine] == ["Rates"] and mine[0]["removable"] is True

    assert _by(found, "memory_base") == {
        "customers": {
            "kind": "memory_base", "id": "customers", "name": "customers", "origin": "yours",
            "on": True, "removable": True, "plugin": "",
        }
    }

    assert _by(found, "program") == {
        "c:/apps/ledger/ledger.exe": {
            "kind": "program", "id": "c:/apps/ledger/ledger.exe", "name": "Ledger", "origin": "yours",
            "on": True, "removable": True, "plugin": "",
        },
        # The user said No to this one: it is listed, switched off. With no
        # name on its row it is named by its id.
        "c:/apps/notes/notes.exe": {
            "kind": "program", "id": "c:/apps/notes/notes.exe", "name": "c:/apps/notes/notes.exe", "origin": "yours",
            "on": False, "removable": True, "plugin": "",
        },
    }
    # No store holds a saved page before P5: the kind is listed, with nothing in it.
    assert _by(found, "screen") == {}
    assert {"kind": "screen", "count": 0, "more": False} in found["kinds"]

    extensions = _by(found, "extension")
    assert extensions["ledger"] == {
        "kind": "extension", "id": "ledger", "name": "ledger", "origin": "yours",
        "on": True, "removable": True, "plugin": "",
    }
    assert extensions["resting_ext"]["on"] is False
    assert extensions["office"]["origin"] == "came_with_app"
    assert extensions["office"]["removable"] is False


def test_what_came_with_the_app_says_so_and_cannot_be_removed(platform):
    """A fresh install: nothing added. What is listed came with the app."""
    found = I.collect(platform)
    assert found["unreadable"] == []
    own = [u for u in found["units"] if u["origin"] in ("yours", "jarvis", "plugin")]
    assert own == []
    builtin_skills = [u for u in found["units"] if u["kind"] == "skill" and u["origin"] == "came_with_app"]
    assert builtin_skills and all(u["removable"] is False for u in builtin_skills)
    example = [u for u in found["units"] if u["kind"] == "web_service"]
    assert [(u["origin"], u["removable"]) for u in example] == [("came_with_app", False)]


def test_counts_are_real_counts(seeded):
    found = I.collect(seeded)
    counts = {k["kind"]: k["count"] for k in found["kinds"]}
    for kind in C.KINDS:
        assert counts[kind] == len([u for u in found["units"] if u["kind"] == kind])
    assert counts["tool"] == 2 and counts["agent"] == 2 and counts["extension"] == 3
    assert counts["workflow"] == 1 and counts["memory_base"] == 1


def test_every_listed_thing_fits_the_published_shape(seeded):
    props = UNIT_SCHEMA["properties"]
    for unit in I.collect(seeded)["units"]:
        assert set(unit) == set(UNIT_SCHEMA["required"]) == set(props)
        assert unit["kind"] in props["kind"]["enum"]
        assert unit["origin"] in props["origin"]["enum"]
        assert isinstance(unit["on"], bool) and isinstance(unit["removable"], bool)
        assert isinstance(unit["id"], str) and unit["id"] and isinstance(unit["name"], str)
        assert unit["plugin"] == ""


def test_names_only_no_instruction_address_command_or_argument(seeded):
    """The marker is planted in a skill's body, a tool's description and
    command, an agent's instructions, a workflow's steps and description, a
    web service's address and description, a memory base's address, folder and
    key name, and an extension's arguments and environment. None of it is read into the answer."""
    assert PLANTED not in json.dumps(I.collect(seeded))


def test_the_read_writes_nothing(seeded):
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import DynamicToolRecord, EventRecord

    def state():
        with session_scope(seeded.engine) as db:
            events = len(list(db.exec(select(EventRecord.id))))
            tools = sorted(db.exec(select(DynamicToolRecord.name)))
        return events, tools, json.dumps(seeded.config.mcp_servers, sort_keys=True)

    before = state()
    I.collect(seeded)
    I.collect(seeded)
    assert state() == before


def test_the_same_install_reads_the_same_twice_in_a_fixed_order(seeded):
    first = I.collect(seeded)
    assert first == I.collect(seeded)
    order = [u["kind"] for u in first["units"]]
    assert order == sorted(order, key=list(C.KINDS).index)
    for kind in C.KINDS:
        ids = [u["id"] for u in first["units"] if u["kind"] == kind]
        assert ids == sorted(ids, key=lambda s: (s.lower(), s))


# --------------------------------------------------------------------------- #
# A store that cannot be read is NAMED.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("broken", list(C.KINDS))
def test_a_store_that_fails_is_named_and_hides_no_other(seeded, monkeypatch, broken):
    whole = I.collect(seeded)

    def boom(_platform):
        raise RuntimeError(f"cannot open C:/somewhere/private {PLANTED}")

    monkeypatch.setitem(I.READERS, broken, boom)
    found = I.collect(seeded)
    assert found["unreadable"] == [{"kind": broken, "reason": "RuntimeError"}]
    assert broken not in [k["kind"] for k in found["kinds"]]
    assert [u for u in found["units"] if u["kind"] == broken] == []
    # Every other kind is exactly what it was.
    assert [u for u in found["units"]] == [u for u in whole["units"] if u["kind"] != broken]
    # The error's own words (a path, a value) never reach the answer.
    assert PLANTED not in json.dumps(found)


def test_a_dropped_table_is_unreadable_not_empty(seeded):
    """The real failure, not a stand-in: the tools table is gone. The read
    says so; it does not say "no custom tools"."""
    from sqlalchemy import text

    with seeded.engine.begin() as conn:
        conn.execute(text("DROP TABLE dynamictoolrecord"))
    found = I.collect(seeded)
    assert [u["kind"] for u in found["unreadable"]] == ["tool"]
    assert "tool" not in [k["kind"] for k in found["kinds"]]
    assert _by(found, "agent") and _by(found, "extension")


def test_an_extension_row_without_a_name_is_unreadable_not_skipped(seeded):
    seeded.config.mcp_servers = [{"name": "ledger", "command": "npx"}, {"command": "npx"}]
    found = I.collect(seeded)
    assert found["unreadable"] == [{"kind": "extension", "reason": "ValueError"}]
    assert _by(found, "extension") == {}


@pytest.mark.parametrize(
    "servers",
    ["not a list", [["a row that is not a table"]], None],
    ids=["not-a-list", "row-not-a-table", "missing"],
)
def test_extension_rows_of_a_shape_the_settings_refuse_are_still_named(seeded, servers):
    """The settings object refuses these shapes on assignment, so a stand-in
    holds them: the read names the kind whatever it is handed."""
    stand_in = SimpleNamespace(
        engine=seeded.engine, skills=seeded.skills, integrations=seeded.integrations,
        config=SimpleNamespace(mcp_servers=servers),
    )
    found = I.collect(stand_in)
    assert [u["kind"] for u in found["unreadable"]] == ["extension"]
    assert _by(found, "tool") and _by(found, "skill")


def test_a_platform_missing_a_store_names_it(seeded):
    bare = SimpleNamespace(
        engine=seeded.engine, config=seeded.config, integrations=seeded.integrations
    )  # no skill registry
    found = I.collect(bare)
    assert found["unreadable"] == [{"kind": "skill", "reason": "AttributeError"}]
    assert _by(found, "tool") and _by(found, "workflow")


# --------------------------------------------------------------------------- #
# Bounded, and it says so.
# --------------------------------------------------------------------------- #
def test_a_kind_over_the_limit_is_cut_and_says_so(seeded, monkeypatch):
    monkeypatch.setattr(I, "PER_KIND", 1)
    found = I.collect(seeded)
    kinds = {k["kind"]: k for k in found["kinds"]}
    assert kinds["tool"] == {"kind": "tool", "count": 2, "more": True}
    assert kinds["workflow"] == {"kind": "workflow", "count": 1, "more": False}
    assert [u["id"] for u in found["units"] if u["kind"] == "tool"] == ["count_pages"]


# --------------------------------------------------------------------------- #
# Where a skill came from.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("source", "created_by", "origin"),
    [
        ("builtin", "user", "came_with_app"),
        ("user", "user", "yours"),
        ("user", "starter", "came_with_app"),
        ("user", "agent", "jarvis"),
        ("user", "proposal", "jarvis"),
        ("user", "recording", "jarvis"),
        ("user", "github", "elsewhere"),
        ("user", "something-new", "not_recorded"),
        ("claude", "user", "elsewhere"),
        ("codex", "agent", "elsewhere"),
        ("custom", "user", "elsewhere"),
    ],
)
def test_where_a_skill_came_from_is_read_from_its_record(source, created_by, origin):
    assert I.skill_origin(source, created_by) == origin


def test_every_way_a_skill_can_be_written_has_an_origin():
    """A new ``created_by`` in the skill loader must be given an origin here,
    not fall silently to "not recorded"."""
    from iron_jarvis.skills.loader import CREATED_BY_VALUES

    for created_by in CREATED_BY_VALUES:
        assert I.skill_origin("user", created_by) != "not_recorded", created_by


def test_every_kind_has_a_reader():
    assert tuple(I.READERS) == C.KINDS
