"""Falsifiable evals for M2: self-correcting tool argument validation
(unknown/misspelled optional args + enum constraints) and valid array `items`
schemas across the entire registry and OpenAI/Google adapters.

Offline, deterministic, zero network calls.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.google import GoogleAdapter
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult


def _ctx(platform, ws: Path) -> ToolContext:
    return ToolContext(
        workspace=ws,
        session_id="m2-s1",
        agent_run_id="m2-r1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )


def test_m2_unknown_and_misspelled_optional_args_fail_loud_with_hints(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "app.py").write_text(
            "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
            encoding="utf-8",
        )
        sub = ws / "sub"
        sub.mkdir()
        (sub / "mod.py").write_text("def sub(a, b):\n    return a - b\n", encoding="utf-8")
        ctx = _ctx(platform, ws)

        # 1. list_files(dir="sub") used to silently succeed on repo root!
        r_list = asyncio.run(
            platform.registry.invoke("list_files", {"dir": "sub"}, ctx, platform.permissions)
        )
        assert r_list.ok is False
        assert "dir" in (r_list.error or "")
        assert "path" in (r_list.error or "")

        # 2. read_file(path="app.py", start_line=4, end_line=5) used to ignore window!
        r_read = asyncio.run(
            platform.registry.invoke(
                "read_file",
                {"path": "app.py", "start_line": 4, "end_line": 5},
                ctx,
                platform.permissions,
            )
        )
        assert r_read.ok is False
        err_read = r_read.error or ""
        assert "start_line" in err_read and "offset" in err_read
        assert "end_line" in err_read and "limit" in err_read

        # 3. grep(pattern="def", dir="sub") used to silently grep repo root!
        r_grep = asyncio.run(
            platform.registry.invoke(
                "grep",
                {"pattern": "def", "dir": "sub"},
                ctx,
                platform.permissions,
            )
        )
        assert r_grep.ok is False
        assert "dir" in (r_grep.error or "")
        assert "path" in (r_grep.error or "")

        # Positive controls: corrected calls succeed cleanly on the right scope!
        ok_list = asyncio.run(
            platform.registry.invoke("list_files", {"path": "sub"}, ctx, platform.permissions)
        )
        assert ok_list.ok is True and "mod.py" in ok_list.output and "app.py" not in ok_list.output

        ok_read = asyncio.run(
            platform.registry.invoke(
                "read_file",
                {"path": "app.py", "offset": 4, "limit": 2},
                ctx,
                platform.permissions,
            )
        )
        assert ok_read.ok is True and "def mul" in ok_read.output and "def add" not in ok_read.output
    finally:
        platform.engine.dispose()


def test_m2_enum_constraints_validated_with_allowed_choices_and_aliases_preserved(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        ctx = _ctx(platform, ws)

        # Invalid enum on memory_write rejected at schema layer listing valid layers
        bad_layer = asyncio.run(
            platform.registry.invoke(
                "memory_write",
                {"layer": "global", "key": "k", "text": "v"},
                ctx,
                platform.permissions,
            )
        )
        assert bad_layer.ok is False
        err = bad_layer.error or ""
        assert "global" in err
        for choice in ("session", "project", "user", "org"):
            assert choice in err

        # Combined missing required + invalid enum + unknown alias `value` -> `text`
        bad_combo = asyncio.run(
            platform.registry.invoke(
                "memory_write",
                {"layer": "global", "key": "k", "value": "v"},
                ctx,
                platform.permissions,
            )
        )
        assert bad_combo.ok is False
        combo_err = bad_combo.error or ""
        assert "missing required: text" in combo_err
        assert "global" in combo_err
        assert "'value'" in combo_err and "'text'" in combo_err

        # Deliberate synonym aliases on worklist_done remain accepted
        asyncio.run(
            platform.registry.invoke(
                "worklist_add", {"items": ["a.pdf"]}, ctx, platform.permissions
            )
        )
        ok_alias = asyncio.run(
            platform.registry.invoke(
                "worklist_done",
                {"key": "a.pdf", "status": "completed"},
                ctx,
                platform.permissions,
            )
        )
        assert ok_alias.ok is True, ok_alias.error

        # Invalid status on worklist_done refused with valid choices
        bad_status = asyncio.run(
            platform.registry.invoke(
                "worklist_done",
                {"key": "a.pdf", "status": "mostly"},
                ctx,
                platform.permissions,
            )
        )
        assert bad_status.ok is False
        assert "mostly" in (bad_status.error or "")
        assert "done" in (bad_status.error or "")
    finally:
        platform.engine.dispose()


def test_m2_additional_properties_true_opts_out_and_control_args_pass(tmp_path: Path):
    class _FlexibleTool(Tool):
        name = "flex_test_tool"
        description = "Accepts arbitrary extra keys"
        reversibility = Reversibility.READONLY
        risk_class = RiskClass.READ
        input_schema = {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": True,
        }

        async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            return ToolResult(ok=True, output=str(sorted(args)))

    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        platform.registry.register(_FlexibleTool())
        ws = tmp_path / "ws"
        ws.mkdir()
        ctx = _ctx(platform, ws)
        res = asyncio.run(
            platform.registry.invoke(
                "flex_test_tool",
                {"id": "1", "extra_custom_flag": True},
                ctx,
                platform.permissions,
                session_allow={"flex_test_tool"},
            )
        )
        assert res.ok is True, res.error
    finally:
        platform.engine.dispose()


def test_m2_zero_array_properties_missing_items_across_entire_registry_and_adapters(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        missing: list[tuple[str, str]] = []

        def _walk(tool_name: str, schema: Any, path: str = "") -> None:
            if not isinstance(schema, dict):
                return
            if schema.get("type") == "array" and not isinstance(schema.get("items"), dict):
                missing.append((tool_name, path))
            for k, v in (schema.get("properties") or {}).items():
                _walk(tool_name, v, f"{path}.{k}" if path else k)
            if isinstance(schema.get("items"), dict):
                _walk(tool_name, schema["items"], f"{path}[]")

        specs = []
        for name in platform.registry.names():
            spec = platform.registry.get(name).spec()
            specs.append(spec)
            _walk(name, spec.get("input_schema"))

        assert len(specs) > 100
        assert missing == [], f"array schemas missing items: {missing}"

        # Verify worklist_add specifically through OpenAI & Google wire serializers
        wl_spec = platform.registry.get("worklist_add").spec()
        oai_wire = OpenAIAdapter._to_openai_tools([wl_spec])[0]["function"]["parameters"]
        assert "items" in oai_wire["properties"]["items"]

        goog_wire = GoogleAdapter._to_tools([wl_spec])[0]["function_declarations"][0]["parameters"]
        goog_items = goog_wire["properties"]["items"]["items"]
        assert isinstance(goog_items, dict) and goog_items.get("type") == "string"
        assert "anyOf" not in goog_items

        # Adapter defense-in-depth: even a synthetic bare array tool gets `items`
        bare_tool = [
            {
                "name": "synth_array",
                "description": "test",
                "input_schema": {
                    "type": "object",
                    "properties": {"tags": {"type": "array"}},
                },
            }
        ]
        assert OpenAIAdapter._to_openai_tools(bare_tool)[0]["function"]["parameters"]["properties"]["tags"]["items"] == {"type": "string"}
        assert GoogleAdapter._to_tools(bare_tool)[0]["function_declarations"][0]["parameters"]["properties"]["tags"]["items"] == {"type": "string"}
    finally:
        platform.engine.dispose()


def test_m2_secret_refusing_tools_defer_credential_args_while_catching_plain_typos(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        # Credential-shaped unknown args on secret-refusing tools defer to the
        # tool's own North Star secure-card refusal rather than generic shape error.
        for tool_name, bad_args in (
            ("secret_set", {"name": "demo_key", "value": "not-passed-in-chat"}),
            ("config_secret", {"name": "demo_key", "value": "not-passed-in-chat"}),
            ("channel_connect", {"name": "slack", "type": "slack", "webhook_url": "https://example.invalid/hook"}),
            ("channel_connect", {"name": "slack", "type": "slack", "password": "pw"}),
            ("app_connect", {"app": "slack", "bot_token": "tok"}),
            ("web_service_add", {"name": "svc", "address": "https://example.invalid", "token": "tok"}),
            ("mcp_server_add", {"name": "srv", "address": "https://example.invalid/mcp", "token": "tok"}),
            ("model_server_add", {"name": "box", "address": "http://127.0.0.1:8000", "api_key": "k"}),
            ("account_add", {"vendor": "claude", "name": "work", "password": "pw"}),
            ("account_add", {"vendor": "claude", "name": "work", "code": "123456"}),
            ("memory_base_add", {"name": "notes", "kind": "notion", "notion_token": "tok"}),
        ):
            tool = platform.registry.get(tool_name)
            assert platform.registry._argument_shape_error(tool, bad_args) == "", (
                f"{tool_name} secret arg intercepted by shape error"
            )

        # Ordinary non-secret typos on those same tools are STILL caught!
        err = platform.registry._argument_shape_error(
            platform.registry.get("secret_set"), {"name": "demo_key", "bogus_flag": True}
        )
        assert "unknown argument" in err and "bogus_flag" in err
    finally:
        platform.engine.dispose()
