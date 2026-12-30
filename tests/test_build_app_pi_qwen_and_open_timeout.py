"""Regression pins for Pi in Build › Code:
1. Local/Pi catalog model IDs containing spaces, parentheses, ``@``, or ``+``
   (such as ``swift-qwen-rtx/Swift-Qwen4-35B-A3B (RTX)``) are accepted across
   session creation, patching, ``/model`` resolution, and multi-team presets,
   while CLI flags (leading ``-``), control chars, and shell metacharacters
   remain refused.
2. ``PiDriver.open`` uses ``OPEN_TIMEOUT_S`` (90 s) for its initial
   ``get_state`` handshake so cold Node / extension / package startup does not
   fail after 30 s on the first attempt before succeeding on retry.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import multi_team as MT
from iron_jarvis.hosted import pi as P
from iron_jarvis.hosted import service as S
from tests._build_app_helpers_v1409 import FAKE, client, frames, new_session, sent, starts, stop_all

FIX = Path(__file__).parent / "fixtures"
PI_READ = FIX / "build_app_v1411" / "pi_read.json"

QWEN_ID = "swift-qwen-rtx/Swift-Qwen4-35B-A3B (RTX)"
QWEN_LABEL = "Swift-Qwen4-35B-A3B (RTX)"
DEEPSEEK_ID = "omlx-mac-studio/deepseek-v4.1-flash"
DEEPSEEK_THINK_ID = "omlx-mac-studio/deepseek-v4.1-flash-think"


def _qwen_steps() -> list[dict[str, Any]]:
    steps = json.loads(PI_READ.read_text(encoding="utf-8"))["steps"]
    out: list[dict[str, Any]] = []
    for step in steps:
        row = json.loads(json.dumps(step))
        payload = row.get("out")
        if isinstance(payload, dict) and payload.get("command") == "get_available_models":
            models = list(payload.get("data", {}).get("models") or [])
            models.extend([
                {
                    "provider": "swift-qwen-rtx",
                    "id": QWEN_LABEL,
                    "name": QWEN_LABEL,
                    "reasoning": False,
                    "input": ["text"],
                },
                {
                    "provider": "omlx-mac-studio",
                    "id": "deepseek-v4.1-flash",
                    "name": "deepseek-v4.1-flash (omlx Mac Studio)",
                    "reasoning": False,
                    "input": ["text"],
                },
                {
                    "provider": "omlx-mac-studio",
                    "id": "deepseek-v4.1-flash-think",
                    "name": "deepseek-v4.1-flash-think (omlx Mac Studio)",
                    "reasoning": False,
                    "input": ["text"],
                },
            ])
            payload["data"] = {"models": models}
        out.append(row)
    return out


def test_check_model_accepts_pi_local_model_ids_and_refuses_unsafe_inputs():
    for valid in (
        QWEN_ID,
        DEEPSEEK_ID,
        "cloudflare-workers-ai/@cf/moonshotai/kimi-k2.6",
        "cohere/command-r+",
        "claude-opus-4-6[1m]",
        "p/" + ("m" * 158),
    ):
        assert S.check_model(valid, "pi") == valid
        assert S.check_model(valid, "opencode") == valid
        assert MT._valid_model(valid, "pi"), valid
        assert MT._valid_model(valid, "opencode"), valid

    # Subscription CLIs (claude-code, codex) still refuse spaces in model IDs.
    with pytest.raises(S.Refused):
        S.check_model("a b", "claude-code")
    assert not MT._valid_model("a b", "claude-code")

    for bad in (
        "--approve",
        "-model",
        "bad;rm -rf /",
        "bad&calc",
        "bad|cat",
        "bad$HOME",
        "bad`id`",
        'bad"quote',
        "bad'quote",
        "bad\\slash",
        "bad\nline",
        "bad\x00nul",
        "p/" + ("m" * 159),
    ):
        with pytest.raises(S.Refused):
            S.check_model(bad, "pi")
        assert not MT._valid_model(bad, "pi"), bad


def test_resolve_model_matches_exact_and_unique_substring_only():
    rows = [
        {"id": QWEN_ID, "label": QWEN_LABEL, "group": "swift-qwen-rtx"},
        {"id": DEEPSEEK_ID, "label": "deepseek-v4.1-flash (omlx Mac Studio)", "group": "omlx-mac-studio"},
        {"id": DEEPSEEK_THINK_ID, "label": "deepseek-v4.1-flash-think (omlx Mac Studio)", "group": "omlx-mac-studio"},
    ]
    assert P.resolve_model(QWEN_ID, rows) == QWEN_ID
    assert P.resolve_model(QWEN_LABEL, rows) == QWEN_ID
    assert P.resolve_model("qwen", rows) == QWEN_ID
    assert P.resolve_model("deepseek-v4.1-flash", rows) == DEEPSEEK_ID
    # Ambiguous substring across two deepseek models must not guess.
    assert P.resolve_model("deepseek", rows) == ""
    assert P.resolve_model("nope", rows) == ""


async def test_pi_session_starts_and_switches_to_qwen_model_with_spaces_and_parens(tmp_path, monkeypatch):
    from iron_jarvis.hosted import claude as CL

    monkeypatch.setattr(P, "LAST_MODELS", [
        {"id": QWEN_ID, "label": QWEN_LABEL, "group": "swift-qwen-rtx", "efforts": [], "pictures": False},
        {"id": DEEPSEEK_ID, "label": "deepseek-v4.1-flash (omlx Mac Studio)", "group": "omlx-mac-studio",
         "efforts": [], "pictures": False},
    ])
    monkeypatch.setattr(CL, "LAST_COMMANDS", {})
    agent = tmp_path / "pi-agent"
    agent.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))

    work = tmp_path / "work"
    work.mkdir()
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"harness": "pi", "steps": _qwen_steps()}), encoding="utf-8")
    log = tmp_path / "fake.log"
    monkeypatch.setattr(S, "binary_for", lambda harness: [sys.executable, str(FAKE)])
    monkeypatch.setenv("IJ_FAKE_SCENARIO", str(scenario))
    monkeypatch.setenv("IJ_FAKE_LOG", str(log))

    app = create_app(str(tmp_path / "home"))
    async with client(app) as c:
        # 1. Starting a session directly on Qwen (with spaces + parens) succeeds.
        s = await new_session(c, work, harness="pi", model=QWEN_ID)
        assert s["model"] == QWEN_ID
        r = await asyncio.wait_for(
            c.post(f"/build/app/sessions/{s['id']}/turn", json={"text": "hi", "turn_id": "t0"}),
            30,
        )
        assert r.status_code == 200, r.text
        evs = frames(r.text)
        assert evs[-1]["type"] == "done" and evs[-1]["stop"] == "completed"

        # 2. Switching away to DeepSeek via PATCH and back to Qwen via `/model qwen` works live.
        patched = await c.patch(f"/build/app/sessions/{s['id']}", json={"model": DEEPSEEK_ID})
        assert patched.status_code == 200, patched.text
        assert patched.json()["session"]["model"] == DEEPSEEK_ID

        r2 = await asyncio.wait_for(
            c.post(f"/build/app/sessions/{s['id']}/turn", json={"text": "/model qwen", "turn_id": "t1"}),
            30,
        )
        assert r2.status_code == 200, r2.text
        evs2 = frames(r2.text)
        assert any(QWEN_LABEL in e.get("text", "") for e in evs2 if e["type"] == "notice")
        row = (await c.get(f"/build/app/sessions/{s['id']}")).json()["session"]
        assert row["model"] == QWEN_ID
    await stop_all(app)

    [start] = starts(log)
    assert "--model" in start["argv"]
    assert start["argv"][start["argv"].index("--model") + 1] == QWEN_ID
    commands = [{k: v for k, v in x.items() if k != "id"} for x in sent(log)]
    assert {"type": "set_model", "provider": "swift-qwen-rtx", "modelId": QWEN_LABEL} in commands


async def test_pi_open_uses_dedicated_cold_start_timeout(monkeypatch):
    assert P.OPEN_TIMEOUT_S >= 90.0
    assert P.REQUEST_TIMEOUT_S >= 60.0
    assert P.OPEN_TIMEOUT_S > P.REQUEST_TIMEOUT_S

    # Simulate a cold Pi startup that takes longer than REQUEST_TIMEOUT_S but
    # finishes within OPEN_TIMEOUT_S.
    monkeypatch.setattr(P, "REQUEST_TIMEOUT_S", 0.05)
    monkeypatch.setattr(P, "OPEN_TIMEOUT_S", 1.5)

    seen_timeouts: list[float] = []
    driver: P.PiDriver

    async def fake_write(obj: dict[str, Any]) -> None:
        cmd = obj.get("type")
        rid = obj.get("id")
        if cmd == "get_state":
            async def delayed_state() -> None:
                await asyncio.sleep(0.15)
                driver.on_message({
                    "id": rid,
                    "type": "response",
                    "command": "get_state",
                    "success": True,
                    "data": {
                        "sessionId": "b5956e33-075b-4a60-ba16-148db556dfee",
                        "model": {"provider": "omlx-mac-studio", "id": "deepseek-v4.1-flash"},
                        "thinkingLevel": "off",
                    },
                })
            asyncio.create_task(delayed_state())
        else:
            driver.on_message({
                "id": rid,
                "type": "response",
                "command": cmd,
                "success": True,
                "data": {"commands": [], "models": []},
            })

    driver = P.PiDriver(
        cwd=".",
        model=DEEPSEEK_ID,
        effort="",
        mode="own",
        write=fake_write,
        emit=lambda _ev: None,
        ask=lambda _a: None,
        on_session_id=lambda _sid: None,
    )
    orig_request = driver.request

    async def tracked_request(kind: str, _timeout: float = P.REQUEST_TIMEOUT_S, **fields: Any) -> Any:
        seen_timeouts.append(_timeout)
        return await orig_request(kind, _timeout=_timeout, **fields)

    monkeypatch.setattr(driver, "request", tracked_request)
    await driver.open(session_id="b5956e33-075b-4a60-ba16-148db556dfee", resume=False)
    assert seen_timeouts[0] == 1.5
    assert driver.session_id == "b5956e33-075b-4a60-ba16-148db556dfee"
