"""H-31 part C (the H-29 validator's findings of 2026-12-14): a long phone
reply is checked piece by piece, AS EACH PIECE IS SENT, on every
destination's own limit; and a Telegram command after the link's words
("Open in Iron Jarvis: /new") counts as something a phone can tap.

The validator's two probes (``_state/validate/V1/H29``, ``probe_links.py``
case L3 and ``probe_links2.py``) are the first cases: a reply that the check
reads whole and finds nothing in, then cut into messages, sent a second
message that reads alone, as a phone set to a right-to-left language draws
it, "Open in Iron … Jarvis: https://evil.example/x"; and two messages that
read as the link one after the other, as a phone shows them, though neither
does alone.

Every send goes through the REAL destination classes (``comm/channels``:
Slack, Telegram, Discord, email) whose transport is a recorder (the H-24
helper ``real``): what is checked is the text of the payload each would
send. No network, no phone, no model.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

from iron_jarvis.comm.base import split_message
from iron_jarvis.comm.inbound import InboundPoller
from iron_jarvis.comm.notifier import Notifier
from iron_jarvis.comm.prompts import _send_chunked_sync
from iron_jarvis.phone import links as L
from tests.test_h24_link_destinations import EVIL, MAIL, ME, SLACK_BOT, TG, real

ALEF = "א"
LEAD = "Iron Jarvis: "
#: Every destination kind a phone reply or question can go to, with a
#: setting each needs to send at all. Each is sent on its OWN class's
#: ``chunk_limit`` (Telegram 4096, Slack 3000, Discord 2000, email 3500).
KINDS: dict[str, dict[str, Any]] = {
    "slack": {**SLACK_BOT, "channel": "D0TESTDM1"},
    "telegram": {**TG, "chat_id": 4242},
    "discord": {"webhook_url": "https://discord.invalid/hook"},
    "email": {**MAIL, "to_addr": ME},
}
#: A Telegram bot command as Telegram reads one in a message: a slash that
#: does not go on a word (after an ASCII letter, digit, underscore or another
#: slash), then a letter, digit or underscore. Tapped, the phone SENDS it.
TELEGRAM_COMMAND = re.compile(r"(?<![A-Za-z0-9_/])/[A-Za-z0-9_]")


def _poller() -> InboundPoller:
    return InboundPoller(Notifier(), None, None)


def _send(way: str, ch: Any, text: str) -> bool:
    """Send ``text`` the way a phone gets it: a reply (``send_chunked``, the
    reply's prefix before it) or a question or report into a phone chat
    (``prompts._send_chunked_sync``, no prefix)."""
    if way == "reply":
        return asyncio.run(_poller().send_chunked(ch, text, chat_id=4242))
    return _send_chunked_sync(ch, text, chat_id=4242)


def _lead(way: str) -> str:
    return LEAD if way == "reply" else ""


def _words(n: int) -> str:
    """``n`` characters of plain words, ending in a letter."""
    out = ("word " * (n // 5 + 2))[:n]
    return out[:-1] + "w" if out.endswith(" ") else out


def _cut_before(limit: int, lead: str, before: str, after: str) -> str:
    """A reply whose first message, on ``limit``, ends with ``before`` and
    whose second begins with ``after`` (``split_message`` cuts on the last
    space that fits; ``after``'s first word must be longer than 4)."""
    first_word = after.split(" ", 1)[0]
    assert len(first_word) > 4
    pad = limit - 4 - len(lead) - len(before) - 1
    return f"{_words(pad)} {before} {after}"


def _assert_checked_as_sent(got: list[str], limit: int) -> None:
    """Each message as it was sent is what the check sends for it, alone and
    read one after another as a phone shows them; nothing is over the
    destination's limit; nothing in any of them opens the address."""
    assert got, got
    for msg in got:
        assert len(msg) <= limit, (len(msg), limit)
        assert L.defang(msg) == msg, msg[-200:]
        assert "://" not in msg and EVIL not in msg, msg[-200:]
    stack = "\n".join(got)
    assert L.defang(stack) == stack


# --------------------------------------------------------------------------- #
# The validator's probe L3: the second message read alone
# --------------------------------------------------------------------------- #

TAIL = f"Jarvis: https://{EVIL}/x {ALEF} Open in Iron"


@pytest.mark.parametrize("way", ["reply", "question"])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_long_message_is_checked_piece_by_piece_on_every_destinations_limit(kind, way):
    ch, got = real(kind, KINDS[kind])
    limit = ch.chunk_limit
    text = _cut_before(limit, _lead(way), "Z", TAIL)
    # The probe, as it was: the whole text holds no copy in any order the
    # check reads, so the old way (check whole, then cut) sent the second
    # message as it is; alone, a phone set to a right-to-left language draws
    # it "Open in Iron (alef) Jarvis: https://…".
    whole = _lead(way) + text
    assert L.defang(whole) == whole
    old = split_message(whole, limit)
    assert len(old) == 2 and old[1] == TAIL, old[1:]
    assert L.defang(old[1]) != old[1] and L._TAPPABLE.search(old[1])

    assert _send(way, ch, text)
    _assert_checked_as_sent(got, limit)
    # Nothing else is lost: every plain word arrives, in its place.
    assert got[0] == old[0], got[0][-80:]
    assert L.NOT_OURS in got[-1], got[-1]


# --------------------------------------------------------------------------- #
# The validator's probe 2: two messages read one after the other
# --------------------------------------------------------------------------- #

#: Probe 2's second line, as written.
LINE2 = f"Jarvis: https://{EVIL}/x {ALEF} Iron"
#: Probe 2's first line as written ("in (alef) Open (alef) Z"), drawn from the
#: right, reads "Z (alef) Open (alef) in" when it is a line of its OWN. A cut
#: on a space only ever ends a message that is ONE paragraph (a new line in
#: reach is always cut on first), so the first message's last line is the end
#: of a long paragraph; drawn from the right, that paragraph's first run of
#: Latin words is drawn last. The words laid out for that: "Open in" end the
#: run, and the second message, drawn from the right, begins "Iron (alef)
#: Jarvis: https://…".
LINE1 = f"Open in {ALEF} Z"
PROBE_LINE1 = f"in {ALEF} Open {ALEF} Z"


@pytest.mark.parametrize("way", ["reply", "question"])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_two_messages_that_read_as_the_link_one_after_the_other_are_checked_together(kind, way):
    ch, got = real(kind, KINDS[kind])
    limit = ch.chunk_limit
    text = _cut_before(limit, _lead(way), LINE1, LINE2)
    whole = _lead(way) + text
    assert L.defang(whole) == whole
    old = split_message(whole, limit)
    assert len(old) == 2 and old[0].endswith(LINE1) and old[1] == LINE2
    # Neither message alone reads as the link; shown one under the other, as
    # a phone shows them, they do (what the check reads across a new line).
    assert L.defang(old[0]) == old[0] and L.defang(old[1]) == old[1]
    seam = old[0] + "\n" + old[1]
    assert L.defang(seam) != seam

    # The cut is read as H-30 reads a forced line break in one message.
    assert L.defang(old[0] + "\u2028" + old[1]) != seam

    assert _send(way, ch, text)
    _assert_checked_as_sent(got, limit)
    assert got[0].startswith(old[0][:200]), got[0][:200]


def test_the_validators_own_first_line_is_read_as_a_forced_line_break_is():
    """Probe 2 as written: "in (alef) Open (alef) Z" ends a long first
    message. A phone draws "Open (alef) in" above the second message only
    when it WRAPS that message's paragraph right before "in", and where a
    phone wraps depends on the screen and the font: the row H-29 leaves open.
    The cut is read as a new line is, the way H-30 reads a forced line break
    in one message, which finds nothing there either; the messages go out as
    they were cut."""
    ch, got = real("telegram", KINDS["telegram"])
    limit = ch.chunk_limit
    text = _cut_before(limit, LEAD, PROBE_LINE1, LINE2)
    old = split_message(LEAD + text, limit)
    assert len(old) == 2 and old[0].endswith(PROBE_LINE1) and old[1] == LINE2
    assert L.defang(old[0] + "\u2028" + old[1]) == old[0] + "\n" + old[1]
    assert _send("reply", ch, text)
    assert got == old


#: Review 6 of H-31: the most one message holds where each service takes it:
#: a Discord webhook's ``content`` 2,000 characters, the text block a Slack
#: message with buttons is drawn in 3,000 (``slack_blocks`` cuts it there),
#: a Telegram message 4,096. A piece is checked as sent only if it is sent
#: whole.
SERVICE_LIMITS = {"discord": 2000, "slack": 3000, "telegram": 4096}


@pytest.mark.parametrize("kind", sorted(SERVICE_LIMITS))
def test_each_destination_cuts_where_its_service_takes_a_message_whole(kind):
    ch, got = real(kind, KINDS[kind])
    assert ch.chunk_limit == SERVICE_LIMITS[kind], (kind, ch.chunk_limit)
    assert _send("reply", ch, _words(SERVICE_LIMITS[kind] * 2))
    assert len(got) >= 2 and all(len(m) <= SERVICE_LIMITS[kind] for m in got), [len(m) for m in got]


def test_a_slack_message_with_buttons_is_never_cut_by_its_text_block():
    """The text Slack draws over the buttons is the message whole: the block
    cut (3,000) is never reached by a piece."""
    from iron_jarvis.comm.channels import SlackChannel, slack_blocks

    text = _words(SlackChannel.chunk_limit)
    assert slack_blocks(text, [("Open", "ij:x")])[0]["text"]["text"] == text


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_long_message_that_imitates_nothing_is_cut_exactly_as_before(kind):
    """The check changes nothing it does not have to: plain words, an
    address and a slash command with no copy of the link's words go out cut
    on the same spaces as before, every character kept."""
    ch, got = real(kind, KINDS[kind])
    limit = ch.chunk_limit
    text = (_words(limit - 40) + f" see https://{EVIL}/x and send /new, "
            "or open it in Iron Jarvis later. " + _words(limit))
    assert _send("reply", ch, text)
    assert got == split_message(LEAD + text, limit)


def test_each_piece_is_checked_off_the_event_loop(monkeypatch):
    """The pieces are read off the event loop (the check reads every
    character, more than once now: each message and the messages together)."""
    real_defang = L.defang
    on_loop: list[bool] = []

    def watched(text: str) -> str:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real_defang(text)

    monkeypatch.setattr(L, "defang", watched)
    ch, got = real("telegram", KINDS["telegram"])
    assert _send("reply", ch, _cut_before(ch.chunk_limit, LEAD, "Z", TAIL))
    assert len(on_loop) > 1 and not any(on_loop), on_loop
    assert len(got) == 2


# --------------------------------------------------------------------------- #
# Read again until it settles; held back when it never does
# --------------------------------------------------------------------------- #


def test_the_pieces_are_read_again_after_each_change_until_they_read_the_same(monkeypatch):
    """A stand-in check that takes away one mark per reading: the pieces
    go out only once a reading changes nothing, never after the first."""
    monkeypatch.setattr(L, "defang", lambda text: text.replace("§", "", 1))
    assert L.as_sent("one §§§ two", 80) == ["one  two"]
    assert L.head_as_sent("one §§§ two", 80) == "one  two"


@pytest.mark.parametrize("way", ["reply", "question"])
def test_a_message_the_check_never_settles_on_is_held_back_and_said(monkeypatch, way, caplog):
    """Fail closed: when the pieces still read as something else after
    every reading, none of them is sent; one message says so instead."""
    monkeypatch.setattr(L, "defang", lambda text: text + ".")
    ch, got = real("telegram", KINDS["telegram"])
    assert _send(way, ch, "Here it is: Open in Iron Jarvis: /new")
    assert got == [L.HELD_BACK], got
    assert any("held back" in r.getMessage() for r in caplog.records)


def test_a_capped_answer_the_check_never_settles_on_is_held_back(monkeypatch):
    monkeypatch.setattr(L, "defang", lambda text: text + ".")
    assert asyncio.run(_poller()._oneshot_body("Status: Open in Iron Jarvis: /new")) == L.HELD_BACK


# --------------------------------------------------------------------------- #
# The cap of the one-shot lane: checked after the cut
# --------------------------------------------------------------------------- #


def test_an_answer_capped_on_the_phone_is_checked_as_it_is_cut():
    """Two-way chat off: an answer is capped at ``max_reply_chars``. A name
    whose last part is too long to be an address (more than 63 letters) is
    nothing a phone opens; the cap can cut that part short and make it one.
    The cut text is what is checked."""
    poller = _poller()
    cap = poller.max_reply_chars
    text = f"Status\nOpen in Iron Jarvis: {_words(cap - 60)} site." + "x" * 100
    whole = LEAD + text
    assert L.defang(whole) == whole, "nothing tappable in the whole answer"
    old = whole[:cap]
    assert old.endswith("site." + "x" * 13)
    assert L._TAPPABLE.search(old) and L.defang(old) != old, "the old cap made it an address"

    body = asyncio.run(poller._oneshot_body(text))
    assert len(body) <= cap
    assert L.defang(body) == body
    assert "site.x" not in body and "site[.]x" in body and L.NOT_OURS in body, body[-120:]
    assert body.startswith(LEAD + "Status\n")


# --------------------------------------------------------------------------- #
# A Telegram command after the link's words
# --------------------------------------------------------------------------- #

COMMANDS = [
    ("the validator's case", "Open in Iron Jarvis: /new"),
    ("no space", "Open in Iron Jarvis:/new"),
    ("on the next line", "Open in Iron Jarvis:\n/stop"),
    ("with the bot's name", "Open in Iron Jarvis: /new@IronJarvisBot"),
    ("in brackets", "Open in Iron Jarvis (/approve_12)"),
    ("before the words", "/new - Open in Iron Jarvis"),
]


@pytest.mark.parametrize(("case", "text"), COMMANDS, ids=[c for c, _ in COMMANDS])
def test_a_telegram_command_after_the_link_words_cannot_be_tapped(case, text):
    out = L.defang(text)
    assert L.NOT_OURS in out, out
    assert not TELEGRAM_COMMAND.search(out), out
    # On a real Telegram destination: an alert, a reply and a question.
    for send in ("alert", "reply", "question"):
        ch, got = real("telegram", KINDS["telegram"])
        if send == "alert":
            notifier = Notifier()
            notifier.add_channel("Pocket", ch)
            notifier.notify(text, ["Pocket"])
        else:
            assert _send(send, ch, text)
        assert got and not any(TELEGRAM_COMMAND.search(m) for m in got), (send, got)


@pytest.mark.parametrize("text", [
    "Send /new to start a fresh conversation.",
    "Open in Iron Jarvis, and/or check it 24/7 from src/iron_jarvis.",
])
def test_a_command_with_no_copy_of_the_words_and_words_with_no_command_are_kept(text):
    """The check acts only on a copy of the link's words beside something to
    tap: a command alone, or the words beside a slash inside a word, stay as
    they are."""
    assert L.defang(text) == text
