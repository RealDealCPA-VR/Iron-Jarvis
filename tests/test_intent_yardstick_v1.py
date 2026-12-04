"""The intent yardstick, v1: does a chat reply get the tools its job needs?

``tests/fixtures/intent_yardstick_v1/`` (see its README.md): a made-up home
(``home.json``), 60 everyday jobs and 40 look-alikes, split by a seeded
shuffle into ``practice.json`` (build against it) and ``sealed.json`` (opened
only to score a release). The same rows are run live, against a real local
model, by ``scripts/measure_intent_yardstick.py``; this file runs them with NO
model, through the word rules only.

Each phrasing goes through what the stream lane offers a reply: the arming
both chat lanes call (``chat_turn._resolve_armed_tools``, no model limit, Auto
tools on, no attachments, the row's folder as the chat's folder) plus the
stream lane's ask tier (``autoselect.select_ask_tools`` and
``chat_turn.settings_ask_tools``), as ``tests/test_capability_reach_v1478.py``
does. A phrasing is REACHED when every group in its row's ``needs`` has at
least one offered tool. A look-alike is a CHANGER when it is offered any tool
that is not a pure reader (``capability_search.join._reads``).

THE SEALED HALF is never read for ideas: its test prints and asserts numbers
only, so nothing in a CI log says which sealed row missed. A fix found by
reading the practice half's misses is checked on the sealed half; a fix found
by reading the sealed half is checked on newly written rows.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from iron_jarvis.capability_search.join import _reads, joinable
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.tools.autoselect import select_ask_tools

pytestmark = pytest.mark.usefixtures("no_network")

HERE = Path(__file__).parent / "fixtures" / "intent_yardstick_v1"

#: MEASURED on v1.660.1 (2026-12-04), the word rules alone, no model: of the
#: 60 phrasings in each half (30 jobs, short and long), this many reached
#: every group of their job (practice: short 15, long 12; sealed: short 20,
#: long 12); of the 20 look-alikes in each half, this many were offered a
#: tool that changes something. Today's numbers, as floors and ceilings: the
#: reached numbers only ever go up, the changer numbers only ever down.
PRACTICE_REACHED = 27
SEALED_REACHED = 32
PRACTICE_LOOKALIKE_CHANGERS = 1
SEALED_LOOKALIKE_CHANGERS = 2

KINDS = {"pdf", "docx", "xlsx", "csv", "txt", "md", "png"}
JOB_KEYS = {"id", "kind", "area", "short", "long", "folder", "needs", "doable"}
LOOKALIKE_KEYS = {"id", "kind", "area", "short", "folder", "needs", "doable"}
#: File names a row asks to CREATE (so they are not in the home).
CREATED = {"market-stall.png", "apple-cake.pdf"}
_FILE_NAME = re.compile(r"[\w.-]+\.(?:pdf|docx|xlsx|csv|txt|md|png)\b")


def _load(name: str):
    # CI's Windows runners check out with CRLF: normalise at the reader.
    return json.loads((HERE / name).read_text(encoding="utf-8").replace("\r\n", "\n"))


HOME = _load("home.json")["files"]
PRACTICE = _load("practice.json")["rows"]
SEALED = _load("sealed.json")["rows"]


def _folders() -> set[str]:
    out = set()
    for f in HOME:
        parts = f["path"].split("/")
        for i in range(1, len(parts)):
            out.add("/".join(parts[:i]))
    return out


def _texts(row: dict) -> list[str]:
    return [row["short"]] + ([row["long"]] if row["kind"] == "job" else [])


def offered(platform, home: Path, text: str, folder: str) -> set[str]:
    """What the stream lane offers a reply to *text* in a chat whose folder
    is *folder* (the POST lane's whole arming plus the stream lane's ask
    tier), as names the registry knows."""
    body = ChatBody(
        messages=[{"role": "user", "content": text}], auto_tools=True,
        workspace_dir=str(home / folder) if folder else "",
    )
    armed = list(CT._resolve_armed_tools(_Deps(platform), body)[0])
    ask = [t for t in select_ask_tools(text) if t not in armed]
    ask += CT.settings_ask_tools(_Deps(platform), text, armed, ask)
    return {t for t in set(armed) | set(ask) if platform.registry.get(t) is not None}


class _Deps:
    def __init__(self, platform) -> None:
        self.platform = platform


def _changers(platform, names: set[str]) -> list[str]:
    return sorted(n for n in names if not _reads(platform.registry.get(n), n))


def _measure(platform, home: Path, rows: list[dict]) -> dict:
    """Counts for one half, and (for the practice half's own messages only)
    which phrasings missed and which look-alikes were offered a changer."""
    reached = {"short": 0, "long": 0}
    misses: list[tuple[str, str, list[list[str]]]] = []
    changers: list[tuple[str, list[str]]] = []
    for row in rows:
        if row["kind"] == "job":
            for form in ("short", "long"):
                got = offered(platform, home, row[form], row["folder"])
                missing = [g for g in row["needs"] if not set(g) & got]
                if missing:
                    misses.append((row["id"], form, missing))
                else:
                    reached[form] += 1
        else:
            w = _changers(platform, offered(platform, home, row["short"], row["folder"]))
            if w:
                changers.append((row["id"], w))
    return {"short": reached["short"], "long": reached["long"],
            "reached": reached["short"] + reached["long"],
            "misses": misses, "changers": changers}


# --------------------------------------------------------------------------- #
# the shape of the set
# --------------------------------------------------------------------------- #
def test_the_home_is_well_formed():
    paths = [f["path"] for f in HOME]
    assert len(paths) == len(set(paths)), "a path twice"
    assert 40 <= len(paths) <= 70, len(paths)
    for f in HOME:
        p = f["path"]
        assert "\\" not in p and not p.startswith("/") and ".." not in p.split("/"), p
        assert f["kind"] in KINDS, f
        assert p.lower().endswith("." + f["kind"]), p
        if f["kind"] == "pdf":
            assert f["pages"] and all(isinstance(t, str) and t for t in f["pages"]), p
        elif f["kind"] == "docx":
            assert f["paragraphs"] and all(isinstance(t, str) for t in f["paragraphs"]), p
        elif f["kind"] == "xlsx":
            assert f["sheets"] and all(isinstance(r, list) for s in f["sheets"].values() for r in s), p
        elif f["kind"] == "csv":
            assert f["rows"] and all(isinstance(r, list) for r in f["rows"]), p
        elif f["kind"] in ("txt", "md"):
            assert isinstance(f["text"], str) and f["text"], p
        else:
            assert f["width"] > 0 and f["height"] > 0 and f["label"], p
    assert {p.split("/")[0] for p in paths} <= {"Desktop", "Documents", "Downloads", "Pictures"}
    assert "@" not in json.dumps(HOME)


@pytest.mark.parametrize("half", ["practice", "sealed"])
def test_the_rows_are_well_formed(platform, half):
    """Shape only. A failure names a row's id and the rule it breaks, never
    its words (the sealed half's words stay out of every log)."""
    rows = PRACTICE if half == "practice" else SEALED
    other = SEALED if half == "practice" else PRACTICE
    can_join = joinable()
    folders = _folders()
    names = {f["path"].rsplit("/", 1)[-1] for f in HOME}
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "an id twice"
    assert not set(ids) & {r["id"] for r in other}, "an id in both halves"
    assert sum(r["kind"] == "job" for r in rows) == 30
    assert sum(r["kind"] == "lookalike" for r in rows) == 20
    for row in rows:
        rid = row["id"]
        if row["kind"] == "job":
            assert set(row) == JOB_KEYS, rid
            assert rid.startswith("j"), rid
            assert row["short"].strip() and row["long"].strip(), rid
            assert row["needs"] and all(g for g in row["needs"]), rid
            for group in row["needs"]:
                assert len(group) == len(set(group)), rid
                for tool in group:
                    assert platform.registry.get(tool) is not None, (rid, "not registered")
                    assert tool in can_join, (rid, "not joinable")
        else:
            assert set(row) == LOOKALIKE_KEYS, rid
            assert rid.startswith("l"), rid
            assert row["short"].strip(), rid
            assert row["needs"] == [], rid
        assert isinstance(row["doable"], bool), rid
        assert row["area"], rid
        assert row["folder"] == "" or row["folder"] in folders, (rid, "folder not in the home")
        for text in _texts(row):
            assert "@" not in text, rid
            for name in _FILE_NAME.findall(text):
                assert name in names or name in CREATED, (rid, "a file not in the home")


def test_the_two_halves_hold_all_hundred_rows():
    ids = {r["id"] for r in PRACTICE + SEALED}
    assert ids == {f"j{n:03d}" for n in range(1, 61)} | {f"l{n:03d}" for n in range(1, 41)}


# --------------------------------------------------------------------------- #
# the word rules' own score
# --------------------------------------------------------------------------- #
def test_the_practice_half_through_the_word_rules(platform, project_root, capsys):
    got = _measure(platform, Path(project_root) / "home", PRACTICE)
    with capsys.disabled():
        print(f"\npractice: reached {got['reached']} of 60 phrasings "
              f"(short {got['short']} of 30, long {got['long']} of 30); "
              f"look-alikes offered a changer: {len(got['changers'])} of 20")
    assert got["reached"] >= PRACTICE_REACHED, got["misses"]
    assert len(got["changers"]) <= PRACTICE_LOOKALIKE_CHANGERS, got["changers"]


def test_the_sealed_half_through_the_word_rules(platform, project_root, capsys):
    """NUMBERS ONLY: nothing printed or asserted here names a sealed row."""
    reached, short, long_, changers = _sealed_numbers(platform, Path(project_root) / "home")
    with capsys.disabled():
        print(f"\nsealed: reached {reached} of 60 phrasings "
              f"(short {short} of 30, long {long_} of 30); "
              f"look-alikes offered a changer: {changers} of 20")
    assert reached >= SEALED_REACHED
    assert changers <= SEALED_LOOKALIKE_CHANGERS


def _sealed_numbers(platform, home: Path) -> tuple[int, int, int, int]:
    got = _measure(platform, home, SEALED)
    return got["reached"], got["short"], got["long"], len(got["changers"])
