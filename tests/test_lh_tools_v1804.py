"""Proof tests for v1.804.0 Window-Aware Local Frontier Native Harness Tools.

Falsifiable unit & integration coverage for all 5 deliverables owned by
``doer-local-tools``:
  1. Window-tiered local tool profile (``harness/mode.py``: ``LARGE_LOCAL_WINDOW``,
     ``window_tier``, ``_use_local_profile``, ``plan_tools``)
  2. Fast bounded AST + ripgrep symbol navigation (``harness/symbols.py`` +
     ``SymbolInfoTool`` + registration/confinement/twin consistency)
  3. Line-hash anchored edits (``hashline``: ``line_hash``, ``ReadFileTool(hashed=True)``,
     ``EditFileTool`` / ``MultiEditTool`` ``start_ref``/``end_ref``, BOM/CRLF/LF/undo)
  4. Sub-350 ms single-file semantic ruff lint in ``harness/verify.py`` (gated on
     ``semantic=True`` so plain ``check_file`` stays pure in-process) + AST duplicate-key check
  5. Deterministic command output distiller (``harness/distill.py``) and O(1)
     ``related_files_hint`` footer in ``tools/builtins.py``

Offline, deterministic, zero bare sleeps, zero secret-shaped values.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core.config import default_permissions, load_config
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.procs import Result
from iron_jarvis.tools.base import Reversibility, ToolContext


def _ctx(ws: Path, session_id: str = "build:lh1", home: Path | None = None) -> ToolContext:
    root_home = home or (ws.parent / "_ij_home")
    root_home.mkdir(parents=True, exist_ok=True)
    cfg = load_config(str(root_home))
    return ToolContext(
        workspace=ws,
        session_id=session_id,
        agent_run_id="run-lh1",
        config=cfg,
        event_bus=EventBus(),
        engine=None,
    )


class _FakeReg:
    def __init__(self, names: list[str]) -> None:
        self._tools = {
            n: SimpleNamespace(
                name=n,
                perm_key=lambda _n=n: _n,
                description=f"Tool {n}",
                input_schema={"type": "object", "properties": {}},
            )
            for n in names
        }

    def get(self, name: str):
        return self._tools.get(name)

    def names(self):
        return list(self._tools.keys())


class _FakePerms:
    def __init__(self, ask_set: set[str] | None = None) -> None:
        self._ask = ask_set or set()

    def mode_for(self, key: str, overrides=None):
        return SimpleNamespace(value="ask" if key in self._ask else "allow")


# =========================================================================== #
# Deliverable 1: Window-Tiered Local Tool Profile
# =========================================================================== #


class TestWindowTieredLocalProfile:
    def test_window_tier_classification(self):
        from iron_jarvis.harness.mode import window_tier

        assert window_tier(None) == "unknown"
        assert window_tier(0) == "unknown"
        assert window_tier(-100) == "unknown"
        assert window_tier(True) == "unknown"  # type: ignore[arg-type]

        for small in (4_096, 8_192, 16_384, 32_768, 48_000, 49_152):
            assert window_tier(small) == "small", small
        for med in (50_000, 65_536, 128_000, 131_072, 191_999):
            assert window_tier(med) == "medium", med
        for large in (192_000, 196_608, 200_000, 262_144, 524_288, 1_000_000, 1_048_576):
            assert window_tier(large) == "large", large

    def test_use_local_profile_threshold_and_provider_rules(self):
        from iron_jarvis.harness.mode import LARGE_LOCAL_WINDOW, _use_local_profile

        assert LARGE_LOCAL_WINDOW == 65_536

        # Unknown or small local windows stay on the slim local profile.
        assert _use_local_profile("ollama", None) is True
        assert _use_local_profile("ollama", 8_192) is True
        assert _use_local_profile("ollama", 32_768) is True
        assert _use_local_profile("custom", 65_535) is True
        assert _use_local_profile("fleet-gpu1", None) is True

        # Local models >= 65,536 (64K+, 128K, 256K, 1M) graduate off slim profile!
        assert _use_local_profile("ollama", 65_536) is False
        assert _use_local_profile("ollama", 131_072) is False
        assert _use_local_profile("ollama", 262_144) is False
        assert _use_local_profile("custom", 1_048_576) is False
        assert _use_local_profile("fleet-gpu1", 262_144) is False

        # Cloud and mock never use local profile regardless of window.
        assert _use_local_profile("mock", 8_192) is False
        assert _use_local_profile("anthropic", 32_768) is False
        assert _use_local_profile("openai", 16_384) is False

        # Untagged callers with tiny windows <= 32,768 stay slim; larger/None stay full.
        assert _use_local_profile("", 16_384) is True
        assert _use_local_profile("", 32_768) is True
        assert _use_local_profile("", 65_536) is False
        assert _use_local_profile("", None) is False

    def test_plan_tools_graduates_large_local_models_to_full_coding_plus_nav(self):
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import CODING_TOOLS, LOCAL_CODING_TOOLS, plan_tools

        all_tools = list(
            dict.fromkeys(
                list(CODING_TOOLS)
                + list(LOCAL_CODING_TOOLS)
                + ["file_outline", "symbol_info", "mcp__demo__ping", "ask_user", "exit_plan_mode"]
            )
        )
        reg = _FakeReg(all_tools)
        perms = _FakePerms({"shell", "process_start", "process_write", "exit_plan_mode"})
        dialect = DIALECTS["generic"]

        # 1. Small/unknown local window -> slim LOCAL_CODING_TOOLS (with symbol_info & file_outline).
        for win in (None, 16_384, 32_768):
            slim = plan_tools(
                reg, perms, dialect, family="generic", stream=True,
                provider="ollama", window=win,
            )
            assert "file_outline" in slim.gate
            assert "symbol_info" in slim.gate
            assert "multi_edit" not in slim.gate
            assert "apply_patch" not in slim.gate
            assert "process_start" not in slim.gate
            assert "notebook_edit" not in slim.gate
            assert "skill_load" not in slim.gate
            assert "mcp_list_resources" not in slim.gate

        # 2. Large local window (64K, 256K, 1M) -> FULL CODING_TOOLS PLUS file_outline & symbol_info!
        for win in (65_536, 262_144, 1_048_576):
            large = plan_tools(
                reg, perms, dialect, family="generic", stream=True,
                provider="ollama", window=win,
            )
            for must_have in (
                "multi_edit", "apply_patch", "process_start", "process_read",
                "process_write", "process_stop", "notebook_edit",
                "skill_search", "skill_load", "mcp_list_resources", "mcp_read_resource",
                "file_outline", "symbol_info",
            ):
                assert must_have in large.gate, (win, must_have)

        # 3. Large local in plan_mode -> FULL PLAN_MODE_TOOLS PLUS file_outline & symbol_info (no writers!).
        large_plan = plan_tools(
            reg, perms, dialect, family="generic", stream=True,
            plan_mode=True, provider="ollama", window=262_144,
        )
        assert {"file_outline", "symbol_info", "process_read", "skill_load", "exit_plan_mode"} <= large_plan.gate
        assert not ({"write_file", "edit_file", "multi_edit", "apply_patch", "shell"} & large_plan.gate)

        # 4. Cloud provider keeps exact CODING_TOOLS (does not alter cloud prompt goldens).
        cloud = plan_tools(
            reg, perms, dialect, family="claude", stream=True,
            provider="anthropic", window=200_000,
        )
        assert "multi_edit" in cloud.gate
        assert "file_outline" not in cloud.gate
        assert "symbol_info" not in cloud.gate

    def test_model_specs_include_hashline_covers_qwen_and_claude_dialects_without_mutating(self):
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import CODING_TOOLS, model_specs, plan_tools
        from iron_jarvis.tools.builtins import EditFileTool, ReadFileTool
        from iron_jarvis.harness.tools import MultiEditTool

        class _SpecReg(_FakeReg):
            def specs(self, names, **kw):
                real = {
                    "read_file": ReadFileTool().spec(),
                    "edit_file": EditFileTool().spec(),
                    "multi_edit": MultiEditTool().spec(),
                }
                return [real[n] for n in names if n in real]

        reg = _SpecReg(list(CODING_TOOLS) + ["file_outline", "symbol_info"])
        perms = _FakePerms({"shell"})

        # Qwen dialect (e.g. qwen3-coder)
        qwen_plan = plan_tools(
            reg, perms, DIALECTS["qwen"], family="qwen", stream=True,
            provider="ollama", window=131_072,
        )
        q_off = {s["name"]: s for s in model_specs(reg, qwen_plan, include_hashline=False)}
        q_on = {s["name"]: s for s in model_specs(reg, qwen_plan, include_hashline=True)}
        assert "hashed" not in q_off["read_file"]["input_schema"]["properties"]
        assert "start_ref" not in q_off["edit"]["input_schema"]["properties"]
        assert "hashed" in q_on["read_file"]["input_schema"]["properties"]
        assert {"start_ref", "end_ref"} <= set(q_on["edit"]["input_schema"]["properties"])
        # Underlying dialect schemas remain unmutated.
        assert "hashed" not in DIALECTS["qwen"].lookup("read_file").input_schema["properties"]
        assert "start_ref" not in DIALECTS["qwen"].lookup("edit").input_schema["properties"]

        # Claude dialect (e.g. deepseek)
        claude_plan = plan_tools(
            reg, perms, DIALECTS["claude"], family="deepseek", stream=True,
            provider="ollama", window=131_072,
        )
        c_off = {s["name"]: s for s in model_specs(reg, claude_plan, include_hashline=False)}
        c_on = {s["name"]: s for s in model_specs(reg, claude_plan, include_hashline=True)}
        assert "hashed" not in c_off["Read"]["input_schema"]["properties"]
        assert "start_ref" not in c_off["Edit"]["input_schema"]["properties"]
        assert "hashed" in c_on["Read"]["input_schema"]["properties"]
        assert {"start_ref", "end_ref"} <= set(c_on["Edit"]["input_schema"]["properties"])
        assert {"start_ref", "end_ref"} <= set(c_on["MultiEdit"]["input_schema"]["properties"]["edits"]["items"]["properties"])
        assert "hashed" not in DIALECTS["claude"].lookup("Read").input_schema["properties"]
        assert "start_ref" not in DIALECTS["claude"].lookup("Edit").input_schema["properties"]


# =========================================================================== #
# Deliverable 2: Fast AST + ripgrep Symbol Navigation
# =========================================================================== #


class TestSymbolNavigation:
    def test_python_ast_definitions_dotted_method_and_bounded_refs_fallback(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness import symbols as SYM

        # Force Python fallback scan to verify it works cleanly even without rg.
        monkeypatch.setattr(SYM, "_rg_binary", lambda: None)

        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "billing.py").write_text(
            "class Billing:\n"
            '    """Handles invoice charges."""\n'
            "    async def charge(self, amount: int, currency: str = 'USD') -> bool:\n"
            '        """Charge a positive amount to the account."""\n'
            "        return amount > 0\n\n"
            "def compute_tax(subtotal: float) -> float:\n"
            '    """Compute sales tax."""\n'
            "    return subtotal * 0.08\n",
            encoding="utf-8",
        )
        (tmp_path / "src" / "api.py").write_text(
            "from billing import Billing, compute_tax\n\n"
            "async def checkout(b: Billing):\n"
            "    tax = compute_tax(100.0)\n"
            "    return await b.charge(int(100 + tax))\n",
            encoding="utf-8",
        )
        # Noisy ignored dirs MUST be skipped.
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "noise.py").write_text("def compute_tax(): pass\n", encoding="utf-8")
        (tmp_path / ".venv").mkdir()
        (tmp_path / ".venv" / "noise.py").write_text("def compute_tax(): pass\n", encoding="utf-8")

        # 1. Plain function definition + docstring + signature + line range + refs.
        rep_fn = SYM.lookup_symbol(tmp_path, "compute_tax")
        assert len(rep_fn.definitions) == 1
        d = rep_fn.definitions[0]
        assert d.path == "src/billing.py"
        assert d.line == 7 and d.end_line == 9
        assert d.kind == "function"
        assert "def compute_tax(subtotal: float) -> float" in d.signature
        assert d.docstring == "Compute sales tax."
        assert len(rep_fn.references) == 2
        assert all(r.path == "src/api.py" for r in rep_fn.references)

        # 2. Dotted class method `Billing.charge`.
        rep_meth = SYM.lookup_symbol(tmp_path, "Billing.charge")
        assert len(rep_meth.definitions) == 1
        dm = rep_meth.definitions[0]
        assert dm.name == "Billing.charge"
        assert dm.kind == "async method"
        assert dm.line == 3 and dm.end_line == 5
        assert "async def charge(self, amount: int, currency: str) -> bool" in dm.signature
        assert "Charge a positive amount" in dm.docstring
        assert any(r.path == "src/api.py" and r.line == 5 for r in rep_meth.references)

        # 3. max_refs caps references honestly and sets truncated=True.
        (tmp_path / "src" / "many.py").write_text(
            "\n".join(f"v_{i} = compute_tax({i})" for i in range(30)) + "\n",
            encoding="utf-8",
        )
        rep_capped = SYM.lookup_symbol(tmp_path, "compute_tax", max_refs=5)
        assert len(rep_capped.references) == 5
        assert rep_capped.total_refs >= 32
        assert rep_capped.truncated is True
        assert rep_capped.reason == "ref_limit"
        rendered = SYM.render_symbol_report(rep_capped)
        assert "References (5 of " in rendered
        assert "showing first 5 of" in rendered

    def test_ts_go_rust_definitions_and_rg_fast_path(self, tmp_path: Path, monkeypatch):
        import json

        from iron_jarvis.harness import symbols as SYM

        # Test TS/JS/Go/Rust on fallback first.
        monkeypatch.setattr(SYM, "_rg_binary", lambda: None)
        (tmp_path / "view.ts").write_text(
            "export interface Invoice { id: string }\n"
            "export async function renderInvoice(inv: Invoice) { return inv.id }\n"
            "export const total = renderInvoice({ id: '1' })\n",
            encoding="utf-8",
        )
        (tmp_path / "srv.go").write_text(
            "package main\n"
            "type Engine struct{}\n"
            "func (e *Engine) StartEngine() error { return nil }\n"
            "func main() { var e Engine; _ = e.StartEngine() }\n",
            encoding="utf-8",
        )
        (tmp_path / "lib.rs").write_text(
            "pub struct Runner {}\n"
            "pub async fn boot_runner() {}\n"
            "fn call() { let _ = boot_runner(); }\n",
            encoding="utf-8",
        )

        r_ts = SYM.lookup_symbol(tmp_path, "renderInvoice")
        assert len(r_ts.definitions) == 1 and r_ts.definitions[0].kind == "async function"
        assert len(r_ts.references) == 1 and r_ts.references[0].line == 3

        r_go = SYM.lookup_symbol(tmp_path, "StartEngine")
        assert len(r_go.definitions) == 1 and r_go.definitions[0].kind == "method"
        assert len(r_go.references) == 1 and r_go.references[0].line == 4

        r_rs = SYM.lookup_symbol(tmp_path, "boot_runner")
        assert len(r_rs.definitions) == 1 and r_rs.definitions[0].kind == "fn"
        assert len(r_rs.references) == 1 and r_rs.references[0].line == 3

        # Verify rg fast path argv safety (never -L/--follow, uses -F -w --json, prunes node_modules).
        captured_argv: list[list[str]] = []
        ts_path = str(tmp_path / "view.ts")
        fake_stdout = (
            json.dumps({
                "type": "match",
                "data": {
                    "path": {"text": ts_path},
                    "line_number": 2,
                    "lines": {"text": "export async function renderInvoice(inv: Invoice) { return inv.id }\n"},
                },
            })
            + "\n"
            + json.dumps({
                "type": "match",
                "data": {
                    "path": {"text": ts_path},
                    "line_number": 3,
                    "lines": {"text": "export const total = renderInvoice({ id: '1' })\n"},
                },
            })
            + "\n"
        ).encode("utf-8")

        monkeypatch.setattr(SYM, "_rg_binary", lambda: "/usr/bin/rg")
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: (captured_argv.append(list(argv)), Result(0, fake_stdout, b"", False))[1],
        )
        r_rg = SYM.lookup_symbol(tmp_path, "renderInvoice")
        assert len(captured_argv) == 1
        argv = captured_argv[0]
        assert "--json" in argv and "-F" in argv and "-w" in argv
        assert "-L" not in argv and "--follow" not in argv
        # Positive extension globs MUST precede negative exclusions (including nested **/node_modules/**).
        glob_vals = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "--glob"]
        pos_idxs = [i for i, g in enumerate(glob_vals) if not g.startswith("!")]
        neg_idxs = [i for i, g in enumerate(glob_vals) if g.startswith("!")]
        assert pos_idxs and neg_idxs and max(pos_idxs) < min(neg_idxs), glob_vals
        assert "**/node_modules/**" in [g.lstrip("!") for g in glob_vals]
        assert "**/.venv/**" in [g.lstrip("!") for g in glob_vals]
        assert len(r_rg.definitions) == 1 and len(r_rg.references) == 1

    def test_symbol_nested_class_js_owner_and_deadline_cutoff(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness import symbols as SYM

        monkeypatch.setattr(SYM, "_rg_binary", lambda: None)
        (tmp_path / "nested.py").write_text(
            "class Outer:\n"
            "    class Inner:\n"
            '        """Nested class."""\n'
            "        pass\n",
            encoding="utf-8",
        )
        (tmp_path / "mod.ts").write_text(
            "export function run() { return 1 }\n"
            "export class Worker {\n"
            "  run() { return 2 }\n"
            "}\n",
            encoding="utf-8",
        )

        # Nested Python class `Outer.Inner`.
        r_nested = SYM.lookup_symbol(tmp_path, "Outer.Inner")
        assert len(r_nested.definitions) == 1
        assert r_nested.definitions[0].name == "Outer.Inner"
        assert r_nested.definitions[0].kind == "class"

        # JS/TS dotted `Worker.run` ignores top-level `export function run()` and keeps method `run()`.
        r_js = SYM.lookup_symbol(tmp_path, "Worker.run")
        assert len(r_js.definitions) == 1
        assert r_js.definitions[0].kind == "method"
        assert r_js.definitions[0].line == 3

        # Deadline cutoff via injected monotonic clock (zero bare sleep!).
        ticks = iter([100.0, 100.0, 101.0, 101.0, 101.0])
        monkeypatch.setattr(SYM.time, "monotonic", lambda: next(ticks, 101.0))
        r_cut = SYM.lookup_symbol(tmp_path, "Outer", deadline_s=0.1)
        assert r_cut.truncated is True and r_cut.reason == "deadline"

    def test_symbol_info_tool_confinement_off_loop_own_source_and_registration(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness import parity
        from iron_jarvis.harness.step_target import step_target
        from iron_jarvis.harness.tools import SymbolInfoTool, harness_tools
        from iron_jarvis.tools.builtins import OWN_SOURCE_KEY

        ws = tmp_path / "proj"
        ws.mkdir()
        (ws / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
        (ws / "mod.py").write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
        outside = tmp_path / "outside.py"
        outside.write_text("def secret_fn():\n    return 1\n", encoding="utf-8")

        # Try creating a symlink escaping the workspace (skip gracefully if Windows lacks symlink privilege).
        link = ws / "escape.py"
        try:
            link.symlink_to(outside)
            has_symlink = True
        except OSError:
            has_symlink = False

        tool = SymbolInfoTool()
        assert tool.name == "symbol_info"
        assert tool.reversibility == Reversibility.READONLY
        assert tool.returns_untrusted_content is True
        assert tool.marks_own_source is True
        assert any(t.name == "symbol_info" for t in harness_tools())
        assert default_permissions().get("symbol_info") == "allow"
        assert "symbol_info" in parity.CLAUDE_CODE["LSP"].jarvis
        assert step_target("symbol_info", {"symbol": "greet", "path": "src/mod.py"}) == "mod.py"

        # Verify execution runs off the event loop.
        run_threads: list[bool] = []
        orig_lookup = __import__("iron_jarvis.harness.symbols", fromlist=["lookup_symbol"]).lookup_symbol

        def _spy_lookup(*a, **kw):
            run_threads.append(threading.current_thread() is threading.main_thread())
            return orig_lookup(*a, **kw)

        monkeypatch.setattr("iron_jarvis.harness.symbols.lookup_symbol", _spy_lookup)
        res = asyncio.run(tool.execute({"symbol": "greet"}, _ctx(ws, "build:s1")))
        assert res.ok is True
        assert "def greet(name: str) -> str" in res.output
        assert res.data.get(OWN_SOURCE_KEY) is True
        assert run_threads == [False], "lookup_symbol must run off the event loop"

        # Non-build session on non-git folder does NOT mark own_source.
        res_chat = asyncio.run(tool.execute({"symbol": "greet"}, _ctx(ws, "chat")))
        assert res_chat.ok is True and not res_chat.data.get(OWN_SOURCE_KEY)

        # Path traversal is refused.
        res_esc = asyncio.run(tool.execute({"symbol": "secret_fn", "path": "../outside.py"}, _ctx(ws, "build:s1")))
        assert res_esc.ok is False

        # Invalid symbol name (injection attempt) is refused.
        res_bad = asyncio.run(tool.execute({"symbol": "foo; rm -rf /"}, _ctx(ws, "build:s1")))
        assert res_bad.ok is False and "invalid `symbol`" in (res_bad.error or "")

        # Symlink escaping workspace is never searched (neither in walk nor when passed directly as path).
        if has_symlink:
            res_sym = asyncio.run(tool.execute({"symbol": "secret_fn"}, _ctx(ws, "build:s1")))
            assert res_sym.ok is True
            assert res_sym.data["definitions"] == 0 and res_sym.data["references"] == 0

            res_direct = asyncio.run(tool.execute({"symbol": "secret_fn", "path": "escape.py"}, _ctx(ws, "build:s1")))
            assert res_direct.ok is False


# =========================================================================== #
# Deliverable 3: Line-Hash Anchored Edits (hashline)
# =========================================================================== #


class TestHashlineEdits:
    def test_line_hash_deterministic_and_read_file_hashed_flag(self, tmp_path: Path):
        from iron_jarvis.harness.textedit import line_hash
        from iron_jarvis.tools.builtins import ReadFileTool

        h1 = line_hash("    return x + 1")
        assert len(h1) == 2 and all(c in "0123456789abcdef" for c in h1)
        assert h1 == line_hash("return x + 1\r")
        assert line_hash("alpha") != line_hash("beta")

        target = tmp_path / "sample.py"
        target.write_text("alpha = 1\nbeta = 2\ngamma = 3\n", encoding="utf-8")
        reader = ReadFileTool()
        ctx = _ctx(tmp_path)

        # Default read_file output stays byte-identical (no hashes).
        r_plain = asyncio.run(reader.execute({"path": "sample.py"}, ctx))
        assert r_plain.ok and r_plain.output == "alpha = 1\nbeta = 2\ngamma = 3\n"

        r_false = asyncio.run(reader.execute({"path": "sample.py", "hashed": False}, ctx))
        assert r_false.ok and r_false.output == r_plain.output

        # Numbered without hashed keeps exact cat -n format.
        r_num = asyncio.run(reader.execute({"path": "sample.py", "numbered": True}, ctx))
        assert r_num.ok and r_num.output.splitlines()[0] == "     1\talpha = 1"

        # hashed=True produces exact `{no:>6}:{hh}\t{body}` format!
        r_hash = asyncio.run(reader.execute({"path": "sample.py", "hashed": True}, ctx))
        assert r_hash.ok
        lines = r_hash.output.splitlines()
        assert lines == [
            f"     1:{line_hash('alpha = 1')}\talpha = 1",
            f"     2:{line_hash('beta = 2')}\tbeta = 2",
            f"     3:{line_hash('gamma = 3')}\tgamma = 3",
        ]

    def test_read_file_hashed_roundtrips_with_edit_on_utf8_bom_and_long_lines(self, tmp_path: Path):
        from iron_jarvis.harness.textedit import line_hash
        from iron_jarvis.tools.builtins import EditFileTool, ReadFileTool

        ws = tmp_path / "ws"
        ws.mkdir()
        ctx = _ctx(ws, "build:hbom", home=tmp_path / "home")
        reader = ReadFileTool()
        editor = EditFileTool()

        # 1. UTF-8 BOM on line 1: ReadFileTool(hashed=True) ref MUST match EditFileTool!
        bom_file = ws / "bom.py"
        bom_file.write_bytes(b"\xef\xbb\xbfdef calc(x):\r\n    return x + 1\r\n")
        r_bom = asyncio.run(reader.execute({"path": "bom.py", "hashed": True}, ctx))
        assert r_bom.ok
        first_line_out = r_bom.output.splitlines()[0]
        ref1 = first_line_out.split("\t", 1)[0].strip()
        assert ref1 == f"1:{line_hash('def calc(x):')}"
        e_bom = asyncio.run(
            editor.execute({"path": "bom.py", "start_ref": ref1, "new": "def compute(x):"}, ctx)
        )
        assert e_bom.ok is True, e_bom.error
        assert bom_file.read_bytes() == b"\xef\xbb\xbfdef compute(x):\r\n    return x + 1\r\n"

        # 2. Line > READ_LINE_MAX (2,100 chars): hash MUST come from untruncated line so EditFileTool accepts it!
        long_file = ws / "long.py"
        long_line = "DATA = '" + ("x" * 2100) + "'"
        long_file.write_text(long_line + "\nend = 1\n", encoding="utf-8")
        r_long = asyncio.run(reader.execute({"path": "long.py", "hashed": True}, ctx))
        assert r_long.ok and "[line cut:" in r_long.output
        long_ref = r_long.output.splitlines()[0].split("\t", 1)[0].strip()
        assert long_ref == f"1:{line_hash(long_line)}"
        e_long = asyncio.run(
            editor.execute({"path": "long.py", "start_ref": long_ref, "new": "DATA = 'short'"}, ctx)
        )
        assert e_long.ok is True, e_long.error
        assert long_file.read_text(encoding="utf-8") == "DATA = 'short'\nend = 1\n"

    def test_hashline_edge_cases_delete_blank_line_and_refusals(self):
        from iron_jarvis.harness.textedit import EditError, apply_hashline_edit, line_hash

        src = "a = 1\nb = 2\nc = 3\n"
        ha, hb, hc = line_hash("a = 1"), line_hash("b = 2"), line_hash("c = 3")

        # 1. Explicit start_ref == end_ref replaces single line.
        out_eq, f, l = apply_hashline_edit(src, f"2:{hb}", f"2:{hb}", "b = 20")
        assert (f, l) == (2, 2) and out_eq == "a = 1\nb = 20\nc = 3\n"

        # 2. new="" deletes the line; new="\n" replaces with ONE blank line (NOT deletion!).
        out_del, _, _ = apply_hashline_edit(src, f"2:{hb}", "", "")
        assert out_del == "a = 1\nc = 3\n"
        out_blank, _, _ = apply_hashline_edit(src, f"2:{hb}", "", "\n")
        assert out_blank == "a = 1\n\nc = 3\n"

        # 3. Invalid refs: end_ref < start_ref, out-of-range, invalid hex, line 0.
        with pytest.raises(EditError, match="is before"):
            apply_hashline_edit(src, f"3:{hc}", f"1:{ha}", "x")
        with pytest.raises(EditError, match="out of range"):
            apply_hashline_edit(src, f"9:{ha}", "", "x")
        with pytest.raises(EditError, match="must look like"):
            apply_hashline_edit(src, "2:zz", "", "x")
        with pytest.raises(EditError, match="at least 1"):
            apply_hashline_edit(src, "0:ab", "", "x")

    def test_hashline_edit_preserves_bom_crlf_indentation_undo_and_refuses_stale(self, tmp_path: Path):
        from iron_jarvis.harness.textedit import line_hash
        from iron_jarvis.tools.builtins import EditFileTool

        ws = tmp_path / "ws"
        ws.mkdir()
        target = ws / "win.py"
        raw_orig = b"\xef\xbb\xbfdef calc(x):\r\n    a = x + 1\r\n    b = a * 2\r\n    return b\r\n"
        target.write_bytes(raw_orig)

        ctx = _ctx(ws, "build:h1", home=tmp_path / "home")
        editor = EditFileTool()

        h_start = line_hash("    a = x + 1")
        h_end = line_hash("    b = a * 2")

        # 1. Mismatched hash refuses honestly with numbered+hashed window and leaves file untouched!
        bad_hash = "00" if h_start != "00" else "ff"
        r_bad = asyncio.run(
            editor.execute(
                {
                    "path": "win.py",
                    "start_ref": f"2:{bad_hash}",
                    "end_ref": f"3:{h_end}",
                    "new": "    return x * 10",
                },
                ctx,
            )
        )
        assert r_bad.ok is False
        assert "hashline mismatch" in (r_bad.error or "")
        assert f"2:{h_start}|" in (r_bad.error or "")
        assert target.read_bytes() == raw_orig  # zero silent wrong-line edit!

        # 2. Valid start_ref + end_ref applies cleanly, preserving BOM, CRLF, indentation, and undo!
        args = {
            "path": "win.py",
            "start_ref": f"2:{h_start}",
            "end_ref": f"3:{h_end}",
            "new": "    a = x + 10\n    b = a * 3",
        }
        undo = asyncio.run(editor.capture_undo(args, ctx))
        assert undo is not None
        r_ok = asyncio.run(editor.execute(args, ctx))
        assert r_ok.ok is True, r_ok.error
        assert r_ok.data.get("matched") == "hashline"
        written = target.read_bytes()
        assert written.startswith(b"\xef\xbb\xbf")  # BOM preserved
        assert b"\r\n" in written and b"\r\n\r\n" not in written  # CRLF preserved
        assert written == b"\xef\xbb\xbfdef calc(x):\r\n    a = x + 10\r\n    b = a * 3\r\n    return b\r\n"

        # 3. Stale ref after edit is now refused!
        r_stale = asyncio.run(editor.execute(args, ctx))
        assert r_stale.ok is False and "hashline mismatch" in (r_stale.error or "")

        # 4. Undo restores exact original bytes!
        rev = asyncio.run(editor.revert(undo, ctx))
        assert rev.ok is True
        assert target.read_bytes() == raw_orig

    def test_hashline_single_line_multi_edit_dialect_and_schema_non_mutation(self, tmp_path: Path):
        from iron_jarvis.harness.dialects import DIALECTS, translate
        from iron_jarvis.harness.textedit import line_hash
        from iron_jarvis.harness.tools import MultiEditTool
        from iron_jarvis.tools.builtins import EditFileTool, ReadFileTool, hashline_spec

        # Registered specs stay untouched (cloud goldens byte-identical), while hashline_spec enriches copies.
        base_read = ReadFileTool().spec()
        base_edit = EditFileTool().spec()
        assert "hashed" not in base_read["input_schema"]["properties"]
        assert "start_ref" not in base_edit["input_schema"]["properties"]
        enriched_read = hashline_spec(base_read)
        enriched_edit = hashline_spec(base_edit)
        assert "hashed" in enriched_read["input_schema"]["properties"]
        assert {"start_ref", "end_ref"} <= set(enriched_edit["input_schema"]["properties"])
        assert "hashed" not in base_read["input_schema"]["properties"]

        # Dialect translation forwards hashed / start_ref / end_ref.
        t_read = translate(DIALECTS["claude"], "Read", {"file_path": "a.py", "hashed": True}, {"read_file"})
        assert t_read.real == "read_file" and t_read.args.get("hashed") is True
        t_edit = translate(
            DIALECTS["claude"],
            "Edit",
            {"file_path": "a.py", "start_ref": "2:ab", "end_ref": "3:cd", "new_string": "x = 1"},
            {"edit_file"},
        )
        assert t_edit.real == "edit_file"
        assert t_edit.args["start_ref"] == "2:ab" and t_edit.args["end_ref"] == "3:cd"

        # MultiEditTool supports single-line start_ref (omitted end_ref) and stays all-or-nothing on mismatch.
        target = tmp_path / "m.py"
        target.write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
        ctx = _ctx(tmp_path, "build:m1")
        multi = MultiEditTool()

        hx = line_hash("x = 1")
        bad = "00" if line_hash("z = 3") != "00" else "ff"
        r_fail = asyncio.run(
            multi.execute(
                {
                    "path": "m.py",
                    "edits": [
                        {"start_ref": f"1:{hx}", "new": "x = 10"},
                        {"start_ref": f"3:{bad}", "new": "z = 30"},
                    ],
                },
                ctx,
            )
        )
        assert r_fail.ok is False and "Nothing was changed" in (r_fail.error or "")
        assert target.read_text(encoding="utf-8") == "x = 1\ny = 2\nz = 3\n"

        hz = line_hash("z = 3")
        r_ok = asyncio.run(
            multi.execute(
                {
                    "path": "m.py",
                    "edits": [
                        {"start_ref": f"1:{hx}", "new": "x = 10"},
                        {"start_ref": f"3:{hz}", "new": "z = 30"},
                    ],
                },
                ctx,
            )
        )
        assert r_ok.ok is True
        assert target.read_text(encoding="utf-8") == "x = 10\ny = 2\nz = 30\n"


# =========================================================================== #
# Deliverable 4: Sub-350ms Single-File Semantic Lint in harness/verify.py
# =========================================================================== #


class TestSemanticVerify:
    def test_ast_duplicate_dict_key_and_plain_check_stays_in_process(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness import verify as V

        monkeypatch.setattr(V.shutil, "which", lambda name: "/usr/bin/ruff" if name == "ruff" else None)
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: (_ for _ in ()).throw(AssertionError(f"plain check_file spawned {argv}")),
        )

        clean = tmp_path / "clean.py"
        clean.write_text("x = {'a': 1, 'b': 2}\n", encoding="utf-8")
        assert V.check_file(clean) == V.PARSES

        dup = tmp_path / "dup.py"
        dup.write_text("x = {'a': 1, 'a': 2}\n", encoding="utf-8")
        msg = V.check_file(dup)
        assert msg is not None and "duplicate dict key 'a'" in msg and "line 1" in msg

        # Zero false positives: different types ({1: 'a', '1': 'b'}, {1: 'a', True: 'b'}) and **unpack (None key).
        for snippet in (
            "x = {1: 'a', '1': 'b'}\n",
            "x = {1: 'a', True: 'b'}\n",
            "d1, d2 = {}, {}\nx = {**d1, **d2}\n",
        ):
            p = tmp_path / "fp_safe.py"
            p.write_text(snippet, encoding="utf-8")
            assert V.check_file(p) == V.PARSES, snippet

    def test_semantic_ruff_diagnostics_timeout_missing_and_build_edit_wiring(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness import verify as V
        from iron_jarvis.tools.builtins import EditFileTool

        py_file = tmp_path / "app.py"
        py_file.write_text("def f():\n    return missing_var\n", encoding="utf-8")

        # 1. Missing ruff -> returns exact PARSES without raising.
        monkeypatch.setattr(V.shutil, "which", lambda name: None)
        assert V.check_file(py_file, semantic=True) == V.PARSES

        # 2. ruff on PATH returning F821/F811/F831 diagnostics -> concise 1-3 issue Check: line.
        captured: list[tuple[list[str], float]] = []

        def _fake_ruff(argv, timeout=None, **kw):
            captured.append((list(argv), float(timeout or 0)))
            out = (
                f"{py_file}:2:12: F821 Undefined name `missing_var`\n"
                f"{py_file}:5:5: F811 Redefinition of unused `helper`\n"
                f"{py_file}:8:10: F831 Duplicate argument name `x`\n"
                f"{py_file}:10:1: F401 Unused import `os`\n"
            ).encode("utf-8")
            return Result(returncode=1, stdout=out, stderr=b"", timed_out=False)

        monkeypatch.setattr(V.shutil, "which", lambda name: "/usr/bin/ruff" if name == "ruff" else None)
        monkeypatch.setattr("iron_jarvis.core.procs.run", _fake_ruff)

        diag = V.check_file(py_file, semantic=True)
        assert diag is not None and diag.startswith("Check: ")
        assert "line 2 F821" in diag
        assert "line 5 F811" in diag
        assert "line 8 F831" in diag
        assert "F401" not in diag  # capped at 3 issues
        assert len(captured) == 1
        argv, timeout = captured[0]
        assert argv[0] == "/usr/bin/ruff"
        assert "--no-cache" in argv and "--select" in argv and "F,E9" in argv
        assert "--output-format" in argv and "concise" in argv and "--no-fix" in argv
        # `--` separator MUST precede path so `-dash.py` cannot be parsed as a ruff flag!
        assert argv[-2] == "--" and argv[-1] == str(py_file)
        assert timeout == pytest.approx(V.RUFF_TIMEOUT_S)

        # 2b. Leading-dash filename passes `--` before path; nonexistent ghost path with source skips ruff cleanly.
        dash_file = tmp_path / "-dash.py"
        dash_file.write_text("def g():\n    return missing_var\n", encoding="utf-8")
        dash_diag = V.check_file(dash_file, semantic=True)
        assert dash_diag is not None and "F821" in dash_diag
        assert captured[-1][0][-2:] == ["--", str(dash_file)]

        ghost_calls_before = len(captured)
        assert V.check_file(tmp_path / "ghost_does_not_exist.py", source="x = 1\n", semantic=True) == V.PARSES
        assert len(captured) == ghost_calls_before

        # 3. Timed-out ruff -> returns exact PARSES (never blocks or fails write).
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: Result(returncode=-1, stdout=b"", stderr=b"", timed_out=True),
        )
        assert V.check_file(py_file, semantic=True) == V.PARSES

        # 4. OSError launching ruff -> returns exact PARSES.
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: (_ for _ in ()).throw(OSError("spawn failed")),
        )
        assert V.check_file(py_file, semantic=True) == V.PARSES

        # 5. File-edit tools (WriteFileTool / EditFileTool) NEVER spawn ruff
        # directly — even in build: sessions — honoring Iron Jarvis's
        # ask_first / low_trust / deny / checkers_once contract, while still
        # catching pure in-process AST syntax & duplicate-key bugs immediately!
        from iron_jarvis.tools.builtins import WriteFileTool

        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: (_ for _ in ()).throw(AssertionError("file-edit tools must never spawn ruff")),
        )
        editor = EditFileTool()
        r_build = asyncio.run(
            editor.execute(
                {"path": "app.py", "old": "missing_var", "new": "other_missing"},
                _ctx(tmp_path, "build:sem1"),
            )
        )
        assert r_build.ok is True
        assert V.PARSES in r_build.output

        # Pure in-process AST duplicate-key bug is still caught immediately on build: write/edit!
        writer = WriteFileTool()
        r_dup = asyncio.run(
            writer.execute(
                {"path": "dup.py", "content": "d = {'a': 1, 'a': 2}\n"},
                _ctx(tmp_path, "build:sem1"),
            )
        )
        assert r_dup.ok is True
        assert "duplicate dict key" in r_dup.output

        # Plain chat session also stays strictly pure in-process.
        r_chat = asyncio.run(
            editor.execute(
                {"path": "app.py", "old": "other_missing", "new": "clean_name"},
                _ctx(tmp_path, "chat"),
            )
        )
        assert r_chat.ok is True and V.PARSES in r_chat.output


# =========================================================================== #
# Deliverable 5: Command Output Distiller + O(1) Related-File Footer
# =========================================================================== #


class TestDistillAndRelatedFiles:
    def test_distill_passthrough_for_short_or_unrecognized(self):
        from iron_jarvis.harness.distill import distill_command_output

        short = "1 passed in 0.10s\n"
        out, distilled = distill_command_output("pytest", short, exit_code=0, max_chars=4000)
        assert distilled is False and out == short

        long_unknown = "\n".join(f"log entry number {i} payload value" for i in range(250))
        out2, distilled2 = distill_command_output("echo dump", long_unknown, exit_code=0, max_chars=1000)
        assert distilled2 is False and out2 == long_unknown

    def test_distill_pytest_drops_venv_noise_and_keeps_summary_and_raw_path(self):
        from iron_jarvis.harness.distill import distill_command_output

        noise_frames = "\n".join(
            f'  File "C:/proj/.venv/Lib/site-packages/_pytest/runner.py", line {100 + i}, in call\n'
            f"    return ihook(item=item)"
            for i in range(60)
        )
        raw = (
            "collected 45 items\n"
            + ("." * 45)
            + "\n=================================== FAILURES ===================================\n"
            "_____________________________ test_charge_amount _______________________________\n"
            + noise_frames
            + "\nsrc/billing.py:42: in charge\n"
            ">       assert amount > 0\n"
            "E       AssertionError: assert -5 > 0\n"
            "=========================== short test summary info ============================\n"
            "FAILED tests/test_billing.py::test_charge_amount - AssertionError: assert -5 > 0\n"
            "========================= 1 failed, 44 passed in 2.31s =========================\n"
        )
        assert len(raw) > 4000
        out, was = distill_command_output(
            "uv run pytest -q tests/test_billing.py",
            raw,
            exit_code=1,
            max_chars=2500,
            raw_path="/tmp/pytest-raw.log",
        )
        assert was is True
        assert len(out) <= 2500
        assert "FAILED tests/test_billing.py::test_charge_amount" in out
        assert "AssertionError: assert -5 > 0" in out
        assert "src/billing.py:42:" in out
        assert "1 failed, 44 passed in 2.31s" in out
        assert "site-packages" not in out
        assert "full output saved at /tmp/pytest-raw.log" in out
        assert "exit=1" in out

    def test_distill_vitest_tsc_ruff_cargo_go_and_build_install(self):
        from iron_jarvis.harness.distill import distill_command_output

        # Vitest
        vitest_raw = (
            "RUN v2.1.0\n"
            + "\n".join(f" ✓ src/ok_{i}.test.ts (3 tests) 4ms" for i in range(80))
            + "\nFAIL src/cart.test.ts > calculates subtotal\n"
            "AssertionError: expected 12 to deeply equal 10\n"
            "    at src/cart.test.ts:18:14\n"
            "    at file:///repo/node_modules/@vitest/runner/dist/index.js:146:11\n"
            "Test Files  1 failed | 80 passed (81)\n"
            "     Tests  1 failed | 240 passed (241)\n"
        )
        v_out, v_did = distill_command_output("pnpm vitest run", vitest_raw, exit_code=1, max_chars=2000)
        assert v_did is True and len(v_out) <= 2000
        assert "FAIL src/cart.test.ts" in v_out
        assert "AssertionError: expected 12" in v_out
        assert "Test Files  1 failed | 80 passed (81)" in v_out
        assert "node_modules" not in v_out

        # tsc with duplicate diagnostics
        tsc_raw = (
            "\n".join(["src/app.ts(12,5): error TS2322: Type 'string' is not assignable to type 'number'."] * 70)
            + "\nFound 70 errors in 1 file.\n"
        )
        t_out, t_did = distill_command_output("npx tsc --noEmit", tsc_raw, exit_code=2, max_chars=1500)
        assert t_did is True and t_out.count("error TS2322") == 1 and "Found 70 errors" in t_out

        # ruff
        ruff_raw = (
            "\n".join([f"src/a.py:{i}:1: F821 Undefined name `x`" for i in range(1, 35)] * 2)
            + "\nFound 68 errors.\n"
        )
        r_out, r_did = distill_command_output("ruff check .", ruff_raw, exit_code=1, max_chars=2000)
        assert r_did is True and r_out.count("src/a.py:1:1: F821") == 1 and "Found 68 errors." in r_out

        # cargo test
        cargo_raw = (
            "\n".join(f"test unit::ok_{i} ... ok" for i in range(90))
            + "\nfailures:\n\n---- unit::bad_case stdout ----\n"
            "thread 'unit::bad_case' panicked at src/lib.rs:24:9:\n"
            "assertion `left == right` failed\n  left: 1\n  right: 2\n"
            "    at /rustc/abc/library/std/src/panicking.rs:100\n"
            "\nfailures:\n    unit::bad_case\n\n"
            "test result: FAILED. 90 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out\n"
        )
        c_out, c_did = distill_command_output("cargo test", cargo_raw, exit_code=101, max_chars=2000)
        assert c_did is True and "unit::bad_case" in c_out and "test result: FAILED." in c_out
        assert "/rustc/" not in c_out

        # go test
        go_raw = (
            "\n".join(f"ok  \texample.com/pkg{i}\t0.01s" for i in range(70))
            + "\n--- FAIL: TestSum (0.00s)\n    sum_test.go:14: got 5 want 6\nFAIL\texample.com/math\t0.02s\n"
        )
        g_out, g_did = distill_command_output("go test ./...", go_raw, exit_code=1, max_chars=2000)
        assert g_did is True and "--- FAIL: TestSum" in g_out and "Passed packages: 70" in g_out

        # pnpm build
        build_raw = (
            "\n".join(f"Creating an optimized production build step {i}..." for i in range(80))
            + "\nFailed to compile.\nType error: Property 'foo' does not exist.\n"
        )
        b_out, b_did = distill_command_output("pnpm build", build_raw, exit_code=1, max_chars=1500)
        assert b_did is True and "Failed to compile." in b_out and "Type error:" in b_out

    def test_distill_pyright_ruff_default_windows_pytest_q_ansi_binary_and_tight_budget(self):
        from iron_jarvis.harness.distill import distill_command_output

        # 1. pyright (`file.py:12:5 - error: ...`)
        pyright_raw = (
            "\n".join(
                f"  src/mod_{i}.py:{i + 1}:5 - error: Type 'str' is not assignable to 'int' (reportAssignmentType)"
                for i in range(70)
            )
            + "\n70 errors, 0 warnings, 0 informations\n"
        )
        p_out, p_did = distill_command_output("pyright", pyright_raw, exit_code=1, max_chars=2500)
        assert p_did is True and "src/mod_0.py:1:5 - error:" in p_out and "70 errors, 0 warnings" in p_out

        # 2. Default ruff full format (`F821 ...` + `--> path:line:col`) + Windows concise `C:\repo\a.py:12:5: F821`
        ruff_full = (
            "\n".join(
                f"F821 Undefined name `sym_{i}`\n --> C:\\repo\\src\\a.py:{i + 1}:5\n  |\n{i + 1} | return sym_{i}\n  |        ^^^^^\n"
                for i in range(25)
            )
            + "\nFound 25 errors.\n"
        )
        rf_out, rf_did = distill_command_output("ruff check .", ruff_full, exit_code=1, max_chars=2500)
        assert rf_did is True and "C:\\repo\\src\\a.py:1:5: F821 Undefined name `sym_0`" in rf_out
        assert "Found 25 errors." in rf_out

        ruff_win = (
            "\n".join(f"C:\\repo\\src\\b.py:{i + 1}:3: F821 Undefined name `w_{i}`" for i in range(65))
            + "\nFound 65 errors.\n"
        )
        rw_out, rw_did = distill_command_output("python -m tool", ruff_win, exit_code=1, max_chars=2000)
        assert rw_did is True and "C:\\repo\\src\\b.py:1:3: F821" in rw_out

        # 3. `pytest -q` bare summary line (no `===` banner)
        pytest_q = (
            "F" + ("." * 80) + "\n"
            + "\n".join(f"noise line {i}" for i in range(70))
            + "\nFAILED tests/test_x.py::test_one - AssertionError: boom\n"
            "1 failed, 80 passed in 1.23s\n"
        )
        pq_out, pq_did = distill_command_output("pytest -q", pytest_q, exit_code=1, max_chars=2000)
        assert pq_did is True and "FAILED tests/test_x.py::test_one" in pq_out
        assert "1 failed, 80 passed in 1.23s" in pq_out

        # 4. Tight max_chars=400 + long raw_path: NEVER overflows max_chars, NEVER negative omitted count!
        long_path = "C:/very/deep/workspace/cache/logs/run_output_file_2026_12_25.log"
        tight_out, tight_did = distill_command_output(
            "pytest -q", pytest_q, exit_code=1, max_chars=400, raw_path=long_path
        )
        assert tight_did is True
        assert len(tight_out) <= 400
        assert "[-" not in tight_out and "- " not in tight_out.split("[distilled", 1)[0] or "omitted" not in tight_out or "... -" not in tight_out
        assert "... -" not in tight_out
        assert long_path in tight_out

        # 5. ANSI CSI `?`, OSC hyperlinks, NUL bytes, and giant single line never crash or leak noise.
        weird = (
            "\x1b[?25l\x1b]8;;https://example.com\x1b\\FAIL src/a.test.ts\x1b]8;;\x1b\\\x00\n"
            "❯ node_modules/vitest/dist/runner.js:12:3\n"
            "AssertionError: " + ("z" * 5000) + "\n"
            "Test Files  1 failed | 0 passed (1)\n"
        )
        w_out, w_did = distill_command_output("vitest run", weird, exit_code=1, max_chars=800)
        assert w_did is True and len(w_out) <= 800
        assert "\x1b[" not in w_out and "\x00" not in w_out and "node_modules" not in w_out
        assert "Test Files  1 failed" in w_out

    def test_related_files_hint_o1_no_walks_and_opt_in_read_file(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.tools.builtins import ReadFileTool, related_files_hint

        ws = tmp_path / "repo"
        (ws / "src" / "pkg").mkdir(parents=True)
        (ws / "tests").mkdir()
        (ws / "src" / "pkg" / "tax.py").write_text("RATE = 0.08\n", encoding="utf-8")
        (ws / "src" / "pkg" / "utils.py").write_text("def fmt(v): return str(v)\n", encoding="utf-8")
        billing = ws / "src" / "pkg" / "billing.py"
        billing.write_text(
            "from .tax import RATE\n"
            "from pkg.utils import fmt\n\n"
            "def total(x):\n"
            "    return fmt(x * (1 + RATE))\n",
            encoding="utf-8",
        )
        (ws / "tests" / "test_billing.py").write_text("def test_total(): assert True\n", encoding="utf-8")

        # TS companion test
        (ws / "ui" / "lib").mkdir(parents=True)
        (ws / "ui" / "__tests__").mkdir(parents=True)
        ts_mod = ws / "ui" / "lib" / "money.ts"
        ts_mod.write_text("export const fmt = (n: number) => `$${n}`\n", encoding="utf-8")
        (ws / "ui" / "__tests__" / "money.test.ts").write_text("test('fmt', () => {})\n", encoding="utf-8")

        # FALSIFIABLE O(1) guarantee: forbid EVERY directory-walking API!
        def _forbid_walk(*a, **kw):
            raise AssertionError("related_files_hint must use O(1) stats only, never directory walks")

        with monkeypatch.context() as mp:
            mp.setattr(os, "walk", _forbid_walk)
            mp.setattr(os, "scandir", _forbid_walk)
            mp.setattr(Path, "rglob", _forbid_walk)
            mp.setattr(Path, "glob", _forbid_walk)
            mp.setattr(Path, "iterdir", _forbid_walk)

            hint_py = related_files_hint(ws, billing)
            assert hint_py.startswith("Related: ")
            assert "tests/test_billing.py" in hint_py
            assert "src/pkg/tax.py" in hint_py
            assert "src/pkg/utils.py" in hint_py

            hint_ts = related_files_hint(ws, ts_mod)
            assert hint_ts == "Related: ui/__tests__/money.test.ts"

        # Default ReadFileTool output is byte-identical (no Related footer); opt-in `related=True` adds it.
        reader = ReadFileTool()
        ctx = _ctx(ws, "build:rel1")
        r_def = asyncio.run(reader.execute({"path": "src/pkg/billing.py"}, ctx))
        assert r_def.ok and "Related:" not in r_def.output

        r_rel = asyncio.run(reader.execute({"path": "src/pkg/billing.py", "related": True}, ctx))
        assert r_rel.ok and "Related: tests/test_billing.py" in r_rel.output
        assert "src/pkg/tax.py" in r_rel.output

        # With offset > 1 and related=True, top-of-file imports are STILL discovered!
        r_rel_off = asyncio.run(
            reader.execute({"path": "src/pkg/billing.py", "offset": 4, "limit": 2, "related": True}, ctx)
        )
        assert r_rel_off.ok
        assert "Related: tests/test_billing.py" in r_rel_off.output
        assert "src/pkg/tax.py" in r_rel_off.output
        assert "src/pkg/utils.py" in r_rel_off.output
