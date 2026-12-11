"""10-c (build-out plan R4.35): one door for anything that should reach the
phone as a file (``comm/media.send_to_phone``).

* The door holds the folder rule for a run's files, the read gate and the
  protected places for a chat's file, and the caps (five files, 20 MB each),
  and says what did not go. Each file that went is one ``comm.file_sent``
  event (never a name); the bot token never reaches a log or a word.
* A Local only run sends nothing until a person says Send on the phone: the
  question names how many files, their kind and size, never a name, and its
  Send keeps no choice for the destination (D-10.3).
* The chat's ``phone_send`` is the REAL registry's tool: on the PC its card
  names the file, its size and the destination and asks every time ("Allow
  once" only), in every approval level, "Don't ask" included; a Local only
  chat's card says so, and the POST lane never arms it there. "Send the March
  report to my phone" from the desk sends the file only after the card.
* In the phone's own chat turn it sends nothing by itself and only into the
  chat that asked: another destination is refused in words, and the file
  goes to the chat that pressed Send.
"""

from __future__ import annotations

import asyncio
import logging
import os
import types
from pathlib import Path

import pytest

from iron_jarvis.comm import files_back
from iron_jarvis.comm import media
from iron_jarvis.comm.notifier import Notifier
from iron_jarvis.comm.prompts import FILE_SEND_KIND
from iron_jarvis.comm.threads import CommThreadStore
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from tests._fakes.phone_back import FakeTelegramBack, press, set_local_only, telegram_back
from tests._fakes.phone_files import BOT_TOKEN, ME, message, poller, run

pytestmark = pytest.mark.usefixtures("no_network")

#: The destination's own chat (where its alert lines go): never the chat that asked.
ALERT_CHAT = "4242"
SHEET = b"PK-sheet-" + b"x" * 2048


def _wire(platform, fake, name: str = "tg", **over):
    ch = telegram_back(fake, chat_id=ALERT_CHAT, **over)
    platform.notifier.add_channel(name, ch)
    return ch


def _events(platform, monkeypatch) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    real = platform.event_bus.publish

    async def spy(etype, payload=None, *a, **kw):
        seen.append((str(etype), dict(payload or {})))
        return await real(etype, payload, *a, **kw)

    monkeypatch.setattr(platform.event_bus, "publish", spy)
    return seen


def _open_prompts(platform):
    from sqlmodel import select

    from iron_jarvis.comm.models import PendingPromptRecord as P

    with session_scope(platform.engine) as db:
        return list(db.exec(select(P).where(P.kind == FILE_SEND_KIND, P.status == "open")).all())


def _everything_sent(fake) -> str:
    words = list(fake.texts)
    for kb in fake.keyboards:
        words.extend(b["text"] for b in kb)
    words.extend(u["name"] for u in fake.uploads)
    return "\n".join(words)


# --------------------------------------------------------------------------- #
# 1. the door
# --------------------------------------------------------------------------- #
def test_the_door_sends_a_file_and_says_so_without_the_token(platform, tmp_path, monkeypatch, caplog):
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    events = _events(platform, monkeypatch)
    sheet = tmp_path / "work" / "march.xlsx"
    sheet.parent.mkdir(parents=True)
    sheet.write_bytes(SHEET)

    with caplog.at_level(logging.DEBUG):
        out = asyncio.run(media.send_to_phone(
            platform, str(sheet), origin=media.ORIGIN_CHAT, destination="tg", said_yes=True))

    assert out.status == "sent", out
    assert [(u["method"], u["name"], u["fields"]["chat_id"]) for u in fake.uploads] == [
        ("sendDocument", "march.xlsx", ALERT_CHAT)]
    assert fake.uploads[0]["data"] == SHEET
    assert out.sent == {"tg": [str(sheet.resolve())]}
    assert out.words == "Sent 1 spreadsheet (2 KB) to Telegram."
    sent = [p for t, p in events if t == str(EventType.COMM_FILE_SENT)]
    assert sent == [{"channel": "tg", "kind": "spreadsheet", "bytes": len(SHEET)}]
    assert BOT_TOKEN not in caplog.text and "march.xlsx" not in str(sent)


def test_a_failed_upload_is_said_in_words_never_the_address(platform, tmp_path, caplog):
    fake = FakeTelegramBack([])
    fake.upload_error = RuntimeError(f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument refused")
    _wire(platform, fake)
    sheet = tmp_path / "work" / "march.xlsx"
    sheet.parent.mkdir(parents=True)
    sheet.write_bytes(SHEET)

    with caplog.at_level(logging.DEBUG):
        out = asyncio.run(media.send_to_phone(
            platform, str(sheet), origin=media.ORIGIN_CHAT, destination="tg", said_yes=True))

    assert out.status == "nothing" and out.sent == {}
    assert out.failed and out.failed[0][1] == "march.xlsx"
    assert BOT_TOKEN not in out.words and BOT_TOKEN not in str(out.failed) and BOT_TOKEN not in caplog.text


@pytest.mark.parametrize("origin", [media.ORIGIN_SCHEDULE, media.ORIGIN_RULE, media.ORIGIN_REPLAY])
def test_a_runs_file_outside_the_folders_it_worked_in_never_goes(platform, tmp_path, origin):
    """Every run's door (review 5: a recorded task's proof picture's too)."""
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work = tmp_path / "work"
    work.mkdir()
    (work / "inside.xlsx").write_bytes(SHEET)
    outside = tmp_path / "elsewhere" / "private.xlsx"
    outside.parent.mkdir()
    outside.write_bytes(SHEET)

    out = asyncio.run(media.send_to_phone(
        platform, [str(outside), str(work / "inside.xlsx")], origin=origin,
        folders=[work]))

    assert [u["name"] for u in fake.uploads] == ["inside.xlsx"]
    assert out.left == [("private.xlsx", "it is not in the folder this work was done in")]


def test_the_caps_hold_at_the_door(platform, tmp_path):
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work = tmp_path / "work"
    work.mkdir()
    names = [f"sheet{i}.xlsx" for i in range(6)]
    for n in names:
        (work / n).write_bytes(SHEET)
    big = work / "huge.xlsx"
    with big.open("wb") as f:
        f.truncate(21 * 1024 * 1024)

    out = asyncio.run(media.send_to_phone(
        platform, [str(big)] + [str(work / n) for n in names], origin=media.ORIGIN_SCHEDULE,
        folders=[work]))

    assert [u["name"] for u in fake.uploads] == names[:5]
    assert out.left == [("huge.xlsx", "it is 21 MB, and the most sent is 20 MB"),
                        ("sheet5.xlsx", "at most 5 files go back with one answer")]


def test_a_chats_file_in_a_protected_place_never_goes(platform, tmp_path):
    from iron_jarvis.core import fs_policy

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "keys.txt").write_bytes(b"not for the phone")
    # conftest puts the protected roots back after each test.
    fs_policy.register_protected_root(kept)

    out = asyncio.run(media.send_to_phone(
        platform, str(kept / "keys.txt"), origin=media.ORIGIN_CHAT, destination="tg", said_yes=True))

    assert out.status == "nothing" and fake.uploads == []
    assert out.left == [("keys.txt", "it is kept on this PC only")]


def test_with_no_destination_that_takes_files_nothing_goes_and_it_says_where_to_add_one(platform, tmp_path):
    sheet = tmp_path / "march.xlsx"
    sheet.write_bytes(SHEET)
    out = asyncio.run(media.send_to_phone(
        platform, str(sheet), origin=media.ORIGIN_CHAT, said_yes=True))
    assert out.status == "refused" and out.words == media.NO_FILE_DESTINATION


def test_the_notifier_says_why_a_destination_takes_no_file(platform, tmp_path):
    from iron_jarvis.comm.channels import DesktopChannel

    n = Notifier()
    n.add_channel("desk", DesktopChannel({}))
    fake = FakeTelegramBack([])
    fake.upload_error = RuntimeError(f"bot{BOT_TOKEN} said no")
    n.add_channel("tg", telegram_back(fake, chat_id=ALERT_CHAT))
    sheet = tmp_path / "a.xlsx"
    sheet.write_bytes(SHEET)

    out = n.notify_file([str(sheet)], ["desk", "gone", "tg"])

    assert out["desk"] == [{"ok": False, "detail": "this destination can't take files"}]
    assert out["gone"] == [{"ok": False, "detail": "that destination is not set up"}]
    assert out["tg"][0]["ok"] is False and BOT_TOKEN not in str(out)


class _RaisingDestination:
    """A destination whose upload RAISES with the address in its words (the
    Telegram address holds the bot token)."""

    display_name = "Telegram"
    supports_files = True

    def send_files(self, paths, *, chat_id=None, caption=""):
        raise RuntimeError(f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument said no")


def test_an_upload_that_raises_is_said_in_plain_words_never_its_words_or_its_class(platform, tmp_path, caplog):
    n = Notifier()
    n.add_channel("tg", _RaisingDestination())
    sheet = tmp_path / "a.xlsx"
    sheet.write_bytes(SHEET)

    with caplog.at_level(logging.DEBUG):
        out = n.notify_file([str(sheet)], ["tg"])
    assert out == {"tg": [{"ok": False, "detail": "the upload did not go through"}]}
    # 10-c review: the exception's class is logged, never shown.
    assert "RuntimeError" in caplog.text

    platform.notifier.add_channel("raising", _RaisingDestination())
    with caplog.at_level(logging.DEBUG):
        sent = asyncio.run(media.send_to_phone(
            platform, str(sheet), origin=media.ORIGIN_CHAT, destination=["raising"], said_yes=True))
    assert sent.status == "nothing" and sent.failed == [("Telegram", "a.xlsx", "the upload did not go through")]
    assert BOT_TOKEN not in sent.words and BOT_TOKEN not in caplog.text
    assert "RuntimeError" not in sent.words and "Error" not in str(sent.failed)


def test_every_file_to_the_phone_goes_through_the_one_door():
    """10-c review: the ONLY call of a destination's ``send_files`` outside
    the destinations themselves is ``Notifier.notify_file``, and its ONLY
    caller is ``comm/media.send_to_phone``: a phone reply's files and a Send
    pressed on the phone (``comm/inbound._send_files_now``) go through it too."""
    import re

    src = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"
    calls: list[tuple[str, str, str]] = []
    for path in sorted(src.rglob("*.py")):
        # CRLF on CI's Windows checkout: normalized at the reader.
        text = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        rel = path.relative_to(src).as_posix()
        # A call, or a method handed to a worker (``to_thread(ch.send_files, ...)``);
        # never the switch of the same name (``rule.send_files is True``).
        for m in re.finditer(r"(\w+)\.(send_files?|notify_file)\s*[(,]", text):
            calls.append((rel, m.group(1), m.group(2)))
    sends = sorted({(rel, who) for rel, who, what in calls if what != "notify_file"})
    # A destination's own loop (base: send_files calls send_file; email:
    # send_file calls send_files) and the notifier's one fan-out.
    assert sends == [("comm/base.py", "self"), ("comm/channels.py", "self"), ("comm/notifier.py", "channel")], sends
    assert sum(1 for rel, _w, what in calls if rel == "comm/notifier.py" and what != "notify_file") == 1
    assert sorted({rel for rel, _w, what in calls if what == "notify_file"}) == ["comm/media.py"]
    # And the phone poller's own files go through the door.
    inbound = (src / "comm" / "inbound.py").read_bytes().decode("utf-8").replace("\r\n", "\n")
    assert "_media.send_to_phone(" in inbound and "origin=_media.ORIGIN_REPLY" in inbound


def test_one_question_per_person_two_askers_at_once_leave_one(platform, tmp_path):
    """10-c review: an older question is closed and the new one kept in ONE
    step under one lock, so a schedule's thread and the phone poller asking
    the same person at once never leave two open questions."""
    import threading

    from iron_jarvis.comm import prompts as P
    from iron_jarvis.comm.prompts import PendingPromptStore

    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    a.write_bytes(SHEET)
    b.write_bytes(SHEET)
    first, second = PendingPromptStore(platform.engine), PendingPromptStore(platform.engine)
    second_done: list = []

    def ask(store, path):
        return files_back.ask_merged(store, "tg", str(ME), "", [str(path)], [], local_only=True, once=True,
                                     of="schedule", words=lambda fs, _lo, _on, _st, _of: f"Send {len(fs)}?")

    def words_while_the_other_asks(fs, _lo, _on, _st, _of):
        # The question is built under the lock that also closes and keeps.
        assert P._REPLACE_LOCK.locked()
        other = threading.Thread(target=lambda: second_done.append(ask(second, b)))
        other.start()
        other.join(timeout=0.5)
        assert other.is_alive(), "the second asker was not held while the first kept its question"
        words_while_the_other_asks.other = other
        return f"Send {len(fs)}?"

    got = files_back.ask_merged(first, "tg", str(ME), "", [str(a)], [], local_only=True, once=True,
                                of="schedule", words=words_while_the_other_asks)
    words_while_the_other_asks.other.join(timeout=30)

    assert got is not None and second_done and second_done[0] is not None
    (rec,) = _open_prompts(platform)
    paths, _lo, _left = files_back.read_ref(rec.ref_id)
    assert paths == [str(a), str(b)] and rec.question == "Send 2?"


# --------------------------------------------------------------------------- #
# 2. Local only work asks on the phone first (D-10.3)
# --------------------------------------------------------------------------- #
def test_a_local_only_run_asks_first_naming_no_file_and_send_keeps_no_choice(platform, tmp_path):
    secret = "family-budget.xlsx"
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work = tmp_path / "work"
    work.mkdir()
    (work / secret).write_bytes(SHEET)

    out = asyncio.run(media.send_to_phone(
        platform, str(work / secret), origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True))

    assert out.status == "asked" and out.asked == ["tg"]
    assert fake.uploads == []
    assert fake.sent[-1]["chat_id"] == str(ME)
    assert fake.sent[-1]["text"] == (
        "Iron Jarvis: This schedule is Local only, so the 1 spreadsheet (2 KB) it made was not sent. "
        "Send it through Telegram? Reply 1 to send or 2 to keep it on the PC.")
    assert [b["text"] for b in fake.keyboards[-1]] == ["Send", "Keep it on the PC"]
    assert secret not in _everything_sent(fake)
    (rec,) = _open_prompts(platform)
    assert secret not in rec.question and files_back.ref_once(rec.ref_id) is True

    poll = poller(platform, ch)
    fake.updates = [press(1, f"ij:p:{rec.id}:1", sender=ME)]
    pressed = run(poll)

    assert pressed[0]["status"] == "file_sent"
    assert [(u["name"], str(u["fields"]["chat_id"])) for u in fake.uploads] == [(secret, str(ME))]
    # Its Send is a yes for THIS file only: nothing is kept for the destination.
    assert platform.config.phone_send_files == "ask"
    assert platform.config.phone_send_files_to == []
    assert platform.config.phone_send_files_kept == []


def test_a_local_only_run_with_nobody_to_ask_keeps_its_files(platform, tmp_path):
    fake = FakeTelegramBack([])
    _wire(platform, fake, chat_enabled=False)
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.xlsx").write_bytes(SHEET)

    out = asyncio.run(media.send_to_phone(
        platform, str(work / "a.xlsx"), origin=media.ORIGIN_RULE, folders=[work], local_only=True))

    assert out.status == "kept" and fake.uploads == [] and fake.sent == []
    assert media.stayed_line(out) == (
        "This rule is Local only, so 1 spreadsheet (2 KB) stayed on this PC: "
        "two-way chat is off, so nobody could be asked on the phone.")


class _DownTelegram(FakeTelegramBack):
    """10-c review 2: a destination whose every line fails (HTTP 502)."""

    def post(self, url, payload):
        if url.rsplit("/", 1)[-1] == "sendMessage":
            self.calls.append(("sendMessage", dict(payload)))
            return {"status_code": 502}
        return super().post(url, payload)


def test_only_an_allowed_sender_is_asked_about_a_local_only_runs_files(platform, tmp_path):
    """Review 2 (M11): a person who wrote to Jarvis on the destination but is
    not on its allowed list is never asked; with only such a person there,
    nobody is asked and the row says why."""
    stranger = "31337"
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    threads = CommThreadStore(platform.engine)
    threads.resolve("tg", stranger, "Not allowed")
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.xlsx").write_bytes(SHEET)

    alone = asyncio.run(media.send_to_phone(
        platform, str(work / "a.xlsx"), origin=media.ORIGIN_RULE, folders=[work], local_only=True))

    assert alone.status == "kept" and fake.sent == [] and _open_prompts(platform) == []
    assert media.stayed_line(alone).endswith(
        "stayed on this PC: nobody on its Allowed senders list has written to Iron Jarvis there yet, "
        "so nobody could be asked.")

    threads.resolve("tg", str(ME), "Val")
    both = asyncio.run(media.send_to_phone(
        platform, str(work / "a.xlsx"), origin=media.ORIGIN_RULE, folders=[work], local_only=True))

    assert both.status == "asked" and [p["chat_id"] for p in fake.sent] == [str(ME)]
    assert [rec.sender_id for rec in _open_prompts(platform)] == [str(ME)]


def test_a_question_that_did_not_reach_the_phone_is_not_asked_and_the_row_says_so(platform, tmp_path):
    """Review 2: a destination counts as asked only when its question reached
    the phone (both tries, with and without buttons, failed here)."""
    fake = _DownTelegram([])
    _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.xlsx").write_bytes(SHEET)

    out = asyncio.run(media.send_to_phone(
        platform, str(work / "a.xlsx"), origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True))

    assert [m for m, _p in fake.calls] == ["sendMessage", "sendMessage"]
    assert out.status == "kept" and out.asked == [] and fake.uploads == []
    assert media.stayed_line(out) == (
        "This schedule is Local only, so 1 spreadsheet (2 KB) stayed on this PC: "
        "the question could not reach the phone.")


def test_files_that_failed_and_a_phone_that_could_not_be_told_are_said_on_the_row(platform, tmp_path):
    """Review 2 (never silent): every upload failed AND the line that says so
    reached no destination, so the row says it (by count, never a name).
    The same with the phone up adds nothing: the phone was told."""
    secret = "family-budget.xlsx"
    work = tmp_path / "work"
    work.mkdir()
    (work / secret).write_bytes(SHEET)
    down = _DownTelegram([])
    down.upload_error = RuntimeError("the line dropped")
    _wire(platform, down, name="tg-down")

    out = asyncio.run(media.send_to_phone(
        platform, str(work / secret), origin=media.ORIGIN_SCHEDULE, destination="tg-down",
        folders=[work], say_missing=True))

    assert out.status == "nothing" and out.sent == {}
    line = media.stayed_line(out)
    assert line == ("Its files were not sent. 1 file could not be sent to Telegram; it is on this PC. "
                    "The phone could not be told.")
    assert secret not in line

    up = FakeTelegramBack([])
    up.upload_error = RuntimeError("the line dropped")
    _wire(platform, up, name="tg-up")
    told = asyncio.run(media.send_to_phone(
        platform, str(work / secret), origin=media.ORIGIN_SCHEDULE, destination="tg-up",
        folders=[work], say_missing=True))
    assert told.status == "nothing" and up.texts and media.stayed_line(told) == ""


def test_files_left_out_with_a_phone_that_could_not_be_told_are_said_on_the_row(platform, tmp_path):
    """Review 2: the same when no file could go at all (outside the folders
    the run worked in) and the line saying so reached no destination."""
    _wire(platform, _DownTelegram([]))
    outside = tmp_path / "elsewhere" / "a.xlsx"
    outside.parent.mkdir()
    outside.write_bytes(SHEET)
    work = tmp_path / "work"
    work.mkdir()

    out = asyncio.run(media.send_to_phone(
        platform, str(outside), origin=media.ORIGIN_RULE, folders=[work], say_missing=True))

    assert out.status == "nothing" and out.left
    assert media.stayed_line(out) == (
        "Its files were not sent. 1 file could not be sent to Telegram; it is on this PC. "
        "The phone could not be told.")


def test_a_send_that_stops_on_a_fault_is_said_on_the_row(platform, tmp_path, monkeypatch):
    """Review 2: a fault inside the door (logged) is never silent either:
    before anything went, the row says the files were not sent; after some
    went, it says the rest stayed."""
    from iron_jarvis.agents import reply_files

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.xlsx").write_bytes(SHEET)

    def broken(*_a, **_k):
        raise RuntimeError("a fault")

    with monkeypatch.context() as m:
        m.setattr(reply_files, "pick", broken)
        before = asyncio.run(media.send_to_phone(
            platform, str(work / "a.xlsx"), origin=media.ORIGIN_RULE, folders=[work], say_missing=True))
    assert media.stayed_line(before) == f"Its files were not sent. {media.SEND_STOPPED}"

    monkeypatch.setattr(files_back, "what_words", broken)
    after = asyncio.run(media.send_to_phone(
        platform, str(work / "a.xlsx"), origin=media.ORIGIN_RULE, folders=[work], say_missing=True))
    assert after.status == "sent" and [u["name"] for u in fake.uploads] == ["a.xlsx"]
    assert media.stayed_line(after) == media.SEND_STOPPED
    # Review 5: never the fault's own words, on the row or the phone.
    assert "a fault" not in media.stayed_line(before) + media.stayed_line(after) + "\n".join(fake.texts)


# --------------------------------------------------------------------------- #
# 2b. review 5: every exit of the door keeps the door's promises (the table in
#     the messaging rules entry names the test for each cell)
# --------------------------------------------------------------------------- #
#: One file that may go, one over the phone's 20 MB, one outside the run's folder.
MAY_GO, TOO_BIG, OUTSIDE = "notes-sheet.xlsx", "big-film.mp4", "elsewhere-list.xlsx"


def _three(tmp_path) -> tuple[Path, list[str]]:
    work = tmp_path / "work"
    work.mkdir()
    (work / MAY_GO).write_bytes(SHEET)
    with (work / TOO_BIG).open("wb") as f:
        f.truncate(21 * 1024 * 1024)
    outside = tmp_path / "elsewhere" / OUTSIDE
    outside.parent.mkdir()
    outside.write_bytes(SHEET)
    return work, [str(work / MAY_GO), str(work / TOO_BIG), str(outside)]


def _said_on_the_phone(fake) -> str:
    """Every word that crossed as a line or a button (an upload's name aside)."""
    words = list(fake.texts)
    for kb in fake.keyboards:
        words.extend(b["text"] for b in kb)
    return "\n".join(words)


def _no_name_no_token(*said: str) -> None:
    text = "\n".join(said)
    for name in (MAY_GO, TOO_BIG, OUTSIDE):
        assert name not in text, f"{name} was named: {text}"
    assert BOT_TOKEN not in text


def test_nothing_to_send_says_nothing(platform):
    fake = FakeTelegramBack([])
    _wire(platform, fake)

    for lo in (False, True):
        out = asyncio.run(media.send_to_phone(
            platform, [], origin=media.ORIGIN_SCHEDULE, folders=[], local_only=lo, say_missing=True))
        assert out.status == "nothing" and media.stayed_line(out) == ""
    assert fake.sent == [] and fake.uploads == []


def test_every_file_left_out_is_said_on_the_phone_by_name_or_by_count(platform, tmp_path):
    """Nothing may go (one over 20 MB, one outside the run's folder): the
    phone hears what stayed, by name and why, or by count in Local only work."""
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work, paths = _three(tmp_path)

    out = asyncio.run(media.send_to_phone(
        platform, paths[1:], origin=media.ORIGIN_SCHEDULE, folders=[work], say_missing=True))

    assert out.status == "nothing" and fake.uploads == [] and media.stayed_line(out) == ""
    said = _said_on_the_phone(fake)
    assert f"{TOO_BIG} (it is 21 MB, and the most sent is 20 MB)" in said
    assert f"{OUTSIDE} (it is not in the folder this work was done in)" in said
    assert BOT_TOKEN not in said

    lo_fake = FakeTelegramBack([])
    _wire(platform, lo_fake, name="tg-lo")
    lo = asyncio.run(media.send_to_phone(
        platform, paths[1:], origin=media.ORIGIN_SCHEDULE, destination="tg-lo", folders=[work],
        local_only=True, say_missing=True))

    assert lo.status == "nothing" and lo_fake.uploads == [] and media.stayed_line(lo) == ""
    assert lo_fake.texts == ["2 files could not be sent to Telegram; they are on this PC."]
    _no_name_no_token(_said_on_the_phone(lo_fake), lo.untold)


def test_a_local_only_run_counts_the_files_left_out_when_another_can_go(platform, tmp_path):
    """Review 5 (the reviewer's probe): a Local only run with one file that
    may go, one over 20 MB and one outside its folder. The question counts
    the two that cannot go and names no file; Send sends only the one, and
    its reply counts the two again."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work, paths = _three(tmp_path)

    out = asyncio.run(media.send_to_phone(
        platform, paths, origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))

    assert out.status == "asked" and fake.uploads == []
    assert fake.sent[-1]["text"] == (
        "Iron Jarvis: This schedule is Local only, so the 1 spreadsheet (2 KB) it made was not sent. "
        "2 other files it made could not be sent to Telegram; they are on this PC. "
        "Send it through Telegram? Reply 1 to send or 2 to keep it on the PC.")
    # The phone was told, in the question: the row adds nothing.
    assert media.stayed_line(out) == ""
    _no_name_no_token(_said_on_the_phone(fake), out.words)

    (rec,) = _open_prompts(platform)
    poll = poller(platform, ch)
    fake.updates = [press(1, f"ij:p:{rec.id}:1", sender=ME)]
    run(poll)

    assert [u["name"] for u in fake.uploads] == [MAY_GO]
    reply = fake.texts[-1]
    assert "Sent 1 spreadsheet (2 KB) to Telegram." in reply, reply
    assert "2 files could not be sent to Telegram; they are on this PC." in reply, reply
    _no_name_no_token(_said_on_the_phone(fake))


def test_a_send_after_the_asked_file_grew_too_big_still_counts_the_files_left_out(platform, tmp_path):
    """Review 5: the reply to a Send counts what was left out when it was
    asked even when the file it asked about can no longer go by then."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work, paths = _three(tmp_path)
    asyncio.run(media.send_to_phone(
        platform, paths[:2], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))
    (rec,) = _open_prompts(platform)
    with Path(paths[0]).open("r+b") as f:
        f.truncate(21 * 1024 * 1024)

    fake.updates = [press(1, f"ij:p:{rec.id}:1", sender=ME)]
    run(poller(platform, ch))

    assert fake.uploads == []
    assert "2 files could not be sent to Telegram" in fake.texts[-1], fake.texts
    _no_name_no_token(_said_on_the_phone(fake))


def test_a_local_only_run_with_nobody_to_ask_counts_the_files_left_out_on_its_row(platform, tmp_path):
    fake = FakeTelegramBack([])
    _wire(platform, fake, chat_enabled=False)
    work, paths = _three(tmp_path)

    out = asyncio.run(media.send_to_phone(
        platform, paths, origin=media.ORIGIN_RULE, folders=[work], local_only=True, say_missing=True))

    assert out.status == "kept" and fake.uploads == [] and fake.sent == []
    line = media.stayed_line(out)
    assert line == (
        "This rule is Local only, so 1 spreadsheet (2 KB) stayed on this PC: two-way chat is off, so "
        "nobody could be asked on the phone. 2 other files it made could not be sent to Telegram; "
        "they are on this PC.")
    _no_name_no_token(line)


def test_files_sent_in_part_say_what_stayed(platform, tmp_path):
    """Only the file within the caps and inside the run's folder goes; the
    phone hears the rest by name and why. With the phone down for lines,
    the row says it by count."""
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work, paths = _three(tmp_path)

    out = asyncio.run(media.send_to_phone(
        platform, paths, origin=media.ORIGIN_SCHEDULE, folders=[work], say_missing=True))

    assert out.status == "sent" and [u["name"] for u in fake.uploads] == [MAY_GO]
    said = _said_on_the_phone(fake)
    assert f"{TOO_BIG} (it is 21 MB, and the most sent is 20 MB)" in said
    assert f"{OUTSIDE} (it is not in the folder this work was done in)" in said
    assert media.stayed_line(out) == "" and BOT_TOKEN not in said

    down = _DownTelegram([])
    _wire(platform, down, name="tg-down")
    part = asyncio.run(media.send_to_phone(
        platform, paths, origin=media.ORIGIN_SCHEDULE, destination="tg-down", folders=[work],
        say_missing=True))

    assert part.status == "sent" and [u["name"] for u in down.uploads] == [MAY_GO]
    assert media.stayed_line(part) == (
        "2 files could not be sent to Telegram; they are on this PC. The phone could not be told.")
    _no_name_no_token(media.stayed_line(part))


def test_a_failed_upload_is_said_on_the_phone_by_name_or_by_count_never_its_own_words(platform, tmp_path):
    fake = FakeTelegramBack([])
    fake.upload_error = RuntimeError(f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument refused")
    _wire(platform, fake)
    work, paths = _three(tmp_path)

    out = asyncio.run(media.send_to_phone(
        platform, paths[0], origin=media.ORIGIN_SCHEDULE, folders=[work], say_missing=True))

    assert out.status == "nothing" and out.sent == {} and media.stayed_line(out) == ""
    said = _said_on_the_phone(fake)
    assert f"I couldn't send {MAY_GO} to Telegram:" in said, said
    assert BOT_TOKEN not in said and "refused" not in said

    # Local only: after the Send on the phone, the upload fails; the reply counts it.
    lo_fake = FakeTelegramBack([])
    ch = _wire(platform, lo_fake, name="tg-lo")
    CommThreadStore(platform.engine).resolve("tg-lo", str(ME), "Val")
    asked = asyncio.run(media.send_to_phone(
        platform, paths[0], origin=media.ORIGIN_SCHEDULE, destination="tg-lo", folders=[work],
        local_only=True, say_missing=True))
    assert asked.status == "asked"
    (rec,) = [r for r in _open_prompts(platform) if r.channel == "tg-lo"]
    lo_fake.upload_error = RuntimeError(f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument refused")
    lo_fake.updates = [press(1, f"ij:p:{rec.id}:1", sender=ME)]
    run(poller(platform, ch, name="tg-lo"))

    assert lo_fake.uploads == []
    assert "1 file could not be sent to Telegram; it is on this PC." in lo_fake.texts[-1], lo_fake.texts
    _no_name_no_token(_said_on_the_phone(lo_fake))
    assert "refused" not in _said_on_the_phone(lo_fake)


# --------------------------------------------------------------------------- #
# 2c. review 6: every count and list the door says is of DISTINCT files that
#     really stayed, a merged question's and a capped list's included
# --------------------------------------------------------------------------- #
def _sheets(folder: Path, n: int, start: int = 0) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(start, start + n):
        p = folder / f"sheet-{i:02d}.xlsx"
        p.write_bytes(SHEET)
        out.append(str(p))
    return out


def _press_send(platform, ch, fake, name: str = "tg") -> str:
    (rec,) = [r for r in _open_prompts(platform) if r.channel == name]
    fake.updates = [press(9, f"ij:p:{rec.id}:1", sender=ME)]
    run(poller(platform, ch, name=name))
    return fake.texts[-1]


def _questions(fake) -> list[str]:
    return [m["text"] for m in fake.sent if m.get("reply_markup")]


def test_a_local_only_schedule_asked_twice_counts_its_left_out_file_once(platform, tmp_path):
    """The reviewer's probe: the same two files (one may go, one over 20 MB)
    from a Local only schedule that fired twice before an answer. Both
    questions, and the reply to Send, count ONE file that stayed."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work, paths = _three(tmp_path)

    for _ in range(2):
        out = asyncio.run(media.send_to_phone(
            platform, paths[:2], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True,
            say_missing=True))
        assert out.status == "asked"
    asked = _questions(fake)
    assert len(asked) == 2
    for q in asked:
        assert q.startswith(
            "Iron Jarvis: This schedule is Local only, so the 1 spreadsheet (2 KB) it made was not sent. "
            "1 other file it made could not be sent to Telegram; it is on this PC."), q
    (rec,) = _open_prompts(platform)
    _paths, _lo, left = files_back.read_ref(rec.ref_id)
    assert len(left) == 1, left

    reply = _press_send(platform, ch, fake)

    assert [u["name"] for u in fake.uploads] == [MAY_GO]
    assert reply == ("Iron Jarvis: → Sent 1 spreadsheet (2 KB) to Telegram.\n"
                     "1 file could not be sent to Telegram; it is on this PC."), reply
    _no_name_no_token(_said_on_the_phone(fake))


def test_a_file_left_out_once_and_then_sent_is_never_also_counted_as_stayed(platform, tmp_path):
    """A file over 20 MB on the first run is small on the second, before an
    answer: the merged question waits on it, counts nothing as stayed, and
    the reply to Send says both went and nothing stayed."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work, paths = _three(tmp_path)
    asyncio.run(media.send_to_phone(
        platform, paths[:2], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))
    Path(paths[1]).write_bytes(SHEET)

    asyncio.run(media.send_to_phone(
        platform, paths[1], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))

    assert _questions(fake)[-1] == (
        "Iron Jarvis: This schedule is Local only, so the 2 files (4 KB) it made were not sent. "
        "Send them through Telegram? Reply 1 to send or 2 to keep them on the PC.")
    before = len(fake.texts)
    _press_send(platform, ch, fake)
    assert sorted(u["name"] for u in fake.uploads) == sorted([MAY_GO, TOO_BIG])
    # Everything went: the pressed button says "Sent" and no line says a file stayed.
    after = "\n".join(fake.texts[before:])
    assert "could not be sent" not in after and "on this PC" not in after, after
    assert fake.edits()[-1] == "Sent", fake.edits()


def test_the_same_file_written_two_ways_is_one_file_left_out():
    """Review 7's note: a file is keyed by its path as the OS compares it
    (``normpath``, and ``normcase`` on Windows), so the same file given two
    ways is counted once."""
    from iron_jarvis.agents.reply_files import LeftOut, distinct_left, file_key

    why = "it is over 20 MB"
    two = [LeftOut("a.xlsx", why, file_key("work/a.xlsx")), LeftOut("a.xlsx", why, file_key("work/./x/../a.xlsx"))]
    assert len(distinct_left(two)) == 1
    if os.name == "nt":
        assert file_key("Work\\A.xlsx") == file_key("work/a.xlsx")


def test_a_file_waited_on_then_left_out_by_the_next_run_is_counted_the_same_by_the_question_and_the_reply(
        platform, tmp_path):
    """The reviewer's probe (review 7): a file a Local only question waits on
    grows past 20 MB, and the next run (with one more small file) leaves it
    out before an answer. The newest run's verdict wins: the merged question
    waits on the small file only and counts the big one as staying, ONCE,
    as the reply to its Send does."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work = tmp_path / "work"
    work.mkdir()
    grows = work / "grows.xlsx"
    grows.write_bytes(SHEET)
    asyncio.run(media.send_to_phone(
        platform, [str(grows)], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True,
        say_missing=True))
    with grows.open("wb") as f:
        f.truncate(21 * 1024 * 1024)
    later = work / "later.xlsx"
    later.write_bytes(SHEET)

    out = asyncio.run(media.send_to_phone(
        platform, [str(grows), str(later)], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True,
        say_missing=True))

    assert out.status == "asked", out
    assert _questions(fake)[-1].startswith(
        "Iron Jarvis: This schedule is Local only, so the 1 spreadsheet (2 KB) it made was not sent. "
        "1 other file it made could not be sent to Telegram; it is on this PC."), _questions(fake)[-1]
    (rec,) = _open_prompts(platform)
    paths, _lo, left = files_back.read_ref(rec.ref_id)
    assert [Path(p).name for p in paths] == ["later.xlsx"] and len(left) == 1, (paths, left)

    reply = _press_send(platform, ch, fake)

    assert [u["name"] for u in fake.uploads] == ["later.xlsx"]
    assert reply == ("Iron Jarvis: → Sent 1 spreadsheet (2 KB) to Telegram.\n"
                     "1 file could not be sent to Telegram; it is on this PC."), reply
    _no_name_no_token(_said_on_the_phone(fake))


def test_seventeen_files_count_twelve_stayed_in_the_question_and_in_the_reply(platform, tmp_path):
    """The reviewer's probe: 17 small sheets from a Local only run. Five may
    go; the question and the reply to Send both count the 12 that stayed
    (the reply said 10 when the ref kept only ten of them)."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work = tmp_path / "work"
    paths = _sheets(work, 17)

    asyncio.run(media.send_to_phone(
        platform, paths, origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))

    assert _questions(fake)[-1].startswith(
        "Iron Jarvis: This schedule is Local only, so the 5 spreadsheets (10 KB) it made were not sent. "
        "12 other files it made could not be sent to Telegram; they are on this PC."), _questions(fake)
    reply = _press_send(platform, ch, fake)
    assert len(fake.uploads) == 5
    assert reply == ("Iron Jarvis: → Sent 5 spreadsheets (10 KB) to Telegram.\n"
                     "12 files could not be sent to Telegram; they are on this PC."), reply
    assert "sheet-" not in _said_on_the_phone(fake)


def test_three_runs_before_an_answer_count_every_file_that_stayed(platform, tmp_path):
    """Three Local only runs of five new sheets each, unanswered: the merged
    question waits on the newest ten and sends five; the five past ten are
    left out, never dropped unsaid. The question counts the 10 that stay,
    and so does the reply to Send."""
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work = tmp_path / "work"
    for start in (0, 5, 10):
        asyncio.run(media.send_to_phone(
            platform, _sheets(work, 5, start), origin=media.ORIGIN_SCHEDULE, folders=[work],
            local_only=True, say_missing=True))

    asked = _questions(fake)
    assert "other file" not in asked[0], asked[0]
    assert "5 other files it made could not be sent to Telegram; they are on this PC." in asked[1], asked[1]
    assert "10 other files it made could not be sent to Telegram; they are on this PC." in asked[2], asked[2]
    reply = _press_send(platform, ch, fake)
    assert len(fake.uploads) == 5
    assert reply.endswith("\n10 files could not be sent to Telegram; they are on this PC."), reply


def test_a_list_by_name_past_ten_says_how_many_more(platform, tmp_path):
    """Work that is not Local only, 17 sheets: five go and the phone hears
    the rest by name, ten of them, then 'and 2 more' (it used to stop at ten
    in silence)."""
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work = tmp_path / "work"
    paths = _sheets(work, 17)

    out = asyncio.run(media.send_to_phone(
        platform, paths, origin=media.ORIGIN_SCHEDULE, folders=[work], say_missing=True))

    assert out.status == "sent" and len(fake.uploads) == 5
    said = _said_on_the_phone(fake)
    named = [f"sheet-{i:02d}.xlsx (at most 5 files go back with one answer)" for i in range(5, 15)]
    assert f"Also made, kept on this PC and not sent: {'; '.join(named)}; and 2 more." in said, said
    assert "sheet-15" not in said and "sheet-16" not in said
    # The PC's words (the chat's line and the row read them) say the same.
    assert out.words.endswith("; and 2 more."), out.words


def test_the_same_file_twice_is_counted_once_everywhere_the_door_says_it(platform, tmp_path):
    """One file outside the run's folder, given twice: the phone hears ONE
    file (by count, and by name once), and a Local only rule's row with
    nobody to ask counts one other file."""
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work, paths = _three(tmp_path)
    twice = [paths[2], paths[2]]

    lo = asyncio.run(media.send_to_phone(
        platform, twice, origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))
    assert lo.status == "nothing" and len(lo.left) == 1
    assert fake.texts[-1] == "1 file could not be sent to Telegram; it is on this PC.", fake.texts

    named = asyncio.run(media.send_to_phone(
        platform, twice, origin=media.ORIGIN_SCHEDULE, folders=[work], say_missing=True))
    assert fake.texts[-1].count(OUTSIDE) == 1, fake.texts[-1]
    assert named.words.count(OUTSIDE) == 1

    off = FakeTelegramBack([])
    _wire(platform, off, name="tg-off", chat_enabled=False)
    kept = asyncio.run(media.send_to_phone(
        platform, [paths[0], paths[2], paths[2]], origin=media.ORIGIN_RULE, destination="tg-off",
        folders=[work], local_only=True, say_missing=True))
    assert kept.status == "kept"
    assert media.stayed_line(kept).endswith(
        "1 other file it made could not be sent to Telegram; it is on this PC."), media.stayed_line(kept)


def test_pick_and_the_chats_read_gate_say_each_file_once(platform, tmp_path):
    """Each file once at both places a left-out list is made: ``pick`` (the
    run's files, a paired computer's answer, the phone's reply) and the
    chat's read gate (a protected file given twice)."""
    from iron_jarvis.agents.reply_files import PHONE_CAPS, pick
    from iron_jarvis.core import fs_policy

    work, paths = _three(tmp_path)
    picked = pick([paths[2], paths[2], paths[1], paths[1]], [work], PHONE_CAPS)
    assert [n for n, _why in picked.left] == [OUTSIDE, TOO_BIG], picked.left

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "keys.txt").write_bytes(b"not for the phone")
    fs_policy.register_protected_root(kept)
    out = asyncio.run(media.send_to_phone(
        platform, [str(kept / "keys.txt")] * 2, origin=media.ORIGIN_CHAT, destination="tg", said_yes=True))
    assert out.left == [("keys.txt", "it is kept on this PC only")], out.left
    assert out.words.count("keys.txt") == 1, out.words


def test_a_local_only_chats_question_counts_the_files_its_send_will_not_send(platform):
    """10-b's Local only chat, a reply that made seven sheets: the question
    counts the two past the phone's five, and the reply to Send counts the
    same two."""
    from tests._fakes.phone_back import making_turn_of

    fake = FakeTelegramBack([message(1, text="split the list into sheets")])
    up = Path(platform.config.home) / "uploads"
    poll = poller(platform, telegram_back(fake),
                  turn=making_turn_of([up / f"part-{i}.xlsx" for i in range(7)], data=SHEET))
    tid = poll.thread_store.resolve("tg", str(ME), "Val").id
    set_local_only(platform, tid)

    run(poll)

    assert _questions(fake)[-1] == (
        "Iron Jarvis: This chat is Local only, so the 5 spreadsheets (10 KB) it made were not sent. "
        "2 other files it made could not be sent to Telegram; they are on this PC. "
        "Send them through Telegram? Reply 1 to send or 2 to keep them on the PC.")
    (rec,) = _open_prompts(platform)
    fake.updates = [press(2, f"ij:p:{rec.id}:1", sender=ME)]
    run(poll)
    assert len(fake.uploads) == 5
    assert fake.texts[-1].endswith("\n2 files could not be sent to Telegram; they are on this PC."), fake.texts
    assert "part-" not in _said_on_the_phone(fake)


def test_more_left_out_than_a_question_keeps_is_said_as_more_than(platform, tmp_path):
    """Past the 1000 left-out files a question keeps a key for, the count is
    said 'more than', never a smaller number: on the question, on the reply
    to Send, and by name ('and more than N more')."""
    from iron_jarvis.agents.reply_files import LeftOut, file_key
    from iron_jarvis.comm.prompts import PendingPromptStore

    keep = _sheets(tmp_path / "work", 1)
    left = [LeftOut(f"x{i}.xlsx", "it is not in the folder this work was done in", file_key(f"/else/x{i}.xlsx"))
            for i in range(files_back.MAX_LEFT_KEPT + 1)]
    seen: list = []
    got = files_back.ask_merged(
        PendingPromptStore(platform.engine), "tg", str(ME), "", keep, left, local_only=True, once=True,
        of="schedule", words=lambda fs, _lo, _on, st, _of: seen.append(st) or files_back.local_only_question(
            "1 spreadsheet (2 KB)", "Telegram", 1, of="schedule", others=st.n, over=st.over))
    assert got is not None and seen[-1].over is True
    assert "More than 1000 other files it made could not be sent to Telegram; they are on this PC." in got.question
    _p, _lo, kept = files_back.read_ref(got.rec.ref_id)
    over = files_back.ref_left_over(got.rec.ref_id)
    assert len(kept) == files_back.MAX_LEFT_KEPT and over is True
    assert files_back.not_sent_line(kept, [], "Telegram", local_only=True, over=over) == (
        "More than 1000 files could not be sent to Telegram; they are on this PC.")
    assert files_back.not_sent_line(kept, [], "Telegram", over=over).endswith("; and more than 990 more.")

    # A later question joins it: still "more than" (the older one's mark is carried).
    again = files_back.ask_merged(
        PendingPromptStore(platform.engine), "tg", str(ME), "", keep, [], local_only=True, once=True,
        of="schedule", words=lambda fs, _lo, _on, st, _of: files_back.local_only_question(
            "1 spreadsheet (2 KB)", "Telegram", 1, of="schedule", others=st.n, over=st.over))
    assert "More than 1000 other files" in again.question, again.question
    assert files_back.ref_left_over(again.rec.ref_id) is True

    # And the reply to its Send says it too.
    fake = FakeTelegramBack([])
    ch = _wire(platform, fake)
    reply = _press_send(platform, ch, fake)
    assert [u["name"] for u in fake.uploads] == ["sheet-00.xlsx"]
    assert reply.endswith("\nMore than 1000 files could not be sent to Telegram; they are on this PC."), reply


def test_the_phones_own_card_counts_an_older_questions_files_that_stay(platform, tmp_path):
    """``phone_send`` in a Local only phone chat joins an older Local only
    question (a run's: one file may go, one over 20 MB). Its card counts the
    file that stays, as the reply to its Send will."""
    from iron_jarvis.comm.phone_send import phone_card
    from iron_jarvis.comm.prompts import PendingPromptStore

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work, paths = _three(tmp_path)
    asyncio.run(media.send_to_phone(
        platform, paths[:2], origin=media.ORIGIN_SCHEDULE, folders=[work], local_only=True, say_missing=True))
    extra = work / "extra-sheet.xlsx"
    extra.write_bytes(SHEET)
    who = types.SimpleNamespace(store=PendingPromptStore(platform.engine), channel="tg", sender_id=str(ME),
                                thread_id="", local_only=True)

    card = phone_card(platform, who, extra)

    assert card.ok, card.words
    # H-18: the older question is a Local only SCHEDULE's, so each part is said truly.
    assert card.words == (
        "These files come from a Local only chat and a Local only schedule, so the 2 spreadsheets (4 KB) were "
        "not sent. 1 other file could not be sent to Telegram; it is on this PC. Send them through Telegram?"), card.words


# --------------------------------------------------------------------------- #
# 3. the chat's card: the real registry's tool, both lanes
# --------------------------------------------------------------------------- #
@pytest.fixture
def app_with_telegram(tmp_path):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "root"))
    fake = FakeTelegramBack([])
    _wire(app.state.platform, fake)
    report = tmp_path / "reports" / "march.xlsx"
    report.parent.mkdir(parents=True)
    report.write_bytes(SHEET)
    return app, fake, report


def _ctx(platform, tmp_path: Path, thread_id: str = ""):
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="", config=platform.config,
                       event_bus=platform.event_bus, engine=platform.engine, thread_id=thread_id)


async def test_the_card_is_the_real_registrys_and_asks_every_time(app_with_telegram, tmp_path):
    app, fake, report = app_with_telegram
    p = app.state.platform
    tool = p.registry.get("phone_send")
    assert tool is not None, "phone_send is not on the real registry"

    check = await tool.spend_check({"path": str(report)}, _ctx(p, tmp_path))

    assert check.ask is True and check.once_only is True and check.dont_ask_skips is False
    assert check.attended_only is True
    assert check.words == "Send march.xlsx (2 KB) to Telegram"
    assert fake.uploads == []


async def test_a_local_only_chats_card_says_so_and_both_lanes_read_one_list(app_with_telegram, tmp_path):
    from iron_jarvis.daemon.chat_turn import post_record_tools, settings_ask_tools
    from iron_jarvis.providers import egress

    app, _fake, report = app_with_telegram
    p = app.state.platform
    d = types.SimpleNamespace(platform=p)
    from iron_jarvis.core.models import ChatThreadRecord

    tid = "chat_lo"
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=tid, messages_json="[]"))
        db.commit()
    text = "send the March report to my phone"

    assert "phone_send" in settings_ask_tools(d, text, [], [])
    assert "phone_send" in post_record_tools(d, text, [])
    # Local only: the tool reaches past this PC, so the one list both lanes
    # read holds it (the stream lane cards it; the POST lane does not arm it).
    assert egress.reaches_outside(p.registry.get("phone_send"))
    assert "phone_send" in egress.ask_first_tools(p.registry, ["phone_send"])
    set_local_only(p, tid)
    check = await p.registry.get("phone_send").spend_check({"path": str(report)}, _ctx(p, tmp_path, tid))
    assert check.ask is True and check.once_only is True
    assert check.words == "Send march.xlsx (2 KB) to Telegram. This chat is Local only"


def test_the_post_lane_never_offers_it_in_a_local_only_chat(app_with_telegram):
    """10-c review: driven through the REAL POST lane (``run_chat_turn``):
    the same words offer ``phone_send`` in an ordinary chat and never in a
    Local only one (it cannot show the card that turn would need)."""
    from iron_jarvis.daemon.chat_turn import run_chat_turn
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.providers.adapters.base import LLMResponse
    from iron_jarvis.providers.router import RouteResult

    app, fake, _report = app_with_telegram
    p = app.state.platform

    class _Router:
        default_provider = "mock"

        def __init__(self):
            self.tools: list[list[str]] = []

        async def complete(self, **kw):
            self.tools.append([t.get("name") for t in kw.get("tools") or []])
            return RouteResult(LLMResponse(text="done", tool_calls=[], usage={}), "mock", "mock")

    router = _Router()
    p.router = router

    def offered(local_only: bool) -> set[str]:
        body = ChatBody(messages=[{"role": "user", "content": "Send the March report to my phone"}],
                        auto_tools=True, local_only=local_only)
        asyncio.run(run_chat_turn(p, {}, body))
        return set(router.tools[-1])

    assert "phone_send" not in offered(True)
    assert "phone_send" in offered(False), "anti-vacuity: the words arm it in an ordinary chat"
    assert fake.uploads == []


@pytest.mark.parametrize("mode", ["approve_for_me", "yolo"])
async def test_send_it_to_my_phone_from_the_desk_goes_only_after_allow_once(app_with_telegram, mode):
    import iron_jarvis.daemon.routes.chat  # noqa: F401 — the lane under test
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _calls_stream

    app, fake, report = app_with_telegram
    p = app.state.platform
    stream = _calls_stream([("phone_send", {"path": str(report)})])
    p.router.stream = stream
    seen: list[dict] = []

    async def decide(data):
        seen.append(dict(data))
        assert fake.uploads == [], "the file went before its card was answered"
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    body = {"messages": [{"role": "user", "content": "Send the March report to my phone"}],
            "auto_tools": True, "approval_mode": mode}
    await _drive_stream(app, body, decide)

    assert "phone_send" in stream.tools[0], "the words did not arm phone_send"
    assert [c.get("tool") for c in seen] == ["phone_send"], f"{mode} skipped the card"
    assert seen[0].get("once_only") is True
    assert "Send march.xlsx (2 KB) to Telegram" in str(seen[0].get("why") or "")
    assert [(u["name"], str(u["fields"]["chat_id"])) for u in fake.uploads] == [("march.xlsx", ALERT_CHAT)]


async def test_a_denied_card_sends_nothing(app_with_telegram):
    import iron_jarvis.daemon.routes.chat  # noqa: F401
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _calls_stream

    app, fake, report = app_with_telegram
    app.state.platform.router.stream = _calls_stream([("phone_send", {"path": str(report)})])

    async def decide(data):
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"})
        assert status == 200

    body = {"messages": [{"role": "user", "content": "send the report to my phone"}],
            "auto_tools": True, "approval_mode": "yolo"}
    await _drive_stream(app, body, decide)
    assert fake.uploads == []


@pytest.mark.parametrize(
    "text, want",
    [
        ("Send the March report to my phone", ["phone_send"]),
        ("can you send it to my phone", ["phone_send"]),
        ("share the spreadsheet on Telegram", ["phone_send"]),
        ("put that file on my phone please", ["phone_send"]),
        ("what is on my phone?", []),
        ("send an email to Sam about lunch", []),
        ("did you send it to my phone?", []),
        ("", []),
    ],
)
def test_the_words_arm_it(text, want):
    from iron_jarvis.comm.phone_send import tools_for

    assert tools_for(text) == want


# --------------------------------------------------------------------------- #
# 4. in the phone's own chat turn: only into the chat that asked
# --------------------------------------------------------------------------- #
def _calling_turn(platform, root: Path, calls: list[dict], results: list):
    """A phone chat turn whose model calls the REAL registry's phone_send
    (inside the phone door's own context, as the lane's tool loop would)."""

    async def turn(platform_, personas, body, **kw):
        tool = platform.registry.get("phone_send")
        ctx = _ctx(platform, root, getattr(body, "thread_id", "") or "")
        for args in calls:
            assert await tool.spend_check(args, ctx) is None, "the phone's turn has no card to show"
            results.append(await tool.execute(args, ctx))
        return {"reply": "Here it is.", "provider": "mock", "model": "m", "tools_used": ["phone_send"],
                "escalate": False, "escalate_reason": "", "documents": []}

    return turn


def test_from_the_phone_it_goes_only_into_the_chat_that_asked(app_with_telegram, tmp_path):
    app, fake, report = app_with_telegram
    p = app.state.platform
    other = FakeTelegramBack([])
    _wire(p, other, name="tg2")
    results: list = []
    turn = _calling_turn(p, tmp_path, [{"path": str(report), "destination": "tg2"},
                                       {"path": str(report)}], results)
    ch = p.notifier.get("tg")
    fake.updates = [message(1, text="send the March report to my phone")]
    poll = poller(p, ch, turn=turn)

    run(poll)

    refused, offered = results
    assert refused.ok is False and refused.error == (
        "From your phone, a file goes only to this chat. To send it somewhere else, ask on your PC.")
    assert offered.ok is True
    # Nothing went by itself: the question did, in the chat that asked.
    assert fake.uploads == [] and other.uploads == [] and other.sent == []
    (rec,) = _open_prompts(p)
    asked = [m for m in fake.sent if m.get("reply_markup")]
    assert asked and str(asked[-1]["chat_id"]) == str(ME)
    assert asked[-1]["text"].startswith("Iron Jarvis: Send march.xlsx (2 KB) to Telegram?")
    assert [b["text"] for b in fake.keyboards[-1]] == ["Send", "Keep it on the PC"]

    fake.updates = [press(2, f"ij:p:{rec.id}:1", sender=ME)]
    pressed = run(poll)

    assert pressed[0]["status"] == "file_sent"
    assert [(u["name"], str(u["fields"]["chat_id"])) for u in fake.uploads] == [("march.xlsx", str(ME))]
    assert other.uploads == []
    # Asked once: its Send keeps no choice for the destination.
    assert p.config.phone_send_files_to == [] and p.config.phone_send_files == "ask"
