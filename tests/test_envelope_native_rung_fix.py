"""The native tool check reaches the model, and a limit never reads a score
nothing measured.

THE REPORT. Every measured card of the owner's own models carried the same
note: ``native errored (KeyError: 'name'); floored to 0.0, not evidence;
strict_json 3/3``, with ``tool_protocols.native`` absent from
``measured_fields``. The owner's local model was then given three tools a
reply and said "I have no tool for that" for jobs the app can do.

TWO FAULTS.

A. The battery's tool spec is the OpenAI wire shape it was ported with
   (``{"type": "function", "function": {"name", ...}}``), and the daemon's
   probe transport handed it to the adapter as it was. Iron Jarvis adapters
   read the app's FLAT shape (``{"name", "description", "input_schema"}``):
   ``OpenAIAdapter._to_openai_tools`` raised ``KeyError: 'name'`` before any
   request, and the Anthropic-protocol fleet adapter dropped the tool. Tests
   used fake transports, so nothing saw it. The tests below drive the REAL
   transport into the REAL adapter, with only the HTTP client stood in.

B. ``CapabilityProfile.max_tools`` read that floored 0.0 as a score: three
   tools. A card that says (per field) native was not measured is now read
   by the best rung that WAS measured; no tool-form rung measured, no limit.

C. A card saved with the errored check gets ONE more look from the idle
   trial; the look replaces the note, so it is never asked again.

Fully offline: no daemon, no model server, nothing on this PC's idle time.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from iron_jarvis.daemon.chat_turn import _resolve_armed_tools
from iron_jarvis.daemon.routes import envelope as envelope_routes
from iron_jarvis.envelope import autotrial as T
from iron_jarvis.envelope.outcomes import STUMBLE_RUN
from iron_jarvis.envelope.probes import _TOOL_SPEC, ToolFormProbe
from iron_jarvis.envelope.profile import CURRENT_PROBE_GENERATION, CapabilityProfile
from iron_jarvis.envelope.runner import run_quick_battery
from iron_jarvis.envelope.store import load_profile, save_profile
from iron_jarvis.fleet import anthropic_compat
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.manager import ProviderManager

M = "qwen3:30b"
ARGS = {"city": "Paris", "units": "celsius"}
#: The note every measured card on the owner's PC carries (read from them).
OWNERS_NOTE = "native errored (KeyError: 'name'); floored to 0.0, not evidence; strict_json 3/3"


def owners_card(**kw) -> CapabilityProfile:
    """A card shaped exactly like the owner's saved ones."""
    base = dict(
        model_id=M, provider="ollama", source="probed",
        probed_at="2026-12-01T10:00:00+00:00",
        chars_per_token=3.6, json_adherence=1.0,
        tool_protocols={"native": 0.0, "strict_json": 1.0},
        measured_fields=["chars_per_token", "json_adherence", "tool_protocols.strict_json"],
        probe_notes={"tool_protocols.native": OWNERS_NOTE},
        probe_generation=CURRENT_PROBE_GENERATION,
    )
    base.update(kw)
    return CapabilityProfile(**base)


# --------------------------------------------------------------------------- #
# A — the native check reaches a real adapter
# --------------------------------------------------------------------------- #
class _Reply:
    status_code = 200

    def __init__(self, data: dict) -> None:
        self._data = data
        self.text = json.dumps(data)

    def json(self) -> dict:
        return self._data


class _ModelServer:
    """The adapter's own HTTP client, stood in: an OpenAI-compatible server
    whose model does exactly what it is asked. Offered tools, it calls the
    FIRST tool the wire names; asked for JSON, it writes the one-call object.
    Every request body is kept, so a test reads what really went out."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []

    async def post(self, url, *, headers=None, json=None, **_kw):  # noqa: A002
        import json as _json

        self.bodies.append(json)
        names = [t["function"]["name"] for t in json.get("tools") or []]
        if names:
            message = {
                "role": "assistant", "content": None,
                "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": names[0], "arguments": _json.dumps(ARGS)},
                }],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": _json.dumps({"tool": "get_weather", "args": ARGS})}
            finish = "stop"
        return _Reply({
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 9},
        })


def _real_adapter(server: _ModelServer) -> OpenAIAdapter:
    # A documentation address (TEST-NET-1): the stand-in client answers, so
    # nothing is ever sent anywhere.
    return OpenAIAdapter(
        model=M, base_url="http://192.0.2.10:11434/v1/chat/completions",
        api_key=None, provider_name="ollama", http=server,
    )


def test_the_native_check_reaches_a_real_adapter_and_is_scored():
    server = _ModelServer()
    transport = envelope_routes.probe_transport(_real_adapter(server))
    result = asyncio.run(ToolFormProbe().run(transport))
    assert result.ok, result.notes
    assert "tool_protocols.native" not in result.floored, result.notes
    assert result.scores.get("tool_protocols.native") == 1.0, result.notes
    assert result.scores.get("tool_protocols.strict_json") == 1.0
    # What went out on the wire: the probe's own tool, by name and schema.
    offered = [b["tools"] for b in server.bodies if "tools" in b]
    assert len(offered) == ToolFormProbe().trials
    for tools in offered:
        assert [t["function"]["name"] for t in tools] == ["get_weather"]
        assert tools[0]["function"]["parameters"]["required"] == ["city", "units"]


def test_a_re_measure_writes_native_as_measured_and_drops_the_old_note(tmp_path):
    """Through the real runner and store: the owner's card, measured again
    over the real transport, carries native as evidence and loses the note
    (and so its limit reads native)."""
    save_profile(tmp_path, owners_card())
    server = _ModelServer()
    asyncio.run(run_quick_battery(
        owners_card(), envelope_routes.probe_transport(_real_adapter(server)),
        probes=[ToolFormProbe()], home=tmp_path,
    ))
    card = load_profile(tmp_path, "ollama", M)
    assert card is not None
    assert "tool_protocols.native" in card.measured_fields
    assert card.tool_protocols["native"] == 1.0
    assert "tool_protocols.native" not in card.probe_notes
    assert card.max_tools() is None


def test_the_probe_spec_reaches_both_adapter_shapes_by_name():
    """The one converter: a nested function spec becomes the app's flat
    shape, which both kinds of adapter read (the OpenAI-shaped one raised
    ``KeyError: 'name'`` on the nested spec; the Anthropic-shaped fleet
    adapter dropped it, so the model was asked to call a tool it never
    saw). An already-flat spec passes through as it is."""
    flat = envelope_routes.adapter_tools([_TOOL_SPEC])
    assert flat == [{
        "name": "get_weather",
        "description": _TOOL_SPEC["function"]["description"],
        "input_schema": _TOOL_SPEC["function"]["parameters"],
    }]
    assert OpenAIAdapter._to_openai_tools(flat)[0]["function"]["name"] == "get_weather"
    sent = anthropic_compat.to_tools(flat)
    assert [t["name"] for t in sent] == ["get_weather"]
    assert sent[0]["input_schema"] == _TOOL_SPEC["function"]["parameters"]
    already = {"name": "ping", "description": "d", "input_schema": {"type": "object"}}
    assert envelope_routes.adapter_tools([already])[0] is already
    assert envelope_routes.adapter_tools(None) == []


# --------------------------------------------------------------------------- #
# B — the tool limit reads only what was measured
# --------------------------------------------------------------------------- #
def test_the_owners_card_has_no_tool_limit():
    """Native was never measured (the card says so, per field); strict_json
    was, at 3 of 3. Today's reading gave 3."""
    assert owners_card().max_tools() is None


def test_a_weak_strict_json_still_narrows_when_native_was_not_measured():
    assert owners_card(tool_protocols={"native": 0.0, "strict_json": 0.5}).max_tools() == 3


def test_a_strict_json_between_its_bar_and_the_top_band_gives_six():
    """Read in native's place, strict_json goes through the SAME bands: 0.92
    is six tools, as a native 0.92 is (the test below), never "no limit"."""
    assert owners_card(tool_protocols={"native": 0.0, "strict_json": 0.92}).max_tools() == 6


def test_no_tool_form_rung_measured_means_no_limit():
    card = owners_card(measured_fields=["chars_per_token", "json_adherence"])
    assert card.max_tools() is None


def test_a_measured_native_zero_still_gives_three():
    card = owners_card(
        measured_fields=["json_adherence", "tool_protocols.native", "tool_protocols.strict_json"],
        probe_notes={},
    )
    assert card.max_tools() == 3


def test_a_card_written_before_per_field_provenance_reads_as_before():
    """Empty ``measured_fields``: we cannot tell, so nothing changes."""
    assert owners_card(measured_fields=[], probe_notes={}).max_tools() == 3


def test_a_measured_native_keeps_its_bands():
    card = owners_card(
        tool_protocols={"native": 0.92, "strict_json": 1.0},
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
        probe_notes={},
    )
    assert card.max_tools() == 6


def _guided_after(tmp_path, form: str) -> ProviderManager:
    save_profile(tmp_path, owners_card())
    pm = ProviderManager(envelope_home=tmp_path)
    assert pm.capability_profile("ollama", M).max_tools() is None
    for _ in range(STUMBLE_RUN):
        pm.note_reply_form("ollama", M, form, False)
    assert pm.reply_guided("ollama", M) is True
    return pm


def test_a_model_guided_for_its_own_tool_calls_is_still_narrowed(tmp_path):
    """The owner's models are asked in their own tool calls (an OpenAI-shaped
    adapter calls tools natively whatever the card says), so five unusable
    replies running move them to guided on the NATIVE rung. That live record
    is the only evidence about native: the limit reads it (three, as today),
    never the strict_json score the battery measured."""
    pm = _guided_after(tmp_path, "native")
    assert pm.capability_profile("ollama", M).max_tools() == 3


def test_a_model_guided_at_the_json_form_is_still_narrowed(tmp_path):
    """A text-only node asked in the guided JSON form that stumbles there:
    the tuner lowers strict_json under its bar, so no tool form holds and
    the limit is the narrowest (three, as today)."""
    pm = _guided_after(tmp_path, "strict_json")
    assert pm.capability_profile("ollama", M).max_tools() == 3


#: A several-part request (the owner's own words, v1.656.0's report).
SEVERAL_PARTS = (
    "combine all the documents in this folder into one PDF that reads October "
    "Management Report. Let me know if there is anything i need to clear up "
    "with the business owner and make sure to preserve the originals. Since "
    "this is in October lets also do a projection out and name any pending "
    "items to make this concrete in an e-mail i can send to her with the "
    "attachment of the management repor"
)


def test_the_owners_model_is_armed_with_more_than_three_tools(platform):
    """Through the arming both chat lanes call, with the limit this card
    yields."""
    body = SimpleNamespace(
        tools=[], skill="", auto_tools=True, attachments=[],
        messages=[SimpleNamespace(role="user", content=SEVERAL_PARTS)],
    )
    d = SimpleNamespace(platform=platform)
    armed, _auto = _resolve_armed_tools(d, body, owners_card().max_tools())
    assert len(armed) > 3, armed
    assert "pdf_arrange" in armed and "read_document" in armed, armed
    # What the old reading gave the same request.
    narrow, _ = _resolve_armed_tools(d, body, 3)
    assert len(narrow) == 3


# --------------------------------------------------------------------------- #
# C — a card saved with the errored check gets ONE more look
# --------------------------------------------------------------------------- #
def test_the_card_test_names_only_the_check_that_never_reached_the_model():
    assert T.native_check_unread(owners_card()) is True
    measured = owners_card(
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
        tool_protocols={"native": 1.0, "strict_json": 1.0}, probe_notes={},
    )
    assert T.native_check_unread(measured) is False
    # A server that refused the tools parameter is a real answer, not this.
    refused = owners_card(probe_notes={
        "tool_protocols.native": "native errored (HTTPStatusError: 400 tools not supported); "
                                 "floored to 0.0, not evidence",
    })
    assert T.native_check_unread(refused) is False
    assert T.native_check_unread(None) is False
    # The note alone is not enough: a card that says native WAS measured has
    # nothing left to look at, whatever an old note beside it says.
    stale_note = owners_card(
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
        tool_protocols={"native": 1.0, "strict_json": 1.0},
    )
    assert T.native_check_unread(stale_note) is False


def _wire(trials: T.AutoTrials, ran: list, writes) -> T.AutoTrials:
    """Stand-in readings and a stand-in battery on a trials worker whose
    card readers are kept as they are."""

    async def run(provider, model):
        ran.append((provider, model))
        writes()

    trials.idle_seconds = lambda: 900.0
    trials.busy = lambda: False
    trials.stopped = lambda: False
    trials.refusal = lambda p, m: ""
    trials.fingerprint = lambda p, m: "same"
    trials.watch = 0.0
    trials.run = run
    return trials


def _step(trials: T.AutoTrials) -> str:
    return asyncio.run(asyncio.wait_for(trials.step(), 10))


def _app(tmp_path):
    from iron_jarvis.daemon.app import create_app

    return create_app(str(tmp_path / "home"))


def test_the_route_reads_the_card_for_one_more_look(tmp_path):
    app = _app(tmp_path)
    home = Path(app.state.platform.config.home)
    trials = app.state.d.auto_trials
    save_profile(home, owners_card())
    assert trials.measured("ollama", M) is False
    assert trials.one_more_look("ollama", M) is True
    save_profile(home, owners_card(
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
        tool_protocols={"native": 0.67, "strict_json": 1.0}, probe_notes={},
    ))
    assert trials.measured("ollama", M) is True
    assert trials.one_more_look("ollama", M) is False


def test_a_model_tried_before_the_fix_is_tried_once_more_and_never_again(tmp_path):
    """The idle trial's own state (``trials.json``) says the model was tried;
    its card carries the errored check. After the update it is queued ONCE
    ("looked at again"), tried, and done; the look wrote a real native score,
    so neither the next tick nor the next start queues it again."""
    app = _app(tmp_path)
    home = Path(app.state.platform.config.home)
    save_profile(home, owners_card())
    real = app.state.d.auto_trials
    # What the old build left behind: tried, done.
    before = T.AutoTrials(
        home=home, is_trusted=lambda p: False, measured=lambda p, m: True,
        refusal=lambda p, m: "", run=None, idle_seconds=lambda: None,
        busy=lambda: True, stopped=lambda: True,
    )
    before._set("ollama", M, T.DONE, "tried")
    before._save()

    def remeasured():
        save_profile(home, owners_card(
            measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
            tool_protocols={"native": 0.67, "strict_json": 1.0}, probe_notes={},
        ))

    ran: list = []
    trials = _wire(real, ran, remeasured)
    assert _step(trials) == T.RAN
    assert ran == [("ollama", M)]
    assert trials.state_of("ollama", M) == T.DONE
    assert _step(trials) == T.NOTHING
    # The next start: the same file, the same card readers.
    again = _wire(T.AutoTrials(
        home=home, is_trusted=lambda p: False, measured=real.measured,
        one_more_look=real.one_more_look, refusal=lambda p, m: "", run=None,
        idle_seconds=lambda: 900.0, busy=lambda: False, stopped=lambda: False,
    ), ran, remeasured)
    assert _step(again) == T.NOTHING
    assert ran == [("ollama", M)]


def test_a_look_that_errors_again_for_another_reason_is_not_repeated(tmp_path):
    """The look itself replaces the note: a server that then refuses the
    tools parameter is its answer, and the model is not queued again."""
    app = _app(tmp_path)
    home = Path(app.state.platform.config.home)
    save_profile(home, owners_card())
    real = app.state.d.auto_trials

    def refused_tools():
        save_profile(home, owners_card(
            probed_at="2026-12-05T02:00:00+00:00",
            probe_notes={"tool_protocols.native": "native errored (HTTPStatusError: 400 "
                                                  "tools not supported); floored to 0.0, not evidence"},
        ))

    ran: list = []
    trials = _wire(real, ran, refused_tools)
    trials._loaded = True
    trials._set("ollama", M, T.DONE, "tried")
    assert _step(trials) == T.RAN
    assert trials.state_of("ollama", M) == T.DONE
    fresh = _wire(T.AutoTrials(
        home=home, is_trusted=lambda p: False, measured=real.measured,
        one_more_look=real.one_more_look, refusal=lambda p, m: "", run=None,
        idle_seconds=lambda: 900.0, busy=lambda: False, stopped=lambda: False,
    ), ran, refused_tools)
    assert _step(fresh) == T.NOTHING
    assert ran == [("ollama", M)]


def test_a_model_done_with_a_good_card_is_never_queued(tmp_path):
    ran: list = []
    trials = _wire(T.AutoTrials(
        home=tmp_path, is_trusted=lambda p: False, measured=lambda p, m: True,
        one_more_look=lambda p, m: False, refusal=lambda p, m: "", run=None,
        idle_seconds=lambda: 900.0, busy=lambda: False, stopped=lambda: False,
    ), ran, lambda: None)
    trials._loaded = True
    trials._set("ollama", M, T.DONE, "tried")
    assert _step(trials) == T.NOTHING and ran == []


def test_the_done_models_are_asked_once_a_start_not_every_pass(tmp_path):
    """The card read behind ``one_more_look`` happens once per start: a model
    whose card is fine is not read again on every pass of the idle watch."""
    asked: list = []

    def look(provider, model):
        asked.append((provider, model))
        return False

    trials = _wire(T.AutoTrials(
        home=tmp_path, is_trusted=lambda p: False, measured=lambda p, m: True,
        one_more_look=look, refusal=lambda p, m: "", run=None,
        idle_seconds=lambda: 900.0, busy=lambda: False, stopped=lambda: False,
    ), [], lambda: None)
    trials._loaded = True
    trials._set("ollama", M, T.DONE, "tried")
    assert _step(trials) == T.NOTHING
    assert _step(trials) == T.NOTHING
    assert _step(trials) == T.NOTHING
    assert asked == [("ollama", M)]
