"""Declarative registry of delegated chat-record families (``settings/records*.py``).

Replaces three parallel hand-maintained dispatch blocks in :mod:`.records`:
* lazy ``_SNAP`` wrappers for delegated record kinds
* the delegated ``if record == ...`` chain inside :func:`.records.restore`
* the delegated tool-collection wrappers inside :func:`.records.record_tools`

Every module is imported lazily on first use so circular imports against
:mod:`.records` remain impossible and boot cost stays flat.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ..tools.base import Tool

SnapMode = Literal["none", "dict", "single", "per_kind"]
RestoreSig = Literal[
    "none",
    "kind_desc",
    "kind_now",
    "single_desc",
    "single_prior",
    "per_kind_desc",
    "per_kind_prior",
    "learned",
]


@dataclass(frozen=True, slots=True)
class RecordFamily:
    """Declarative descriptor for one delegated record family."""

    id: str
    module: str
    kinds: tuple[str, ...] = ()
    snap_mode: SnapMode = "none"
    snap_attr: str = ""
    restore_sig: RestoreSig = "none"
    restore_attr: str = ""
    restore_module: str = ""
    tools_attr: str = ""


#: Single source of truth for every delegated record family, ordered in the exact
#: registration order yielded by :func:`iron_jarvis.settings.records.record_tools`.
RECORD_FAMILIES: tuple[RecordFamily, ...] = (
    RecordFamily(
        id="projects",
        module=".records_projects",
        kinds=("project", "agent"),
        snap_mode="per_kind",
        restore_sig="per_kind_desc",
        tools_attr="project_agent_tools",
    ),
    RecordFamily(
        id="apps",
        module=".records_apps",
        kinds=("app_removed", "destination_removed", "destination_alerts", "app_switched"),
        snap_mode="dict",
        snap_attr="SNAP",
        restore_sig="kind_now",
        restore_attr="restore_kind",
        tools_attr="apps_record_tools",
    ),
    RecordFamily(
        id="history",
        module=".records_history",
        kinds=("goal_contract", "chat_local_only"),
        snap_mode="per_kind",
        restore_sig="per_kind_prior",
        tools_attr="history_tools",
    ),
    RecordFamily(
        id="self",
        module=".records_self",
        kinds=("preference", "persona"),
        snap_mode="per_kind",
        restore_sig="kind_desc",
        restore_attr="restore_kind",
        tools_attr="self_tools",
    ),
    RecordFamily(
        id="build",
        module=".records_build",
        kinds=(
            "night_task",
            "night_order",
            "build_defaults",
            "build_team",
            "build_checks",
            "pr_comments_quiet",
            "night_room",
            "night_issues",
            "night_answer",
            "session_sealed",
        ),
        snap_mode="dict",
        snap_attr="SNAP",
        restore_sig="kind_desc",
        restore_attr="restore_kind",
        tools_attr="build_record_tools",
    ),
    RecordFamily(
        id="connections",
        module=".records_connections",
        kinds=("model_server", "model_default", "model_server_removed", "account", "memory_base"),
        snap_mode="dict",
        snap_attr="SNAP",
        restore_sig="kind_desc",
        restore_attr="restore_kind",
        tools_attr="connections_record_tools",
    ),
    RecordFamily(
        id="tools",
        module=".records_tools",
        kinds=("tool_server", "web_service"),
        snap_mode="dict",
        snap_attr="SNAP",
        restore_sig="kind_desc",
        restore_attr="restore_kind",
        tools_attr="tools_record_tools",
    ),
    RecordFamily(
        id="clients",
        module=".records_clients",
        kinds=("client",),
        snap_mode="per_kind",
        restore_sig="kind_desc",
        restore_attr="restore_kind",
        tools_attr="client_tools",
    ),
    RecordFamily(
        id="upkeep",
        module=".records_upkeep",
        tools_attr="upkeep_tools",
    ),
    RecordFamily(
        id="peers",
        module=".records_peers",
        kinds=("peer_allows",),
        snap_mode="single",
        snap_attr="snap",
        restore_sig="single_desc",
        restore_attr="restore_kind",
        tools_attr="peer_tools",
    ),
    RecordFamily(
        id="app_tasks",
        module=".records_app_tasks",
        kinds=("app_tasks",),
        snap_mode="single",
        snap_attr="snap",
        restore_sig="single_desc",
        restore_attr="restore_kind",
        tools_attr="app_task_tools",
    ),
    RecordFamily(
        id="desktop",
        module=".records_desktop",
        kinds=("desktop_program",),
        snap_mode="single",
        snap_attr="snap",
        restore_sig="single_desc",
        restore_attr="restore_kind",
        tools_attr="desktop_record_tools",
    ),
    RecordFamily(
        id="phone",
        module=".records_phone",
        kinds=("phone",),
        snap_mode="single",
        snap_attr="snap",
        restore_sig="single_desc",
        restore_attr="restore_kind",
        tools_attr="phone_tools",
    ),
    RecordFamily(
        id="phone_send",
        module="..comm.phone_send",
        tools_attr="phone_send_tools",
    ),
    RecordFamily(
        id="library",
        module=".records_library",
        tools_attr="library_tools",
    ),
    RecordFamily(
        id="models",
        module=".records_models",
        tools_attr="model_tools",
    ),
    RecordFamily(
        id="usage",
        module=".records_usage",
        tools_attr="usage_tools",
    ),
    RecordFamily(
        id="scoreboard",
        module=".records_scoreboard",
        tools_attr="scoreboard_tools",
    ),
    RecordFamily(
        id="plugins",
        module=".records_plugins",
        tools_attr="plugin_tools",
    ),
    RecordFamily(
        id="memory",
        module=".records_memory",
        kinds=("memory_fix",),
        snap_mode="single",
        snap_attr="snap",
        restore_sig="single_desc",
        restore_module="..memory.fix",
        restore_attr="restore",
        tools_attr="memory_tools",
    ),
    RecordFamily(
        id="custom_tool",
        module=".page_records",
        kinds=("custom_tool",),
        snap_mode="single",
        snap_attr="snap_custom_tool",
        restore_sig="single_prior",
        restore_attr="restore_custom_tool",
    ),
    RecordFamily(
        id="asked_example",
        module="..capability_search.learned",
        kinds=("asked_example",),
        restore_sig="learned",
    ),
)

_FAMILY_BY_KIND: dict[str, RecordFamily] = {
    kind: fam for fam in RECORD_FAMILIES for kind in fam.kinds
}


def _load(module_path: str) -> Any:
    return importlib.import_module(module_path, package=__package__)


def _make_snap(fam: RecordFamily, kind: str) -> Callable[[Any, str], Any]:
    if fam.snap_mode == "dict":
        def _snap_dict(platform: Any, name: str) -> Any:
            return getattr(_load(fam.module), fam.snap_attr)[kind](platform, name)

        return _snap_dict
    if fam.snap_mode == "single":
        def _snap_single(platform: Any, name: str) -> Any:
            return getattr(_load(fam.module), fam.snap_attr)(platform, name)

        return _snap_single
    # per_kind: snap_<kind>
    fn_name = f"snap_{kind}"

    def _snap_per_kind(platform: Any, name: str) -> Any:
        return getattr(_load(fam.module), fn_name)(platform, name)

    return _snap_per_kind


def build_delegated_snaps() -> dict[str, Callable[[Any, str], Any]]:
    """Build lazy snapshot dispatch entries for every snap-capable :data:`RECORD_FAMILIES` kind."""
    out: dict[str, Callable[[Any, str], Any]] = {}
    for fam in RECORD_FAMILIES:
        if fam.snap_mode == "none":
            continue
        for kind in fam.kinds:
            out[kind] = _make_snap(fam, kind)
    return out


def restore_delegated(
    platform: Any,
    record: str,
    name: str,
    prior: Any,
    desc: Mapping[str, Any],
    *,
    error_cls: type[Exception],
) -> str | None:
    """Restore a delegated record kind via :data:`RECORD_FAMILIES`, or ``None`` if not registered."""
    fam = _FAMILY_BY_KIND.get(record)
    if fam is None or fam.restore_sig == "none":
        return None
    mod = _load(fam.restore_module or fam.module)
    if fam.restore_sig == "learned":
        try:
            back = mod.restore(platform.engine, prior)
        except ValueError as exc:
            raise error_cls(str(exc)) from None
        if not back:
            return "undo: those ways of asking are already kept again"
        return f"undo: {back} way{'s' if back != 1 else ''} of asking kept again"
    if fam.restore_sig == "kind_desc":
        return getattr(mod, fam.restore_attr)(platform, record, name, prior, desc)
    if fam.restore_sig == "kind_now":
        return getattr(mod, fam.restore_attr)(platform, record, name, prior, str(desc.get("now") or ""))
    if fam.restore_sig == "single_desc":
        return getattr(mod, fam.restore_attr)(platform, name, prior, desc)
    if fam.restore_sig == "single_prior":
        return getattr(mod, fam.restore_attr)(platform, name, prior)
    if fam.restore_sig == "per_kind_desc":
        return getattr(mod, f"restore_{record}")(platform, name, prior, desc)
    if fam.restore_sig == "per_kind_prior":
        return getattr(mod, f"restore_{record}")(platform, name, prior)
    return None


def delegated_record_tools(platform: Any) -> list[Tool]:
    """Instantiate all delegated chat-record tools in exact :data:`RECORD_FAMILIES` order."""
    out: list[Tool] = []
    for fam in RECORD_FAMILIES:
        if not fam.tools_attr:
            continue
        mod = _load(fam.module)
        out.extend(getattr(mod, fam.tools_attr)(platform))
    return out


__all__ = [
    "RECORD_FAMILIES",
    "RecordFamily",
    "build_delegated_snaps",
    "delegated_record_tools",
    "restore_delegated",
]
