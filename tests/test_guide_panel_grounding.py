"""Guide panel grounding & anti-leak prompt framing in ``agents/threads.py``.

Pins:
1. ``run_round`` with ``@guide how to add my outlook`` after 3 unrelated chat
   turns passes clean ``"how to add my outlook"`` (no ``@guide``, no ``user:``,
   no prior assistant or unrelated turn words) into ``ground()``, and
   supplements retrieval with canonical ``Microsoft 365`` so the Outlook /
   Microsoft 365 setup material reaches the Guide seat's system prompt.
2. Short follow-up ``@guide what about a work account?`` retains context from
   the prior user question about Outlook within ``DEFAULT_GROUND_CHARS``
   without polluting standalone questions.
3. Backward compatibility with 4-argument ``_speak_local(seat, others,
   transcript, d)`` test doubles and direct callers, plus 2-argument
   ``_guide_material(transcript, d)`` fallback extracting only the last
   ``User:`` turn from ``transcript``.
4. ``iron_jarvis.agents.threads`` has zero imports from ``iron_jarvis.daemon``.
5. Guide panel system prompt includes :data:`PANEL_GUIDE_RULES` (anti-leak and
   no-"ask me in the main chat" deflection rules) right after
   :data:`PANEL_NO_TOOLS` and before ``# Iron Jarvis reference``, while
   non-Guide seats stay untouched.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import iron_jarvis.agents.threads as threads_mod
from iron_jarvis.agents.threads import (
    PANEL_GUIDE_RULES,
    PANEL_NO_TOOLS,
    PROJECT_ROOM_LINE,
    AgentThreads,
    clean_participants,
)
from iron_jarvis.agents.types import get_agent_definition
from iron_jarvis.core.models import AgentType
from iron_jarvis.daemon.app import create_app
from iron_jarvis.guide.corpus import DEFAULT_GROUND_CHARS
from tests._fakes.rooms import rooms


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path))


def _spy_adapter_systems(platform) -> list[str]:
    seen: list[str] = []
    real_get = platform.providers.get

    def spy_get(provider, model=None):
        adapter = real_get(provider, model)
        if getattr(adapter, "_ij_guide_panel_spied", False):
            return adapter
        adapter._ij_guide_panel_spied = True
        real_complete = adapter.complete

        async def spy(*, system, messages, tools):
            seen.append(system)
            return await real_complete(system=system, messages=messages, tools=tools)

        adapter.complete = spy
        return adapter

    platform.providers.get = spy_get
    return seen


_UNRELATED_CHAT_HISTORY = [
    {
        "who": "user",
        "content": "parse the quarterly depreciation CSV ledger for warehouse forklifts",
    },
    {
        "who": "jarvis",
        "content": (
            "I parsed 42 forklift rows from the CSV ledger and flagged two "
            "salvage-value anomalies in column F."
        ),
    },
    {
        "who": "user",
        "content": "format those depreciation anomalies as a markdown table",
    },
    {
        "who": "jarvis",
        "content": (
            "Here is the markdown table comparing straight-line MACRS basis "
            "against the book ledger figures."
        ),
    },
    {
        "who": "user",
        "content": "double-check the five-year half-year convention arithmetic",
    },
    {
        "who": "jarvis",
        "content": (
            "Verified: year-one depreciation uses 20% under the half-year "
            "convention with zero rounding drift."
        ),
    },
]


# --------------------------------------------------------------------------- #
# 1. Clean standalone query after 3 unrelated chat turns + canonical app alias
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_run_round_passes_clean_outlook_query_to_ground_after_unrelated_turns(
    app, monkeypatch
):
    import iron_jarvis.guide as guide_pkg

    real_ground = guide_pkg.ground
    ground_queries: list[str] = []

    def spy_ground(platform, query: str, **kwargs) -> str:
        ground_queries.append(query)
        return real_ground(platform, query, **kwargs)

    monkeypatch.setattr(guide_pkg, "ground", spy_ground)
    systems = _spy_adapter_systems(app.state.platform)

    threads = AgentThreads(app.state.platform.engine)
    room = threads.create(
        "Chat panel",
        clean_participants([{"source": "builtin", "name": "guide", "role": "participant"}]),
    )
    out = await threads.run_round(
        room.id,
        "@guide how to add my outlook",
        app.state.d,
        chat_history=list(_UNRELATED_CHAT_HISTORY),
    )

    assert out["spoke"] == ["builtin:guide"]
    assert ground_queries, "ground() was never called for @guide"
    # Primary ground() call receives the exact cleaned question.
    assert ground_queries[0] == "how to add my outlook"

    for q in ground_queries:
        low = q.lower()
        assert "@guide" not in low
        assert "user:" not in low
        assert "iron jarvis:" not in low
        # Zero pollution from the 3 prior unrelated chat turns or assistant replies.
        for noise in ("forklift", "depreciation", "macrs", "salvage", "warehouse", "csv"):
            assert noise not in low, f"unrelated word {noise!r} leaked into query {q!r}"

    # Canonical app supplementation ("outlook" -> "Microsoft 365") ensures the
    # Handbook's Microsoft 365 setup chapter reaches the Guide's system prompt.
    assert any("microsoft 365" in q.lower() for q in ground_queries)
    assert systems, "adapter never received a system prompt"
    guide_system = systems[-1]
    assert "Microsoft 365, locked down for client data" in guide_system
    assert "Settings › Connections" in guide_system


@pytest.mark.asyncio
async def test_guide_material_without_user_message_extracts_only_last_user_turn(
    app, monkeypatch
):
    """When ``_guide_material(transcript, d)`` is called with 2 args (empty
    ``user_message``), it extracts ONLY the final ``User:`` turn rather than
    dumping ``transcript[-600:]`` with assistant prose."""
    import iron_jarvis.guide as guide_pkg

    real_ground = guide_pkg.ground
    ground_queries: list[str] = []

    def spy_ground(platform, query: str, **kwargs) -> str:
        ground_queries.append(query)
        return real_ground(platform, query, **kwargs)

    monkeypatch.setattr(guide_pkg, "ground", spy_ground)

    transcript = (
        "The conversation so far — the user's chat with Iron Jarvis and this "
        "panel, oldest first:\n\n"
        "User: summarize the forklift CSV anomalies\n\n"
        "Iron Jarvis: Look at VOCABULARY.md and the /chat routes in the daemon "
        "for forklift salvage rules and pipeline details.\n\n"
        "User: @guide: how to add my outlook?"
    )
    material = await AgentThreads._guide_material(transcript, app.state.d)
    assert ground_queries
    assert ground_queries[0] == "how to add my outlook"
    for q in ground_queries:
        for noise in ("forklift", "vocabulary", "salvage", "@guide", "user:"):
            assert noise not in q.lower()
    assert "Microsoft 365, locked down for client data" in material


# --------------------------------------------------------------------------- #
# 2. Short follow-up retains context from the prior user question about Outlook
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_short_followup_retains_prior_outlook_question_context(app, monkeypatch):
    import iron_jarvis.guide as guide_pkg

    real_ground = guide_pkg.ground
    ground_calls: list[tuple[str, int | None]] = []

    def spy_ground(platform, query: str, **kwargs) -> str:
        ground_calls.append((query, kwargs.get("char_budget")))
        return real_ground(platform, query, **kwargs)

    monkeypatch.setattr(guide_pkg, "ground", spy_ground)
    systems = _spy_adapter_systems(app.state.platform)

    threads = AgentThreads(app.state.platform.engine)
    room = threads.create(
        "Outlook panel",
        clean_participants([{"source": "builtin", "name": "guide", "role": "participant"}]),
    )
    history = list(_UNRELATED_CHAT_HISTORY) + [
        {"who": "user", "content": "@guide how to add my outlook"},
        {
            "who": "builtin:guide",
            "content": "Open Settings › Connections and pick the Microsoft 365 card.",
        },
    ]

    out = await threads.run_round(
        room.id,
        "@guide what about a work account?",
        app.state.d,
        chat_history=history,
    )

    assert out["spoke"] == ["builtin:guide"]
    queries = [q for q, _b in ground_calls]
    assert queries[0] == "what about a work account"
    # Secondary lookup carries the prior Outlook question (and canonical M365),
    # never the older unrelated forklift turns or the assistant's reply words.
    assert len(queries) >= 2
    assert any("how to add my outlook" in q.lower() for q in queries[1:])
    for q in queries:
        for noise in ("forklift", "depreciation", "@guide", "user:"):
            assert noise not in q.lower()

    guide_system = systems[-1]
    ref_start = guide_system.index("# Iron Jarvis reference")
    app_search_marker = "\n\n# Matching things in this install"
    ref_end = (
        guide_system.index(app_search_marker)
        if app_search_marker in guide_system
        else len(guide_system)
    )
    ref_block = guide_system[ref_start:ref_end]
    # Merged reference block stays within DEFAULT_GROUND_CHARS (+ small truncation suffix).
    assert len(ref_block) <= DEFAULT_GROUND_CHARS + 30
    assert "Work or school account" in ref_block
    assert "Microsoft 365, locked down for client data" in ref_block


@pytest.mark.asyncio
async def test_canonical_app_alias_supplements_app_search_too(app):
    """If the user has a workflow named after canonical ``Microsoft 365``,
    asking ``@guide`` about ``my outlook`` still surfaces it via ``app_search``."""
    with TestClient(app) as client:
        r = client.post(
            "/workflows",
            json={
                "name": "Microsoft 365 Morning Triage",
                "description": "Summarize morning mail",
                "steps": [{"name": "s", "agent": "builder", "task": "t"}],
            },
        )
        assert r.status_code in (200, 201), r.text
        material = await AgentThreads._guide_material(
            "User: @guide how to add my outlook",
            app.state.d,
            user_message="@guide how to add my outlook",
        )
        assert "Matching things in this install" in material
        assert "Microsoft 365 Morning Triage" in material


# --------------------------------------------------------------------------- #
# 3. 4-argument _speak_local test-double & caller signature compatibility
# --------------------------------------------------------------------------- #
def test_four_arg_speak_local_test_double_stays_compatible(app, monkeypatch):
    """Existing tests monkeypatch ``AgentThreads._speak_local`` with a strict
    4-parameter signature ``(self, p, others, transcript, d)`` and no
    ``**kwargs``. ``run_round`` with a non-empty ``user_message`` must not
    raise ``TypeError: unexpected keyword argument 'user_message'``."""
    seen: list[tuple[str, str]] = []

    async def strict_four_arg_spy(self, seat, others, transcript, d):
        seen.append((seat["name"], transcript))
        return f"{seat['name']} ok"

    monkeypatch.setattr(AgentThreads, "_speak_local", strict_four_arg_spy)

    with TestClient(app) as client:
        tid = (
            rooms(client)
            .post(
                "/agents/threads",
                json={"participants": [{"source": "builtin", "name": "guide", "role": "lead"}]},
            )
            .json()["id"]
        )
        res = rooms(client).post(
            f"/agents/threads/{tid}/say",
            json={"message": "@guide how to add my outlook"},
        )
        assert res.status_code == 200, res.text
        entries = res.json()["entries"]
        guide_entry = next(e for e in entries if e["who"] == "builtin:guide")
        assert guide_entry["content"] == "guide ok"
        assert "error" not in guide_entry
    assert len(seen) == 1
    assert seen[0][0] == "guide"


@pytest.mark.asyncio
async def test_direct_four_arg_caller_of_speak_local_still_works(app):
    threads = AgentThreads(app.state.platform.engine)
    seat = {"key": "builtin:guide", "source": "builtin", "name": "guide", "role": "advisor"}
    reply = await threads._speak_local(
        seat,
        [],
        "User: @guide how do updates install?",
        app.state.d,
    )
    assert isinstance(reply, str) and reply.strip()


# --------------------------------------------------------------------------- #
# 4. Hard import boundary: zero imports from iron_jarvis.daemon in threads.py
# --------------------------------------------------------------------------- #
def test_agents_threads_has_zero_imports_from_daemon():
    threads_path = Path(inspect.getsourcefile(threads_mod) or "")
    source = threads_path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    tree = ast.parse(source, filename=str(threads_path))

    bad_imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "iron_jarvis.daemon" or alias.name.startswith(
                    "iron_jarvis.daemon."
                ):
                    bad_imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level == 0 and (
                mod == "iron_jarvis.daemon" or mod.startswith("iron_jarvis.daemon.")
            ):
                bad_imports.append(mod)
            elif node.level >= 2 and (mod == "daemon" or mod.startswith("daemon.")):
                bad_imports.append(f"{'.' * node.level}{mod}")
            elif node.level >= 2 and mod == "" and any(a.name == "daemon" for a in node.names):
                bad_imports.append("..daemon")

    assert bad_imports == [], f"threads.py must never import from daemon: {bad_imports}"
    assert "daemon.routes" not in source
    assert "from ..daemon" not in source


# --------------------------------------------------------------------------- #
# 5. Guide panel system prompt anti-leak / anti-deflection & PANEL_NO_TOOLS order
# --------------------------------------------------------------------------- #
def test_guide_system_prompt_has_anti_leak_rules_after_panel_no_tools(app):
    guide_seat = {"key": "builtin:guide", "source": "builtin", "name": "guide", "role": "advisor"}
    builder_seat = {
        "key": "builtin:builder",
        "source": "builtin",
        "name": "builder",
        "role": "builder",
    }

    guide_base = get_agent_definition(AgentType.GUIDE).system_prompt
    guide_sys = AgentThreads._system_for(guide_seat, [builder_seat], guide_base)

    # Spine order preserved: identity -> role_line -> PANEL_NO_TOOLS -> PANEL_GUIDE_RULES.
    assert "As the Guide" in guide_sys
    assert PANEL_NO_TOOLS in guide_sys
    assert PANEL_GUIDE_RULES in guide_sys
    assert (
        guide_sys.index("As the Guide")
        < guide_sys.index("in a panel conversation")
        < guide_sys.index(PANEL_NO_TOOLS)
        < guide_sys.index(PANEL_GUIDE_RULES)
    )

    # Anti-leak & anti-deflection rules explicitly present.
    for forbidden_leak in (
        "for this round",
        "the guide reference I was handed",
        "handed",
        "live catalog",
        "chat routes",
        "injected block",
        "in a normal session I would search",
        "ask me in the main chat",
    ):
        assert forbidden_leak in guide_sys

    assert "separate grants" in guide_sys
    assert "one plain sentence" in guide_sys

    # Non-Guide seats do NOT receive Guide-specific panel rules.
    builder_base = get_agent_definition(AgentType.BUILDER).system_prompt
    builder_sys = AgentThreads._system_for(builder_seat, [guide_seat], builder_base)
    assert PANEL_NO_TOOLS in builder_sys
    assert PANEL_GUIDE_RULES not in builder_sys

    # End-to-end check in a real round (and inside a project room):
    # PANEL_NO_TOOLS < PANEL_GUIDE_RULES < PROJECT_ROOM_LINE < # Iron Jarvis reference.
    systems = _spy_adapter_systems(app.state.platform)
    with TestClient(app) as client:
        p_root = Path(app.state.platform.config.home) / "proj"
        p_root.mkdir(parents=True, exist_ok=True)
        pid = client.post(
            "/projects",
            json={"name": "Client Tax", "root": str(p_root), "instructions": "Keep figures exact."},
        ).json()["id"]
        tid = (
            rooms(client)
            .post(
                "/agents/threads",
                json={
                    "participants": [{"source": "builtin", "name": "guide", "role": "advisor"}],
                    "project_id": pid,
                },
            )
            .json()["id"]
        )
        r = rooms(client).post(
            f"/agents/threads/{tid}/say",
            json={"message": "@guide how to add my outlook"},
        )
        assert r.status_code == 200, r.text

    full_sys = systems[-1]
    assert (
        full_sys.index(PANEL_NO_TOOLS)
        < full_sys.index(PANEL_GUIDE_RULES)
        < full_sys.index(PROJECT_ROOM_LINE)
        < full_sys.index("# Iron Jarvis reference")
    )
