"""Next leaps 13-c (master plan R4.23): the same question from your phone
(``docs/next-leaps/04-a-memory-that-compounds.md``, idea 13, "Ask the
record"; decision D-13.2 as settled: titles, dates and status when you ask
from the phone; a title that names a client only when your own message
named that client; recap lines and Local only work never).

Texting "what did we finish this week?" gets the week's work back as plain
lines, "- <title> · <day> · <how it stands>": no folder, no file, no link,
no recap line, nothing from Local only work, and no client's name the
owner's own message did not put there.

The kinds this closes, each with its own case below:

* the LINE the phone gets (``workmap/tools.phone_line``): title, the owner's
  day, how it stands; "still open" counted from the kept recap, whose lines
  are never sent;
* every PATH inside a title, cut to its last part (``block.phone_title``),
  in the tool's lines AND in the block every phone turn is given unasked;
* a TITLE that names a client the owner's message did not name, in any
  case, whoever owns the row's folder (``lookup.Reader.told`` through
  ``wall.names_in``), in the tool AND the block;
* the ``client`` argument on the phone: honoured only for a client the
  owner's message named, never only because the chat is that client's
  (the answer would carry the name);
* the whole door: a Telegram message through the real daemon's phone
  poller and the real chat turn, the model a script.

Made-up names and folders only (Hartleys, Smith, Jones).
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import AgentRun, ChatThreadRecord, Session, SessionStatus
from iron_jarvis.providers import egress
from iron_jarvis.providers import failure_words as FW
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import keys
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap import tools as WT
from iron_jarvis.workmap.clients import ClientRoot, Waiting, names, store, wall
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkRecap

H_ID = "client_00000000000a"  # Hartleys
S_ID = "client_00000000000b"  # Smith
J_ID = "client_00000000000c"  # Jones (waiting for the owner's answer)

H = r"D:\Clients\Hartleys"
H_OTHER = r"D:\Work\B-1234"  # Hartleys' too: a folder that does not carry the name
S = r"D:\Clients\Smith"
JONES = r"D:\Work\Jones"
SITE = r"C:\Users\Owner\Projects\Website"
DOCS = r"C:\Users\Owner\Documents\Templates"


def _k(folder: str) -> str:
    return keys.folder_key(keys.home_folder(folder))


def make_map() -> store.ClientMap:
    confirmed = [(H_ID, "Hartleys", [H, H_OTHER]), (S_ID, "Smith", [S])]
    roots = tuple(ClientRoot(cid, name, _k(f), f) for cid, name, folders in confirmed for f in folders)
    return store.ClientMap(
        version=1, confirmed=roots, waiting=(Waiting(J_ID, "Jones", (_k(JONES),)),),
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
    yield s
    engine.dispose()


def _chat(scene, title, folder, *, hours_ago=1.0, docs=(), local_only=False) -> str:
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


def _run(scene, task, folder, *, hours_ago=1.0, status=SessionStatus.COMPLETED) -> str:
    at = utcnow() - timedelta(hours=hours_ago)
    with session_scope(scene.engine) as db:
        s = Session(task=task, summary="All done.", status=status, origin="chat",
                    workspace_path=folder, created_at=at, finished_at=at, options_json="{}")
        db.add(s)
        db.commit()
        db.refresh(s)
        db.add(AgentRun(session_id=s.id, parent_id=None))
        db.commit()
        return s.id


def _recap(scene, tid, text):
    with session_scope(scene.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT, text=text,
                         source_updated=R.stamp_of(rec.updated_at)))
        db.commit()


async def _ask(scene, *, folder="", words="", args=None, phone=True):
    """One ``work_history`` call in the wall of a turn in ``folder`` whose
    OWNER said ``words``; on the phone unless ``phone`` is False."""
    scene.wm.refresh(force=True)
    with wall.turn_scope(wall.turn_wall(scene.engine, folder, words)):
        if not phone:
            return await scene.tool.execute(dict(args or {}), SimpleNamespace(thread_id="", session_id="chat"))
        with FW.phone_surface():
            return await scene.tool.execute(dict(args or {}), SimpleNamespace(thread_id="", session_id="chat"))


def _block(scene, *, folder="", words="", phone=True) -> str:
    scene.wm.refresh(force=True)
    if not phone:
        return B.work_block(scene.platform, folder=folder, query=words)
    with FW.phone_surface():
        return B.work_block(scene.platform, folder=folder, query=words)


def _titles(result) -> list[str]:
    return [r["title"] for r in (result.data or {}).get("rows", [])]


def _lines(result) -> list[str]:
    return [ln for ln in result.output.splitlines() if ln.startswith("- ")]


# --------------------------------------------------------------------------- #
# 1. the phone's own line: title, day, how it stands
# --------------------------------------------------------------------------- #
async def test_the_phone_gets_plain_lines_title_day_and_how_it_stands(scene):
    tid = _chat(scene, "Homepage copy", SITE, hours_ago=2, docs=[SITE + r"\index.html"])
    _recap(scene, tid, "DONE: wrote the homepage copy\nOPEN: the footer text waits on the owner")
    _run(scene, "Resize the product photos", SITE, hours_ago=3)
    _run(scene, "Import the old price list", SITE, hours_ago=4, status=SessionStatus.FAILED)
    got = await _ask(scene, words="what did we finish this week?", args={"folder": SITE})
    day = B.date_words(utcnow() - timedelta(hours=2))
    assert _lines(got) == [
        f"- Homepage copy · {day} · still open",
        f"- Resize the product photos · {B.date_words(utcnow() - timedelta(hours=3))} · finished",
        f"- Import the old price list · {B.date_words(utcnow() - timedelta(hours=4))} · failed",
    ], got.output
    # Nothing but those: no folder, no file, no link, no recap line, no kind.
    assert SITE not in got.output and "index.html" not in got.output and "/chat?" not in got.output
    assert "footer text" not in got.output and B.RECAP_NOTE not in got.output
    assert "[chat" not in got.output and "agent run" not in got.output and " ago" not in got.output
    assert got.output.endswith(WT.PHONE_NOTE)
    row = next(r for r in got.data["rows"] if r["title"] == "Homepage copy")
    assert row["status"] == WT.STILL_OPEN and row["open"] == 1
    assert row["link"] == "" and row["folder"] == "" and row["files"] == [] and row["paths"] == []
    assert row["decisions"] == "" and not row["has_recap"]
    assert WT.screen_rows(got) == []  # nothing to draw, nothing in a frame
    # The control: in the app the same piece carries its folder, file and recap.
    app = await _ask(scene, folder=SITE, words="what did we finish this week?", phone=False)
    assert SITE in app.output and "index.html" in app.output and "footer text" in app.output


def test_the_reader_itself_counts_open_for_the_phone_and_nothing_more(scene):
    """The one reader, below the tool's words: for the phone it counts the
    Open lines and carries neither the lines nor where the decisions are
    read; for the app it carries both (the control)."""
    from iron_jarvis.workmap import lookup as L

    tid = _chat(scene, "Homepage copy", SITE, hours_ago=2)
    _recap(scene, tid, "DECIDED: blue header\nOPEN: the footer text waits on the owner")
    scene.wm.refresh(force=True)
    turn = wall.turn_wall(scene.engine, SITE, "what did we do here?")
    phone = L.lookup(scene.platform, turn=turn, folder=SITE, phone=True)
    (row,) = phone.rows
    assert row["open"] == 1 and "recap" not in row and "decisions" not in row
    app = L.lookup(scene.platform, turn=turn, folder=SITE)
    assert app.rows[0]["open"] == 1 and app.rows[0]["recap"] and app.rows[0]["decisions"]


async def test_the_phone_lists_at_most_eight_and_says_how_many_more(scene):
    for i in range(10):
        _chat(scene, f"Product page {i}", SITE, hours_ago=i + 1)
    got = await _ask(scene, words="what did we do this week?", args={"folder": SITE, "limit": 20})
    assert len(_lines(got)) == WT.PHONE_MAX == 8
    assert "(and 2 more on record" in got.output


def test_the_answer_itself_stops_at_eight_lines_on_the_phone():
    """The second guard, below the tool's limit: ``answer`` handed ten rows
    sends eight on the phone and counts the rest; in the app (the control)
    it sends all ten."""
    at = utcnow() - timedelta(hours=1)
    rows = [{"id": f"r{i}", "kind": "chat", "ref": f"t{i}", "title": f"Product page {i}",
             "updated": at, "outcome": "", "times": 1, "open": 0, "folder": "", "files": []}
            for i in range(10)]
    found = SimpleNamespace(unreadable=False, client_refused=False, wall_ok=True, rows=rows,
                            partial=False, matched=10, held_back=0, building=False,
                            in_client=False, client_names=())
    now = utcnow().replace(tzinfo=None)  # as the tool passes it
    got = WT.answer(found, phone=True, now=now)
    assert len(_lines(got)) == WT.PHONE_MAX == 8 and got.data["count"] == 8, got.output
    assert "(and 2 more on record" in got.output
    app = WT.answer(found, phone=False, now=now)
    assert len(_lines(app)) == 10 and app.data["count"] == 10


# --------------------------------------------------------------------------- #
# 2. no folder path beyond its last part, in the tool and in the block
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("title", "sent"), [
    (r"Tidy C:\Users\Owner\Projects\Website\old images", "Tidy old images"),
    ("Fix /home/owner/site/menu.css now", "Fix menu.css now"),
    (r"Copy \\nas\share\photos\summer to the site", "Copy summer to the site"),
    (r"Check Projects\Website\draft.md", "Check draft.md"),
    ("Sort ~/Pictures/site/new before Friday", "Sort new before Friday"),
    ("C:\\Users\\Owner\\Projects\\Website\\", "Website"),
    # Never prose: these keep every word.
    ("Write the Q3/Q4 plan and/or a w/ notes page", "Write the Q3/Q4 plan and/or a w/ notes page"),
    ("See https://example.com/a/b for the layout", "See https://example.com/a/b for the layout"),
])
def test_a_path_inside_a_title_is_cut_to_its_last_part(title, sent):
    assert B.phone_title(title) == sent


async def test_a_title_holding_a_path_reaches_the_phone_without_it(scene):
    _chat(scene, r"Tidy C:\Users\Owner\Projects\Website\old images", SITE)
    got = await _ask(scene, words="what did we do this week?", args={"folder": SITE})
    assert _titles(got) == ["Tidy old images"]
    assert r"C:\Users" not in got.output and "Projects" not in got.output
    block = _block(scene, folder=SITE, words="what did we do here?")
    assert "Tidy old images" in block and r"C:\Users" not in block
    # The control: in the app the title is the owner's own words, path and all.
    app = _block(scene, folder=SITE, words="what did we do here?", phone=False)
    assert r"Tidy C:\Users\Owner\Projects\Website\old images" in app


#: Each part of the block a phone turn is given unasked, reached alone:
#: (turn folder, the owner's words, the row's title, its folder).
PARTS = {
    # Matched elsewhere by the message's words ("Elsewhere on record").
    "there": (DOCS, "tidy the website images", r"Tidy C:\Users\Owner\Projects\Website\images", SITE),
    # A client the owner named, in its folder that does not carry its name.
    "named": ("", "anything new for Hartleys?", r"Merge D:\Work\B-1234\drafts into one", H_OTHER),
    # A chat in the client's folder: that client's other folders.
    "others": (H, "anything new for Hartleys?", r"Merge D:\Work\B-1234\drafts into one", H_OTHER),
}


@pytest.mark.parametrize("part", sorted(PARTS))
def test_every_part_of_the_phones_block_cuts_paths_from_titles(scene, part):
    folder, said, title, where = PARTS[part]
    _chat(scene, title, where, hours_ago=2)
    phone = _block(scene, folder=folder, words=said)
    app = _block(scene, folder=folder, words=said, phone=False)
    assert title in app, app  # the control: the part is reached, and in the app tells the title whole
    short = B.phone_title(title)
    assert short and short in phone and title not in phone, phone
    assert "\\" not in phone and B.PHONE_NOTE in phone


# --------------------------------------------------------------------------- #
# 3. a title that names a client goes only when the owner's message named it
# --------------------------------------------------------------------------- #
async def test_a_named_clients_piece_whose_title_names_another_client_stays_home(scene):
    """The row's FOLDER is Hartleys' (named), its TITLE names Smith (not
    named): the title would put Smith's name on the messaging service."""
    _chat(scene, "Send Smith the price list", H + r"\Prices", hours_ago=2)
    _chat(scene, "Hartleys price list", H + r"\Prices", hours_ago=3)
    said = "what did we do for Hartleys this week?"
    got = await _ask(scene, words=said, args={"query": "price list"})
    assert _titles(got) == ["Hartleys price list"]
    assert "Smith" not in got.output and got.data["held_back"] == 1
    assert WT.left_out_words(1, in_client=False, phone=True) in got.output
    block = _block(scene, words=said)
    assert "Hartleys price list" in block and "Smith" not in block
    # Both named: both go.
    both = await _ask(scene, words="what did we do for Hartleys and Smith?", args={"query": "price list"})
    assert set(_titles(both)) == {"Send Smith the price list", "Hartleys price list"}
    # The control: in the app the Hartleys chat is told the title.
    app = await _ask(scene, words=said, args={"query": "price list"}, phone=False)
    assert "Send Smith the price list" in _titles(app)


@pytest.mark.parametrize("title", ["Invoice for smith", "jones follow up", "Note to JONES"])
async def test_a_client_named_in_any_case_in_a_title_stays_home(scene, title):
    """Lower case names nobody for the wall (``names.named_in``), but it
    still puts the name on the phone; a waiting name too."""
    _chat(scene, title, DOCS, hours_ago=2)
    _chat(scene, "Letter template", DOCS, hours_ago=3)
    got = await _ask(scene, words="what did we do this week?", args={"folder": DOCS})
    assert _titles(got) == ["Letter template"]
    assert title not in got.output and got.data["held_back"] == 1
    assert title not in _block(scene, folder=DOCS, words="what did we do here?")
    # The control: in the app, in a chat with no client, it is told.
    app = await _ask(scene, words="what did we do this week?", args={"folder": DOCS}, phone=False)
    assert title in _titles(app)


async def test_a_lower_case_name_the_owner_did_name_goes(scene):
    _chat(scene, "Invoice for smith", DOCS, hours_ago=2)
    got = await _ask(scene, words="what did we do for Smith?", args={"folder": DOCS})
    assert _titles(got) == ["Invoice for smith"]


def test_names_in_reads_any_case_and_waiting_names(scene):
    cmap = scene.cmap
    assert wall.names_in(cmap, "invoice for smith") == {"client:" + S_ID}
    assert wall.names_in(cmap, "jones and HARTLEYS") == {"waiting:" + J_ID, "client:" + H_ID}
    assert wall.names_in(cmap, "Letter template") == frozenset()
    # The owner's own words keep the capital rule.
    assert names.named_in("invoice for smith", cmap.names) == frozenset()


# --------------------------------------------------------------------------- #
# 4. the client argument on the phone
# --------------------------------------------------------------------------- #
async def test_on_the_phone_the_chats_own_client_is_not_named_unless_the_owner_did(scene):
    _chat(scene, "Hartleys price list", H + r"\Prices", hours_ago=2)
    got = await _ask(scene, folder=H, words="what did we do this week?", args={"client": "Hartleys"})
    assert got.output == WT.NAME_THE_CLIENT and _titles(got) == []
    assert "Hartleys" not in got.output
    named = await _ask(scene, folder=H, words="what did we do for Hartleys this week?",
                       args={"client": "Hartleys"})
    assert _titles(named) == ["Hartleys price list"]
    # The control: in the app the chat's own client is honoured.
    app = await _ask(scene, folder=H, words="what did we do this week?", args={"client": "Hartleys"},
                     phone=False)
    assert _titles(app) == ["Hartleys price list"]


def test_the_block_of_a_clients_phone_chat_names_the_client_only_when_the_owner_did(scene):
    """The block a phone chat in a client's folder (a chat tagged into that
    client's project) is given unasked: none of the client's work, and so no
    "In Hartleys' other folders" line, until the owner's message names it."""
    _chat(scene, "Price draft", H + r"\Prices", hours_ago=2)
    _chat(scene, "Bank feed fix", H_OTHER, hours_ago=3)
    quiet = _block(scene, folder=H + r"\Prices", words="what is left to do?")
    assert "Hartleys" not in quiet and "Price draft" not in quiet and "Bank feed fix" not in quiet
    named = _block(scene, folder=H + r"\Prices", words="what is left to do for Hartleys?")
    assert "Price draft" in named and "Bank feed fix" in named and "Hartleys" in named
    # The control: in the app the chat's own client is told without the name.
    app = _block(scene, folder=H + r"\Prices", words="what is left to do?", phone=False)
    assert "Price draft" in app and "Bank feed fix" in app and "Hartleys" in app


# --------------------------------------------------------------------------- #
# 5. Local only never
# --------------------------------------------------------------------------- #
async def test_on_the_phone_local_only_work_is_never_sent_even_on_this_network(scene):
    _chat(scene, "Private budget", SITE, hours_ago=1, local_only=True)
    _chat(scene, "Homepage copy", SITE, hours_ago=2)
    with egress.local_only_scope(True):
        got = await _ask(scene, words="what did we do this week?", args={"folder": SITE})
        app = await _ask(scene, folder=SITE, words="what did we do this week?", phone=False)
    assert _titles(got) == ["Homepage copy"]
    assert "Private budget" in _titles(app)  # the control: this network's own chat is told


# --------------------------------------------------------------------------- #
# 6. the whole door: a Telegram message, the real daemon and chat turn
# --------------------------------------------------------------------------- #
@pytest.mark.usefixtures("no_network")
def test_a_message_from_the_phone_gets_this_weeks_work_back_as_text(tmp_path, monkeypatch):
    import iron_jarvis.daemon.chat_turn as CT
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.providers.router import RouteResult
    from iron_jarvis.workmap.clients import store as store_mod
    from tests._fakes.phone_files import FakeTelegram, chat_root, message, telegram

    monkeypatch.setattr(CT, "GROUNDING_SOFT_S", 60.0)
    app = create_app(str(tmp_path / "home"))
    d = app.state.d
    platform = d.platform
    chat_root(platform, tmp_path)
    site = tmp_path / "Website"
    hartleys = tmp_path / "Hartleys"
    site.mkdir()
    hartleys.mkdir()
    store_mod.create(platform, folder=str(hartleys), name="Hartleys")
    s = SimpleNamespace(engine=platform.engine)
    copy = _chat(s, "Homepage copy", str(site), hours_ago=2, docs=[str(site / "index.html")])
    _recap(s, copy, "DONE: wrote the homepage copy\nOPEN: the footer text waits on the owner")
    _run(s, "Resize the product photos", str(site), hours_ago=5)
    # A title that holds a full path (short and fixed: the record keeps a
    # title clipped, and a runner's own folder is long).
    _chat(s, "Tidy C:" + chr(92) + "Sites" + chr(92) + "shop" + chr(92) + "old images", str(site), hours_ago=6)
    _chat(s, "Private budget", str(site), hours_ago=3, local_only=True)
    _chat(s, "Hartleys price list", str(hartleys), hours_ago=4)
    _chat(s, "Last month's banner", str(site), hours_ago=24 * 40)

    today = date.today()
    week = {"after": (today - timedelta(days=6)).isoformat(), "before": today.isoformat()}
    seen: dict = {"tools": [], "told": []}

    async def fake_complete(*, system, messages, tools=None, **kw):
        seen["tools"].append([t.get("name") for t in tools or []])
        told = [str(getattr(m, "content", "")) for m in messages if getattr(m, "role", "") == "tool"]
        if not told:
            return RouteResult(LLMResponse(text="", tool_calls=[ToolCall("c1", "work_history", week)],
                                           usage={"input_tokens": 3, "output_tokens": 1}), "mock", "mock")
        seen["told"].append(told[-1])
        # The model relays the lines it was given, as a model would.
        lines = [ln for ln in told[-1].splitlines() if ln.startswith("- ")]
        return RouteResult(LLMResponse(text="This week:\n" + "\n".join(lines),
                                       usage={"input_tokens": 3, "output_tokens": 1}), "mock", "mock")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    fake = FakeTelegram([message(10, text="what did we finish this week?")])
    poll = d.inbound_poller
    poll.notifier.add_channel("tg", telegram(fake))

    async def go():
        res = await poll.poll_once()
        await poll.drain()
        return res

    results = asyncio.run(go())
    row = next(r for r in results if r.get("channel") == "tg")
    assert row["status"] == "chat", row
    assert seen["tools"] and "work_history" in seen["tools"][0], seen["tools"][:1]  # armed by the words
    assert seen["told"], "the tool never answered"
    sent = fake.texts[-1]
    assert f"- Homepage copy · {B.date_words(utcnow() - timedelta(hours=2))} · still open" in sent, sent
    assert "- Resize the product photos · " in sent and "· finished" in sent
    assert "- Tidy old images · " in sent  # the path cut to its last part
    assert "Sites" not in sent and "shop" not in sent
    # Nothing from Local only work, another month, or a client the message did not name.
    for gone in ("Private budget", "banner", "Hartleys"):
        assert gone not in sent and gone not in seen["told"][-1], gone
    # No path, file, link or recap line, in what was sent or what the model was told.
    for text in (sent, seen["told"][-1]):
        assert str(tmp_path) not in text and str(site) not in text
        assert "index.html" not in text and "/chat?" not in text and "/memory?" not in text
        assert "footer text" not in text
