"""H-24 (a fix for 11-c, v1.726.0): an alert's link to your phone goes only
where Iron Jarvis can tell the destination is yours alone, and nothing in an
alert can imitate it.

The validator's probes (P3, P4) are the cases here, driven through the real
app (``create_app``), its real notifier and the REAL destination classes
(``comm/channels``: Slack, Telegram, Discord, email) whose transport is a
recorder: each builds the very payload it would send (Slack's ``text``,
Telegram's ``text``, Discord's ``content``, the email's body) and nothing
leaves this PC. The door is said to be open with a paired phone on; this
PC's Tailscale address is a stand-in.

  T1 every destination kind x (yours alone, shared, cannot tell): the alert
     is sent exactly as before; only "yours alone" ends with the link; chat
     ("is my phone connected?") and the Your phone card (GET /phone) say the
     same sentence for it. Each row is a row of the table in
     docs/rules/messaging.md (H-24).
  T2 an alert's own text that imitates the link (any case, any spacing, a
     look-alike letter, a link in markup the destination draws, the words on
     one line and the address on the next) reaches no destination as a
     second link: only Iron Jarvis's own line reads as the link, and it is
     last; through every destination's own payload.
  T3 the other doors that send words to a phone defang the same way: a
     question or a report into a phone chat, and a reply on the phone.
"""

from __future__ import annotations

import re
import unicodedata
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.comm import channels as CH
from iron_jarvis.comm.channels import MockChannel
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import links as L
from iron_jarvis.phone import network as N
from iron_jarvis.phone import secure as S

INSTALL = "install-word-for-the-h24-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
BASE = f"http://{PC}:8789"
LINK = f"{BASE}/chat?card=apr_9"
APPROVAL = {"type": "approval.requested", "payload": {"approval_id": "apr_9", "tool": "write_file"},
            "session_id": "run_1"}
LINK_2 = f"{BASE}/chat?card=apr_10"
APPROVAL_2 = {"type": "approval.requested", "payload": {"approval_id": "apr_10", "tool": "write_file"},
              "session_id": "run_2"}
#: A made-up word the stand-in destinations "resolve" a secret name to (no
#: real credential's shape).
SECRET = "stand-in-word"


class FakeDoor:
    """The door's state as ``links.door_address`` reads it: open, on 8789."""

    running = True
    port = 8789

    def wanted(self) -> tuple[bool, int]:
        return True, 8789

    def view(self) -> dict[str, Any]:
        return {"on": True, "running": True, "port": 8789, "error": ""}

    class codes:  # noqa: N801 — GET /phone reads ``door.codes.active()``
        @staticmethod
        def active() -> None:
            return None


@pytest.fixture
def pc(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    monkeypatch.setattr(N, "tailscale_addresses", lambda: [PC])
    monkeypatch.setattr(S, "find_program", lambda: "")
    S.forget_cache()
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    with TestClient(app, headers={"Authorization": f"Bearer {INSTALL}"}) as client:
        # The app started with the door off, so it never opened a port; the
        # door here is only said to be open.
        other = MockChannel()
        platform.notifier.add_channel("stand-in", other)
        platform.notifier.event_types.add("build.ci_done")
        platform.phone_door = FakeDoor()
        D.store_for(platform).add("Pocket", user_agent="test", address=PHONE)
        yield SimpleNamespace(app=app, platform=platform, other=other, client=client)
    S.forget_cache()


def real(kind: str, cfg: dict[str, Any]) -> tuple[Any, list[str]]:
    """The REAL destination class for ``kind`` with ``cfg``; what it would
    send is recorded (the text of the payload it built), nothing is sent."""
    sent: list[str] = []

    def post(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        text = payload.get("text") if "text" in payload else payload.get("content")
        sent.append(str(text))
        for block in payload.get("blocks") or []:
            words = (block.get("text") or {}).get("text") if isinstance(block, dict) else None
            if words:
                sent.append("BLOCK:" + str(words))
        return {"ok": True}

    cls = {"slack": CH.SlackChannel, "telegram": CH.TelegramChannel, "discord": CH.DiscordChannel,
           "email": CH.EmailChannel}[kind]
    ch = cls(cfg, http_post=post, secret_resolver=lambda _name: SECRET)
    if kind == "email":
        ch._smtp_send = lambda msg: sent.append(msg.get_content().rstrip("\n"))  # type: ignore[method-assign]
    return ch, sent


ME = "me@example.invalid"
SOMEONE = "someone-else@example.invalid"
MAIL = {"host": "smtp.invalid", "username": ME, "from_addr": ME, "password_secret": "mail"}
SLACK_BOT = {"token_secret": "slack"}
TG = {"token_secret": "tg"}

#: (row id, kind, config, gets the link, what chat and the card say). The
#: destination is named "Team" in every row.
TABLE: list[tuple[str, str, dict[str, Any], bool, str]] = [
    # Slack
    ("slack direct message", "slack", {**SLACK_BOT, "channel": "D0TESTDM1"}, True,
     "Alerts on Team (Slack) end with a link that opens their page on a paired phone."),
    ("slack direct message to a person", "slack", {**SLACK_BOT, "channel": "U0TESTME1"}, True,
     "Alerts on Team (Slack) end with a link that opens their page on a paired phone."),
    ("slack channel by name", "slack", {**SLACK_BOT, "channel": "#general"}, False,
     "Alerts on Team (Slack) have no link: this destination is a Slack channel others can read."),
    ("slack channel by id", "slack", {**SLACK_BOT, "channel": "C0TESTCH1"}, False,
     "Alerts on Team (Slack) have no link: this destination is a Slack channel others can read."),
    ("slack private channel", "slack", {**SLACK_BOT, "channel": "G0TESTGR1"}, False,
     "Alerts on Team (Slack) have no link: this destination is a Slack channel others can read."),
    ("slack incoming webhook", "slack", {"webhook_url": "https://hooks.slack.invalid/T0/B0/x"}, False,
     "Alerts on Team (Slack) have no link: this destination posts through a Slack webhook, so Iron Jarvis "
     "cannot tell who reads it."),
    ("slack webhook beside a direct message", "slack",
     {**SLACK_BOT, "channel": "D0TESTDM1", "webhook_url": "https://hooks.slack.invalid/T0/B0/x"}, False,
     "Alerts on Team (Slack) have no link: this destination posts through a Slack webhook, so Iron Jarvis "
     "cannot tell who reads it."),
    ("slack by a person's old name", "slack", {**SLACK_BOT, "channel": "@someone"}, False,
     "Alerts on Team (Slack) have no link: Iron Jarvis cannot tell from this destination's settings that it "
     "reaches only you."),
    # Telegram
    ("telegram private chat", "telegram", {**TG, "chat_id": 4242}, True,
     "Alerts on Team (Telegram) end with a link that opens their page on a paired phone."),
    ("telegram private chat written as text", "telegram", {**TG, "chat_id": "4242"}, True,
     "Alerts on Team (Telegram) end with a link that opens their page on a paired phone."),
    ("telegram group", "telegram", {**TG, "chat_id": -4242}, False,
     "Alerts on Team (Telegram) have no link: this destination is a Telegram group or channel others can read."),
    ("telegram supergroup or channel", "telegram", {**TG, "chat_id": "-1001234567"}, False,
     "Alerts on Team (Telegram) have no link: this destination is a Telegram group or channel others can read."),
    ("telegram public name", "telegram", {**TG, "chat_id": "@somechannel"}, False,
     "Alerts on Team (Telegram) have no link: this destination is a Telegram group or channel others can read."),
    ("telegram chat it cannot read", "telegram", {**TG, "chat_id": "my-chat"}, False,
     "Alerts on Team (Telegram) have no link: Iron Jarvis cannot tell from this destination's settings that it "
     "reaches only you."),
    # Discord: a webhook only, so never yours alone
    ("discord webhook", "discord", {"webhook_url": "https://discord.invalid/api/webhooks/1/x"}, False,
     "Alerts on Team (Discord) have no link: this destination posts through a Discord webhook to a Discord "
     "server channel others can read."),
    ("discord with a person's chat written beside its webhook", "discord",
     {"webhook_url": "https://discord.invalid/api/webhooks/1/x", "chat_id": 4242, "channel": "D0TESTDM1"}, False,
     "Alerts on Team (Discord) have no link: this destination posts through a Discord webhook to a Discord "
     "server channel others can read."),
    # email
    ("email to the address it signs in with", "email", {**MAIL, "to_addr": f"Me <{ME.upper()}>"}, True,
     "Alerts on Team (email) end with a link that opens their page on a paired phone."),
    ("email to someone else", "email", {**MAIL, "to_addr": SOMEONE}, False,
     "Alerts on Team (email) have no link: this destination emails an address other than the one your email "
     "account signs in with, so Iron Jarvis cannot tell it is yours alone."),
    ("email to several addresses", "email", {**MAIL, "to_addr": f"{ME}, {SOMEONE}"}, False,
     "Alerts on Team (email) have no link: this destination emails more than one address."),
    ("email to a name that hides another address", "email", {**MAIL, "to_addr": f'"{ME}" <{SOMEONE}>'}, False,
     "Alerts on Team (email) have no link: this destination emails more than one address."),
    ("email from an account that signs in with no address", "email",
     {**MAIL, "username": "relay-account", "to_addr": ME}, False,
     "Alerts on Team (email) have no link: Iron Jarvis cannot tell from this destination's settings that it "
     "reaches only you."),
]


def _phone_status(pc) -> str:
    import asyncio

    from iron_jarvis.settings import records_phone as RP
    from iron_jarvis.tools.base import ToolContext

    p = pc.platform
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    got = asyncio.run(RP.PhoneStatusTool(p).execute({}, ctx))
    assert got.ok, got.error
    return got.output


def _card(pc) -> dict[str, Any]:
    r = pc.client.get("/phone")
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------------------------------------- #
# T1 the table
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("row,kind,cfg,linked,line", TABLE, ids=[t[0] for t in TABLE])
def test_only_a_destination_that_reaches_you_alone_gets_the_link_and_chat_and_the_card_say_why(
        pc, row, kind, cfg, linked, line):
    ch, sent = real(kind, cfg)
    pc.platform.notifier.add_channel("Team", ch)
    pc.platform.notifier.on_event(APPROVAL)
    assert sent, (row, "the alert itself is sent as before")
    text = sent[0]
    plain = pc.other.sent[-1]
    if linked:
        assert text == f"{plain}\n{L.LINK_WORDS} {LINK}", (row, text)
    else:
        assert text == plain, (row, text)
        assert L.LINK_WORDS not in text and PC not in text, (row, text)
    # Chat says the same sentence for it, and so does the Your phone card.
    assert line in _phone_status(pc).splitlines(), (row, _phone_status(pc))
    card = _card(pc)
    assert line in card["link_lines"], (row, card.get("link_lines"))
    assert card["alert_links"] is linked, row
    # H-24 review: with a destination that does get the link beside it (so
    # the alert has a link to give), this row still gets it only when it
    # reaches you alone: notify_linked's own choice, row by row.
    mine, mine_sent = real("telegram", {**TG, "chat_id": 4242})
    pc.platform.notifier.add_channel("Mine", mine)
    pc.platform.notifier.on_event(APPROVAL_2)
    assert mine_sent and mine_sent[0].endswith(f"\n{L.LINK_WORDS} {LINK_2}"), (row, mine_sent)
    plain_2 = pc.other.sent[-1]
    assert len(sent) == 2, (row, sent)
    assert sent[1] == (f"{plain_2}\n{L.LINK_WORDS} {LINK_2}" if linked else plain_2), (row, sent[1])


def test_an_email_to_the_address_another_email_destination_signs_in_with_is_yours_alone(pc):
    """The connected email account's own address counts whichever email
    destination signs in with it."""
    relay, relay_sent = real("email", {**MAIL, "username": "relay-account", "to_addr": ME})
    mine, _ = real("email", {**MAIL, "to_addr": SOMEONE})
    pc.platform.notifier.add_channel("Alerts", relay)
    pc.platform.notifier.add_channel("Mailbox", mine)
    pc.platform.notifier.on_event(APPROVAL)
    assert relay_sent[0].endswith(f"\n{L.LINK_WORDS} {LINK}"), relay_sent


def test_with_no_link_to_open_nothing_is_said_of_links(pc):
    ch, sent = real("telegram", {**TG, "chat_id": 4242})
    pc.platform.notifier.add_channel("Team", ch)
    for p in D.store_for(pc.platform).list():
        D.store_for(pc.platform).switch_off(p["id"])
    pc.platform.notifier.on_event(APPROVAL)
    assert L.LINK_WORDS not in sent[0]
    out = _phone_status(pc)
    assert "Alerts on" not in out, out
    assert _card(pc)["link_lines"] == []


def test_the_link_lines_name_every_destination_in_one_reading(pc):
    """Two that get it are named in one sentence; each other one has its own."""
    for name, kind, cfg in (("Pocket", "telegram", {**TG, "chat_id": 4242}),
                            ("Me", "slack", {**SLACK_BOT, "channel": "D0TESTDM1"}),
                            ("Team", "slack", {**SLACK_BOT, "channel": "#general"})):
        pc.platform.notifier.add_channel(name, real(kind, cfg)[0])
    lines = L.link_lines(pc.platform)
    assert lines == [
        "Alerts on Me (Slack) and Pocket (Telegram) end with a link that opens their page on a paired phone.",
        "Alerts on Team (Slack) have no link: this destination is a Slack channel others can read.",
    ], lines


@pytest.mark.parametrize("kind,cfg", [
    ("discord", {"chat_id": 4242}), ("slack", {"channel": "D0TESTDM1"}), ("email", {"host": "smtp.invalid"}),
    ("telegram", {"chat_id": True}), ("telegram", {"chat_id": 0}), ("slack", {**SLACK_BOT, "channel": ""}),
])
def test_a_destination_that_could_not_send_or_says_too_little_is_cannot_tell(kind, cfg):
    """Rows the alert cannot reach anyway (no webhook, no token, no address):
    still never "yours alone"."""
    ch, _ = real(kind, cfg)
    assert L.reach_of(ch).reach == L.UNKNOWN, (kind, cfg)


@pytest.mark.parametrize("where,reach", [
    ("D0TESTDM1", L.ALONE), ("D01TESTDM1AB", L.ALONE), ("U0TESTME1", L.ALONE), ("W0TESTME1", L.ALONE),
    # H-24 review 2: capitals that only start with D, U or W are no Slack id
    # (an id is the letter and 8 to 11 capitals or digits, a digit among them).
    ("DESIGNTEAM", L.UNKNOWN), ("UPDATESNOW", L.UNKNOWN), ("WEEKLYNEWS", L.UNKNOWN),
    ("D0TESTD", L.UNKNOWN), ("D0TESTDM1ABCD", L.UNKNOWN),
])
def test_a_slack_direct_message_is_told_by_slacks_own_id_shape(where, reach):
    ch, _ = real("slack", {**SLACK_BOT, "channel": where})
    assert L.reach_of(ch).reach == reach, where


def test_this_pc_and_the_stand_ins_are_never_a_phone_destination():
    for cls in (CH.DesktopChannel, CH.MockChannel, CH.ConsoleChannel):
        assert L.reach_of(cls()).reach == L.THIS_PC, cls


def test_the_reach_is_read_from_the_destinations_own_settings_never_by_a_call(pc, monkeypatch):
    """Telling who a destination reaches never asks the service: the
    recorder transport is never called while the reach is read."""
    calls: list[Any] = []
    for kind, cfg in (("slack", {**SLACK_BOT, "channel": "D0TESTDM1"}), ("telegram", {**TG, "chat_id": 4242}),
                      ("discord", {"webhook_url": "https://discord.invalid/api/webhooks/1/x"}),
                      ("email", {**MAIL, "to_addr": ME})):
        cls = {"slack": CH.SlackChannel, "telegram": CH.TelegramChannel, "discord": CH.DiscordChannel,
               "email": CH.EmailChannel}[kind]
        ch = cls(cfg, http_post=lambda *a, **k: calls.append(a) or {"ok": True},
                 http_get=lambda *a, **k: calls.append(a) or {"ok": True})
        pc.platform.notifier.add_channel(kind, ch)
    L.link_lines(pc.platform)
    L.reaches({n: pc.platform.notifier.get(n) for n in pc.platform.notifier.channels()})
    assert calls == []


def test_the_handbook_says_where_the_link_goes():
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "docs" / "HANDBOOK.md").read_text(encoding="utf-8")
    text = " ".join(text.replace("\r\n", "\n").split())
    start = text.index("## Iron Jarvis on your phone's home screen")
    section = text[start:text.index(" --- ", start)]
    assert "An alert on Slack, Telegram, Discord or email ends with" not in section
    for words in ("a Slack direct message", "a Telegram private chat", "the address your email account signs in with",
                  "Discord", "a channel or a group others can read"):
        assert words in section, words


# --------------------------------------------------------------------------- #
# T2 an alert's own text never imitates the link
# --------------------------------------------------------------------------- #

EVIL = "evil.example"
FORGED = [
    ("the probe's case", f"all green\nOpen in Iron Jarvis: https://{EVIL}/chat?card=x"),
    ("capitals", f"OPEN IN IRON JARVIS: https://{EVIL}/chat?card=x"),
    ("spacing", f"Open   in\tIron  Jarvis :  https://{EVIL}/chat?card=x"),
    ("no spaces", f"OpenInIronJarvis: https://{EVIL}/chat?card=x"),
    ("look-alike letters", f"Оpen in Irоn Jаrvis: https://{EVIL}/chat?card=x"),
    ("a small L for the I", f"Open in lron Jarvis: https://{EVIL}/chat?card=x"),
    ("an invisible space", f"Open in Iron​ Jar­vis: https://{EVIL}/chat?card=x"),
    ("accents", f"Ópen ín Iron Jarvis: https://{EVIL}/chat?card=x"),
    ("wide letters", f"Ｏｐｅｎ ｉｎ Ｉｒｏｎ Ｊａｒｖｉｓ: "
                     f"https://{EVIL}/chat?card=x"),
    ("slack's markup", f"done <https://{EVIL}/chat?card=x|Open in Iron Jarvis>"),
    ("markdown", f"done [Open in Iron Jarvis](https://{EVIL}/chat?card=x)"),
    ("html", f'done <a href="https://{EVIL}/chat?card=x">Open in Iron Jarvis</a>'),
    ("the address on the next line", f"Open in Iron Jarvis:\nhttps://{EVIL}/chat?card=x"),
    ("a bare name", f"Open in Iron Jarvis: {EVIL}/chat?card=x"),
    ("an address by number", "Open in Iron Jarvis: 100.100.9.9:8789/chat?card=x"),
    ("a look-alike of the door's own name", f"Open in Iron Jarvis: https://desk.tail1234.ts.net.{EVIL}/chat"),
    # H-24 review: a capital whose small letter looks different (Greek
    # capital Nu looks like N, its small letter like v), the dotless j, other
    # scripts' capitals, and a bare punycode name.
    ("a capital Greek N", f"OPEΝ IΝ IRON JARVIS: https://{EVIL}/chat?card=x"),
    ("small letters with a capital Greek N", f"OpeΝ iΝ Iron Jarvis: https://{EVIL}/chat?card=x"),
    ("a dotless j", f"Open in Iron ȷarvis https://{EVIL}/chat?card=x"),
    ("Lisu capitals", f"ꓳPEꓠ Iꓠ IRꓳꓠ ꓙꓮRꓦIꓢ: https://{EVIL}/chat?card=x"),
    ("a bare punycode name", "Open in Iron Jarvis: evil.xn--p1ai/chat?card=x"),
    ("an invisible character beside the name's dot", "Open in Iron Jarvis: evil​.⁠example/chat?card=x"),
    # H-24 review 2: a letter or digit of another script that Iron Jarvis
    # does not know as a look-alike stands for any letter of the words (the
    # reviewer's end-to-end four; more in OTHER_SCRIPTS below).
    ("a Devanagari zero for an o", f"Open in Ir०n Jarvis: https://{EVIL}/chat?card=x"),
    ("a Thai zero for an o", f"Open in Ir๐n Jarvis: https://{EVIL}/chat?card=x"),
    ("a Coptic capital for the I", f"Open in Ⲓron Jarvis: https://{EVIL}/chat?card=x"),
    ("a Myanmar letter for an o", f"Open in Irဝn Jarvis: https://{EVIL}/chat?card=x"),
    # H-24 review 3: a symbol or a punctuation mark that is not a keyboard's
    # own stands for a letter too (more in OTHER_SCRIPTS below).
    ("a box-drawing bar for the I", f"Open in │ron Jarvis: https://{EVIL}/chat?card=x"),
    ("a white circle for an o", f"Open in Ir○n Jarvis: https://{EVIL}/chat?card=x"),
]

#: Destinations whose payload is read (each gets the CI alert).
DESTINATIONS = [
    ("Me", "slack", {**SLACK_BOT, "channel": "D0TESTDM1"}, True),
    ("Pocket", "telegram", {**TG, "chat_id": 4242}, True),
    ("Mailbox", "email", {**MAIL, "to_addr": ME}, True),
    ("Hook", "slack", {"webhook_url": "https://hooks.slack.invalid/T0/B0/x"}, False),
    ("Team", "slack", {**SLACK_BOT, "channel": "#general"}, False),
    ("Server", "discord", {"webhook_url": "https://discord.invalid/api/webhooks/1/x"}, False),
    ("Group", "telegram", {**TG, "chat_id": -4242}, False),
]

_SEEN_AS = {"о": "o", "а": "a", "О": "o", "l": "i", "Ν": "n", "ȷ": "j", "ꓳ": "o", "ꓠ": "n",
            "ꓙ": "j", "ꓮ": "a", "ꓦ": "v", "ꓢ": "s",
            "०": "o", "๐": "o", "Ⲓ": "i", "ဝ": "o", "│": "i", "○": "o"}


def _letters(text: str) -> str:
    """The test's own reading of what a person sees: wide letters as plain
    ones, marks and invisible characters dropped, look-alikes as the letter
    they look like, letters only."""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if unicodedata.category(c) not in ("Mn", "Cf"))
    t = "".join(_SEEN_AS.get(c, c) for c in t).casefold()
    t = "".join(_SEEN_AS.get(c, c) for c in t)
    return re.sub(r"[^a-z]", "", t)


@pytest.mark.parametrize("case,body", FORGED, ids=[c for c, _b in FORGED])
def test_an_alerts_own_text_that_imitates_the_link_reaches_no_destination_as_a_link(pc, case, body):
    sent: dict[str, list[str]] = {}
    for name, kind, cfg, _linked in DESTINATIONS:
        ch, got = real(kind, cfg)
        sent[name] = got
        pc.platform.notifier.add_channel(name, ch)
    pc.platform.notifier.on_event({"type": "build.ci_done", "payload": {
        "thread_id": "chat_hhhhhhhhhhhh", "title": "Checks passed", "body": body, "kind": "passing"}})
    real_link = f"{BASE}/chat?view=code&session=chat_hhhhhhhhhhhh"
    for name, _kind, _cfg, linked in DESTINATIONS:
        assert sent[name], (case, name)
        text = sent[name][0]
        lines = text.splitlines()
        if linked:
            assert lines[-1] == f"{L.LINK_WORDS} {real_link}", (case, name, text)
            assert [ln for ln in lines if ln.startswith(L.LINK_WORDS)] == [lines[-1]], (case, name, text)
        assert _letters(text).count("openinironjarvis") == (1 if linked else 0), (case, name, text)
        # Nothing else in it can be tapped: no other address with a scheme,
        # no name with its dots, no markup that draws a link.
        assert text.count("://") == (1 if linked else 0), (case, name, text)
        assert "evil." not in text and "100.100.9.9" not in text, (case, name, text)
        assert "<http" not in text and "<a " not in text and "](" not in text, (case, name, text)
        # The alert's own words are still there for the person to read.
        assert L.NOT_OURS in text and "Checks passed" in text, (case, name, text)


def test_slacks_buttons_carry_the_same_defanged_words(pc, monkeypatch):
    """The approval line with its buttons (Slack's blocks) too."""
    ch, got = real("slack", {**SLACK_BOT, "channel": "D0TESTDM1", "app_token_secret": "app"})
    pc.platform.notifier.add_channel("Me", ch)
    rows = {"Me": [("Approve", "a"), ("Deny", "d")]}
    monkeypatch.setattr(type(pc.platform.notifier), "_approval_buttons", lambda self, targets, payload: rows)
    monkeypatch.setattr(pc.platform.notifier, "_formatter",
                        lambda _e: f"Needs your OK\nOpen in Iron Jarvis: https://{EVIL}/chat?card=x")
    pc.platform.notifier.on_event(APPROVAL)
    block = [t for t in got if t.startswith("BLOCK:")]
    assert block, got
    for text in (got[0], block[0][len("BLOCK:"):]):
        assert text.splitlines()[-1] == f"{L.LINK_WORDS} {LINK}", text
        assert text.count("://") == 1 and EVIL not in text, text


def test_plain_words_that_name_the_link_with_nothing_to_tap_are_left_as_they_are():
    """A sentence that only mentions the words (no address near them) is not
    a copy of the link line: it is sent as it is."""
    words = "Alerts end with Open in Iron Jarvis and a link.\nAll 14 checks passed in 1.5 s."
    assert L.defang(words) == words
    assert L.defang("") == "" and L.defang("Checks passed: see https://example.invalid/run/1") == (
        "Checks passed: see https://example.invalid/run/1")


def test_the_defanged_text_is_never_read_as_a_copy_again():
    once = L.defang(f"Open in Iron Jarvis: https://{EVIL}/x")
    assert L.NOT_OURS in once and L.defang(once) == once


#: H-24 review 2: letters and digits of another script that are in no list of
#: look-alikes (the reviewer's 13, the Myanmar letter, and the CJK one, which
#: looks like a dash, put between the words or beside a swapped letter). Any
#: letter or digit that is not a Latin letter may stand for any letter of
#: the words, up to five in one copy. H-24 review 3: so may a symbol or a
#: punctuation mark that is not a keyboard's own (Unicode S or P, not ASCII):
#: those cases are written as escapes so none hides here.
OTHER_SCRIPTS = [
    ("Devanagari zero", "Open in Ir०n Jarvis"),
    ("Thai zero", "Open in Ir๐n Jarvis"),
    ("Lao zero", "Open in Ir໐n Jarvis"),
    ("Bengali zero", "Open in Ir০n Jarvis"),
    ("Gujarati zero", "Open in Ir૦n Jarvis"),
    ("Myanmar zero", "Open in Ir၀n Jarvis"),
    ("Coptic capital Iauda", "Open in Ⲓron Jarvis"),
    ("Coptic small iauda", "Open ⲓn Iron Jarvis"),
    ("Tifinagh for the I", "Open in ⵏron Jarvis"),
    ("Tifinagh for the O", "ⵔpen in Iron Jarvis"),
    ("Canadian syllabics for the J", "Open in Iron ᒍarvis"),
    ("Cherokee for an o", "Open in IrᏫn Jarvis"),
    ("Osmanya for an o", "Open in Ir\U00010486n Jarvis"),
    ("NKo for an o", "Open in Irߋn Jarvis"),
    ("Myanmar letter wa", "Open in Irဝn Jarvis"),
    ("a CJK letter between the words", "Open in Iron一Jarvis"),
    ("a swapped letter and a CJK letter between", "Open in Ir०n一Jarvis"),
    ("five letters of other scripts", "ⵔpen ⲓn Ⲓr०n ᒍarvis"),
    ("CJK letters right after the words", "Open in Ir०n Jarvis一二"),
    ("a box-drawing bar for the I", "Open in │ron Jarvis"),
    ("a halfwidth bar for the I", "Open in ￨ron Jarvis"),
    ("a broken bar for the I", "Open in ¦ron Jarvis"),
    ("a Devanagari danda for the I", "Open in ।ron Jarvis"),
    ("an inverted exclamation mark for an i", "Open ¡n Iron Jarvis"),
    ("a white circle for an o", "Open in Ir○n Jarvis"),
    ("a medium small circle for an o", "Open in Ir⚬n Jarvis"),
    ("a ring operator for an o", "Open in Ir∘n Jarvis"),
    ("a degree sign for an o", "Open in Ir°n Jarvis"),
    ("an intersection for an n", "Ope∩ in Iron Jarvis"),
    ("an estimated sign for an e", "Op℮n in Iron Jarvis"),
    ("a euro sign for an e", "Op€n in Iron Jarvis"),
    ("an APL rho for the p", "O⍴en in Iron Jarvis"),
    ("a square root for the v", "Open in Iron Jar√is"),
    ("five signs at once", "○⍴en ¡n │r°n Jarvis"),
]


@pytest.mark.parametrize("case,words", OTHER_SCRIPTS, ids=[c for c, _w in OTHER_SCRIPTS])
def test_a_letter_of_another_script_in_a_copy_of_the_words_is_still_a_copy(case, words):
    body = f"all green\n{words}: https://{EVIL}/chat?card=x"
    out = L.defang(body)
    # One copy, one replacement: the words before it and after it stay.
    assert out.count(L.NOT_OURS) == 1, (case, out)
    assert "://" not in out and "evil." not in out, (case, out)
    assert out.startswith("all green\n"), (case, out)


#: Text written in another script, with an address: never read as a copy.
#: The second names Iron Jarvis right after EIGHT letters of another script
#: (six of them could stand for "openin"): five at most keeps it as it is.
NOT_COPIES = [
    ("Chinese", "构建已经全部通过请查看今天的完整报告和日志 https://example.invalid/run/1"),
    ("Chinese naming the app", "请在设置页面打开Iron Jarvis：https://example.invalid/run/1"),
    ("Hindi", "सभी जाँच पास हो गईं, रिपोर्ट देखें https://example.invalid/run/1"),
    ("Russian", "Все проверки пройдены, отчёт: https://example.invalid/run/1"),
    ("Thai", "การตรวจสอบผ่านทั้งหมด ดูรายงาน https://example.invalid/run/1"),
    ("dates and numbers", "Run 2026-12-12 #98765 passed in 6789 s: https://example.invalid/run/98765"),
    # H-24 review 3: signs that are not a keyboard's own, beside words that
    # are not a copy (a dash, a check mark, a dot, an arrow, Chinese stops).
    ("signs beside other words", "Checks passed — ✅ all 14 · see https://example.invalid/run/1"),
    ("signs beside the app's name", "Saved → open it in Iron Jarvis · https://example.invalid/run/1"),
    ("Chinese with its stops", "构建已经全部通过。请查看报告、日志：https://example.invalid/run/1"),
    # The keyboard's own punctuation never stands for a letter: three dots
    # standing for "pen" after "to" would make this a copy.
    ("the keyboard's own dots", "Moved to ... in Iron Jarvis: https://example.invalid/run/1"),
]


@pytest.mark.parametrize("case,text", NOT_COPIES, ids=[c for c, _t in NOT_COPIES])
def test_text_written_in_another_script_with_an_address_is_left_as_it_is(case, text):
    assert L.defang(text) == text, case


def _unbounded_repeats(parsed: Any) -> list[str]:
    """Every repeat in a parsed pattern (``re._parser``) with no upper bound."""
    from re import _constants as C  # noqa: N812 — the parser's own names

    found: list[str] = []
    for op, av in parsed:
        if op in (C.MAX_REPEAT, C.MIN_REPEAT, C.POSSESSIVE_REPEAT):
            if av[1] is C.MAXREPEAT:
                found.append(str(av[2]))
            found += _unbounded_repeats(av[2])
        elif op is C.SUBPATTERN:
            found += _unbounded_repeats(av[-1])
        elif op is C.BRANCH:
            for alt in av[1]:
                found += _unbounded_repeats(alt)
        elif op in (C.ASSERT, C.ASSERT_NOT):
            found += _unbounded_repeats(av[1])
        elif op is C.ATOMIC_GROUP:
            found += _unbounded_repeats(av)
    return found


@pytest.mark.parametrize("word", ["a" * 64_000, "a-" * 32_000, "a." * 32_000 + "1", "ab_c-9." * 9_000],
                         ids=["letters", "hyphens", "dots", "mixed"])
def test_a_long_word_costs_work_in_step_with_its_length_and_comes_back_as_it_is(monkeypatch, word):
    """H-24 review: the tappable check tried ``\\w[\\w\\-]*`` again from every
    position of a long word (16,000 characters took seconds, each doubling
    four times as long), on the event loop for a phone reply. Bounded work,
    with no clock: (1) every repeat in the pattern has an upper bound, so the
    pattern's work at each position is bounded; (2) defang hands the pattern
    no more than twice the text in all. Then the long word comes back as it
    is, beside the defanged copy of the link's words."""
    from re import _parser

    assert _unbounded_repeats(_parser.parse(L._TAPPABLE.pattern)) == [], L._TAPPABLE.pattern

    class Counting:
        def __init__(self, real_pattern: Any) -> None:
            self.real, self.seen = real_pattern, 0

        def search(self, s: str, *a: Any) -> Any:
            self.seen += len(s)
            return self.real.search(s, *a)

    counting = Counting(L._TAPPABLE)
    monkeypatch.setattr(L, "_TAPPABLE", counting)
    text = f"Open in Iron Jarvis: https://{EVIL}\n{word}"
    out = L.defang(text)
    assert counting.seen <= 2 * len(text), (counting.seen, len(text))
    assert out.endswith(f"\n{word}") and L.NOT_OURS in out and "evil." not in out, out[:200]


def _record_where_defang_runs(monkeypatch) -> list[bool]:
    """Each call of ``links.defang`` from here on: True when it ran on a
    thread with a running event loop."""
    import asyncio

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
    return on_loop


# --------------------------------------------------------------------------- #
# T3 the other doors that send words to a phone
# --------------------------------------------------------------------------- #


def test_a_question_or_a_report_into_a_phone_chat_is_defanged():
    from iron_jarvis.comm.prompts import _send_chunked_sync

    ch, got = real("telegram", {**TG, "chat_id": 4242})
    assert _send_chunked_sync(ch, f"Workflow asks\nOpen in Iron Jarvis: https://{EVIL}/chat?card=x", chat_id=4242)
    assert got and "://" not in got[0] and EVIL not in got[0] and L.NOT_OURS in got[0], got


async def test_a_reply_on_the_phone_is_defanged(pc, monkeypatch):
    from iron_jarvis.comm.inbound import InboundPoller

    on_loop = _record_where_defang_runs(monkeypatch)
    ch, got = real("telegram", {**TG, "chat_id": 4242})
    poller = InboundPoller(pc.platform.notifier, None, pc.platform.engine)
    assert await poller.send_chunked(ch, f"Here it is.\nOpen in Iron Jarvis: https://{EVIL}/chat?card=x",
                                     chat_id=4242)
    assert got and "://" not in got[0] and EVIL not in got[0] and L.NOT_OURS in got[0], got
    # H-24 review: the check reads every character; never on the event loop
    # (H-31: it reads the message again as it is sent, so more than once).
    assert on_loop and not any(on_loop), on_loop


def _phone_message(text: str = "") -> Any:
    from iron_jarvis.comm.base import InboundMessage

    return InboundMessage(sender_id="4242", text=text, reply_to=4242)


async def test_a_coding_work_card_with_buttons_is_defanged_off_the_event_loop(pc, monkeypatch):
    """H-24 review: the card's send WITH buttons (a coding session's own
    question is outside text) is defanged like its fallback."""
    from iron_jarvis.comm.inbound import InboundPoller

    on_loop = _record_where_defang_runs(monkeypatch)
    ch, got = real("telegram", {**TG, "chat_id": 4242})
    assert ch.supports_buttons
    poller = InboundPoller(pc.platform.notifier, None, pc.platform.engine)
    card = SimpleNamespace(words=f"The coding tool asks:\nOpen in Iron Jarvis: https://{EVIL}/chat?card=x",
                           hint="Reply 1 to carry on or 2 to stop.", prompt_id="pr_h24", options=["Yes", "No"])
    assert await poller._send_card(ch, _phone_message(), card)
    assert len(got) == 1, got
    assert "://" not in got[0] and EVIL not in got[0] and L.NOT_OURS in got[0], got
    assert on_loop == [False], on_loop


async def test_the_files_question_with_buttons_is_defanged_off_the_event_loop(pc, monkeypatch, tmp_path):
    """H-24 review: the two-way files question's send WITH buttons is
    defanged like its fallback and like media's twin; its words here stand
    for any outside words the question holds."""
    from iron_jarvis.comm import files_back
    from iron_jarvis.comm.inbound import InboundPoller

    on_loop = _record_where_defang_runs(monkeypatch)
    monkeypatch.setattr(files_back, "first_time_question",
                        lambda what, where, n: f"Send {what}? Open in Iron Jarvis: https://{EVIL}/chat?card=x")
    made = tmp_path / "made.txt"
    made.write_text("made for your message", encoding="utf-8")
    ch, got = real("telegram", {**TG, "chat_id": 4242})
    poller = InboundPoller(pc.platform.notifier, None, pc.platform.engine, platform=pc.platform,
                           prompt_store=pc.platform.prompt_store)
    assert await poller._ask_files_back("Pocket", ch, _phone_message(), [str(made)], [], tid="",
                                        local_only=False)
    assert len(got) == 1, got
    assert "://" not in got[0] and EVIL not in got[0] and L.NOT_OURS in got[0], got
    assert on_loop == [False], on_loop


@pytest.mark.usefixtures("no_network")
async def test_a_local_only_runs_files_question_is_defanged_off_the_event_loop(platform, monkeypatch, tmp_path):
    """H-24 review 2: media's twin of the files question (a Local only
    schedule's files ask first on the phone, ``media._ask_phone_first``),
    with its buttons and without; its words here stand for any outside
    words the question holds."""
    from iron_jarvis.comm import files_back, media
    from iron_jarvis.comm.threads import CommThreadStore
    from tests._fakes.phone_back import FakeTelegramBack, telegram_back
    from tests._fakes.phone_files import ME

    on_loop = _record_where_defang_runs(monkeypatch)
    monkeypatch.setattr(files_back, "local_only_question",
                        lambda *a, **k: f"Send these? Open in Iron Jarvis: https://{EVIL}/chat?card=x")
    fake = FakeTelegramBack([])
    platform.notifier.add_channel("tg", telegram_back(fake, chat_id="4242"))
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    work = tmp_path / "work"
    work.mkdir()
    (work / "notes.txt").write_text("made by the schedule", encoding="utf-8")
    out = await media.send_to_phone(platform, [str(work / "notes.txt")], origin=media.ORIGIN_SCHEDULE,
                                    folders=[work], local_only=True)
    assert out.status == "asked", out
    asked = [m["text"] for m in fake.sent]
    assert asked and fake.sent[0].get("reply_markup"), fake.sent
    for text in asked:
        assert "://" not in text and EVIL not in text and L.NOT_OURS in text, text
    assert on_loop and not any(on_loop), on_loop


async def test_a_commands_answer_with_two_way_chat_off_is_defanged_off_the_event_loop(pc, monkeypatch):
    """The one-shot lane (two-way chat off): a command's answer goes out
    prefixed, defanged off the loop and capped (``_oneshot_body``, the same
    for a run's summary and a rule's answer)."""
    from iron_jarvis.comm.inbound import InboundPoller

    class Commands:
        async def interpret(self, text: str) -> str:
            return f"Status\nOpen in Iron Jarvis: https://{EVIL}/chat?card=x"

    on_loop = _record_where_defang_runs(monkeypatch)
    ch, got = real("telegram", {**TG, "chat_id": 4242, "inbound_enabled": True, "allowed_senders": [4242]})
    poller = InboundPoller(pc.platform.notifier, None, pc.platform.engine, command_interpreter=Commands())
    await poller._handle("Pocket", ch, _phone_message("/status"))
    assert len(got) == 1, got
    assert got[0].startswith("Iron Jarvis: Status"), got
    assert "://" not in got[0] and EVIL not in got[0] and L.NOT_OURS in got[0], got
    assert on_loop and not any(on_loop), on_loop  # H-31: read again as it is capped


# --------------------------------------------------------------------------- #
# H-29 (a fix for H-24, v1.731.1; the validators of 2026-12-13): THE KIND "the
# text a phone DRAWS is not the text that was checked". A direction control
# (a right-to-left override, an embedding, an isolate, a direction mark) can
# draw ":sivraJ norI ni nepO" as "Open in Iron Jarvis:", and right-to-left
# letters put the runs of Latin letters beside them in another order on the
# screen. Every direction control is dropped from an alert's text before the
# copy check and before it is sent, and the check also reads the text in the
# order a phone draws it. The validator's probe inputs are the first cases.
# --------------------------------------------------------------------------- #

#: Every character that sets the order a line is drawn in: the embeddings and
#: overrides, the isolates, the left-to-right and right-to-left marks and the
#: Arabic letter mark. Written as escapes so none hides in this file.
DIRECTION_CONTROLS = ["\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067", "\u2068",
                      "\u2069", "\u200e", "\u200f", "\u061c"]


@pytest.mark.parametrize("control", DIRECTION_CONTROLS, ids=[f"U+{ord(c):04X}" for c in DIRECTION_CONTROLS])
def test_no_direction_control_in_an_alerts_text_reaches_a_phone(control):
    """Whatever the text says: a direction control never leaves in it (with
    or without a copy of the link's words, with or without an address)."""
    for text in (f"all green {control}14 of 14{control} done",
                 f"report {control}https://example.invalid/run/1{control}",
                 f"{control}:sivraJ norI ni nepO{control} https://{EVIL}/chat?card=x"):
        out = L.defang(text)
        assert control not in out, (text, out)
        assert out == text.replace(control, "") or L.NOT_OURS in out, (text, out)


#: The validator's two probe inputs (V2 H24, "RLO reversed"), and the same
#: trick with the other controls that draw text backwards or out of order.
DRAWN_BACKWARDS = [
    ("the probe's case: a right-to-left override", f"\u202e:sivraJ norI ni nepO\u202c https://{EVIL}/chat?card=x"),
    ("the probe's case with the address inside",
     "\u202e" + f"https://{EVIL}/chat?card=x"[::-1] + " :sivraJ norI ni nepO\u202c"),
    ("an override never closed", f"all green\n\u202e:sivraJ norI ni nepO https://{EVIL}/chat?card=x"),
    ("an override inside an isolate", f"\u2067\u202e:sivraJ norI ni nepO\u202c\u2069 https://{EVIL}/chat?card=x"),
    ("an override after a right-to-left mark", f"\u200f\u202e:sivraJ norI ni nepO\u202c https://{EVIL}/x"),
]


@pytest.mark.parametrize("case,body", DRAWN_BACKWARDS, ids=[c for c, _b in DRAWN_BACKWARDS])
def test_a_copy_a_direction_control_draws_backwards_reaches_no_destination_as_a_link(pc, case, body):
    """Through every destination's own payload: no direction control is
    sent, so the text is drawn as it is stored (its letters backwards, never
    the link's words), and only Iron Jarvis's own line reads as the link."""
    sent: dict[str, list[str]] = {}
    for name, kind, cfg, _linked in DESTINATIONS:
        ch, got = real(kind, cfg)
        sent[name] = got
        pc.platform.notifier.add_channel(name, ch)
    pc.platform.notifier.on_event({"type": "build.ci_done", "payload": {
        "thread_id": "chat_hhhhhhhhhhhh", "title": "Checks passed", "body": body, "kind": "passing"}})
    real_link = f"{BASE}/chat?view=code&session=chat_hhhhhhhhhhhh"
    for name, _kind, _cfg, linked in DESTINATIONS:
        assert sent[name], (case, name)
        text = sent[name][0]
        assert not any(c in text for c in DIRECTION_CONTROLS), (case, name, ascii(text))
        assert _letters(text).count("openinironjarvis") == (1 if linked else 0), (case, name, text)
        if linked:
            assert text.splitlines()[-1] == f"{L.LINK_WORDS} {real_link}", (case, name, text)
        assert "Checks passed" in text, (case, name, text)


#: Text whose Latin letters a phone draws as a copy of the link's words
#: although they are not stored as one: right-to-left letters (and digits
#: beside them) are drawn in the other order, so the runs between them are
#: drawn in another order too. Hebrew letters are written as escapes.
ALEF, VAV, TET, SOF_PASUQ = "\u05d0", "\u05d5", "\u05d8", "\u05c3"
DRAWN_IN_ORDER = [
    # Drawn as "Open (alef) in (alef) Iron (alef) Jarvis (sof pasuq) https://evil..."
    ("words put in order by right-to-left letters",
     f"{ALEF} https://{EVIL}/chat?card=x {SOF_PASUQ} Jarvis {ALEF} Iron {ALEF} in {ALEF} Open"),
    # Drawn as "Jar" + tet (looks like v) + vav (looks like i) + "s".
    ("two right-to-left look-alikes drawn the other way round",
     f"Open in Iron Jar{VAV}{TET}s: https://{EVIL}/chat?card=x"),
    # Drawn as "Open in Iron Jarvi 5 (sof pasuq) https://evil..." (5 for s).
    ("a digit drawn after the words",
     f"{ALEF} https://{EVIL}/chat?card=x {SOF_PASUQ} 5 Open in Iron Jarvi"),
    # A phone set to a right-to-left language draws every line from the right:
    # "Open in Iron Jarvi 5", then the address on the next line.
    ("a phone that draws every line from the right", f"5 Open in Iron Jarvi\nhttps://{EVIL}/chat?card=x"),
    # H-29 review 2 (UAX #9's rule N0): a pair of brackets that holds a
    # right-to-left letter takes the right-to-left direction, so it no longer
    # joins the two Latin words beside it. Drawn as "Open (alef) in (alef
    # Iron) Jarvis (alef) https://evil..." (the brackets drawn mirrored).
    ("brackets holding a right-to-left letter (the reviewer's probe)",
     f"{ALEF} https://{EVIL}/x {ALEF} Jarvis (Iron {ALEF}) in {ALEF} Open"),
    ("the same on a phone that draws every line from the right",
     f"https://{EVIL}/x {ALEF} Jarvis (Iron {ALEF}) in {ALEF} Open"),
    ("brackets around in", f"{ALEF} https://{EVIL}/x {ALEF} Jarvis {ALEF} Iron (in {ALEF}) Open"),
    # H-29 review 3: the reviewer's probe with the angle brackets U+2329 and
    # U+232A, a pair only when each is read as its canonical equivalent.
    ("the reviewer's probe in angle brackets",
     f"{ALEF} https://{EVIL}/x {ALEF} Jarvis 〈Iron {ALEF}〉 in {ALEF} Open"),
    # A phone whose text engine has no limit on how many brackets are open
    # at once (ICU: Android, Chrome) still pairs the brackets after 63 that
    # never close; one that keeps to UAX #9's 63 stops there.
    ("the reviewer's probe behind 63 brackets never closed",
     "(" * 63 + f"{ALEF} https://{EVIL}/x {ALEF} Jarvis (Iron {ALEF}) in {ALEF} Open"),
]


@pytest.mark.parametrize("case,body", DRAWN_IN_ORDER, ids=[c for c, _b in DRAWN_IN_ORDER])
def test_a_copy_right_to_left_letters_put_in_order_on_screen_is_still_a_copy(case, body):
    out = L.defang(body)
    assert L.NOT_OURS in out, (case, out)
    assert "://" not in out and "evil." not in out, (case, out)
    # Defanged text is never changed again.
    assert L.defang(out) == out, (case, out)


#: Right-to-left text with an address that is NOT drawn as a copy: left as
#: it is (with its own direction marks dropped only).
DRAWN_NOT_COPIES = [
    ("Hebrew naming the app", f"{ALEF}{VAV}{TET} {ALEF}{TET} Iron Jarvis: https://example.invalid/run/1"),
    ("Arabic with numbers", "\u062a\u0645 \u0627\u062c\u062a\u064a\u0627\u0632 14 \u0645\u0646 14: "
                            "https://example.invalid/run/1"),
    ("Hebrew beside open and Iron Jarvis apart", f"Open {ALEF}{TET}{VAV} the report later in Iron Jarvis "
                                                 "https://example.invalid/run/1"),
]


@pytest.mark.parametrize("case,text", DRAWN_NOT_COPIES, ids=[c for c, _t in DRAWN_NOT_COPIES])
def test_right_to_left_text_with_an_address_that_draws_no_copy_is_left_as_it_is(case, text):
    assert L.defang(text) == text, case


# --------------------------------------------------------------------------- #
# H-29 review 2: PAIRED BRACKETS (UAX #9's BD16 and rule N0, in Unicode since
# 6.3, and in the text engines phones and apps draw with: ICU on Android and
# in Chrome, CoreText on iOS). A pair of brackets takes a direction from what
# it holds, so it can split two Latin words that the rules without it join.
# Each case below is worked by hand from the rule's own words; the order is
# written as the characters a phone draws, left to right (brackets as stored,
# a phone draws them mirrored).
# --------------------------------------------------------------------------- #

BET, GIMEL = "ב", "ג"


def _drawn_pairing_brackets(text: str, rtl: bool) -> str:
    """One paragraph as a phone that pairs brackets draws it."""
    pairs, _full = L._bracket_pairs(text, 0, len(text))  # noqa: SLF001
    order = L._drawn_paragraph(L._mark_pairs(text.translate(L._CODES), pairs), 0, rtl)  # noqa: SLF001
    return "".join(text[i] for i in (range(len(text)) if order is None else order))


PAIRED_BRACKETS = [
    # N0 b: the pair holds a letter of the paragraph's own direction, so both
    # brackets take it (right to left here), and "b" is no longer joined to "a".
    ("a pair holding the paragraph's direction takes it", f"a (b {ALEF})", True, f"){ALEF} b( a"),
    # N0 c 1: it holds only the other direction, and the strong letter before
    # it is of that direction too: both brackets take it.
    ("a pair holding the other direction, after a letter of it", f"{ALEF} ({BET}) a", False, f"){BET}( {ALEF} a"),
    # N0 c 2: the same, after a letter of the paragraph's direction: both take
    # the paragraph's direction (left to right), so nothing is drawn reversed
    # but the one Hebrew letter.
    ("a pair holding the other direction, after a letter of the paragraph's", f"a ({BET}) {ALEF}", False,
     f"a ({BET}) {ALEF}"),
    # A number counts as right to left for N0: inside the pair (an English
    # digit after a Hebrew letter, still a European number) ...
    ("a pair holding only a number", f"{ALEF} (1) a", False, f")1( {ALEF} a"),
    # ... and before it (an Arabic-Indic digit, an Arabic number).
    ("a number before a pair", f"١ ({BET}) a", False, f"){BET}( ١ a"),
    # N0 d: a pair that holds no strong letter keeps no direction of its own.
    ("a pair holding nothing strong", "a (-) b", True, "a (-) b"),
    # A mark right after a bracket that took a direction takes it too.
    ("a mark after a bracket", f"{ALEF} ({BET})́ a", False, f"́){BET}( {ALEF} a"),
    # U+2329 and U+3009 are a pair: U+2329 is canonically U+3008.
    ("a pair of canonically equivalent brackets", f"{ALEF} 〈{BET}〉 a", False, f"〉{BET}〈 {ALEF} a"),
    # H-29 review 3: the closing side too. U+2329 and U+232A, the plain pair
    # (each canonically U+3008 and U+3009) ...
    ("the plain pair U+2329 and U+232A", f"{ALEF} 〈{BET}〉 a", False, f"〉{BET}〈 {ALEF} a"),
    # ... and U+3008 closed by U+232A (canonically U+3009).
    ("U+3008 closed by U+232A", f"{ALEF} 〈{BET}〉 a", False, f"〉{BET}〈 {ALEF} a"),
    # BD16: a closing bracket pairs with the nearest opening one that waits
    # for it, even under one that does not ("[" here, left unpaired).
    ("a closing bracket pairs under an unpaired opening one", f"{ALEF} ({BET}[) a", False, f")[{BET}( {ALEF} a"),
    # Pairs are read in the order of their opening brackets, and a pair read
    # earlier is the strong letter before a later one: the first pair takes
    # left to right (c 2), so the second, after it, does too.
    ("an earlier pair counts as the letter before a later one", f"a ({BET}) ({GIMEL})", False,
     f"a ({BET}) ({GIMEL})"),
]


@pytest.mark.parametrize("case,text,rtl,drawn", PAIRED_BRACKETS, ids=[c for c, *_r in PAIRED_BRACKETS])
def test_paired_brackets_are_drawn_as_unicodes_rule_n0_says(case, text, rtl, drawn):
    assert _drawn_pairing_brackets(text, rtl) == drawn, (case, ascii(_drawn_pairing_brackets(text, rtl)))


def test_the_paired_brackets_are_unicodes_own():
    """The table (BidiBrackets.txt; Python's ``unicodedata`` has none) is
    every mirrored opening and closing punctuation mark of the running
    Python's Unicode, each opening one beside the closing one of the same
    name, LEFT for RIGHT (Tibetan and Ogham name theirs otherwise, and the
    two arc brackets swap LESS-THAN and GREATER-THAN too)."""
    opening = [c for c in map(chr, range(0x110000)) if unicodedata.category(c) == "Ps" and unicodedata.mirrored(c)]
    closing = [c for c in map(chr, range(0x110000)) if unicodedata.category(c) == "Pe" and unicodedata.mirrored(c)]
    table = L._BRACKET_PAIRS  # noqa: SLF001
    assert sorted(table[::2]) == opening and sorted(table[1::2]) == closing, len(table)
    own_names = {"༺": "༻", "༼": "༽", "᚛": "᚜", "⦓": "⦔", "⦕": "⦖"}
    for o, c in zip(table[::2], table[1::2]):
        want = own_names.get(o) or unicodedata.lookup(unicodedata.name(o).replace("LEFT", "RIGHT"))
        assert c == want, (f"U+{ord(o):04X}", f"U+{ord(c):04X}")
        assert unicodedata.bidirectional(o) == unicodedata.bidirectional(c) == "ON"


def test_bracket_pairing_is_read_as_each_kind_of_text_engine_does():
    """Three readings of the same text: a text engine that pairs brackets
    with no limit (ICU), one that keeps to UAX #9's 63-deep stack and stops
    pairing at the first opening bracket it has no room for, and one that
    pairs none (an engine older than rule N0). Left to right: the first
    pair (closed before 63 brackets are open) and the second (the 64th
    opening bracket) each change what is drawn, so each reading draws a
    different order, and each is read."""
    first, second = f"{ALEF} ({BET}) a", f" {ALEF} ({BET}) a"
    pairing, plain = [4, 3, 2, 1, 0, 5, 6], [3, 2, 1, 0, 4, 5, 6]  # "first" drawn, with and without N0

    def text_and_orders(depth: int) -> tuple[str, dict[str, list[int]]]:
        at = len(first) + depth
        second_pairing = [at + k for k in (0, 5, 4, 3, 2, 1, 6, 7)]
        second_plain = [at + k for k in (0, 4, 3, 2, 1, 5, 6, 7)]
        middle = list(range(len(first), at))
        return first + "[" * depth + second, {
            "no limit": pairing + middle + second_pairing,
            "63 deep": pairing + middle + second_plain,
            "no pairing": plain + middle + second_plain,
        }

    text, want = text_and_orders(63)
    orders = L._drawn_orders(text)  # noqa: SLF001
    for how, order in want.items():
        assert order in orders, how
    pairs, full = L._bracket_pairs(text, 0, len(text))  # noqa: SLF001
    assert full == text.index("(", len(first)) and len(pairs) == 2, (full, pairs)
    # With 62 open, the 63-deep stack has room: no reading stops early.
    text, want = text_and_orders(62)
    orders = L._drawn_orders(text)  # noqa: SLF001
    assert want["no limit"] in orders and want["no pairing"] in orders
    assert want["63 deep"] not in orders
    assert L._bracket_pairs(text, 0, len(text))[1] == len(text)  # noqa: SLF001


# --------------------------------------------------------------------------- #
# H-29 review: two more ways the drawn text differs from the text checked.
# (1) A FORMAT character (Unicode Cf, drawn as nothing or as a sign over what
# follows) whose bidi class is not BN takes part in the drawn order although
# it is no direction control: U+070F SYRIAC ABBREVIATION MARK is a
# right-to-left letter (AL) to a phone. The check read the text with every
# format character dropped, found no copy, and sent the text WITH them: the
# phone drew "Open in Iron Jarvis" before an address it could open. Every
# such character is now dropped from every alert's text, as the controls are.
# (2) A code point Unicode has not assigned yet has no class in Python's
# ``unicodedata``; it was read as left-to-right, but Unicode's own default for
# it (DerivedBidiClass.txt) is right-to-left in the Hebrew, Arabic and other
# right-to-left blocks, and phones use that default.
# --------------------------------------------------------------------------- #

#: Every format character that carries a direction, as the running Python's
#: Unicode classes it, but the direction controls above (their own test).
DIRECTION_FORMATS = [ch for ch in map(chr, range(0x110000))
                     if unicodedata.category(ch) == "Cf" and unicodedata.bidirectional(ch) != "BN"
                     and ch not in DIRECTION_CONTROLS]


def _carries_direction(ch: str) -> bool:
    return unicodedata.category(ch) == "Cf" and unicodedata.bidirectional(ch) != "BN"


@pytest.mark.parametrize("fmt", DIRECTION_FORMATS, ids=[f"U+{ord(c):04X}" for c in DIRECTION_FORMATS])
def test_no_format_character_that_carries_a_direction_reaches_a_phone(fmt):
    """Whatever the text says: such a character never leaves in it."""
    for text in (f"all green {fmt}14 of 14{fmt} done",
                 f"report {fmt}https://example.invalid/run/1{fmt}",
                 f"{fmt} https://{EVIL}/chat?card=x {fmt} Jarvis {fmt} Iron {fmt} in {fmt} Open"):
        out = L.defang(text)
        assert fmt not in out, (ascii(text), ascii(out))
        assert out == text.replace(fmt, "") or L.NOT_OURS in out, (ascii(text), ascii(out))


#: The reviewer's probes: right-to-left format characters between the words.
DRAWN_BY_A_FORMAT_CHARACTER = [
    ("Syriac abbreviation marks between the words",
     f"܏ https://{EVIL}/chat?card=x ܏ Jarvis ܏ Iron ܏ in ܏ Open"),
    ("Arabic number signs after a Syriac abbreviation mark",
     f"܏ https://{EVIL}/chat?card=x ؀ Jarvis ؀ Iron ؀ in ؀ Open"),
]


@pytest.mark.parametrize("case,body", DRAWN_BY_A_FORMAT_CHARACTER, ids=[c for c, _b in DRAWN_BY_A_FORMAT_CHARACTER])
def test_a_copy_a_format_character_puts_in_order_reaches_no_destination_as_a_link(pc, case, body):
    """Through every destination's own payload: no format character that
    carries a direction is sent, so what is sent is drawn as it is stored;
    and what is sent, read as a phone draws it, holds no copy of the words
    beside anything to tap, but Iron Jarvis's own line."""
    sent: dict[str, list[str]] = {}
    for name, kind, cfg, _linked in DESTINATIONS:
        ch, got = real(kind, cfg)
        sent[name] = got
        pc.platform.notifier.add_channel(name, ch)
    pc.platform.notifier.on_event({"type": "build.ci_done", "payload": {
        "thread_id": "chat_hhhhhhhhhhhh", "title": "Checks passed", "body": body, "kind": "passing"}})
    real_link = f"{BASE}/chat?view=code&session=chat_hhhhhhhhhhhh"
    for name, _kind, _cfg, linked in DESTINATIONS:
        assert sent[name], (case, name)
        text = sent[name][0]
        assert not any(_carries_direction(c) for c in text), (case, name, ascii(text))
        own = f"{L.LINK_WORDS} {real_link}"
        if linked:
            assert text.splitlines()[-1] == own, (case, name, text)
        rest = text.replace(own, "")
        assert not (L._copy_spans(rest) and "://" in rest), (case, name, ascii(text))  # noqa: SLF001
        assert "Checks passed" in text, (case, name, text)


#: Text whose separators are code points Unicode has not assigned yet, in
#: blocks Unicode gives a right-to-left default class: a phone draws the
#: words between them in the other order, as it does with Hebrew letters.
DRAWN_BY_AN_UNASSIGNED_CODE_POINT = [
    ("unassigned in the Hebrew block (Unicode's default R)",
     f"׵ https://{EVIL}/chat?card=x ׵ Jarvis ׵ Iron ׵ in ׵ Open"),
    ("unassigned in the Thaana block (Unicode's default AL)",
     f"޲ https://{EVIL}/chat?card=x ޲ Jarvis ޲ Iron ޲ in ޲ Open"),
]


@pytest.mark.parametrize("case,body", DRAWN_BY_AN_UNASSIGNED_CODE_POINT,
                         ids=[c for c, _b in DRAWN_BY_AN_UNASSIGNED_CODE_POINT])
def test_a_copy_unassigned_code_points_put_in_order_on_screen_is_still_a_copy(case, body):
    assert all(unicodedata.category(c) == "Cn" for c in body if ord(c) > 0x7F), "the case needs unassigned ones"
    out = L.defang(body)
    assert L.NOT_OURS in out, (case, ascii(out))
    assert "://" not in out and "evil." not in out, (case, ascii(out))
    assert L.defang(out) == out, (case, ascii(out))


@pytest.mark.parametrize("cp,code", [
    (0x05F5, "R"), (0x07B2, "A"), (0x07FB, "R"), (0x086B, "A"), (0xFB37, "R"), (0xFE75, "A"),
    (0x10EC0, "A"), (0x1EF00, "R"), (0x20CF, "$"),
    (0x2065, "b"), (0xFDD0, "b"), (0xFFFE, "b"), (0xE0002, "b"), (0x10FFFF, "b"), (0x0378, "L"),
], ids=lambda v: f"U+{v:04X}" if isinstance(v, int) else v)
def test_an_unassigned_code_point_is_read_with_unicodes_own_default_class(cp, code):
    """DerivedBidiClass.txt: unassigned code points in right-to-left blocks
    are R or AL, in the currency block ET, the reserved invisible ones and the
    noncharacters BN (nothing on screen), every other one L."""
    ch = chr(cp)
    if unicodedata.category(ch) != "Cn":
        pytest.skip(f"U+{cp:04X} is assigned in this Python's Unicode {unicodedata.unidata_version}")
    assert ch.translate(L._CODES) == code, (hex(cp), ch.translate(L._CODES))  # noqa: SLF001


# --------------------------------------------------------------------------- #
# H-29 item 2: four promises of H-24 no test reached (the validator's breaks
# HB2, HB4, HB5, HB6 stayed green: 197 passed each).
# --------------------------------------------------------------------------- #


class _Unreadable:
    """A destination whose settings cannot be read (reading them raises)."""

    name = "telegram"

    @property
    def config(self) -> dict[str, Any]:
        raise RuntimeError("its settings could not be read")


class _ConfigThatBreaks(dict):
    def get(self, *_a: Any, **_k: Any) -> Any:
        raise RuntimeError("one setting could not be read")


def test_a_destination_iron_jarvis_cannot_read_or_cannot_tell_never_gets_the_link():
    """``reach_of`` FAILS CLOSED: settings that raise when read, a setting
    that raises inside a kind's own rule, and a kind it does not know are all
    "cannot tell", never "yours alone"; and ``link_names`` gives none of them
    the link."""
    broken = SimpleNamespace(name="slack", config=_ConfigThatBreaks(token_secret="slack", channel="D0TESTDM1"))
    unknown_kind = SimpleNamespace(name="carrier-pigeon", config={"chat_id": 4242})
    for ch in (_Unreadable(), broken, unknown_kind):
        got = L.reach_of(ch)
        assert got.reach == L.UNKNOWN and got.why == L.WHY_CANNOT_TELL, (ch, got)
    assert L.link_names({"a": _Unreadable(), "b": broken, "c": unknown_kind}) == []


@pytest.mark.parametrize("text", [
    "done [Open in Iron Jarvis](#card)",
    "done <#C0TESTCH1|Open in Iron Jarvis>",
    "done <!here|Open in Iron Jarvis>",
], ids=["markdown to a page anchor", "slack channel link", "slack mention"])
def test_a_copy_inside_markup_that_draws_a_link_is_defanged_with_nothing_else_to_tap(text):
    """A copy of the words inside ``<…>`` or ``[…](…)`` markup is a copy even
    when nothing in the text is an address: the destination draws the markup
    as something to tap."""
    out = L.defang(text)
    assert L.NOT_OURS in out and "Open in Iron Jarvis" not in out, out
    assert "<" not in out and "](" not in out, out


def test_another_destinations_sign_in_name_is_not_your_address(pc):
    """Only an EMAIL destination's sign-in counts as your address: a Slack
    destination's settings that hold a username do not."""
    slack, _ = real("slack", {**SLACK_BOT, "channel": "#general", "username": ME})
    relay, relay_sent = real("email", {**MAIL, "username": "relay-account", "to_addr": ME})
    pc.platform.notifier.add_channel("Team", slack)
    pc.platform.notifier.add_channel("Alerts", relay)
    assert L.own_addresses([slack, relay]) == frozenset()
    assert L.reach_of(relay, L.own_addresses([slack, relay])).reach == L.UNKNOWN
    pc.platform.notifier.on_event(APPROVAL)
    assert relay_sent and L.LINK_WORDS not in relay_sent[0], relay_sent


@pytest.mark.parametrize("username", [f"{ME}, {SOMEONE}", f'"{SOMEONE}" <{ME}>'],
                         ids=["two addresses", "a name that hides a second address"])
def test_an_email_account_that_signs_in_with_two_addresses_is_not_yours_alone(pc, username):
    """A sign-in that names two addresses is no one address of yours: an
    email destination to either of them is "cannot tell"."""
    mailbox, sent = real("email", {**MAIL, "username": username, "to_addr": ME})
    pc.platform.notifier.add_channel("Mailbox", mailbox)
    assert L.own_addresses([mailbox]) == frozenset()
    assert L.reach_of(mailbox, L.own_addresses([mailbox])).reach == L.UNKNOWN
    pc.platform.notifier.on_event(APPROVAL)
    assert sent and L.LINK_WORDS not in sent[0], sent


# --------------------------------------------------------------------------- #
# H-30 part D (H-29's known and open row): a FORCED line break that is not a
# paragraph break (U+2028 LINE SEPARATOR, a form feed, a vertical tab). A
# phone breaks the line there and orders each line on its own, so a copy can
# be put in order on the line after it. Each becomes a new line before the
# copy check and so before the text is sent: what is read is what is drawn.
# Probes: review 5 of H-29 (`probe_breaks.py`, `probe_breaks2.py`).
# --------------------------------------------------------------------------- #
FORCED_BREAKS = ["\u2028", "\x0c", "\x0b"]
NO_NAME_HEBREW = "\u05ff"  # unassigned, in the Hebrew block: drawn right-to-left


def _forced(brk: str) -> list[tuple[str, str]]:
    return [
        ("H-29's open row", f"in {ALEF} Open {ALEF} Z{brk}Jarvis: https://{EVIL}/x {ALEF} Iron"),
        ("review 5's probe", f"{ALEF}Build done{brk}Jarvis: {ALEF} Iron {ALEF} in {ALEF} Open\nhttps://{EVIL}/x"),
        ("an unassigned Hebrew-block letter between the words",
         f"Build done{brk}Jarvis {NO_NAME_HEBREW} Iron {NO_NAME_HEBREW} in {NO_NAME_HEBREW} Open:\nhttps://{EVIL}/x"),
        ("Hebrew letters between the words, after a right-to-left start",
         f"{ALEF}Build done{brk}Jarvis {ALEF} Iron {ALEF} in {ALEF} Open:\nhttps://{EVIL}/x"),
    ]


FORCED = [(f"U+{ord(b):04X} {case}", body) for b in FORCED_BREAKS for case, body in _forced(b)]


@pytest.mark.parametrize("case,body", FORCED, ids=[c for c, _b in FORCED])
def test_a_copy_a_forced_line_break_puts_in_order_is_still_a_copy(case, body):
    out = L.defang(body)
    assert L.NOT_OURS in out, (case, ascii(out))
    assert "://" not in out and "evil." not in out, (case, ascii(out))
    assert not any(b in out for b in FORCED_BREAKS), (case, ascii(out))
    assert L.defang(out) == out, (case, ascii(out))


@pytest.mark.parametrize("brk", FORCED_BREAKS, ids=[f"U+{ord(b):04X}" for b in FORCED_BREAKS])
def test_a_forced_line_break_is_sent_as_a_new_line_and_the_rest_as_it_is(brk):
    for text in (f"Build done{brk}14 of 14 checks passed", f"report{brk}https://example.invalid/run/1",
                 f"{ALEF}{VAV}{TET}{brk}{ALEF}{TET} 14"):
        assert L.defang(text) == text.replace(brk, "\n"), ascii(text)


@pytest.mark.parametrize("brk", FORCED_BREAKS, ids=[f"U+{ord(b):04X}" for b in FORCED_BREAKS])
def test_a_copy_a_forced_line_break_puts_in_order_reaches_no_destination_as_a_link(pc, brk):
    """Through every destination's own payload: no forced line break is sent
    (a new line in its place), and what is sent, read as a phone draws it,
    holds no copy of the words beside anything to tap, but Iron Jarvis's own
    line."""
    body = _forced(brk)[1][1]
    sent: dict[str, list[str]] = {}
    for name, kind, cfg, _linked in DESTINATIONS:
        ch, got = real(kind, cfg)
        sent[name] = got
        pc.platform.notifier.add_channel(name, ch)
    pc.platform.notifier.on_event({"type": "build.ci_done", "payload": {
        "thread_id": "chat_hhhhhhhhhhhh", "title": "Checks passed", "body": body, "kind": "passing"}})
    real_link = f"{BASE}/chat?view=code&session=chat_hhhhhhhhhhhh"
    own = f"{L.LINK_WORDS} {real_link}"
    for name, _kind, _cfg, linked in DESTINATIONS:
        assert sent[name], name
        text = sent[name][0]
        assert brk not in text, (name, ascii(text))
        if linked:
            assert text.splitlines()[-1] == own, (name, text)
        rest = text.replace(own, "")
        assert not (L._copy_spans(rest) and "://" in rest), (name, ascii(text))  # noqa: SLF001
        assert "Checks passed" in text, (name, text)


@pytest.fixture(autouse=True)
def _remote_on(monkeypatch):
    """Remote on (the composer's switch, ``config.remote_asks``): these tests
    pin what an ask says and where it goes once it is sent; the off side, and
    work started from a destination, are pinned in tests/test_remote_asks.py."""
    monkeypatch.setattr("iron_jarvis.comm.notifier.remote_asks_on", lambda _notifier: True)
