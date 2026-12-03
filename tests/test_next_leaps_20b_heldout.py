"""Next leaps 20-b: THE REACH ON THE NEW HELD-OUT SET of extension requests
(``tests/data/capability_extensions_heldout.json``, 40 requests written on
2026-12-02 before the lookup knew any extension or Directory entry).

Each request's own words are the query (no model: the lookup's "two other
ways to name it" would need one); a request is REACHED when one of its
entries is among the lookup's first five lines (``capability_search/tool.
answer``, exactly what ``find_capability`` answers). The stand-in extensions
of the file are registered on in-process ``FakeTransport`` clients (nothing
is started, the network is blocked); every Directory row is not connected.

THE SET IS HELD OUT: it is never edited, and nothing (an entry, a
description, a phrasing, a word list) is changed because a row misses. This
test fails below the number its FIRST run measured (:data:`FIRST_RUN`). The
extensions plan's E1b asks for "at least as often as for built-in tools":
the built-in tools' own-words reach on the first held-out set
(``tests/test_capability_index_v1478.py -k held_out``, the same first five)
is 90 of 164 (55%) on this tree (it was 67 of 164, 41%, at v1.478.0), and
this set's is 24 of 40 (60%), extension tools alone 18 of 31 (58%).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from iron_jarvis.capability_search import index as I
from iron_jarvis.capability_search import tool as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.mcp.client import FakeTransport, MCPClient
from iron_jarvis.mcp.tools import MCPRemoteTool

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

SET = Path(__file__).parent / "data" / "capability_extensions_heldout.json"

#: Measured at this test's FIRST run (2026-12-03, v1.653.1 + 20-b): 24 of 40
#: reached (60%): 18 of the 31 extension-tool requests, 6 of the 9 Directory
#: requests; English 23 of 36, other languages 1 of 4. Against the built-in
#: tools' own-words reach on this tree, 90 of 164 (55%). A floor, never a
#: target.
FIRST_RUN = {"all": 24, "extension_tool": 18, "directory": 6}
#: The built-in tools' own-words reach on the first held-out set, first five,
#: measured on this tree (2026-12-03) by ``test_capability_index_v1478.py -k
#: held_out`` ("right entry in the first 5 for 90 of 164"); 67 at v1.478.0.
BUILT_IN_OWN_WORDS = (90, 164)


def _load() -> dict:
    return json.loads(SET.read_text(encoding="utf-8"))


def _platform(tmp_path):
    p = create_app(str(tmp_path / "home")).state.platform
    data = _load()
    for server, tools in data["extensions"].items():
        p.config.mcp_servers.append({"name": server, "command": f"{server}-standin"})
        client = MCPClient(
            FakeTransport({"tools/call": lambda q: {"content": [{"type": "text", "text": "ok"}]}}), name=server,
        )
        for t in tools:
            p.registry.register(
                MCPRemoteTool(client, server, t["name"], t["description"], None,
                              {"readOnlyHint": True} if t["read_only"] else {}),
                mcp=True,
            )
    return p


def _hit(match: dict, want: dict) -> bool:
    if want["kind"] == "extension_tool":
        return match.get("kind") == "extension_tool" and match.get("id") == want["tool"]
    return match.get("kind") == "directory" and match.get("app") == want["app"]


def measure(platform) -> dict:
    """Reached rows by kind and language, and the misses' ids."""
    data = _load()
    got = {"all": 0, "extension_tool": 0, "directory": 0, "en": 0, "other_language": 0, "missed": []}
    for row in data["requests"]:
        _text, answer = CT.answer(platform, row["text"][: I.QUERY_CHARS], 5)
        matches = answer.get("matches") or []
        if any(_hit(m, w) for m in matches for w in row["want"]):
            got["all"] += 1
            got[row["want"][0]["kind"]] += 1
            got["en" if row["lang"] == "en" else "other_language"] += 1
        else:
            got["missed"].append(row["id"])
    return got


def test_the_set_is_the_one_written_before_the_lookup_knew_extensions():
    data = _load()
    rows = data["requests"]
    assert len(rows) == 40 and len({r["id"] for r in rows}) == 40
    assert sum(r["want"][0]["kind"] == "extension_tool" for r in rows) == 31
    assert sum(r["want"][0]["kind"] == "directory" for r in rows) == 9
    assert "@" not in SET.read_text(encoding="utf-8")


def test_the_reach_on_the_new_set_is_never_below_its_first_run(tmp_path, monkeypatch):
    monkeypatch.delenv("PIXIO_API_KEY", raising=False)
    got = measure(_platform(tmp_path))
    print(
        f"\n20-b held-out reach (own words, first five): {got['all']} of 40; "
        f"extension tools {got['extension_tool']} of 31, Directory {got['directory']} of 9; "
        f"English {got['en']} of 36, other languages {got['other_language']} of 4; "
        f"missed {got['missed']}; built-in own words {BUILT_IN_OWN_WORDS[0]} of {BUILT_IN_OWN_WORDS[1]}"
    )
    for kind, floor in FIRST_RUN.items():
        assert got[kind] >= floor, (kind, got[kind], floor, got["missed"])
