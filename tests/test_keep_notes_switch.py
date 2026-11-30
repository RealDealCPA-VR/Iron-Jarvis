"""Keeping a chat's once-only blocks in place (v1.630.0): the switch and its parts.

* the switch learns from the model server's own counts alone, per provider
  and model: four later replies running that it reused nothing of keep the
  blocks in place; while they are kept EVERY later reply is judged as what it
  was, and each twelve with fewer than six hits send them once again, with no
  new try for 30 days on an injected clock; the state survives a restart and
  a new measurement of the model starts over;
* what is held is in memory only, bounded, and never a person's words;
* the router hands a held block, and the sentence of the kept form, only to
  the model server they are for (provider, model and address);
* the model's page, its card's line and chat's answer say the state.

The lanes are driven in ``tests/test_keep_notes_lanes.py``. Nothing here
sleeps and nothing is called over a network.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.context import prefix as P
from iron_jarvis.daemon import chat_notes
from iron_jarvis.daemon.app import create_app
from iron_jarvis.envelope import outcomes as O
from iron_jarvis.envelope.plain import GUIDED_CARD_LINE, KEEPS_NOTES_LINE, plain_lines
from iron_jarvis.envelope.profile import CURRENT_PROBE_GENERATION, CapabilityProfile
from iron_jarvis.envelope.store import save_profile
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse
from iron_jarvis.providers.egress import server_of
from iron_jarvis.providers.router import only_kept_for
from iron_jarvis.settings import records_models as RM
from tests._keep_notes import MODEL, switch_on

START = datetime(2031, 2, 3, 9, 30, tzinfo=timezone.utc)
SERVER = ("ollama", MODEL, "http://127.0.0.1:9/v1")


@pytest.fixture
def clock(monkeypatch):
    at = [START]
    monkeypatch.setattr(O, "now", lambda: at[0])
    return at


def _ledger() -> O.OutcomeLedger:
    return O.OutcomeLedger(model_id=MODEL, provider="ollama")


def _note(ledger, at=START, **kw) -> str:
    """One later reply's first call: 5,000 tokens sent, none reused, unless said."""
    return ledger.record_reuse(**{"sent": 5_000, "reused": 0, "later": True, "at": at, **kw})


def _kept_ledger() -> O.OutcomeLedger:
    ledger = _ledger()
    assert [_note(ledger) for _ in range(4)][-1] == O.NOTES_NOW_KEPT
    return ledger


def _app(home: Path):
    app = create_app(str(home))
    platform = app.state.platform
    platform.config.ollama_base_url = "http://127.0.0.1:9"  # nothing listens there; nothing is called
    platform.providers.configure_local(ollama_base_url="http://127.0.0.1:9", ollama_model=MODEL)
    return app


# --------------------------------------------------------------------------- #
# the switch, from the server's own counts
# --------------------------------------------------------------------------- #
def test_four_later_replies_running_that_reused_nothing_keep_the_blocks():
    ledger = _ledger()
    assert [_note(ledger) for _ in range(3)] == ["", "", ""] and ledger.notes_miss_run == 3
    # A reply the server reused a fifth of or more: it shares what chats begin with.
    assert _note(ledger, reused=1_000) == "" and ledger.notes_miss_run == 0
    assert [_note(ledger) for _ in range(3)] == ["", "", ""] and not ledger.notes_kept
    assert _note(ledger) == O.NOTES_NOW_KEPT
    assert ledger.notes_kept and ledger.notes_since == START.isoformat() and ledger.notes_miss_run == 0


@pytest.mark.parametrize("call", (
    {"reused": None},                       # the server reported no count
    {"later": False},                       # the first reply of a chat has nothing to reuse
    {"sent": 999},                          # too small a request to tell
    {"sent": 5_000, "reused": 250},         # 5%: neither a miss nor a shared opening
    {"sent": 5_000, "reused": 999},         # just under a fifth: the run stands
    {"sent": 0}, {"reused": True},
))
def test_a_reply_that_tells_nothing_changes_nothing(call):
    ledger = _ledger()
    for _ in range(3):
        _note(ledger)
    for _ in range(6):
        assert _note(ledger, **call) == ""
    assert ledger.notes_miss_run == 3 and not ledger.notes_kept
    assert _note(ledger) == O.NOTES_NOW_KEPT


def test_while_kept_every_later_reply_is_judged_and_twelve_with_under_six_hits_turn_it_off():
    assert (O.NOTES_JUDGE_AFTER, O.NOTES_MIN_HITS, O.NOTES_HIT_AT, O.NOTES_RETRY_DAYS) == (12, 6, 0.50, 30)
    ledger = _kept_ledger()
    # Six of twelve reused by half or more: it pays, it stays, and the judging starts over.
    reuse = [2_500, 0, 5_000, 0, 2_500, 0, 4_000, 0, 2_500, 0, 2_500, 0]
    assert [_note(ledger, reused=r) for r in reuse] == [""] * 12
    assert ledger.notes_kept and (ledger.notes_tried, ledger.notes_hits) == (0, 0)
    # Five of twelve (one just under half): it does not pay.
    later = START + timedelta(days=3)
    reuse = [2_500, 0, 5_000, 0, 2_500, 0, 4_000, 0, 2_499, 0, 2_500, 0]
    moved = [_note(ledger, reused=r, at=later) for r in reuse]
    assert moved == [""] * 11 + [O.NOTES_NOW_ONCE]
    assert not ledger.notes_kept and ledger.notes_since == later.isoformat()
    assert ledger.notes_off_until == (later + timedelta(days=30)).isoformat()
    assert (ledger.notes_tried, ledger.notes_hits, ledger.notes_miss_run) == (0, 0, 0)


def test_no_reply_built_in_the_kept_form_is_excused_while_the_blocks_are_kept():
    """A reply whose tool list changed, that followed a tool round or a side
    question, or whose history was cut is a later reply like any other: it
    is sent, the server reports what it reused of it, and that counts. The
    ONE thing the ledger is told beyond the counts is whether the reply was
    built in the kept form at all: a reply the app itself built in the usual
    form (a pane, low trust, a chat that holds nothing more) says nothing
    about whether keeping pays, and is not counted."""
    import inspect

    assert list(inspect.signature(O.OutcomeLedger.record_reuse).parameters) == [
        "self", "sent", "reused", "later", "at", "kept_form"]
    usual = _kept_ledger()
    for _ in range(40):
        assert _note(usual, kept_form=False) == "" and _note(usual, kept_form=False, reused=5_000) == ""
    assert usual.notes_kept and (usual.notes_tried, usual.notes_hits) == (0, 0)
    # (Before the blocks are kept every reply is in the usual form, and its misses count toward keeping.)
    off = _ledger()
    assert [_note(off, kept_form=False) for _ in range(4)][-1] == O.NOTES_NOW_KEPT
    ledger = _kept_ledger()
    for n in range(1, 12):
        assert _note(ledger) == "" and (ledger.notes_tried, ledger.notes_hits) == (n, 0)
    assert _note(ledger) == O.NOTES_NOW_ONCE
    # What still changes nothing: a first reply, and a count the server did not report.
    ledger = _kept_ledger()
    for call in ({"later": False}, {"reused": None}, {"sent": 0}):
        for _ in range(20):
            assert _note(ledger, **call) == ""
    assert ledger.notes_kept and (ledger.notes_tried, ledger.notes_hits) == (0, 0)
    # A small request is judged too once the blocks are kept (only a MISS toward
    # switching on needs 1,000 tokens).
    assert _note(ledger, sent=400, reused=390) == "" and (ledger.notes_tried, ledger.notes_hits) == (1, 1)


def test_no_new_try_before_thirty_days_and_the_state_survives_a_restart(tmp_path, clock):
    home = tmp_path / "home"
    pm = _app(home).state.platform.providers
    records = Path(_app(home).state.platform.config.home)
    switch_on(_app(home).state.platform)          # a first app notes four misses...
    assert pm.keeps_notes("ollama", MODEL) is False, "control: this app has not read the record yet"
    assert pm.load_guided_states() == 0           # ...and this one reads the record at start-up
    assert pm.notes_state("ollama", MODEL) == (True, START.isoformat())

    def note(manager, **kw):
        return manager.note_reply_reuse("ollama", MODEL, **{"sent": 5_000, "reused": 0, "later": True, **kw})

    clock[0] = START + timedelta(days=1)
    assert [note(pm) for _ in range(12)] == [""] * 11 + ["once"]
    assert pm.notes_state("ollama", MODEL) == (False, clock[0].isoformat())
    # Restarted: still off, and the 30 days are still counted.
    pm2 = _app(home).state.platform.providers
    pm2.load_guided_states()
    clock[0] = START + timedelta(days=30, hours=23)
    assert [note(pm2) for _ in range(6)] == [""] * 6
    assert pm2.keeps_notes("ollama", MODEL) is False
    record = O.OutcomeLedger.load(records, "ollama", MODEL)
    assert record.notes_off_until == (START + timedelta(days=31)).isoformat(), "control: the record is read"
    assert record.notes_miss_run == 0
    clock[0] = START + timedelta(days=31, seconds=1)
    assert [note(pm2) for _ in range(4)] == ["", "", "", "kept"]
    assert pm2.keeps_notes("ollama", MODEL) is True
    # With no start-up read at all, the first reply's record brings the state back.
    pm3 = _app(home).state.platform.providers
    assert pm3.keeps_notes("ollama", MODEL) is False
    note(pm3, reused=5_000)
    assert pm3.keeps_notes("ollama", MODEL) is True


def test_a_new_measurement_of_the_model_starts_over(tmp_path, clock):
    platform = _app(tmp_path / "home").state.platform
    home = Path(platform.config.home)
    switch_on(platform)
    assert O.OutcomeLedger.load(home, "ollama", MODEL).notes_kept, "control: the record is read"
    save_profile(home, CapabilityProfile(
        model_id=MODEL, provider="ollama", source="probed", probed_at="2031-02-04T03:00:00+00:00",
        tool_protocols={"native": 1.0, "strict_json": 1.0}, probe_generation=CURRENT_PROBE_GENERATION,
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
    ))
    assert platform.providers.keeps_notes("ollama", MODEL) is False
    platform.providers.note_reply_reuse("ollama", MODEL, sent=5_000, reused=0, later=True)
    record = O.OutcomeLedger.load(home, "ollama", MODEL)
    assert (record.notes_kept, record.notes_miss_run, record.notes_since) == (False, 1, "")


def test_a_new_measurement_does_not_erase_the_thirty_day_pause(tmp_path, clock):
    """Keeping did not pay on this server: that is a fact about the server.
    Measuring the model again (the idle trial does it by itself) resets the
    counters, never the pause, or the mode would be tried again at once."""
    platform = _app(tmp_path / "home").state.platform
    home, pm = Path(platform.config.home), platform.providers
    switch_on(platform)
    for _ in range(12):
        pm.note_reply_reuse("ollama", MODEL, sent=5_000, reused=0, later=True)
    until = (START + timedelta(days=30)).isoformat()
    assert O.OutcomeLedger.load(home, "ollama", MODEL).notes_off_until == until, "control: the pause began"
    pm.note_reply_reuse("ollama", MODEL, sent=5_000, reused=5_000, later=True)   # (a shared reply: nothing to reset)
    clock[0] = START + timedelta(days=2)
    save_profile(home, CapabilityProfile(
        model_id=MODEL, provider="ollama", source="probed", probed_at="2031-02-05T03:00:00+00:00",
        tool_protocols={"native": 1.0, "strict_json": 1.0}, probe_generation=CURRENT_PROBE_GENERATION,
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
    ))
    for _ in range(8):
        assert pm.note_reply_reuse("ollama", MODEL, sent=5_000, reused=0, later=True) == ""
    record = O.OutcomeLedger.load(home, "ollama", MODEL)
    assert record.profile_stamp.endswith("2031-02-05T03:00:00+00:00"), "control: the new measurement was seen"
    assert (record.notes_kept, record.notes_miss_run, record.notes_off_until) == (False, 0, until)
    assert pm.keeps_notes("ollama", MODEL) is False
    # The ledger's own rule, without the files: counters go, the pause stays.
    ledger = _kept_ledger()
    for _ in range(12):
        _note(ledger)
    assert ledger.notes_off_until and ledger.ensure_stamp("gen9:measured:later") is True
    assert (ledger.notes_kept, ledger.notes_since, ledger.notes_miss_run, ledger.notes_tried, ledger.notes_hits) == (
        False, "", 0, 0, 0)
    assert ledger.notes_off_until == until
    # When the pause is over, four misses try again as ever.
    assert [_note(ledger, at=START + timedelta(days=30, seconds=1)) for _ in range(4)][-1] == O.NOTES_NOW_KEPT


def test_a_pause_a_wrong_clock_wrote_far_ahead_has_expired():
    """The PC's clock was wrong when keeping was switched off: the pause it
    wrote ends decades from now. A pause never ends more than 30 days ahead,
    so one that does is read as over."""
    ledger = _ledger()
    ledger.notes_off_until = (START + timedelta(days=365 * 40)).isoformat()
    assert [_note(ledger) for _ in range(4)] == ["", "", "", O.NOTES_NOW_KEPT]
    # Exactly 30 days ahead is a real pause; one second more is not.
    real = _ledger()
    real.notes_off_until = (START + timedelta(days=30)).isoformat()
    assert [_note(real) for _ in range(6)] == [""] * 6 and real.notes_miss_run == 0
    wrong = _ledger()
    wrong.notes_off_until = (START + timedelta(days=30, seconds=1)).isoformat()
    assert [_note(wrong) for _ in range(4)][-1] == O.NOTES_NOW_KEPT
    # A clock set BACK later: the pause then ends more than 30 days ahead of "now" and is over too.
    back = _ledger()
    back.notes_off_until = (START + timedelta(days=30)).isoformat()
    assert [_note(back, at=START - timedelta(days=90)) for _ in range(4)][-1] == O.NOTES_NOW_KEPT


def test_only_one_of_your_own_model_servers_is_ever_noted(tmp_path, clock):
    platform = _app(tmp_path / "home").state.platform
    home, pm = Path(platform.config.home), platform.providers
    for provider, model in (("openai", "gpt-x"), ("anthropic", "claude-x"), ("mock", "mock"), ("standin", "m")):
        for _ in range(8):
            assert pm.note_reply_reuse(provider, model, sent=5_000, reused=0, later=True) == ""
        assert pm.notes_state(provider, model) == (False, "")
    assert not list((home / "envelopes").glob("*.outcomes.json")), "a record was written for a model that is not yours"
    # A count the server did not report touches no file either.
    pm.note_reply_reuse("ollama", MODEL, sent=5_000, reused=None, later=True)
    assert not list((home / "envelopes").glob("*.outcomes.json"))
    # (Control: one that was reported is written there.)
    pm.note_reply_reuse("ollama", MODEL, sent=5_000, reused=0, later=True)
    assert len(list((home / "envelopes").glob("*.outcomes.json"))) == 1


def test_a_damaged_record_reads_as_the_default_and_the_other_records_are_untouched():
    bad = O.OutcomeLedger.from_dict({
        "version": 2, "model_id": MODEL, "provider": "ollama", "notes_kept": "yes", "notes_since": 7,
        "notes_miss_run": -3, "notes_tried": "many", "notes_hits": True, "notes_off_until": "soon",
    })
    assert (bad.notes_kept, bad.notes_since, bad.notes_miss_run, bad.notes_tried, bad.notes_hits,
            bad.notes_off_until) == (False, "", 0, 0, 0, "")
    good = _kept_ledger()
    _note(good, reused=5_000)
    again = O.OutcomeLedger.from_dict(good.to_dict())
    assert (again.notes_kept, again.notes_since, again.notes_tried, again.notes_hits) == (
        True, START.isoformat(), 1, 1)
    # Release 9's own record is what it was: five unusable replies running guide
    # the model, ten usable ones bring it back, and a round trip keeps both.
    for _ in range(O.STUMBLE_RUN - 1):
        assert good.record_reply_form("native", False) == ""
    assert good.record_reply_form("native", False) == O.MOVED_TO_GUIDED
    back = O.OutcomeLedger.from_dict(good.to_dict())
    assert (back.guided, back.guided_rung, back.notes_kept, back.version) == (True, "native", True, 2)
    for _ in range(O.RECOVER_RUN - 1):
        assert back.record_reply_form("strict_json", True) == ""
    assert back.record_reply_form("strict_json", True) == O.MOVED_BACK and back.notes_kept
    # A new measurement starts both over.
    assert back.ensure_stamp("gen9:measured:later") is True
    assert (back.guided, back.notes_kept, back.notes_since, back.notes_off_until) == (False, False, "", "")


def test_the_standing_text_is_held_with_the_blocks_under_the_same_bounds():
    store = chat_notes.NotesStore()
    store.put("t", SERVER, {0: ("d", "block")}, standing=("LIVE", "LAST"), tools=["read_file", "list_files"], tip=4)
    held = store.get("t")
    assert (held.standing, held.tools, held.tip) == (("LIVE", "LAST"), ("read_file", "list_files"), 4)
    assert store.chars("t") == len("block") + len("LIVE") + len("LAST")
    # Nothing given: nothing held (a chat with no standing text continues on none).
    store.put("t", SERVER, {0: ("d", "block")})
    assert (store.get("t").standing, store.get("t").tools, store.get("t").tip) == (("", ""), (), -1)
    # One too long to hold is not held (it is worked out afresh every reply)...
    long = "s" * (chat_notes.MAX_BLOCK_CHARS // 2 + 1)
    store.put("t", SERVER, {0: ("d", "block")}, standing=(long, long), tools=["x"], tip=0)
    assert store.get("t").standing == ("", "") and store.chars("t") == len("block")
    # ...and what is held counts toward the chat's ceiling: nineteen blocks and
    # the text fit exactly; with twenty the chat is past it (and is closed, below).
    big, text = "b" * chat_notes.MAX_BLOCK_CHARS, "s" * (chat_notes.MAX_BLOCK_CHARS // 2)
    store.put("t", SERVER, {i: ("d", big) for i in range(0, 38, 2)}, standing=(text, text), tools=[], tip=36)
    assert store.get("t").standing == (text, text) and len(store.get("t").blocks) == 19
    assert store.chars("t") == chat_notes.MAX_CHAT_CHARS and not store.is_full("t")
    store.put("t", SERVER, {i: ("d", big) for i in range(0, 40, 2)}, standing=(text, text), tools=[], tip=38)
    assert store.is_full("t") and store.chars("t") == 0
    # It goes with the chat.
    store.forget("t")
    assert store.get("t") is None


def test_the_standing_text_comes_in_two_parts_and_only_the_live_one_is_ever_the_old_one():
    from iron_jarvis.daemon.chat_prefix import StableTurn

    tail = (P.standing("\n\n# What I can remember\n4 notes") + P.found("\n\n# From memory\na note")
            + P.standing_last("\n\n# Tools\nUse them."))
    assert P.standing_parts(tail) == ("\n\n# What I can remember\n4 notes", "\n\n# Tools\nUse them.")
    assert P.standing_text(tail) == "".join(P.standing_parts(tail))
    tools = [{"name": "read_file"}, {"name": "list_files"}]
    names = ("read_file", "list_files")

    def turn(prior, held=(4,)):
        t = StableTurn(active=True, thread="t")
        t._prior, t._held = prior, {place: "block" for place in held}
        return t

    old = "\n\n# What I can remember\n3 notes"
    last = "\n\n# Tools\nUse them."
    prior = chat_notes.ChatNotes(SERVER, {4: ("d", "block")}, (old, last), names, 4)
    # A chat that continues: the live part it was last sent, exactly.
    t = turn(prior)
    assert t._standing_for(tail, tools) == old + last and t._standing == (old, last) and t._tools == names
    fresh = "".join(P.standing_parts(tail))
    # Nothing held for this server; the last newest message is not sent again with its block;
    # another tool list; another text after the tools (a changed setting): all fresh.
    assert turn(None)._standing_for(tail, tools) == fresh
    assert turn(prior, held=(0, 2))._standing_for(tail, tools) == fresh
    assert turn(prior)._standing_for(tail, [*tools, {"name": "recall"}]) == fresh
    assert turn(prior)._standing_for(tail, list(reversed(tools))) == fresh
    changed = chat_notes.ChatNotes(SERVER, {4: ("d", "block")}, (old, last + " Ask first."), names, 4)
    assert turn(changed)._standing_for(tail, tools) == fresh
    unknown = chat_notes.ChatNotes(SERVER, {4: ("d", "block")}, (old, last), names, -1)
    assert turn(unknown)._standing_for(tail, tools) == fresh


# --------------------------------------------------------------------------- #
# what is held: memory only, bounded
# --------------------------------------------------------------------------- #
def test_the_store_holds_sixty_four_chats_and_a_bounded_size_for_each():
    store = chat_notes.NotesStore()
    for i in range(chat_notes.MAX_CHATS + 6):
        store.put(f"t{i}", SERVER, {0: ("d", "block")})
    assert len(store) == chat_notes.MAX_CHATS
    assert store.get("t0") is None and store.get("t5") is None and store.get("t6") is not None
    # Using a chat keeps it: the one used longest ago goes first.
    store.get("t7")
    store.put("new", SERVER, {})
    assert store.get("t6") is not None and store.get("t8") is None and store.get("t7") is not None
    # One chat: a block over the block ceiling is never held.
    big = "b" * chat_notes.MAX_BLOCK_CHARS
    store.put("big", SERVER, {i: ("d", big) for i in range(0, 40, 2)} | {99: ("d", big + "!")})
    held = store.get("big")
    assert 99 not in held.blocks and len(held.blocks) == 20
    assert store.chars("big") == chat_notes.MAX_CHAT_CHARS and not held.full and not store.is_full("big")
    # A chat that would PASS its ceiling is closed: everything held for it goes
    # (trimming the oldest block instead would change an earlier message on
    # every reply), and nothing more is held for it.
    store.put("big", SERVER, {i: ("d", big) for i in range(0, 42, 2)}, standing=("L", "T"), tools=["x"], tip=40)
    closed = store.get("big")
    assert store.is_full("big") and closed.full and closed.blocks == {} and closed.standing == ("", "")
    assert (closed.tools, closed.tip, store.chars("big")) == ((), -1, 0)
    # A reply's own bookkeeping leaves it closed; deleting the chat forgets it whole.
    store.forget("big", closed_too=False)
    assert store.is_full("big")
    store.forget("t7", closed_too=False)
    assert store.get("t7") is None, "an open chat is forgotten either way"
    # Nothing is held for no chat or no server.
    store.put("", SERVER, {0: ("d", "x")})
    store.put("t", ("", MODEL, "http://x"), {0: ("d", "x")})
    store.put("t", None, {0: ("d", "x")})
    assert store.get("") is None and store.get("t") is None
    store.forget("big")
    assert store.get("big") is None
    store.clear()
    assert len(store) == 0


def test_a_chats_blocks_are_for_one_server_by_provider_model_and_address():
    store = chat_notes.NotesStore()
    store.put("t", SERVER, {0: ("d", "block")})
    held = store.get("t")
    assert held.is_for(SERVER) and held.is_for(list(SERVER))
    for other in (("ollama", "other:7b", SERVER[2]), ("custom", MODEL, SERVER[2]),
                  ("ollama", MODEL, "http://10.0.0.7:11434/v1"), ("ollama", MODEL, ""), ("", "", ""), None, ()):
        assert not held.is_for(other), other
    # A copy is handed out: changing it changes nothing that is held.
    held.blocks.clear()
    assert store.get("t").blocks == {0: ("d", "block")}


def test_a_server_is_named_by_its_provider_its_model_and_the_address_it_is_at(tmp_path):
    class _At(LLMAdapter):
        def __init__(self, provider, model, endpoint=""):
            self.provider, self.model = provider, model
            if endpoint:
                self._endpoint = endpoint

        async def complete(self, **kw):  # pragma: no cover - never called
            raise AssertionError

    pm = _app(tmp_path / "home").state.platform.providers
    here = server_of(_At("ollama", MODEL), pm)
    assert here[:2] == ("ollama", MODEL) and here[2].startswith("http://127.0.0.1:9")
    # Its own address wins; the manager's configured one is the fallback; a wrapped adapter answers for its inner one.
    assert server_of(_At("ollama", MODEL, "http://10.0.0.7:11434/v1/chat/completions"), pm)[2] == \
        "http://10.0.0.7:11434/v1/chat/completions"
    from iron_jarvis.providers.adapters.prompted_tools import PromptedToolsAdapter

    assert server_of(PromptedToolsAdapter(_At("ollama", MODEL)), pm) == here
    pm.configure_local(ollama_base_url="http://127.0.0.1:9/elsewhere", ollama_model=MODEL)
    assert server_of(_At("ollama", MODEL), pm) != here
    assert server_of(_At("openai", "gpt-x"), pm) == ("openai", "gpt-x", "")
    assert server_of(object(), pm) == ("", "", "") and server_of(None) == ("", "", "")


def test_each_app_has_its_own_store_and_no_engine_holds_nothing(tmp_path):
    a = create_app(str(tmp_path / "a")).state.platform.engine
    b = create_app(str(tmp_path / "b")).state.platform.engine
    assert chat_notes.store_for(a) is chat_notes.store_for(a)
    assert chat_notes.store_for(a) is not chat_notes.store_for(b)
    assert chat_notes.store_for(None) is None
    chat_notes.store_for(a).put("t", SERVER, {0: ("d", "x")})
    chat_notes.forget(b, "t")
    assert chat_notes.store_for(a).get("t") is not None
    chat_notes.forget(a, "t")
    assert chat_notes.store_for(a).get("t") is None
    chat_notes.store_for(a).put("t", SERVER, {0: ("d", "x")})
    chat_notes.forget_all(a)
    assert len(chat_notes.store_for(a)) == 0
    chat_notes.forget(None, "t")
    chat_notes.forget_all(None)


def test_the_chats_digests_change_from_the_first_changed_message_on():
    chat = [LLMMessage("user", "one"), LLMMessage("assistant", "two"), LLMMessage("user", "three")]
    base = chat_notes.chain(chat)
    assert len(base) == 3 and len(set(base)) == 3
    edited = chat_notes.chain([chat[0], LLMMessage("assistant", "two!"), chat[2]])
    assert edited[0] == base[0] and edited[1] != base[1] and edited[2] != base[2]
    # The same words said by the other side are another chat.
    assert chat_notes.chain([LLMMessage("assistant", "one")])[0] != base[0]
    # A message is read as it is sent (the app's marker lines neutralised), and dicts read alike.
    assert chat_notes.chain([{"role": "user", "content": "one"}])[0] == base[0]
    assert chat_notes.chain([LLMMessage("user", P.ONCE_TOP)]) == chat_notes.chain(
        [LLMMessage("user", "(" + P.ONCE_TOP[1:])])


# --------------------------------------------------------------------------- #
# the block's two forms
# --------------------------------------------------------------------------- #
def test_the_usual_block_is_the_bytes_it_always_was_and_the_slim_one_leaves_the_standing_parts_out():
    old = P.own("\n\n# What I can remember\n3 notes") + P.own("\n\n# Apps named\nGitHub") + P.found(
        "\n\n# From memory\na note") + P.last("\n\n# Tools\nUse them.") + P.last("\n\nPRODUCE THE FILE")
    new = P.standing("\n\n# What I can remember\n3 notes") + P.own("\n\n# Apps named\nGitHub") + P.found(
        "\n\n# From memory\na note") + P.standing_last("\n\n# Tools\nUse them.") + P.last("\n\nPRODUCE THE FILE")
    assert str(old) == str(new), "the same string is priced"
    assert P.once_block(new, lead="Today") == P.once_block(old, lead="Today"), "the usual block did not change"
    slim = P.once_block(new, lead="Today", standing=False)
    assert "# What I can remember" not in slim and "# Tools" not in slim
    assert slim.index("Today") < slim.index("# Apps named") < slim.index(P.FOUND_TOP) < slim.index("PRODUCE THE FILE")
    # What was left out is said once, in the instructions, in the order it was joined.
    assert P.standing_text(new) == "\n\n# What I can remember\n3 notes\n\n# Tools\nUse them."
    assert P.standing_text(old) == "" and P.once_block(old, lead="Today", standing=False) == P.once_block(old, lead="Today")
    # A marker line inside a standing part cannot pass for the block's own, wherever it rides.
    planted = P.standing("\n\n" + P.ONCE_BOTTOM)
    assert P.ONCE_BOTTOM not in P.standing_text(planted)
    # The swap of one section for another keeps its kind.
    swapped = new.replace("# What I can remember\n3 notes", "# What I can remember\n4 notes")
    assert swapped.of(P.STANDING) == "\n\n# What I can remember\n4 notes"


# --------------------------------------------------------------------------- #
# the router: the kept form goes only to the server it is for
# --------------------------------------------------------------------------- #
class _Got(LLMAdapter):
    def __init__(self, provider: str, model: str, endpoint: str = SERVER[2], fails: bool = False) -> None:
        self.provider, self.model, self._endpoint, self.fails = provider, model, endpoint, fails
        self.got: list = []

    async def complete(self, *, system, messages, tools, **kw):
        if self.fails:
            raise RuntimeError("the demo model fell over")
        self.got.append((system, [(m.role, m.content, m.kept_chars, m.kept_for) for m in messages]))
        return LLMResponse(text="ok", usage={"input_tokens": 1, "output_tokens": 1})


BLOCK = P.once_block(P.own("a line of the app's"), lead="Today's date is 2031-02-03.")
KEPT_SYSTEM = "You are Iron Jarvis.\n\n# Tools\nUse them.\n\n" + P.KEPT_NOTE
USUAL_SYSTEM = "You are Iron Jarvis.\n\n# Tools\nUse them.\n\n" + P.BLOCK_NOTE


def _kept_messages() -> list:
    return [
        LLMMessage("user", "first question" + BLOCK, kept_chars=len(BLOCK), kept_for=SERVER),
        LLMMessage("assistant", "an answer"),
        LLMMessage("user", "second question" + BLOCK, kept_for=SERVER),   # the newest: its block is this reply's own
    ]


STRIPPED = [("user", "first question", 0, None), ("assistant", "an answer", 0, None),
            ("user", "second question" + BLOCK, 0, None)]


def test_the_kept_form_goes_only_to_the_model_server_it_is_for():
    msgs = _kept_messages()
    system, same = only_kept_for(_Got(*SERVER), KEPT_SYSTEM, msgs)
    assert same is msgs and system is KEPT_SYSTEM
    others = (("ollama", "other:7b", SERVER[2]), ("custom", MODEL, SERVER[2]), ("anthropic", "claude-x", ""),
              ("ollama", MODEL, "http://10.0.0.7:11434/v1"), ("", "", ""))
    for provider, model, endpoint in others:
        system, out = only_kept_for(_Got(provider, model, endpoint), KEPT_SYSTEM, msgs)
        assert [(m.role, m.content, m.kept_chars, m.kept_for) for m in out] == STRIPPED, (provider, model, endpoint)
        # ...and no word of the kept form: the sentence every other request has.
        assert system == USUAL_SYSTEM and P.KEPT_NOTE not in system
    # The caller's own messages are never changed (the lane keeps sending them to the server they are for).
    assert msgs[0].content == "first question" + BLOCK and msgs[0].kept_for == SERVER
    # A request in the usual form is handed back as it is, whoever the adapter is.
    plain = [LLMMessage("user", "hello" + BLOCK)]
    assert only_kept_for(_Got("anthropic", "claude-x", ""), USUAL_SYSTEM, plain) == (USUAL_SYSTEM, plain)
    assert only_kept_for(_Got("anthropic", "claude-x", ""), USUAL_SYSTEM, plain)[1] is plain
    # The first reply of a kept chat has no earlier block, and its sentence still follows the adapter.
    first = [LLMMessage("user", "hello" + BLOCK, kept_for=SERVER)]
    system, out = only_kept_for(_Got("openai", "gpt-x", ""), KEPT_SYSTEM, first)
    assert system == USUAL_SYSTEM and out[0].content == "hello" + BLOCK and out[0].kept_for is None


@pytest.mark.parametrize("stream", (False, True))
def test_the_router_strips_the_kept_form_at_the_call_to_any_other_adapter(tmp_path, stream):
    """Through the router's own call sites (a failover or a reroute hands the
    same instructions and messages to another adapter there)."""
    router = create_app(str(tmp_path / "home")).state.platform.router
    msgs = _kept_messages()

    async def call(adapter):
        if not stream:
            await router._timed_complete(adapter, system=KEPT_SYSTEM, messages=msgs, tools=[])
            return
        for retry in (False, True):
            async for _frame in router._stream_one(
                adapter, system=KEPT_SYSTEM, messages=msgs, tools=[], deadline=router._clock() + 30, retry=retry,
            ):
                pass

    mine, other = _Got(*SERVER), _Got("openai", "gpt-x", "")
    asyncio.run(call(mine))
    asyncio.run(call(other))
    assert len(mine.got) == len(other.got) == (2 if stream else 1)
    assert all(system == KEPT_SYSTEM and sent[0][1] == msgs[0].content for system, sent in mine.got)
    assert all(system == USUAL_SYSTEM and sent == STRIPPED for system, sent in other.got)


@pytest.mark.parametrize("stream", (False, True))
def test_the_demo_fallback_gets_the_usual_form_too(tmp_path, stream):
    """The one place the router answers from the demo model after a demo
    model failed (the offline path). It hands the request over there as well,
    so it is cut the same way."""
    platform = create_app(str(tmp_path / "home")).state.platform
    broken, demo = _Got("mock", "broken", "", fails=True), _Got("mock", "mock", "")
    platform.providers.register("mock", lambda model=None: broken if model == "broken" else demo)
    router, msgs = platform.router, _kept_messages()

    async def call():
        kw = dict(provider="mock", model="broken", system=KEPT_SYSTEM, messages=msgs, tools=[])
        if not stream:
            return await router.complete(**kw)
        async for _frame in router.stream(**kw):
            pass

    asyncio.run(call())
    assert demo.got == [(USUAL_SYSTEM, STRIPPED)], "the demo fallback was handed the kept form"


# --------------------------------------------------------------------------- #
# reviewable: the model's page, its card's line, chat's answer
# --------------------------------------------------------------------------- #
def test_the_models_page_says_whether_its_chats_are_sent_that_way(tmp_path, clock):
    app = _app(tmp_path / "home")
    client = TestClient(app)
    before = client.get(f"/envelope/ollama/{MODEL}").json()
    assert before["keeps_notes"] is False
    switch_on(app.state.platform)
    after = client.get(f"/envelope/ollama/{MODEL}").json()
    assert after["keeps_notes"] is True
    assert after["trusted"] is False and after["guided"] is False
    # Off again: the page says so.
    clock[0] = START + timedelta(days=2)
    for _ in range(12):
        app.state.platform.providers.note_reply_reuse("ollama", MODEL, sent=5_000, reused=0, later=True)
    off = client.get(f"/envelope/ollama/{MODEL}").json()
    assert off["keeps_notes"] is False
    # Nothing the page does not show is sent: since when is in the model's own record only.
    assert all("since" not in key for answer in (before, after, off) for key in answer)
    assert app.state.platform.providers.notes_state("ollama", MODEL)[1] == clock[0].isoformat()
    # A cloud model's page has nothing of the kind to say.
    assert "keeps_notes" not in client.get("/envelope/openai/gpt-x").json()


def test_the_line_is_said_last_only_while_it_is_so_and_is_true_wherever_it_shows():
    measured = CapabilityProfile(
        model_id=MODEL, provider="ollama", source="probed", probed_at="2026-11-27T03:00:00+00:00",
        tool_protocols={"native": 1.0, "strict_json": 1.0}, probe_generation=CURRENT_PROBE_GENERATION,
        holds_chars=36000, holds_more=0, words_per_second=24.6,
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json", "holds_chars", "holds_more",
                         "words_per_second"],
    )
    usual = ["Uses tools well.", "Holds about 12 pages at once.", "Writes about 25 words a second."]
    assert plain_lines(measured) == usual and plain_lines(measured, False, False) == usual
    assert plain_lines(measured, keeps_notes=True) == [*usual, KEEPS_NOTES_LINE]
    assert plain_lines(measured, True, True) == [GUIDED_CARD_LINE, *usual[1:], KEEPS_NOTES_LINE]
    # No profile, no line: the card draws nothing for a model it has no profile of, and the two agree.
    assert plain_lines(None, keeps_notes=True) == [] and plain_lines(None, True, True) == [GUIDED_CARD_LINE]
    assert KEEPS_NOTES_LINE == (
        "Where it can, Iron Jarvis sends this model server a chat's earlier messages exactly as it "
        "sent them before, so the server can reuse them. Long chats on it get full sooner."
    )
    # It claims nothing about EVERY chat (Auto, a pane and a chat with a file never go that way),
    # it does not use the word that means memory notes, and it says the price.
    low = KEEPS_NOTES_LINE.lower()
    assert "where it can" in low and "each chat" not in low and "every chat" not in low
    assert not re.search(r"\bnotes?\b", low) and "get full sooner" in low
    # The card's own copy of the line is this one, word for word (a string in pieces there).
    card = (Path(__file__).resolve().parents[1] / "dashboard" / "components" / "connections" / "EnvelopeCard.tsx")
    source = card.read_text(encoding="utf-8").replace("\r\n", "\n")
    pieces = re.search(r"export const KEEPS_NOTES_LINE =\s*((?:\"[^\"\n]*\"\s*\+?\s*)+);", source)
    assert pieces and "".join(re.findall(r"\"([^\"\n]*)\"", pieces.group(1))) == KEEPS_NOTES_LINE
    vocabulary = (Path(__file__).resolve().parents[1] / "VOCABULARY.md").read_text(encoding="utf-8")
    assert f"**{KEEPS_NOTES_LINE}**" in vocabulary


def test_what_is_this_model_good_at_says_it_too(tmp_path, clock):
    app = _app(tmp_path / "home")
    platform = app.state.platform
    tool = RM.ModelReportTool(platform)
    out = asyncio.run(tool.execute({"model": MODEL}, None))
    assert out.ok and KEEPS_NOTES_LINE not in out.output
    switch_on(platform)
    # A model there is no profile of: chat says what the card says for it, which is nothing of this.
    out = asyncio.run(tool.execute({"model": MODEL}, None))
    assert out.ok and KEEPS_NOTES_LINE not in out.output
    assert f"{MODEL}: not measured yet; {RM.PRESS_MEASURE}" in out.output
    save_profile(platform.config.home, CapabilityProfile(
        model_id=MODEL, provider="ollama", source="probed", probed_at="2026-11-27T03:00:00+00:00",
        tool_protocols={"native": 1.0, "strict_json": 1.0}, probe_generation=CURRENT_PROBE_GENERATION,
        holds_chars=36000, holds_more=0, measured_fields=["tool_protocols.native", "tool_protocols.strict_json",
                                                         "holds_chars", "holds_more"],
    ))
    # (A new measurement starts the judging over: four more misses bring it back.)
    switch_on(platform)
    out = asyncio.run(tool.execute({"model": MODEL}, None))
    assert f"{MODEL}: Uses tools well. Holds about 12 pages at once. {KEEPS_NOTES_LINE}" in out.output
    # The tool's own definition did not change: every other model's request is the bytes it was.
    assert "earlier messages" not in tool.description and "reuse" not in tool.description
