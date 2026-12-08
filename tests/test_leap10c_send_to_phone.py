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


def test_a_runs_file_outside_the_folders_it_worked_in_never_goes(platform, tmp_path):
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    work = tmp_path / "work"
    work.mkdir()
    (work / "inside.xlsx").write_bytes(SHEET)
    outside = tmp_path / "elsewhere" / "private.xlsx"
    outside.parent.mkdir()
    outside.write_bytes(SHEET)

    out = asyncio.run(media.send_to_phone(
        platform, [str(outside), str(work / "inside.xlsx")], origin=media.ORIGIN_SCHEDULE,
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


def test_an_upload_that_raises_is_said_by_its_kind_never_its_words(platform, tmp_path, caplog):
    n = Notifier()
    n.add_channel("tg", _RaisingDestination())
    sheet = tmp_path / "a.xlsx"
    sheet.write_bytes(SHEET)

    out = n.notify_file([str(sheet)], ["tg"])
    assert out == {"tg": [{"ok": False, "detail": "the upload failed (RuntimeError)"}]}

    platform.notifier.add_channel("raising", _RaisingDestination())
    with caplog.at_level(logging.DEBUG):
        sent = asyncio.run(media.send_to_phone(
            platform, str(sheet), origin=media.ORIGIN_CHAT, destination=["raising"], said_yes=True))
    assert sent.status == "nothing" and sent.failed == [("Telegram", "a.xlsx", "the upload failed (RuntimeError)")]
    assert BOT_TOKEN not in sent.words and BOT_TOKEN not in caplog.text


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


async def test_a_local_only_chats_card_says_so_and_the_post_lane_never_arms_it(app_with_telegram, tmp_path):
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
