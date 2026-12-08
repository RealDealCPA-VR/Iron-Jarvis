"""Next leaps 14-d (master plan R4.25): the phone can stand in a folder
(``docs/next-leaps/04-a-memory-that-compounds.md``, idea 14, "Every worker
starts with the full story"; what is told follows decision D-13.2).

Texting "in the website folder, what is left to do?" gets an answer that
knows that folder's history: when the owner's own message names exactly ONE
folder on record, the phone's chat turn is given that folder for the work
record only (``workmap/phone_folder``).

The kinds this closes, each with its own cases below:

* THE NAME RULE: the whole name beside the word "folder", or written as a
  name; a word of a longer name, a generic name, a sentence's first word,
  two folders with that name, and two folders in one message bind nothing;
* WHO IT MAY BE: a folder of a client the message did not name, a folder
  waiting for the owner's answer or under a Clients-type folder, a folder
  whose own name names a client the message did not, a phone chat in a
  project, a phone chat whose own folder is a client's: nothing; the client
  tables unreadable: nothing;
* WHAT IT CHANGES: the work block (its lead names the folder by its name
  only) and ``work_history`` asked with nothing; nothing else: the body's
  folder (file tools), the turn's own wall and every other reader keep the
  turn's own; the scope is answered only on the phone and ends with the
  turn;
* WHAT IS TOLD (D-13.2): no recap line, no folder path, no Local only work,
  a client's work only when the message named that client;
* WHOSE WORDS: the owner's own only. A file's name (sent with no words, as
  a caption, as an e-mail's subject or body line, taken or not), a message
  forwarded into Telegram (its voice note too, heard on arrival or after the
  owner's yes for the speech service), the earlier e-mail a reply quotes or
  a forward carries (its voice memo too), and a reply's or forward's subject
  name no folder;
* the whole door: a Telegram message through the real daemon's phone poller
  and the real chat turn, the model a script.

Made-up names and folders only (Hartleys, Smith, Jones).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.providers import failure_words as FW
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import keys
from iron_jarvis.workmap import phone_folder as PF
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap import tools as WT
from iron_jarvis.workmap.clients import ClientRoot, Waiting, names, store, wall
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkRecap

H_ID = "client_00000000000a"  # Hartleys
S_ID = "client_00000000000b"  # Smith
J_ID = "client_00000000000c"  # Jones (waiting for the owner's answer)

H = r"D:\Clients\Hartleys"
H_LANE = r"D:\Work\Harbour Lane"  # Hartleys' too: a folder that does not carry the name
S = r"D:\Clients\Smith"
JONES = r"D:\Work\Jones"
ACME = r"D:\Work\Acme Build"  # waiting for the owner's answer on Jones, without the name
NEWCO = r"D:\Clients\Newco"  # under a Clients-type folder, no answer yet
SITE = r"C:\Users\Owner\Projects\Website"
SHOP = r"C:\Users\Owner\Projects\Shop site"
DOCS = r"C:\Users\Owner\Documents"
PHONE_FILES = r"C:\Users\Owner\Documents\Iron Jarvis\Phone"


def _k(folder: str) -> str:
    return keys.folder_key(keys.home_folder(folder))


def make_map() -> store.ClientMap:
    confirmed = [(H_ID, "Hartleys", [H, H_LANE]), (S_ID, "Smith", [S])]
    roots = tuple(ClientRoot(cid, name, _k(f), f) for cid, name, folders in confirmed for f in folders)
    return store.ClientMap(
        version=1, confirmed=roots, waiting=(Waiting(J_ID, "Jones", (_k(JONES), _k(ACME))),),
        names={cid: (name, names.signature(name), ()) for cid, name, _f in confirmed},
        waiting_names={J_ID: ("Jones", names.signature("Jones"), ())},
    )


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    engine = make_engine(tmp_path / "record.db")
    init_db(engine)
    home = tmp_path / "home"
    home.mkdir()
    cmap = make_map()
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)
    s = SimpleNamespace(engine=engine, home=home, cmap=cmap, tmp=tmp_path)
    s.platform = SimpleNamespace(engine=engine, config=SimpleNamespace(home=home))
    s.wm = work_map(engine, home)
    s.tool = WT.WorkHistoryTool(s.platform)
    _chat(s, "Contact form fix", SITE, hours_ago=2)
    _chat(s, "Logo ideas", SHOP, hours_ago=1)
    yield s
    engine.dispose()


def _chat(scene, title, folder, *, hours_ago=1.0, local_only=False, docs=()) -> str:
    setup: dict = {"workspace_dir": folder} if folder else {}
    if local_only:
        setup["local_only"] = True
    messages = [{"role": "user", "content": "hi"},
                {"role": "assistant", "content": "done", "documents": list(docs)}]
    with session_scope(scene.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages),
                               setup_json=json.dumps(setup) if setup else "",
                               updated_at=utcnow() - timedelta(hours=hours_ago))
        db.add(rec)
        db.commit()
        return rec.id


def _recap(scene, tid, text):
    with session_scope(scene.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT, text=text,
                         source_updated=R.stamp_of(rec.updated_at)))
        db.commit()


def _bind(scene, words, **kw) -> str:
    scene.wm.refresh(force=True)
    return PF.folder_for_message(scene.platform, words, **kw)


# --------------------------------------------------------------------------- #
# 1. the name rule
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("words", [
    "in the website folder, what is left to do?",
    "what is left in the Website folder?",
    "folder website: what is left?",
    "what is left in the folder called website?",
    "what is left in the folder named website?",
])
def test_one_folder_named_beside_the_word_folder_binds(scene, words):
    assert _bind(scene, words) == SITE


def test_a_folder_named_as_a_name_binds(scene):
    assert _bind(scene, "what is left in Website?") == SITE
    assert _bind(scene, "what is left in Shop Site?") == SHOP


@pytest.mark.parametrize("words", [
    "Website: what is left?",  # the first word of a sentence is no name
    "what is left on the website?",  # no name, no "folder"
    "in the shop folder, what is left?",  # one word of a longer name
    "in the site folder, what is left?",  # the other word of it
    "what is left in the websites folder?",  # not its name
    "",
])
def test_anything_less_than_the_whole_name_said_as_a_folders_binds_nothing(scene, words):
    assert _bind(scene, words) == ""


def test_the_word_folder_is_english_only_and_a_name_with_a_capital_binds_in_any_language(scene):
    """The rules entry's OPEN: "folder", "called" and "named" are English
    words; in another language only a name written with a capital in the
    middle of a sentence names a folder (less, never more)."""
    assert _bind(scene, "¿qué falta en la carpeta website?") == ""
    assert _bind(scene, "was fehlt im website Ordner?") == ""
    assert _bind(scene, "¿qué falta en la carpeta Website?") == SITE
    assert _bind(scene, "was fehlt im Website Ordner?") == SITE


def test_two_folders_with_that_name_bind_nothing(scene):
    _chat(scene, "Old banner", r"D:\Backup\Website", hours_ago=30)
    assert _bind(scene, "in the website folder, what is left to do?") == ""


def test_two_folders_named_in_one_message_bind_nothing(scene):
    assert _bind(scene, "in the website folder and the shop site folder, what is left?") == ""


def test_a_name_inside_a_longer_name_named_there_counts_as_the_longer_one(scene):
    site_only = r"C:\Users\Owner\Projects\Site"
    _chat(scene, "Site map", site_only, hours_ago=3)
    assert _bind(scene, "in the shop site folder, what is left?") == SHOP
    assert _bind(scene, "in the site folder, what is left?") == site_only


def test_a_generic_folder_name_never_binds(scene):
    _chat(scene, "Cover letter", DOCS, hours_ago=3)
    _chat(scene, "Sort the installers", r"C:\Users\Owner\Downloads", hours_ago=3)
    _chat(scene, "Year plan", r"D:\Work\2026", hours_ago=3)
    assert _bind(scene, "in the documents folder, what is left?") == ""
    assert _bind(scene, "what is left in Documents?") == ""
    assert _bind(scene, "in the downloads folder, what is left?") == ""
    assert _bind(scene, "what is left in Downloads?") == ""
    assert _bind(scene, "in the 2026 folder, what is left?") == ""


def test_a_coding_sessions_own_copy_is_its_repository_not_a_second_folder(scene):
    _chat(scene, "Form fix branch", SITE + r".ij-worktrees\fix-form", hours_ago=3)
    assert _bind(scene, "in the website folder, what is left?") == SITE
    # A repository on record only through a session's own copy is named by its own name.
    app = r"C:\Users\Owner\Projects\Shop app"
    _chat(scene, "New cart", app + r".ij-worktrees\new-cart", hours_ago=3)
    assert _bind(scene, "in the shop app folder, what is left?") == app
    assert _bind(scene, "in the new-cart folder, what is left?") == ""


def test_more_folders_on_record_than_are_read_bind_nothing(scene, monkeypatch):
    monkeypatch.setattr(PF, "FOLDERS_READ_MAX", 1)  # two folders on record
    assert _bind(scene, "in the website folder, what is left?") == ""


# --------------------------------------------------------------------------- #
# 2. who it may be
# --------------------------------------------------------------------------- #
def test_a_clients_folder_binds_only_when_the_message_named_that_client(scene):
    _chat(scene, "Rent schedule", H_LANE, hours_ago=3)
    assert _bind(scene, "in the harbour lane folder, what is left?") == ""
    assert _bind(scene, "in the harbour lane folder for Hartleys, what is left?") == H_LANE
    # A one-word name names the client only with a capital (the Handbook says so).
    assert _bind(scene, "in the harbour lane folder for hartleys, what is left?") == ""
    # Another client named instead: still nothing.
    assert _bind(scene, "in the harbour lane folder for Smith, what is left?") == ""


@pytest.mark.parametrize("folder,words", [
    (JONES, "what is left in the Jones folder?"),  # waiting for the owner's answer
    (NEWCO, "what is left in the Newco folder?"),  # under a Clients-type folder
])
def test_a_folder_whose_client_is_not_confirmed_binds_nothing(scene, folder, words):
    _chat(scene, "Letter draft", folder, hours_ago=3)
    assert _bind(scene, words) == ""


def test_a_folder_waiting_for_the_owners_answer_is_never_used_even_without_the_name(scene, monkeypatch):
    """A waiting folder whose own name does not carry the waiting client's
    name: the folder-name check passes it, so only the owner check refuses
    it, whether or not the message names the waiting client."""
    _chat(scene, "Site plan", ACME, hours_ago=3)
    assert _bind(scene, "in the acme build folder, what is left?") == ""
    assert _bind(scene, "what is left in Acme Build?") == ""
    assert _bind(scene, "in the acme build folder for Jones, what is left?") == ""
    # The control: the same folder, no longer waiting, binds.
    unwaited = store.ClientMap(
        version=2, confirmed=scene.cmap.confirmed, waiting=(Waiting(J_ID, "Jones", (_k(JONES),)),),
        names=scene.cmap.names, waiting_names=scene.cmap.waiting_names,
    )
    monkeypatch.setattr(store, "load_map", lambda engine: unwaited)
    assert _bind(scene, "in the acme build folder, what is left?") == ACME


def test_a_folder_whose_name_names_a_client_binds_only_when_the_message_did(scene):
    letters = r"D:\Scans\Smith letters"  # no client's folder, but its name says Smith
    _chat(scene, "Scan the letters", letters, hours_ago=3)
    assert _bind(scene, "in the smith letters folder, what is left?") == ""
    assert _bind(scene, "in the Smith letters folder, what is left?") == letters


def test_a_phone_chat_in_a_project_binds_nothing(scene):
    assert _bind(scene, "in the website folder, what is left?", project_id="proj-1") == ""


def test_a_phone_chat_whose_own_folder_is_a_clients_binds_nothing(scene):
    words = "in the website folder, what is left?"
    assert _bind(scene, words, own_folder=H) == ""
    assert _bind(scene, words, own_folder=PHONE_FILES) == SITE


def test_client_tables_that_cannot_be_read_bind_nothing(scene, monkeypatch):
    def unreadable(engine):
        raise store.ClientsUnreadable("locked")

    monkeypatch.setattr(store, "load_map", unreadable)
    assert _bind(scene, "in the website folder, what is left?") == ""


# --------------------------------------------------------------------------- #
# 3. what it changes, and only on the phone
# --------------------------------------------------------------------------- #
def test_the_folder_is_answered_only_on_the_phone_and_only_inside_the_turn():
    with PF.scope(SITE):
        assert PF.current() == ""
        with FW.phone_surface():
            assert PF.current() == SITE
    with FW.phone_surface():
        assert PF.current() == ""
    assert PF.STORY.get() == ""


def test_the_blocks_lead_names_the_folder_by_its_name_only(scene):
    scene.wm.refresh(force=True)
    words = "in the website folder, what is left to do?"
    with FW.phone_surface():
        named = B.work_block(scene.platform, folder=SITE, query=words, named_folder=True)
        plain = B.work_block(scene.platform, folder=SITE, query=words)
        default = B.work_block(scene.platform, folder=SITE, query=words, named_folder=False)
    assert B.NAMED_HERE_LEAD.format(name="Website") in named and B.HERE_LEAD not in named
    assert "Contact form fix" in named
    assert "Projects" not in named and "Owner" not in named  # the name, never the path
    assert plain == default and B.HERE_LEAD in plain and "this message names" not in plain


async def _ask(scene, args=None, *, session_id="chat", phone=True, named=SITE, words="what is left?"):
    scene.wm.refresh(force=True)
    with wall.turn_scope(wall.turn_wall(scene.engine, "", words)), PF.scope(named):
        ctx = SimpleNamespace(thread_id="", session_id=session_id)
        if not phone:
            return await scene.tool.execute(dict(args or {}), ctx)
        with FW.phone_surface():
            return await scene.tool.execute(dict(args or {}), ctx)


def _titles(result) -> list[str]:
    return [r["title"] for r in (result.data or {}).get("rows", [])]


async def test_work_history_asked_with_nothing_lists_the_named_folder(scene):
    _chat(scene, "Rent schedule", H_LANE, hours_ago=3)
    assert _titles(await _ask(scene)) == ["Contact form fix"]
    # The controls: nothing named, words, a folder of its own, either date,
    # a kind, a client, a helper's call, off the phone: each reads as it
    # did, not the folder.
    assert "Logo ideas" in _titles(await _ask(scene, named=""))
    assert _titles(await _ask(scene, {"query": "logo"})) == ["Logo ideas"]
    assert _titles(await _ask(scene, {"folder": SHOP})) == ["Logo ideas"]
    week = {"after": (utcnow() - timedelta(days=6)).date().isoformat()}
    assert "Logo ideas" in _titles(await _ask(scene, week))
    tomorrow = {"before": (datetime.now() + timedelta(days=1)).date().isoformat()}
    assert "Logo ideas" in _titles(await _ask(scene, tomorrow))
    assert "Logo ideas" in _titles(await _ask(scene, {"kinds": "chat"}))
    hartleys = await _ask(scene, {"client": "Hartleys"}, words="what is left for Hartleys?")
    assert _titles(hartleys) == ["Rent schedule"]
    assert "Logo ideas" in _titles(await _ask(scene, session_id="run-1"))
    assert "Logo ideas" in _titles(await _ask(scene, phone=False))


def test_a_named_clients_folder_tells_titles_never_its_recap(scene):
    """D-13.2: the phone is never told a recap line, even for the folder its
    message named and the client it named."""
    tid = _chat(scene, "Rent schedule", H_LANE, hours_ago=3)
    _recap(scene, tid, "DONE: drafted the rent schedule\nOPEN: the March figure waits on the owner")
    scene.wm.refresh(force=True)
    words = "in the harbour lane folder for Hartleys, what is left?"
    with FW.phone_surface():
        got = B.work_block(scene.platform, folder=H_LANE, query=words, named_folder=True)
    assert B.NAMED_HERE_LEAD.format(name="Harbour Lane") in got and "Rent schedule" in got
    assert "March figure" not in got and "drafted the rent" not in got and "Done:" not in got
    # The control: in the app the same folder's recap is told.
    app = B.work_block(scene.platform, folder=H_LANE, query=words)
    assert "March figure" in app


# --------------------------------------------------------------------------- #
# 4. the whole door: a Telegram message, the real daemon and chat turn
# --------------------------------------------------------------------------- #
def _door(tmp_path, monkeypatch):
    import iron_jarvis.daemon.chat_turn as CT
    from iron_jarvis.daemon.app import create_app
    from tests._fakes.phone_files import chat_root

    monkeypatch.setattr(CT, "GROUNDING_SOFT_S", 60.0)
    app = create_app(str(tmp_path / "home"))
    d = app.state.d
    chat_root(d.platform, tmp_path)
    return d, app


def _run_door(d, monkeypatch, texts, *, own_folder="", updates=None, files=None, channel=None,
              voice_deps=None):
    """Send ``texts`` from the phone, one after the other; ``seen`` holds,
    per chat turn, what its model was given (the system prompt and the
    newest message, where what was found for the question rides), the
    turn's own wall while the model was asked, and the chat body's folder.
    ``channel``: ``(name, channel)`` instead of the fake Telegram."""
    from tests._fakes.phone_files import FakeTelegram, message, telegram

    if channel is None:
        fake = FakeTelegram(updates if updates is not None else [message(10 + n, text=t) for n, t in enumerate(texts)],
                            files=files)
        name, ch = "tg", telegram(fake)
    else:
        fake, (name, ch) = None, channel
    seen, poll = _watch_door(d, monkeypatch, name, ch, own_folder=own_folder, voice_deps=voice_deps)
    results = _poll(poll)
    rows = [r for r in results if r.get("channel") == name]
    assert rows and all(r["status"] == "chat" for r in rows), rows
    return seen, fake


def _poll(poll) -> list:
    """One look at the phone, and every chat turn it started run to its end."""

    async def go():
        res = await poll.poll_once()
        await poll.drain()
        return res

    return asyncio.run(go())


def _watch_door(d, monkeypatch, name, ch, *, own_folder="", voice_deps=None):
    """The daemon's phone poller, reading ``ch`` as ``name``, with the model
    a script and every chat turn watched (``_run_door``'s ``seen``)."""
    from iron_jarvis.providers.router import RouteResult

    seen: dict = {"system": [], "wall": [], "workspace": [], "named": []}

    async def fake_complete(*, system, messages, tools=None, **kw):
        newest = [str(getattr(m, "content", "")) for m in messages if getattr(m, "role", "") == "user"]
        given = str(system or "") + "\n" + (newest[-1] if newest else "")
        seen["system"].append(given)
        turn = wall.current()
        seen["wall"].append((turn.folder_key, turn.owner))
        # The model cites the newest piece in the folder it was told about.
        lines = given.splitlines()
        cite = ""
        for n, line in enumerate(lines):
            if "this message names" in line and n + 1 < len(lines):
                cite = lines[n + 1]
        return RouteResult(LLMResponse(text=f"Newest there: {cite}" if cite else "Nothing on record.",
                                       usage={"input_tokens": 3, "output_tokens": 1}), "mock", "mock")

    monkeypatch.setattr(d.platform.router, "complete", fake_complete)
    poll = d.inbound_poller
    poll.notifier.add_channel(name, ch)
    if voice_deps is not None:
        poll.voice_deps = voice_deps
    if own_folder:
        # The phone chat's own folder (where its files are kept) is this one.
        monkeypatch.setattr(poll, "_chat_files", lambda *a, **k: {"workspace_dir": own_folder})
    real = poll.chat_turn

    async def spy(platform, personas, body, **kw):
        seen["workspace"].append(str(getattr(body, "workspace_dir", "") or ""))
        seen["named"].append(PF.STORY.get())
        return await real(platform, personas, body, **kw)

    poll.chat_turn = spy
    return seen, poll


@pytest.mark.usefixtures("no_network")
def test_a_phone_message_that_names_a_folder_gets_its_story(tmp_path, monkeypatch):
    d, app = _door(tmp_path, monkeypatch)
    site, shop = tmp_path / "Website", tmp_path / "Shop site"
    site.mkdir()
    shop.mkdir()
    s = SimpleNamespace(engine=d.platform.engine)
    newest = _chat(s, "Contact form fix", str(site), hours_ago=2, docs=[str(site / "contact.html")])
    _recap(s, newest, "DONE: fixed the contact form\nOPEN: the footer text waits on the owner")
    _chat(s, "Homepage copy", str(site), hours_ago=5)
    _chat(s, "Private budget", str(site), hours_ago=1, local_only=True)
    _chat(s, "Logo ideas", str(shop), hours_ago=1)

    seen, fake = _run_door(d, monkeypatch, ["in the website folder, what is left to do?", "and after that?"])

    system = seen["system"][0]
    lead = B.NAMED_HERE_LEAD.format(name="Website")
    assert lead in system, system[-1500:]
    told = system.split(lead, 1)[1]
    assert told.index("Contact form fix") < told.index("Homepage copy")
    # D-13.2: no recap line, no path, no file name, no Local only work;
    # nothing of another folder.
    for gone in ("footer text", "fixed the contact form", "Private budget", "Logo ideas", str(site),
                 "contact.html"):
        assert gone not in system, gone
    # The reply cites the newest piece of work there.
    assert "Contact form fix" in fake.texts[0], fake.texts
    # Nothing else gained the folder: not the body (file tools), not the
    # turn's own wall; the folder was the scope's only, and only for the turn.
    assert seen["named"][0] == str(site)
    assert seen["workspace"][0] == "" and seen["wall"][0] == ("", None)
    # For that message only: the next one names no folder and stands in none.
    assert seen["named"][1] == "" and lead not in seen["system"][1]
    assert PF.STORY.get() == ""


@pytest.mark.usefixtures("no_network")
def test_a_file_sent_with_no_words_names_no_folder_even_when_its_name_says_one(tmp_path, monkeypatch):
    """A file sent with no message: the turn's line names the file, and a
    file's name is not the owner's own words, so it stands in no folder."""
    from tests._fakes.phone_files import document

    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)

    seen, _fake = _run_door(d, monkeypatch, [], updates=[
        document(10, "D1", name="website folder notes.txt", mime="text/plain"),
        document(11, "D2", name="notes.txt", mime="text/plain", caption="in the website folder, what is left?"),
        # A caption that is only the file's name is not the owner's words either.
        document(12, "D3", name="website folder notes.txt", mime="text/plain",
                 caption="website folder notes"),
    ], files={"D1": b"plain notes", "D2": b"more notes", "D3": b"plain notes"})
    assert seen["named"] == ["", str(site), ""]


# An e-mail through the real e-mail channel: only IMAP and SMTP are fakes.
MAIL_CFG = {"host": "smtp.example.com", "imap_host": "imap.example.com", "username": "jarvis@example.com",
            "password_secret": "imap_pw", "to_addr": "alice@example.com", "inbound_enabled": True,
            "chat_enabled": True, "allowed_senders": ["alice@example.com"]}
#: The line a mail app puts above the e-mail a reply quotes, and Jarvis's
#: last answer quoted under it: it names the Website folder.
ON_WROTE = "On Mon, Dec 7, 2026 at 9:00 AM Iron Jarvis <jarvis@example.com> wrote:"
QUOTED = "> In the Website folder, the newest piece is Contact form fix."


class _IMAP:
    def __init__(self, mails):
        self.mails = mails

    def login(self, user, password):
        return "OK", [b"ok"]

    def select(self, mailbox="INBOX"):
        return "OK", [b"1"]

    def uid(self, command, *args):
        if command.upper() == "SEARCH":
            return "OK", [b" ".join(str(u).encode() for u, _ in self.mails)]
        for u, raw in self.mails:
            if u == int(args[0]):
                return "OK", [(f"{u} (RFC822".encode(), raw), b")"]
        return "OK", [None]

    def logout(self):
        return "BYE", [b"bye"]


class _SMTP:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, *a):
        pass

    def send_message(self, msg):
        pass


def _mail(subject, body, *, memo=False, files=()):
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Authentication-Results"] = "mx.example.com; dkim=pass header.d=example.com"
    msg["From"] = "Alice <alice@example.com>"
    msg["To"] = "jarvis@example.com"
    msg["Subject"] = subject
    msg.set_content(body)
    if memo:
        msg.add_attachment(b"\x00\x00\x00\x18ftypM4A memo", maintype="audio", subtype="mp4",
                           filename="New Recording 3.m4a")
    for name in files:
        msg.add_attachment(b"plain notes", maintype="text", subtype="plain", filename=name)
    return msg


def _mailbox(monkeypatch, mails):
    import smtplib

    from iron_jarvis.comm.channels import EmailChannel

    fake = _IMAP([(10 + i, m.as_bytes()) for i, m in enumerate(mails)])
    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda host, port: fake)
    monkeypatch.setattr(smtplib, "SMTP", _SMTP)
    return "mail", EmailChannel(dict(MAIL_CFG), secret_resolver=lambda n: "pw-test" if n == "imap_pw" else None)


class _OfflineSpeech:
    """The daemon's voice deps: an offline speech model on this PC."""

    _VOICE_MAX_BYTES = 25 * 1024 * 1024

    def __init__(self, platform):
        self.platform = platform

    def _vosk_model_path(self):
        return "vosk-model"

    def _voice_backend(self):
        return None


@pytest.mark.usefixtures("no_network")
def test_an_email_names_a_folder_only_in_what_the_owner_typed_into_it(tmp_path, monkeypatch):
    """An e-mail's body keeps the earlier e-mail a reply quotes or a forward
    carries, and Jarvis's own answer usually names the folder. Only what the
    owner typed into THIS e-mail is read: its subject (unless a reply's), its
    body up to the earlier e-mail, and a voice memo's words."""
    from iron_jarvis.comm import voice_note as VN

    d, app = _door(tmp_path, monkeypatch)
    site, shop = tmp_path / "Website", tmp_path / "Shop site"
    site.mkdir()
    shop.mkdir()
    s = SimpleNamespace(engine=d.platform.engine)
    _chat(s, "Contact form fix", str(site), hours_ago=2)
    _chat(s, "Logo ideas", str(shop), hours_ago=1)
    monkeypatch.setattr(VN, "_ask_worker", lambda request, timeout: {
        "text": "what is left in the website folder", "seconds": 2.0})
    mails = [
        # A reply whose own words name no folder: the quote's folder is not stood in.
        _mail("Re: Iron Jarvis", f"thanks!\n\n{ON_WROTE}\n{QUOTED}\n"),
        # A reply that names another folder: that one, not two.
        _mail("Re: Iron Jarvis", f"and what is left in the shop site folder?\n\n{ON_WROTE}\n{QUOTED}\n"),
        # Typed below the quote.
        _mail("Re: Iron Jarvis", f"{ON_WROTE}\n{QUOTED}\n\nthanks!\n"),
        # Outlook's reply: the earlier e-mail under a line, with no ">".
        _mail("RE: Iron Jarvis", "ok, thanks\n\n________________________________\n"
              "From: Iron Jarvis <jarvis@example.com>\nSent: Monday, December 7, 2026 9:00 AM\n"
              "Subject: Iron Jarvis\n\nIn the Website folder, the newest piece is Contact form fix.\n"),
        # A forward: someone else's words.
        _mail("Fwd: launch plan", "what do you make of this?\n\n---------- Forwarded message ---------\n"
              "From: Bob <bob@example.com>\nSubject: launch plan\n\nWe finished the Website folder's form.\n"),
        # The controls: a new e-mail's subject is the owner's words, and so is its body ...
        _mail("Website folder", "what is left?"),
        _mail("A question", "in the website folder, what is left to do?"),
        # ... and the words heard in a voice memo e-mailed with nothing typed.
        _mail("New Recording 3", "Sent from my iPhone", memo=True),
    ]
    seen, _fake = _run_door(d, monkeypatch, [], channel=_mailbox(monkeypatch, mails),
                            voice_deps=_OfflineSpeech(d.platform))
    assert seen["named"] == ["", str(shop), "", "", "", str(site), str(site), str(site)]
    # The turn still reads the whole e-mail: only the folder is read from less.
    assert "Contact form fix" in seen["system"][0]


@pytest.mark.usefixtures("no_network")
def test_a_voice_memo_in_a_forwarded_email_names_no_folder(tmp_path, monkeypatch):
    """An e-mail the owner forwards carries someone else's e-mail, and its
    voice memo with it: the forward is words of the e-mail's own, so the memo
    is not heard as the owner's message and names no folder."""
    from iron_jarvis.comm import voice_note as VN

    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)
    monkeypatch.setattr(VN, "_ask_worker", lambda request, timeout: {"text": SPOKEN, "seconds": 2.0})
    mails = [
        _mail("Fwd: voice memo", "---------- Forwarded message ---------\n"
              "From: Bob <bob@example.com>\nSubject: voice memo\n", memo=True),
        # The control: the owner's own memo, e-mailed with nothing typed.
        _mail("New Recording 3", "Sent from my iPhone", memo=True),
    ]
    seen, _fake = _run_door(d, monkeypatch, [], channel=_mailbox(monkeypatch, mails),
                            voice_deps=_OfflineSpeech(d.platform))
    assert seen["named"] == ["", str(site)]


@pytest.mark.usefixtures("no_network")
def test_a_reply_or_forward_subject_names_no_folder(tmp_path, monkeypatch):
    """A subject a mail app wrote for a reply or a forward repeats an
    earlier e-mail's ("Fwd: Website folder handover"): it is not the owner's
    words for this message, so it names no folder."""
    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)
    mails = [
        _mail("Re: Website folder", "thanks!"),
        _mail("Fwd: Website folder handover", "for later"),
        _mail("AW: Website folder", "danke"),
        _mail("Re[2]: Website folder", "ok"),
        # The control: a new e-mail's subject names it.
        _mail("Website folder", "what is left?"),
    ]
    seen, _fake = _run_door(d, monkeypatch, [], channel=_mailbox(monkeypatch, mails))
    assert seen["named"] == ["", "", "", "", str(site)]


@pytest.mark.usefixtures("no_network")
def test_a_file_emailed_with_its_name_for_a_subject_names_no_folder(tmp_path, monkeypatch):
    """A share sheet fills a new e-mail's subject with the file's name, so a
    file shared by e-mail with nothing typed names no folder, as a file sent
    to Telegram with no words names none. A line that is only the names of
    the message's files is not the owner's words, wherever it stands."""
    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)
    plan = "Website folder plan.txt"
    mails = [
        _mail(plan, "Sent from my iPhone", files=[plan]),
        # Without its extension; two files' names; the name as the body's only line.
        _mail("Website folder plan", "", files=[plan]),
        _mail(f"{plan}, notes.txt", "", files=[plan, "notes.txt"]),
        _mail("A file", plan, files=[plan]),
        # A file that is not taken (not a kind taken from the phone): its name still names nothing.
        _mail("Website folder setup.exe", "", files=["Website folder setup.exe"]),
        # The controls: the owner's own words beside it name the folder, and
        # so does a subject that is more than a file's name.
        _mail(plan, "in the website folder, what is left?", files=[plan]),
        _mail("Website folder: what is left?", "", files=["notes.txt"]),
    ]
    seen, _fake = _run_door(d, monkeypatch, [], channel=_mailbox(monkeypatch, mails))
    assert seen["named"] == ["", "", "", "", "", str(site), str(site)]
    # The turn still reads the whole e-mail: only the folder is read from less.
    assert plan in seen["system"][0]


@pytest.mark.usefixtures("no_network")
def test_a_message_forwarded_into_the_chat_names_no_folder(tmp_path, monkeypatch):
    """A message the owner forwards into the bot's chat is someone else's
    words (Telegram marks it), so it names no folder, as an e-mail's
    forwarded part names none. The turn still reads it."""
    from tests._fakes.phone_files import message

    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)
    words = "the website folder is done, the form works"
    bob = {"id": 555, "is_bot": False, "first_name": "Bob"}
    seen, _fake = _run_door(d, monkeypatch, [], updates=[
        message(10, text=words, forward_origin={"type": "user", "sender_user": bob, "date": 1765000000}),
        # The older fields some clients still send.
        message(11, text=words, forward_from=bob, forward_date=1765000000),
        message(12, text=words, forward_sender_name="Bob", forward_date=1765000000),
        # The control: the same words typed by the owner.
        message(13, text=words),
    ])
    assert seen["named"] == ["", "", "", str(site)]
    assert words in seen["system"][0]


#: The speech service chosen in Settings (asked about before a phone
#: recording goes there), and what it hears in every recording.
OPENAI = ("openai", "https://api.openai.com/v1/audio/transcriptions", "test-key")
SPEECH = ("stt", "https://speech.example.com/v1/audio/transcriptions", None)
SPOKEN = "what is left in the website folder"


class _AskedSpeech:
    """The daemon's voice deps: no speech model on this PC, and a speech
    service chosen in Settings, so a phone recording waits for a yes."""

    _VOICE_MAX_BYTES = 25 * 1024 * 1024

    def __init__(self, platform):
        self.platform = platform
        self.backend = OPENAI

    def _vosk_model_path(self):
        return None

    def _voice_backend(self):
        return self.backend


class _SpeechService:
    """The speech service's HTTP client: it hears ``SPOKEN``."""

    def __init__(self, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, data=None, files=None):
        return SimpleNamespace(status_code=200, json=lambda: {"text": SPOKEN}, text="")


def _forwarded(upd: dict) -> dict:
    upd["message"]["forward_origin"] = {"type": "hidden_user", "sender_user_name": "Bob", "date": 1765000000}
    return upd


@pytest.mark.usefixtures("no_network")
@pytest.mark.parametrize("case", [
    "your own",
    "forwarded",
    "forwarded, and the service changed before the yes",
    "forwarded, then one of your own while it waits",
    "your own, then a forwarded one while it waits",
])
def test_a_forwarded_voice_note_heard_after_the_yes_names_no_folder(case, tmp_path, monkeypatch):
    """A voice note forwarded into Telegram is someone else's words when it
    is heard after the owner's yes too (no speech model on this PC; the
    speech service chosen in Settings is asked about first): the recording
    keeps its forward mark while it waits, through a second recording and
    through a question asked again because the service changed. The turn
    still reads the words."""
    from iron_jarvis.core import http as core_http
    from tests._fakes.phone_files import FakeTelegram, message, telegram, voice

    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)
    monkeypatch.setattr(core_http, "async_client", _SpeechService)
    first, second = voice(10, "V1"), voice(11, "V2")
    if case.startswith("forwarded"):
        _forwarded(first)
    elif case.startswith("your own, then"):
        _forwarded(second)
    fake = FakeTelegram([first], files={"V1": b"OggS\x00first", "V2": b"OggS\x00second"})
    deps = _AskedSpeech(d.platform)
    seen, poll = _watch_door(d, monkeypatch, "tg", telegram(fake), voice_deps=deps)

    assert [r["status"] for r in _poll(poll)] == ["voice_asked"]
    assert "Use OpenAI for phone voice notes too?" in fake.texts[-1], fake.texts
    if "while it waits" in case:
        fake.updates = [second]
        assert [r["status"] for r in _poll(poll)] == ["voice_asked"]
        assert "Your 2 voice notes wait on this one answer." in fake.texts[-1], fake.texts
    if "service changed" in case:
        deps.backend = SPEECH
        fake.updates = [message(12, text="1")]
        _poll(poll)
        assert "changed since I asked" in fake.texts[-1], fake.texts
    fake.updates = [message(13, text="1")]
    assert [r["status"] for r in _poll(poll)] == ["chat"]

    assert seen["named"] == ([str(site)] if case == "your own" else [""])
    assert SPOKEN in seen["system"][-1]


@pytest.mark.usefixtures("no_network")
def test_a_forwarded_voice_note_heard_on_this_pc_names_no_folder(tmp_path, monkeypatch):
    """The same voice note heard on arrival by the speech model on this PC:
    the owner's own names the folder, a forwarded one names none."""
    from iron_jarvis.comm import voice_note as VN
    from tests._fakes.phone_files import voice

    d, app = _door(tmp_path, monkeypatch)
    site = tmp_path / "Website"
    site.mkdir()
    _chat(SimpleNamespace(engine=d.platform.engine), "Contact form fix", str(site), hours_ago=2)
    monkeypatch.setattr(VN, "_ask_worker", lambda request, timeout: {"text": SPOKEN, "seconds": 2.0})
    seen, _fake = _run_door(d, monkeypatch, [], updates=[voice(10, "V1"), _forwarded(voice(11, "V2"))],
                            files={"V1": b"OggS\x00first", "V2": b"OggS\x00second"},
                            voice_deps=_OfflineSpeech(d.platform))
    assert seen["named"] == [str(site), ""]
    assert all(SPOKEN in system for system in seen["system"])


@pytest.mark.usefixtures("no_network")
def test_a_phone_chat_whose_own_folder_is_a_clients_stands_in_no_other(tmp_path, monkeypatch):
    from iron_jarvis.workmap.clients import store as store_mod

    d, app = _door(tmp_path, monkeypatch)
    site, theirs = tmp_path / "Website", tmp_path / "Hartleys files"
    site.mkdir()
    theirs.mkdir()
    store_mod.create(d.platform, folder=str(theirs), name="Hartleys")
    s = SimpleNamespace(engine=d.platform.engine)
    _chat(s, "Contact form fix", str(site), hours_ago=2)

    seen, _fake = _run_door(d, monkeypatch, ["in the website folder, what is left to do?"],
                            own_folder=str(theirs))
    assert seen["workspace"] == [str(theirs)] and seen["named"] == [""]
    assert B.NAMED_HERE_LEAD.format(name="Website") not in seen["system"][0]


@pytest.mark.usefixtures("no_network")
def test_a_phone_chat_in_a_project_stands_in_no_other_folder(tmp_path, monkeypatch):
    """A phone chat the owner tagged into a project works in the project's
    folder: a folder its message names is not stood in."""
    from fastapi.testclient import TestClient

    from tests._fakes.phone_files import ME

    d, app = _door(tmp_path, monkeypatch)
    site, books = tmp_path / "Website", tmp_path / "Books"
    site.mkdir()
    books.mkdir()
    s = SimpleNamespace(engine=d.platform.engine)
    _chat(s, "Contact form fix", str(site), hours_ago=2)
    got = TestClient(app).post("/projects", json={"name": "Books", "root": str(books)})
    assert got.status_code in (200, 201), got.text
    thread = d.inbound_poller.thread_store.resolve("tg", str(ME), "")
    with session_scope(d.platform.engine) as db:
        row = db.get(ChatThreadRecord, thread.id)
        row.project_id = got.json()["id"]
        db.add(row)
        db.commit()

    seen, _fake = _run_door(d, monkeypatch, ["in the website folder, what is left to do?"])
    assert seen["named"] == [""]
    assert B.NAMED_HERE_LEAD.format(name="Website") not in seen["system"][0]


@pytest.mark.usefixtures("no_network")
def test_a_reply_typed_into_a_phone_conversation_in_the_app_stands_in_the_folder_too(tmp_path, monkeypatch):
    """The other door a phone conversation's turn runs through: the app's
    box for it (``POST /comm/threads/{id}/send``) reads the folder the same
    way, and a phone chat in a project stands in none there either."""
    from fastapi.testclient import TestClient

    from tests._fakes.phone_files import ME

    d, app = _door(tmp_path, monkeypatch)
    site, books = tmp_path / "Website", tmp_path / "Books"
    site.mkdir()
    books.mkdir()
    s = SimpleNamespace(engine=d.platform.engine)
    _chat(s, "Contact form fix", str(site), hours_ago=2)
    _chat(s, "Homepage copy", str(site), hours_ago=5)

    # The conversation starts on the phone, naming no folder ...
    seen, fake = _run_door(d, monkeypatch, ["hello"])
    assert seen["named"] == [""]
    tid = d.inbound_poller.thread_store.resolve("tg", str(ME), "").id
    client = TestClient(app)
    words = "in the website folder, what is left to do?"
    # ... and the owner answers it from the app.
    got = client.post(f"/comm/threads/{tid}/send", json={"text": words})
    assert got.status_code == 200, got.text
    lead = B.NAMED_HERE_LEAD.format(name="Website")
    assert seen["named"][-1] == str(site) and lead in seen["system"][-1]
    assert seen["wall"][-1] == ("", None) and seen["workspace"][-1] == ""
    assert "Contact form fix" in got.json()["reply"] and "Contact form fix" in fake.texts[-1]
    assert PF.STORY.get() == ""
    # The same chat tagged into a project: no folder from the app either.
    made = client.post("/projects", json={"name": "Books", "root": str(books)})
    assert made.status_code in (200, 201), made.text
    with session_scope(d.platform.engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.project_id = made.json()["id"]
        db.add(row)
        db.commit()
    again = client.post(f"/comm/threads/{tid}/send", json={"text": words})
    assert again.status_code == 200, again.text
    assert seen["named"][-1] == "" and lead not in seen["system"][-1]


def test_every_door_that_answers_the_phone_reads_the_named_folder():
    """A turn runs for the phone only inside ``phone_surface()``: every place
    that opens it (the phone door and the app's box for a phone
    conversation today) sets the folder the message named beside it, so a
    new door cannot forget it."""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"
    doors = []
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for m in re.finditer(r"with phone_surface\(\)[^\n]*", text):
            doors.append((path.relative_to(src).as_posix(), m.group(0)))
    assert {p for p, _w in doors} >= {"comm/inbound.py", "daemon/routes/comm.py"}, doors
    for where, line in doors:
        assert "phone_folder.scope(named_folder)" in line, (where, line)


@pytest.mark.usefixtures("no_network")
def test_a_clients_folder_from_the_phone_tells_titles_only_and_only_when_named(tmp_path, monkeypatch):
    from iron_jarvis.workmap.clients import store as store_mod

    d, app = _door(tmp_path, monkeypatch)
    lane = tmp_path / "Harbour Lane"
    lane.mkdir()
    store_mod.create(d.platform, folder=str(lane), name="Hartleys")
    s = SimpleNamespace(engine=d.platform.engine)
    tid = _chat(s, "Rent schedule", str(lane), hours_ago=2)
    _recap(s, tid, "DONE: drafted the rent schedule\nOPEN: the March figure waits on the owner")

    seen, _fake = _run_door(d, monkeypatch, [
        "in the harbour lane folder, what is left to do?",
        "in the harbour lane folder for Hartleys, what is left to do?",
    ])
    unnamed, named = seen["system"][0], seen["system"][1]
    lead = B.NAMED_HERE_LEAD.format(name="Harbour Lane")
    assert seen["named"] == ["", str(lane)]
    assert lead not in unnamed and "Rent schedule" not in unnamed
    assert lead in named and "Rent schedule" in named
    for system in (unnamed, named):
        assert "March figure" not in system and "drafted the rent" not in system
