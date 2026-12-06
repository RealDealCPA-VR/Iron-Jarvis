"""Every PC-only tool, Undo kind and card kind keeps its EXACT class on the
phone (H-8).

The censuses in ``test_leap11a_phone_held.py`` and
``test_leap11a_phone_fail_closed.py`` prove each tool and kind is classed
somewhere; a reclass from PC-only to phone-safe is still classed, and stayed
green (``coding_session_sealed`` moved to ``PHONE_SAFE_RECORD_TOOLS``: 85
passed; ``session_sealed`` moved to ``PHONE_UNDO_KINDS``: 72 passed). These
tests read the hand-written table ``tests/_fakes/phone_pc_only.py`` (each
row says WHY it is PC-only) and check, for every row:

  P1 the class: in the PC-only set with its own words, never in the
     phone-safe set;
  P2 the behaviour: from a paired phone the tool is held in those words, the
     Undo is refused in ``UNDO_ON_PC`` (a key in ``UNDO_KEY_ON_PC``), the
     card waits in ``CARD_PC_ONLY``; from the PC none of them is held here;
  P3 the table is complete: every PC-only entry of ``phone/allowed`` has a
     row, so a new one gets its reason written down.
  P4 the routes: every route a paired phone is refused keeps its class in
     ``phone/allowed.REFUSED`` and is never in ``phone/census.ALLOWED``; every
     route of the real ``create_app`` that is refused has a row, and every
     class has its reason. (The route census only proves each route is
     classed somewhere: narrowing the "apps" pattern and allowing an app
     tool's trust route stayed green, 278 passed.)
"""

from __future__ import annotations

import json

import pytest

from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import census
from iron_jarvis.phone.context import FROM_PHONE
from tests._fakes import phone_pc_only as T


@pytest.fixture
def on_the_phone():
    token = FROM_PHONE.set("phone_pinned")
    try:
        yield
    finally:
        FROM_PHONE.reset(token)


def _record(kind: str) -> str:
    return json.dumps({"record": kind, "name": "x", "prior": None, "now": "[]"})


# --------------------------------------------------------------------------- #
# P1 / P2 tools
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", sorted(T.PC_ONLY_TOOLS))
def test_a_pc_only_tool_stays_held_for_the_pc(name):
    words_name, why = T.PC_ONLY_TOOLS[name]
    assert why.strip()
    words = getattr(A, words_name)
    assert name not in A.PHONE_SAFE_RECORD_TOOLS, (
        f"{name} was moved to PHONE_SAFE_RECORD_TOOLS, but it waits for the PC: {why}"
    )
    assert name in A.PHONE_HELD_TOOLS, f"{name} is no longer held for the PC, but it must be: {why}"
    assert A.PHONE_HELD_TOOLS[name] == words, f"{name} is held in other words than {words_name}"
    assert "on your PC" in words


@pytest.mark.parametrize("name", sorted(T.PC_ONLY_TOOLS))
def test_a_pc_only_tool_is_refused_from_the_phone_and_not_from_the_pc(name, on_the_phone):
    words = getattr(A, T.PC_ONLY_TOOLS[name][0])
    assert A.tool_refusal(name) == words
    assert A.tool_refusal(name, {}) == words
    assert A.held_now(name, {}) == words
    FROM_PHONE.set("")
    assert A.tool_refusal(name) == ""


@pytest.mark.parametrize("name", sorted(T.PC_ONLY_TOOL_ARGS))
def test_a_tool_held_for_some_arguments_stays_held_for_them(name, on_the_phone):
    field, values, words_name, why = T.PC_ONLY_TOOL_ARGS[name]
    assert why.strip()
    words = getattr(A, words_name)
    assert A.PHONE_HELD_WHEN.get(name) == (field, values, words), (
        f"{name}'s hold for {field} in {sorted(values)} changed, but it waits for the PC: {why}"
    )
    for value in sorted(values):
        assert A.tool_refusal(name, {field: value}) == words, value
    assert A.tool_refusal(name, {field: "off"}) == ""


# --------------------------------------------------------------------------- #
# P1 / P2 Undo
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", sorted(T.PC_ONLY_UNDO_KINDS))
def test_a_pc_only_undo_kind_stays_on_the_pc(kind):
    why = T.PC_ONLY_UNDO_KINDS[kind]
    assert why.strip()
    assert kind not in A.PHONE_UNDO_KINDS, (
        f"the Undo kind {kind} was moved to PHONE_UNDO_KINDS, but it is pressed on the PC: {why}"
    )
    assert kind in A.PC_UNDO_KINDS, f"the Undo kind {kind} is no longer in PC_UNDO_KINDS: {why}"


@pytest.mark.parametrize("kind", sorted(T.PC_ONLY_UNDO_KINDS))
def test_a_pc_only_undo_is_refused_from_the_phone_and_not_from_the_pc(kind, on_the_phone):
    assert A.undo_refusal(A.RECORD_JOURNAL_KIND, _record(kind)) == A.UNDO_ON_PC
    FROM_PHONE.set("")
    assert A.undo_refusal(A.RECORD_JOURNAL_KIND, _record(kind)) == ""


@pytest.mark.parametrize("kind", sorted(T.PC_ONLY_JOURNAL_KINDS))
def test_a_key_is_never_put_back_from_the_phone(kind, on_the_phone):
    assert T.PC_ONLY_JOURNAL_KINDS[kind].strip()
    assert kind in A.PC_UNDO_JOURNAL_KINDS and kind not in A.PHONE_UNDO_JOURNAL_KINDS
    assert A.undo_refusal(kind, json.dumps({"names": {"x": None}})) == A.UNDO_KEY_ON_PC


# --------------------------------------------------------------------------- #
# P1 / P2 cards
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", sorted(T.PC_ONLY_CARD_KINDS))
def test_a_pc_only_card_waits_for_the_pc_however_fresh_the_phone(kind, on_the_phone, monkeypatch):
    from iron_jarvis.phone import context as C

    assert T.PC_ONLY_CARD_KINDS[kind].strip()
    assert kind in A.PC_ONLY_CARD_KINDS
    monkeypatch.setattr(C, "signed_in_fresh", lambda: True)
    assert A.card_waits(kind, "once") == A.CARD_PC_ONLY
    assert A.card_waits(kind, "always") == A.CARD_PC_ONLY
    assert A.card_waits(kind, "deny") == "", "Deny is always the phone's to press"


# --------------------------------------------------------------------------- #
# P3 the table is complete
# --------------------------------------------------------------------------- #


def test_every_pc_only_entry_has_a_row_with_its_reason():
    missing_tools = sorted(set(A.PHONE_HELD_TOOLS) - set(T.PC_ONLY_TOOLS))
    assert not missing_tools, (
        f"held for the PC with no row in tests/_fakes/phone_pc_only.PC_ONLY_TOOLS: {missing_tools}"
    )
    missing_args = sorted(set(A.PHONE_HELD_WHEN) - set(T.PC_ONLY_TOOL_ARGS))
    assert not missing_args, f"held for some arguments with no row in PC_ONLY_TOOL_ARGS: {missing_args}"
    missing_kinds = sorted(A.PC_UNDO_KINDS - set(T.PC_ONLY_UNDO_KINDS))
    assert not missing_kinds, f"an Undo kind pressed on the PC with no row in PC_ONLY_UNDO_KINDS: {missing_kinds}"
    missing_journal = sorted(A.PC_UNDO_JOURNAL_KINDS - set(T.PC_ONLY_JOURNAL_KINDS))
    assert not missing_journal, f"a journal kind with no row in PC_ONLY_JOURNAL_KINDS: {missing_journal}"
    missing_cards = sorted(A.PC_ONLY_CARD_KINDS - set(T.PC_ONLY_CARD_KINDS))
    assert not missing_cards, f"a card kind with no row in PC_ONLY_CARD_KINDS: {missing_cards}"


def test_the_rules_named_ones_are_in_the_table():
    """The sealed room (29-b), Local only and reading a program's windows
    (11-a, v1.672.0) by name, so the table cannot lose them quietly."""
    assert "coding_session_sealed" in T.PC_ONLY_TOOLS
    assert {"session_sealed", "chat_local_only", "desktop_program"} <= set(T.PC_ONLY_UNDO_KINDS)
    assert {"local_only", "privacy", "program"} <= set(T.PC_ONLY_CARD_KINDS)
    assert {"config_secret", "secret_set"} <= set(T.PC_ONLY_TOOLS)


# --------------------------------------------------------------------------- #
# P4 the routes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("method", "template"), sorted(T.PC_ONLY_ROUTES))
def test_a_refused_route_keeps_its_class(method, template):
    key = T.PC_ONLY_ROUTES[(method, template)]
    why = T.PC_ONLY_ROUTE_CLASSES[key]
    assert (method, template) not in census.ALLOWED, (
        f"{method} {template} was added to phone/census.ALLOWED, but a phone is refused it: {why}"
    )
    got = A.refusal_for(method, template)
    assert got is not None, f"{method} {template} is no longer refused to a phone, but it must be: {why}"
    assert got.key == key, f"{method} {template} is refused as {got.key!r}, not {key!r}: {why}"
    assert got.words.strip() and got.href


def test_every_refused_class_has_its_reason():
    assert {r.key for r in A.REFUSED} == set(T.PC_ONLY_ROUTE_CLASSES)
    assert all(why.strip() for why in T.PC_ONLY_ROUTE_CLASSES.values())


def test_every_refused_route_of_the_app_has_a_row(tmp_path, monkeypatch):
    from starlette.routing import Route, WebSocketRoute

    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", "install-word-for-the-pinned-tests")
    app = create_app(str(tmp_path / "pc"))
    routes: set[tuple[str, str]] = set()
    for r in app.routes:
        if isinstance(r, WebSocketRoute):
            routes.add(("WS", r.path))
        elif isinstance(r, Route):
            routes |= {(m, r.path) for m in (r.methods or []) if m != "HEAD"}
    assert len(routes) > 500  # the real app, not a stub
    refused = {rt for rt in routes if A.refusal_for(*rt) is not None}
    missing = sorted(refused - set(T.PC_ONLY_ROUTES), key=lambda x: (x[1], x[0]))
    assert not missing, (
        "routes a phone is refused with no row in tests/_fakes/phone_pc_only.PC_ONLY_ROUTES:\n"
        + "\n".join(f"    ({m!r}, {t!r}): {A.refusal_for(m, t).key!r}," for m, t in missing)
    )
    stale = sorted(set(T.PC_ONLY_ROUTES) - routes)
    assert not stale, "rows for routes that are gone: " + repr(stale)
