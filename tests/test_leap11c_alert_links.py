"""Next leaps 11-c (D-11.3): an alert on your phone destination ends with a
link that opens that chat, that coding session, that card or that night in
Iron Jarvis on your paired phone.

Driven through the real app (``create_app``), its real notifier and event
bus, and, for the card, the real phone door in front of the real app. The
stand-ins: the destinations (a phone-kind stand-in that records what it was
sent, never a real Telegram), the network (this PC's Tailscale address, read
by ``phone/network.tailscale_addresses``) and, where a page is opened, the
dashboard behind the door.

  L1 the plan's "done": an approval alert's link, opened on a paired phone,
     reaches the page with that card, and the bell's own list (through the
     same door) has that card.
  L2 every kind of page an alert names is one the door lets a phone open,
     and a page it does not (a run's own page, Build › Code) is never linked.
  L3 no link unless a paired phone can open it: the door closed or not
     running, no phone paired or every phone switched off, no Tailscale.
  L4 the secure address, when the door has one, is the link's address.
  L5 Local only work: its title line only, and the link.
  L6 every door that sends such an alert carries it: the notifier's alerts,
     the approval line with its buttons, a chat turn's failure held until the
     turn ends, and a schedule's outcome line when it reports to a chat.
  L7 only a phone destination gets the link ("This PC" and the stand-ins
     never), and every kind of destination is classed.
  L8 (review round 1) a link opened where the phone's sign-in is not (a
     browser of Telegram's or Slack's own, or a web mail page's link, opened
     without it): the pairing page says why and offers "Open the page" (only
     a page of this door the phone opens, escaped), which a browser that
     holds the sign-in opens; every kind of page an alert links to gets it.
"""

from __future__ import annotations

import inspect
from html import escape as html_escape
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from iron_jarvis.comm import channels as CH
from iron_jarvis.comm.channels import MockChannel
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import links as L
from iron_jarvis.phone import network as N
from iron_jarvis.phone import secure as S
from iron_jarvis.phone.door import PhoneDoor

INSTALL = "install-word-for-the-link-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
BASE = f"http://{PC}:8789"


class PhoneKind(MockChannel):
    """A phone destination stand-in (its kind is Telegram's, set to a private
    chat: H-24 links only a destination that reaches you alone); it records
    the words and the buttons it was given and sends nothing anywhere."""

    name = "telegram"

    def __init__(self, config: dict[str, Any] | None = None, *a: Any, **k: Any) -> None:
        super().__init__({"chat_id": 4242} if config is None else config, *a, **k)
        self.buttons: list[Any] = []

    def send(self, message: str, **kw: Any) -> dict[str, Any]:
        self.buttons.append(kw.get("buttons"))
        return super().send(message, **kw)


class FakeDoor:
    """The door's state as ``links.door_address`` reads it."""

    def __init__(self, *, running: bool = True, on: bool = True, port: int = 8789) -> None:
        self.running = running
        self.on = on
        self.port = port

    def wanted(self) -> tuple[bool, int]:
        return self.on, self.port


@pytest.fixture
def pc(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    monkeypatch.setattr(N, "tailscale_addresses", lambda: [PC])
    S.forget_cache()
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    phone = PhoneKind()
    other = MockChannel()
    platform.notifier.add_channel("pocket", phone)
    platform.notifier.add_channel("stand-in", other)
    platform.notifier.event_types.add("chat.turn_finished")
    platform.notifier.event_types.add("build.turn_finished")
    platform.phone_door = FakeDoor()
    D.store_for(platform).add("Pocket", user_agent="test", address=PHONE)
    yield SimpleNamespace(app=app, platform=platform, phone=phone, other=other)
    S.forget_cache()


def _ev(etype: str, payload: dict[str, Any], session_id: str | None = None) -> dict[str, Any]:
    return {"type": etype, "payload": payload, "session_id": session_id}


def _last(ch: MockChannel) -> str:
    assert ch.sent, "nothing was sent"
    return ch.sent[-1]


def _link_line(text: str) -> str:
    lines = text.splitlines()
    assert lines[-1].startswith(L.LINK_WORDS), text
    return lines[-1][len(L.LINK_WORDS):].strip()


# --------------------------------------------------------------------------- #
# L1 the plan's done: an approval alert's link lands on that card
# --------------------------------------------------------------------------- #


async def test_an_approval_alerts_link_opened_on_the_paired_phone_lands_on_that_card(pc):
    platform = pc.platform
    approval_id, fut = platform.approvals.request("write_file", {"path": "notes.txt"}, session_id="run_1")
    try:
        await platform.event_bus.publish(
            "approval.requested", {"approval_id": approval_id, "tool": "write_file", "timeout_s": 0},
            session_id="run_1",
        )
        line = _last(pc.phone)
        link = _link_line(line)
        assert link == f"{BASE}/chat?card={approval_id}", line
        # The stand-in that is no phone destination gets the line alone.
        assert pc.other.sent and L.LINK_WORDS not in pc.other.sent[-1]

        # The link, opened on the paired phone, through the REAL door.
        seen: list[str] = []

        def dashboard(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url.raw_path, "latin-1"))
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  stream=httpx.ByteStream(b"<html>chat</html>"))

        door = PhoneDoor(platform, pc.app)
        door._http = httpx.AsyncClient(transport=httpx.MockTransport(dashboard), base_url="http://127.0.0.1:8788")
        transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
        async with httpx.AsyncClient(transport=transport, base_url=BASE, follow_redirects=False) as c:
            code, _ = door.codes.make()
            paired = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": BASE})
            assert paired.status_code == 303, paired.text
            path = link[len(BASE):]
            page = await c.get(path)
            assert page.status_code == 200, page.text
            assert seen == [f"/chat?card={approval_id}"], seen
            # The bell reads the waiting cards through the same door: that
            # card is among them, answerable there.
            pending = await c.get("/api/chat/approvals/pending")
            assert pending.status_code == 200, pending.text
            assert approval_id in {a.get("id") for a in pending.json()["approvals"]}, pending.json()
        await door._http.aclose()
    finally:
        if not fut.done():
            fut.cancel()


# --------------------------------------------------------------------------- #
# L2 every page an alert names opens on the phone; no other is linked
# --------------------------------------------------------------------------- #

PAGES = [
    (_ev("approval.requested", {"approval_id": "apr_1", "tool": "write_file"}, "run_1"), "/chat?card=apr_1"),
    (_ev("approval.requested", {"approval_id": "apr_2", "surface": "build", "thread_id": "chat_c1"}),
     "/chat?view=code&session=chat_c1"),
    (_ev("build.turn_finished", {"thread_id": "chat_c2"}), "/chat?view=code&session=chat_c2"),
    (_ev("build.turn_stalled", {}, "build:chat_c3"), "/chat?view=code&session=chat_c3"),
    (_ev("build.ci_done", {"thread_id": "chat_c4", "kind": "passing"}), "/chat?view=code&session=chat_c4"),
    (_ev("build.night_summary", {"night": "2026-12-10"}), "/chat?view=code&night=2026-12-10"),
    (_ev("chat.turn_finished", {"thread_id": "chat_t1"}), "/chat?thread=chat_t1"),
    (_ev("provider.failed", {"thread_id": "chat_t2", "chat_surface": "chat"}), "/chat?thread=chat_t2"),
    (_ev("provider.failed", {"thread_id": "chat_t3", "chat_surface": "build"}), "/chat?view=code&session=chat_t3"),
    (_ev("session.completed", {"status": "failed", "chat_thread_id": "chat_t4"}, "run_9"), "/chat?thread=chat_t4"),
    (_ev("remote.message", {"chat_thread_id": "chat_t5", "kind": "done"}), "/chat?thread=chat_t5"),
]

NO_PAGE = [
    _ev("approval.requested", {"approval_id": "apr_3", "surface": "build_app", "thread_id": "x"}),
    _ev("build.turn_finished", {"thread_id": "x", "surface": "build_app"}),
    _ev("build.turn_finished", {}, "build_app:x"),
    _ev("session.completed", {"status": "failed"}, "run_9"),
    _ev("review.requested", {"review_id": "r1"}),
    _ev("workflow.completed", {"status": "failed"}),
    _ev("goal.tripped", {"name": "Tidy"}),
    _ev("remote.message", {"thread_id": "room_1"}),
    _ev("build.night_summary", {}),
    _ev("approval.requested", {"tool": "write_file"}),
]


@pytest.mark.parametrize("event,path", PAGES, ids=[e["type"] + ":" + p for e, p in PAGES])
def test_every_page_an_alert_names_is_one_the_phone_opens(event, path):
    assert L.page_path(event) == path
    assert L.opens_on_phone(path), path


@pytest.mark.parametrize("event", NO_PAGE, ids=[str(i) for i in range(len(NO_PAGE))])
def test_an_alert_about_a_page_the_phone_does_not_open_has_no_page(event):
    assert L.page_path(event) == ""


def test_a_page_the_phone_cannot_open_is_never_linked(pc, monkeypatch):
    event = PAGES[0][0]
    assert L.page_link(pc.platform, event) == f"{BASE}/chat?card=apr_1"
    for elsewhere in ("/sessions/run_1", "/terminals?view=code&code=x", "//other.example/chat", "http://x/chat"):
        monkeypatch.setattr(L, "page_path", lambda _e, p=elsewhere: p)
        assert L.page_link(pc.platform, event) == "", elsewhere


def test_a_link_carries_ids_only_never_the_works_words():
    event = _ev("chat.turn_finished", {"thread_id": "chat_t1", "title": "Secret plan for Tuesday"})
    assert L.page_path(event) == "/chat?thread=chat_t1"
    # An id that is not a plain id is not linked at all.
    assert L.page_path(_ev("chat.turn_finished", {"thread_id": "a b"})) == ""
    assert L.page_path(_ev("chat.turn_finished", {"thread_id": 12})) == ""
    assert L.page_path(_ev("chat.turn_finished", {"thread_id": "x/../y&view=1"})) == "/chat?thread=x%2F..%2Fy%26view%3D1"


# --------------------------------------------------------------------------- #
# L3 no link unless a paired phone can open it
# --------------------------------------------------------------------------- #

APPROVAL = _ev("approval.requested", {"approval_id": "apr_9", "tool": "write_file"}, "run_1")


def _send_and_read(pc) -> str:
    pc.platform.notifier.on_event(APPROVAL)
    return _last(pc.phone)


def test_with_a_paired_phone_and_the_door_open_the_line_ends_with_the_link(pc):
    assert _link_line(_send_and_read(pc)) == f"{BASE}/chat?card=apr_9"


@pytest.mark.parametrize("why", ["no door", "not running", "switched off in settings", "no tailscale",
                                 "no phone", "every phone switched off", "phone idle"])
def test_no_link_unless_a_paired_phone_can_open_it(pc, monkeypatch, why):
    store = D.store_for(pc.platform)
    if why == "no door":
        pc.platform.phone_door = None
    elif why == "not running":
        pc.platform.phone_door = FakeDoor(running=False)
    elif why == "switched off in settings":
        pc.platform.phone_door = FakeDoor(on=False)
    elif why == "no tailscale":
        monkeypatch.setattr(N, "tailscale_addresses", lambda: [])
    elif why == "no phone":
        for p in store.list():
            store.remove(p["id"])
    elif why == "every phone switched off":
        for p in store.list():
            store.switch_off(p["id"])
    elif why == "phone idle":
        later = datetime.now(timezone.utc) + timedelta(days=D.IDLE_DAYS + 1)
        monkeypatch.setattr(store, "_clock", lambda: later)
    line = _send_and_read(pc)
    assert L.LINK_WORDS not in line, (why, line)
    assert "http" not in line, (why, line)


# --------------------------------------------------------------------------- #
# L4 the secure address
# --------------------------------------------------------------------------- #


def test_the_secure_address_is_the_links_address_when_the_door_has_one(pc):
    name = "desk.tail1234.ts.net"
    S._save(S._home(pc.platform), {"name": name, "port": 8789, "target": f"http://{PC}:8789"})
    assert _link_line(_send_and_read(pc)) == f"https://{name}/chat?card=apr_9"
    # A record for another port (the door moved since) is not used.
    S._save(S._home(pc.platform), {"name": name, "port": 8790, "target": f"http://{PC}:8790"})
    assert _link_line(_send_and_read(pc)) == f"{BASE}/chat?card=apr_9"


# --------------------------------------------------------------------------- #
# L5 Local only: the title line only, and the link
# --------------------------------------------------------------------------- #


def test_local_only_work_gets_its_title_line_only_and_the_link(pc):
    pc.platform.notifier.on_event(_ev(
        "build.turn_finished",
        {"thread_id": "chat_lo", "title": "Quarterly secret plan", "local_only": True, "seconds": 900},
    ))
    line = _last(pc.phone)
    assert "Quarterly secret plan" not in line, line
    assert _link_line(line) == f"{BASE}/chat?view=code&session=chat_lo", line


# --------------------------------------------------------------------------- #
# L6 every door that sends such an alert carries it
# --------------------------------------------------------------------------- #


def test_the_approval_line_keeps_its_buttons_and_gains_the_link(pc, monkeypatch):
    rows = {"pocket": [("Approve", "a"), ("Deny", "d")]}
    monkeypatch.setattr(type(pc.platform.notifier), "_approval_buttons", lambda self, targets, payload: rows)
    pc.platform.notifier.on_event(APPROVAL)
    assert _link_line(_last(pc.phone)) == f"{BASE}/chat?card=apr_9"
    assert pc.phone.buttons[-1] == rows["pocket"]
    assert pc.other.sent and L.LINK_WORDS not in pc.other.sent[-1]


def test_a_chat_turns_failure_has_the_chats_link_now_and_when_held_to_the_turns_end(pc, monkeypatch):
    from iron_jarvis.daemon import durable_turns

    failed = _ev("provider.failed", {"provider": "anthropic", "error": "ProviderError: down",
                                     "turn_id": "turn_1", "thread_id": "chat_f1"})
    pc.platform.notifier.on_event(failed)  # no turn held here: said now
    assert _link_line(_last(pc.phone)) == f"{BASE}/chat?thread=chat_f1"

    held: list[Any] = []

    def after_turn(turn_id: str, fn) -> bool:
        held.append(fn)
        return True

    monkeypatch.setattr(durable_turns, "after_turn", after_turn)
    before = len(pc.phone.sent)
    pc.platform.notifier.on_event({**failed, "payload": {**failed["payload"], "turn_id": "turn_2"}})
    assert len(pc.phone.sent) == before and held, "held until the turn ends"
    held[0]("error", False)
    assert _link_line(_last(pc.phone)) == f"{BASE}/chat?thread=chat_f1"


def test_a_schedule_that_reports_to_a_chat_ends_its_line_with_that_chats_link(pc):
    from fastapi.testclient import TestClient

    platform = pc.platform
    steps = [{"name": "Check", "kind": "tool", "tool": "read_file", "args": {"path": "no-such-file.txt"}}]
    with TestClient(pc.app, headers={"Authorization": f"Bearer {INSTALL}"}) as client:
        r = client.post("/workflows", json={"name": "Tidy", "steps": steps})
        assert r.status_code < 300, r.text
        # The app's start made its own (closed) door: this PC's door is open.
        platform.phone_door = FakeDoor()
        platform.scheduler.add_task("tidy", "0 3 * * *", kind="workflow", payload={"workflow": "Tidy"},
                                    chat_thread_id="chat_s1")
        platform.scheduler.add_task("plain", "0 4 * * *", kind="workflow", payload={"workflow": "Tidy"})
        before, other_before = len(pc.phone.sent), len(pc.other.sent)
        r = client.post("/schedules/tidy/run")
        assert r.status_code == 200, r.text
        lines = [s for s in pc.phone.sent[before:] if s.startswith("Schedule “tidy”")]
        assert len(lines) == 1, pc.phone.sent[before:]
        assert _link_line(lines[0]) == f"{BASE}/chat?thread=chat_s1", lines[0]
        others = [s for s in pc.other.sent[other_before:] if s.startswith("Schedule “tidy”")]
        assert len(others) == 1 and L.LINK_WORDS not in others[0], others
        before = len(pc.phone.sent)
        r = client.post("/schedules/plain/run")
        assert r.status_code == 200, r.text
        plain = [s for s in pc.phone.sent[before:] if s.startswith("Schedule “plain”")]
        assert len(plain) == 1 and L.LINK_WORDS not in plain[0], plain


#: Review round 2: the schedule's OTHER door. A run that ends without raising
#: (done, or finished with a failed step it skipped) reaches
#: ``_fire``'s outcome line, not its error line: each ends with the chat's link.
FINISHED_RUNS = [
    ("done", [{"name": "Say", "kind": "notify", "message": "Tidied the notes."}]),
    ("finished, but part of it failed", [
        {"name": "Check", "kind": "tool", "tool": "read_file", "args": {"path": "no-such-file.txt"},
         "on_failure": "skip"},
        {"name": "Say", "kind": "notify", "message": "Tidied the notes."},
    ]),
]


@pytest.mark.parametrize("head,steps", FINISHED_RUNS, ids=["done", "part failed"])
def test_a_schedule_whose_run_finishes_ends_its_outcome_line_with_that_chats_link(pc, head, steps):
    from fastapi.testclient import TestClient

    from iron_jarvis.scheduling import run_outcome as RO

    platform = pc.platform
    with TestClient(pc.app, headers={"Authorization": f"Bearer {INSTALL}"}) as client:
        r = client.post("/workflows", json={"name": "Tidy", "steps": steps})
        assert r.status_code < 300, r.text
        platform.phone_door = FakeDoor()
        platform.scheduler.add_task("tidy", "0 3 * * *", kind="workflow", payload={"workflow": "Tidy"},
                                    chat_thread_id="chat_s2")
        before, other_before = len(pc.phone.sent), len(pc.other.sent)
        r = client.post("/schedules/tidy/run")
        assert r.status_code == 200, r.text
        lines = [s for s in pc.phone.sent[before:] if s.startswith("Schedule “tidy”")]
        assert len(lines) == 1, pc.phone.sent[before:]
        # The outcome line (its head is the run's own verdict), never the error line.
        assert lines[0].startswith(f"Schedule “tidy”: {head} "), lines[0]
        assert RO.delivery_head("error") not in lines[0].splitlines()[0], lines[0]
        assert _link_line(lines[0]) == f"{BASE}/chat?thread=chat_s2", lines[0]
        others = [s for s in pc.other.sent[other_before:] if s.startswith("Schedule “tidy”")]
        assert len(others) == 1 and L.LINK_WORDS not in others[0], others


# --------------------------------------------------------------------------- #
# L7 only a phone destination gets it; every kind of destination is classed
# --------------------------------------------------------------------------- #


def test_every_kind_of_destination_is_classed_and_only_a_phone_destination_gets_the_link():
    kinds = {
        getattr(obj, "name", "")
        for _n, obj in inspect.getmembers(CH, inspect.isclass)
        if issubclass(obj, CH.Channel) and obj is not CH.Channel and obj.__module__ == CH.__name__
    }
    assert kinds, "no destination kinds found"
    unclassed = kinds - L.PHONE_KINDS - L.NOT_PHONE_KINDS
    assert not unclassed, f"class these destination kinds in phone/links: {sorted(unclassed)}"
    assert not (L.PHONE_KINDS & L.NOT_PHONE_KINDS)
    assert {"telegram", "slack", "discord", "email"} <= L.PHONE_KINDS
    assert {"desktop", "mock", "console"} <= L.NOT_PHONE_KINDS
    assert L.is_phone_destination(PhoneKind()) and not L.is_phone_destination(MockChannel())
    assert not L.is_phone_destination(CH.DesktopChannel()) and not L.is_phone_destination(None)


def test_this_pc_never_gets_the_link(pc, monkeypatch):
    sunk: list[str] = []
    monkeypatch.setattr(CH.DesktopChannel, "sink", lambda title, message: sunk.append(message))
    pc.platform.notifier.add_channel("this-pc", CH.DesktopChannel())
    pc.platform.notifier.on_event(_ev("chat.turn_finished", {"thread_id": "chat_d1", "seconds": 900}))
    assert _link_line(_last(pc.phone)) == f"{BASE}/chat?thread=chat_d1"
    assert sunk and all(L.LINK_WORDS not in s for s in sunk), sunk


# --------------------------------------------------------------------------- #
# L8 (review round 1) a link opened where the phone's sign-in is not
# --------------------------------------------------------------------------- #


def _door_with_dashboard(pc) -> tuple[PhoneDoor, list[str]]:  # noqa: ANN001
    seen: list[str] = []

    def dashboard(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url.raw_path, "latin-1"))
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=httpx.ByteStream(b"<html>ok</html>"))

    door = PhoneDoor(pc.platform, pc.app)
    door._http = httpx.AsyncClient(transport=httpx.MockTransport(dashboard), base_url="http://127.0.0.1:8788")
    return door, seen


def _client(door: PhoneDoor) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    return httpx.AsyncClient(transport=transport, base_url=BASE, follow_redirects=False)


async def test_a_link_opened_without_the_phones_sign_in_says_why_and_offers_the_page_again(pc):
    """A browser of Telegram's or Slack's own holds no sign-in, and a web
    mail page's link is opened without it (it is sent only from the door's
    own pages): the pairing page says why, and "Open the page", a link from
    the door's own page, opens the card in the browser that holds it."""
    from iron_jarvis.phone import door as DOOR

    door, seen = _door_with_dashboard(pc)
    path = "/chat?card=apr_1"
    async with _client(door) as signed_in, _client(door) as elsewhere:
        code, _ = door.codes.make()
        r = await signed_in.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": BASE})
        assert r.status_code == 303, r.text
        # The link with no sign-in: the pairing page, told which page it was.
        r = await elsewhere.get(path)
        assert r.status_code == 303
        assert r.headers["location"] == "/pair?why=link&next=%2Fchat%3Fcard%3Dapr_1", r.headers
        page = await elsewhere.get(r.headers["location"])
        assert page.status_code == 200
        body = page.text
        assert html_escape(DOOR.LINKED) in body
        assert f'<a class="b" href="{html_escape(path)}">{DOOR.OPEN_AGAIN}</a>' in body, body
        assert 'action="/pair"' in body, "a new code can still be typed"
        # "Open the page" in the browser that holds the sign-in opens the card.
        opened = await signed_in.get(path)
        assert opened.status_code == 200, opened.text
        assert seen == [path], seen
        # Where there is no sign-in it comes back to the same page (a press
        # each time, never a loop).
        again = await elsewhere.get(path)
        assert again.status_code == 303 and again.headers["location"].startswith("/pair?why=link&next=")
    await door._http.aclose()


@pytest.mark.parametrize("event,path", PAGES, ids=[e["type"] + ":" + p for e, p in PAGES])
async def test_every_kind_of_alert_link_opened_without_the_sign_in_is_offered_again(pc, event, path):
    from urllib.parse import quote

    door, _seen = _door_with_dashboard(pc)
    async with _client(door) as c:
        r = await c.get(L.page_path(event))
        assert r.status_code == 303
        assert r.headers["location"] == f"/pair?why=link&next={quote(path, safe='')}"
        page = await c.get(r.headers["location"])
        assert f'href="{html_escape(path)}"' in page.text
    await door._http.aclose()


@pytest.mark.parametrize("asked", ["/", "/chat", "/chat?", "/settings?section=connections-phone"])
async def test_a_page_without_an_alerts_query_or_one_the_phone_does_not_open_goes_to_the_plain_pairing_page(
        pc, asked):
    door, _seen = _door_with_dashboard(pc)
    async with _client(door) as c:
        r = await c.get(asked)
        assert r.status_code == 303 and r.headers["location"] == "/pair", (asked, r.headers)
    await door._http.aclose()


@pytest.mark.parametrize("bad", [
    "//elsewhere.example/chat?card=x", "https://elsewhere.example/chat?card=x", "/api/health?x=1",
    "/pair?why=link", "/settings?section=connections-phone", "/chat?card=x\\y", "javascript:alert(1)",
    "/chat?card=" + "x" * 700, "chat?card=x", "/_next/static/x.js?y=1",
    # The home page's path with its slashes doubled: the page list reads it
    # as "/", but a browser reads "//..." as another site's address.
    "//?card=x", "///?card=x",
])
async def test_the_pairing_page_offers_only_a_page_of_this_door_the_phone_opens(pc, bad):
    from urllib.parse import quote

    door, _seen = _door_with_dashboard(pc)
    async with _client(door) as c:
        page = await c.get(f"/pair?why=link&next={quote(bad, safe='')}")
        assert page.status_code == 200
        assert 'class="b"' not in page.text, page.text
    await door._http.aclose()


async def test_the_offered_page_is_escaped_where_it_is_written(pc):
    from urllib.parse import quote

    door, _seen = _door_with_dashboard(pc)
    nasty = '/chat?thread=a"onmouseover="x<b>'
    async with _client(door) as c:
        page = await c.get(f"/pair?why=link&next={quote(nasty, safe='')}")
        assert 'href="/chat?thread=a&quot;onmouseover=&quot;x&lt;b&gt;"' in page.text, page.text
        assert 'onmouseover="x' not in page.text
    await door._http.aclose()


@pytest.fixture(autouse=True)
def _remote_on(monkeypatch):
    """Remote on (the composer's switch, ``config.remote_asks``): these tests
    pin what an ask says and where it goes once it is sent; the off side, and
    work started from a destination, are pinned in tests/test_remote_asks.py."""
    monkeypatch.setattr("iron_jarvis.comm.notifier.remote_asks_on", lambda _notifier: True)
