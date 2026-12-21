"""Plug-ins (P0 of ``docs/PACKS-PLAN-2026-12-19.md``): the contract and the one read.

A PLUG-IN (the word on screen from P1) is anything the user added from
outside: an app, a repo, an artifact. It is a folder with one ``plugin.json``
that says where it came from, what was approved, what it may reach, and
which PARTS it has: skills, workflows, agents, tools, web services, memory
bases, programs on this PC, extensions and saved pages. In the code a plug-in
is a ``kit``, because ``pack`` here already means ONE extension
(``mcp/pack_door.py``, the chat tools ``pack_status`` and ``pack_restart``).

P0 holds two things and no surface:

* :mod:`.contract`: the format of ``plugin.json`` and its refusal codes,
  written so a second implementation in any language gives the same answers.
  The files under ``contracts/kit/v1/`` are generated from it
  (``scripts/gen_kit_contract.py``), and the examples there
  (``fixtures.json``) are the contract's test.
* :mod:`.inventory`: ONE read over everything that has been added to this
  Iron Jarvis, of every kind, in one shape.

WHAT THIS PACKAGE NEVER DOES, in any phase: run a plug-in's code inside the
daemon, grant a permission, hold a secret, or keep a registry or a gate of
its own. Every part of a plug-in is added through the door its kind already
has, and every tool it brings is run by ``ToolRegistry.invoke``.

Nothing in the running app calls this package yet.
"""

from __future__ import annotations

from .contract import (
    CONTRACT,
    KINDS,
    ORIGINS,
    REFUSALS,
    Refusal,
    parse_manifest,
    validate_manifest,
)
from .inventory import collect
from .lifecycle import (
    KitLifecycleError,
    disable_kit,
    enable_kit,
    get_installed_kit,
    install_kit,
    list_installed_kits,
    remove_kit,
    restore_kit,
)

__all__ = [
    "CONTRACT",
    "KINDS",
    "ORIGINS",
    "REFUSALS",
    "KitLifecycleError",
    "Refusal",
    "collect",
    "disable_kit",
    "enable_kit",
    "get_installed_kit",
    "install_kit",
    "list_installed_kits",
    "parse_manifest",
    "remove_kit",
    "restore_kit",
    "validate_manifest",
]
