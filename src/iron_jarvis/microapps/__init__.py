"""On-Demand Sealed Micro-Apps (Option B) backend core.

Exports are resolved lazily via PEP 562 ``__getattr__`` so importing
``iron_jarvis.microapps.models`` during ``core.db.init_db`` pulls in ZERO
cross-area modules (keeping ``test_dep_graph.py`` clean).
"""

from __future__ import annotations

from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    # models
    "MAX_HTML_BYTES": (".models", "MAX_HTML_BYTES"),
    "MAX_STATE_BYTES": (".models", "MAX_STATE_BYTES"),
    "MAX_TITLE_CHARS": (".models", "MAX_TITLE_CHARS"),
    "MAX_VERSIONS": (".models", "MAX_VERSIONS"),
    "MICROAPP_ID_RE": (".models", "MICROAPP_ID_RE"),
    "MicroAppRecord": (".models", "MicroAppRecord"),
    "new_microapp_id": (".models", "new_microapp_id"),
    "parse_state": (".models", "parse_state"),
    "parse_versions": (".models", "parse_versions"),
    "record_to_dict": (".models", "record_to_dict"),
    "versions_summary": (".models", "versions_summary"),
    # sdk
    "MICROAPP_CSP": (".sdk", "MICROAPP_CSP"),
    "build_sealed_srcdoc": (".sdk", "build_sealed_srcdoc"),
    # store
    "DEFAULT_SCOPE_TTL_S": (".store", "DEFAULT_SCOPE_TTL_S"),
    "MicroAppError": (".store", "MicroAppError"),
    "ScopeTokenClaims": (".store", "ScopeTokenClaims"),
    "create_microapp": (".store", "create_microapp"),
    "delete_microapps_for_thread": (".store", "delete_microapps_for_thread"),
    "ensure_microapp_table": (".store", "ensure_microapp_table"),
    "get_microapp": (".store", "get_microapp"),
    "list_microapps_for_thread": (".store", "list_microapps_for_thread"),
    "mint_scope_token": (".store", "mint_scope_token"),
    "rollback_microapp_version": (".store", "rollback_microapp_version"),
    "set_pinned_kit_id": (".store", "set_pinned_kit_id"),
    "update_microapp": (".store", "update_microapp"),
    "update_microapp_state": (".store", "update_microapp_state"),
    "verify_scope_token": (".store", "verify_scope_token"),
    # bridge
    "DEFAULT_PROPOSAL_TTL_S": (".bridge", "DEFAULT_PROPOSAL_TTL_S"),
    "MAX_PROPOSALS": (".bridge", "MAX_PROPOSALS"),
    "MicroAppProposal": (".bridge", "MicroAppProposal"),
    "ProposalStore": (".bridge", "ProposalStore"),
    "decide_microapp_proposal": (".bridge", "decide_microapp_proposal"),
    "handle_microapp_propose": (".bridge", "handle_microapp_propose"),
    "handle_microapp_read": (".bridge", "handle_microapp_read"),
    # pin
    "pin_microapp_as_plugin": (".pin", "pin_microapp_as_plugin"),
    # tools
    "MicroAppRenderTool": (".tools", "MicroAppRenderTool"),
    "MicroAppUpdateTool": (".tools", "MicroAppUpdateTool"),
    "microapp_tools": (".tools", "microapp_tools"),
    # arming
    "MICROAPP_TOOLS": (".arming", "MICROAPP_TOOLS"),
    "MICROAPP_TOOL_NOTE": (".arming", "MICROAPP_TOOL_NOTE"),
    "arm_microapp_tools": (".arming", "arm_microapp_tools"),
    "harness_microapp_tools_for": (".arming", "harness_microapp_tools_for"),
    "thread_has_microapps": (".arming", "thread_has_microapps"),
    "wants_microapp": (".arming", "wants_microapp"),
}

__all__ = sorted(_LAZY_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    mod_name, attr_name = target
    mod = importlib.import_module(mod_name, package=__name__)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val
