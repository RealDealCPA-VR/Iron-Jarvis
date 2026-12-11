"""H-18: what is Local only is said truly, and a setup that cannot be read
is never taken as ordinary.

1. A phone question that joins an older one says what is really Local only,
   off each part's own record: an ordinary phone chat's file asked while a
   Local only SCHEDULE's (or rule's) question still waits never says "This
   chat is Local only" (10-c's askers passed no kind and fell back to
   "chat"). Through the real askers: ``phone_send.phone_card`` and the
   inbound reply's ``_ask_files_back``. Nothing is sent before a Send.
"""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path

import pytest

from iron_jarvis.comm import files_back
from iron_jarvis.comm import media
from iron_jarvis.comm.prompts import FILE_SEND_KIND, FILE_SEND_OPTIONS, PendingPromptStore
from iron_jarvis.comm.threads import CommThreadStore
from tests._fakes.phone_back import FakeTelegramBack, making_turn, telegram_back
from tests._fakes.phone_files import ME, message, poller, run

pytestmark = pytest.mark.usefixtures("no_network")

ALERT_CHAT = "4242"
SHEET = b"PK-sheet-" + b"x" * 2048
SECRET = "family-budget.xlsx"


def _wire(platform, fake, name: str = "tg"):
    ch = telegram_back(fake, chat_id=ALERT_CHAT)
    platform.notifier.add_channel(name, ch)
    return ch


def _older_local_only_question(platform, tmp_path, origin: str) -> None:
    """A Local only schedule's (or rule's) run asks first on the phone, and
    nobody has answered yet."""
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    (work / SECRET).write_bytes(SHEET)
    out = asyncio.run(media.send_to_phone(
        platform, [str(work / SECRET)], origin=origin, folders=[work], local_only=True))
    assert out.status == "asked", out


def _open_prompts(platform):
    from sqlmodel import select

    from iron_jarvis.comm.models import PendingPromptRecord as P
    from iron_jarvis.core.db import session_scope

    with session_scope(platform.engine) as db:
        return list(db.exec(select(P).where(P.kind == FILE_SEND_KIND, P.status == "open")).all())


# --------------------------------------------------------------------------- #
# 1. the phone's own card (phone_send in an ORDINARY phone chat)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("origin", "kind"), [(media.ORIGIN_SCHEDULE, "schedule"), (media.ORIGIN_RULE, "rule")])
def test_an_ordinary_phone_chats_card_beside_a_local_only_runs_question_says_what_is_local_only(
        platform, tmp_path, origin, kind):
    """The validator's probe: 'This chat is Local only, so the 2 files ...
    it made were not sent.' was untrue (the chat is ordinary; a schedule's
    question was waiting)."""
    from iron_jarvis.comm.phone_send import phone_card

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    _older_local_only_question(platform, tmp_path, origin)
    chat_file = tmp_path / "mine" / "notes.pdf"
    chat_file.parent.mkdir()
    chat_file.write_bytes(b"%PDF" + b"y" * 4092)
    who = types.SimpleNamespace(store=PendingPromptStore(platform.engine), channel="tg", sender_id=str(ME),
                                thread_id="", local_only=False)

    card = phone_card(platform, who, chat_file)

    assert card.ok, card.words
    assert "This chat is Local only" not in card.words
    assert card.words == (
        f"Some files here come from a Local only {kind}, so the 2 files (6 KB) were not sent. "
        "Send them through Telegram?"), card.words
    assert SECRET not in card.words and "notes.pdf" not in card.words
    assert fake.uploads == []
    (rec,) = _open_prompts(platform)
    assert files_back.ref_of(rec.ref_id) == files_back.LocalOnlyOf((kind,), True)


def test_a_local_only_schedules_second_question_still_says_this_schedule(platform, tmp_path):
    """One kind alone keeps its words."""
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    _older_local_only_question(platform, tmp_path, media.ORIGIN_SCHEDULE)
    _older_local_only_question(platform, tmp_path / "again", media.ORIGIN_SCHEDULE)

    (rec,) = _open_prompts(platform)
    assert rec.question == "This schedule is Local only, so the 2 spreadsheets (4 KB) it made were not sent. " \
                           "Send them through Telegram?", rec.question


def test_a_local_only_schedules_question_beside_an_ordinary_chats_says_what_is_local_only(platform, tmp_path):
    """The other way round: an ordinary phone chat's card waits, then a
    Local only schedule's run asks (``media._ask_phone_first``)."""
    from iron_jarvis.comm.phone_send import phone_card

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    mine = tmp_path / "mine" / "notes.pdf"
    mine.parent.mkdir()
    mine.write_bytes(b"%PDF" + b"y" * 4092)
    who = types.SimpleNamespace(store=PendingPromptStore(platform.engine), channel="tg", sender_id=str(ME),
                                thread_id="", local_only=False)
    assert phone_card(platform, who, mine).ok

    _older_local_only_question(platform, tmp_path, media.ORIGIN_SCHEDULE)

    (rec,) = _open_prompts(platform)
    assert rec.question == ("Some files here come from a Local only schedule, so the 2 files (6 KB) were not "
                            "sent. Send them through Telegram?"), rec.question
    assert fake.uploads == []


def test_a_question_kept_before_h18_names_no_kind(platform, tmp_path):
    """An older question kept with no kind on its record: the words name
    none ('Local only work'), never a guess."""
    from iron_jarvis.comm.phone_send import phone_card

    fake = FakeTelegramBack([])
    _wire(platform, fake)
    old = tmp_path / "old.xlsx"
    old.write_bytes(SHEET)
    store = PendingPromptStore(platform.engine)
    store.replace_kind(FILE_SEND_KIND, "tg", str(ME), "", lambda _older: (
        json.dumps({"paths": [str(old)], "local_only": True, "left": [], "once": True}), "old question"),
        FILE_SEND_OPTIONS)
    mine = tmp_path / "mine.xlsx"
    mine.write_bytes(SHEET)
    who = types.SimpleNamespace(store=store, channel="tg", sender_id=str(ME), thread_id="", local_only=True)

    card = phone_card(platform, who, mine)

    assert card.words == ("These files come from Local only work, so the 2 spreadsheets (4 KB) were not sent. "
                          "Send them through Telegram?"), card.words


# --------------------------------------------------------------------------- #
# 1. the inbound reply's question (a reply's own files, 10-b)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("origin", "kind"), [(media.ORIGIN_SCHEDULE, "schedule"), (media.ORIGIN_RULE, "rule")])
def test_an_ordinary_phone_replys_question_beside_a_local_only_runs_says_what_is_local_only(
        platform, tmp_path, origin, kind):
    fake = FakeTelegramBack([])
    _wire(platform, fake)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    _older_local_only_question(platform, tmp_path, origin)
    sheet = Path(platform.config.home) / "uploads" / "march.xlsx"
    fake.updates = [message(1, text="turn this into a spreadsheet")]

    run(poller(platform, telegram_back(fake), turn=making_turn(sheet)))

    question = [m["text"] for m in fake.sent if m.get("reply_markup")][-1]
    assert "This chat is Local only" not in question, question
    assert question.startswith(
        f"Iron Jarvis: Some files here come from a Local only {kind}, so the 2 spreadsheets (2 KB) were not "
        "sent. Send them through Telegram?"), question
    assert SECRET not in question and "march.xlsx" not in question
    assert fake.uploads == []


# --------------------------------------------------------------------------- #
# 2. a chat whose saved setup cannot be read (GET and PUT /chat/threads/{id})
# --------------------------------------------------------------------------- #
#: A Local only chat's saved setup, cut off mid-write: it cannot be parsed.
DAMAGED = '{"local_only": true, "provider": "ollama", "model": "qwen3:8b", "workspace_dir": "C:/w'


def _damaged_chat(engine, raw: str = DAMAGED) -> str:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(engine) as db:
        r = ChatThreadRecord(title="Budget talk", setup_json=raw,
                             messages_json=json.dumps([{"role": "user", "content": "the figures"}]))
        db.add(r)
        db.commit()
        return r.id


def _stored_setup(engine, tid: str) -> str:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(engine) as db:
        return db.get(ChatThreadRecord, tid).setup_json


@pytest.fixture
def chat_app(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "root"))
    # No lifespan: no background loop starts.
    return app.state.platform.engine, TestClient(app)


@pytest.mark.parametrize("raw", [DAMAGED, "[1, 2]", "not json at all"])
def test_a_chat_whose_setup_cannot_be_read_is_served_local_only(chat_app, raw):
    engine, c = chat_app
    tid = _damaged_chat(engine, raw)

    got = c.get(f"/chat/threads/{tid}")

    assert got.status_code == 200, got.text
    assert got.json()["setup"] == {"local_only": True, "local_only_unread": True}


def test_a_readable_setup_is_served_as_saved(chat_app):
    engine, c = chat_app
    tid = _damaged_chat(engine, json.dumps({"provider": "ollama", "model": "qwen3:8b"}))

    assert c.get(f"/chat/threads/{tid}").json()["setup"] == {"provider": "ollama", "model": "qwen3:8b"}


@pytest.mark.parametrize("setup", [
    {"provider": "claude-cli", "model": "sonnet", "local_only": False},  # the page's save of another change
    {"provider": "claude-cli", "model": "sonnet"},
    None,  # a clear
])
def test_a_save_over_a_setup_that_cannot_be_read_keeps_local_only_on(chat_app, setup):
    """The page shows Local only on (GET above); a save of anything else in
    that chat's setup never makes it an ordinary chat."""
    engine, c = chat_app
    tid = _damaged_chat(engine)

    r = c.put(f"/chat/threads/{tid}", json={"messages": [{"role": "user", "content": "the figures"}],
                                            "setup": setup})

    assert r.status_code == 200, r.text
    stored = json.loads(_stored_setup(engine, tid))
    assert stored["local_only"] is True
    assert c.get(f"/chat/threads/{tid}").json()["setup"]["local_only"] is True
    if setup:
        assert stored["provider"] == "claude-cli", "the rest of the save is kept"


def test_the_persons_own_turn_off_makes_it_ordinary(chat_app):
    engine, c = chat_app
    tid = _damaged_chat(engine)

    r = c.put(f"/chat/threads/{tid}", json={
        "messages": [{"role": "user", "content": "the figures"}],
        "setup": {"provider": "claude-cli", "model": "sonnet", "local_only": False, "local_only_turned_off": True}})

    assert r.status_code == 200, r.text
    stored = json.loads(_stored_setup(engine, tid))
    assert "local_only" not in stored and "local_only_turned_off" not in stored
    assert stored["provider"] == "claude-cli"


def test_a_readable_local_only_chat_is_still_turned_off_by_its_save(chat_app):
    """Nothing changes for a chat whose setup reads: its save turns it off."""
    engine, c = chat_app
    tid = _damaged_chat(engine, json.dumps({"local_only": True}))

    c.put(f"/chat/threads/{tid}", json={"messages": [], "setup": {"provider": "claude-cli", "model": "sonnet"}})

    assert "local_only" not in json.loads(_stored_setup(engine, tid))


# --------------------------------------------------------------------------- #
# 6. a Local only coding session whose saved setup cannot be read stays home
# --------------------------------------------------------------------------- #
#: A Local only coding session's saved setup, cut off mid-write.
DAMAGED_SESSION = '{"local_only": true, "provider": "ollama", "model": "qwen3:8b", "workspace_dir": "C:/w'
SESSION_SECRET = "PRIVATE-FIGURES-42"


def _damage_session(engine, tid: str, raw: str = DAMAGED_SESSION) -> None:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.setup_json = raw
        db.add(row)
        db.commit()


@pytest.mark.parametrize("raw", [DAMAGED_SESSION, "[1]", "nonsense"])
def test_every_reader_of_a_sessions_setup_reads_one_that_cannot_be_read_as_local_only(raw):
    from iron_jarvis.daemon.routes import build as B
    from iron_jarvis.daemon.routes import build_harness as BH
    from iron_jarvis.harness import sessions as S

    row = types.SimpleNamespace(setup_json=raw)
    for reader in (S._setup, B._setup_of, BH._setup):  # noqa: SLF001
        assert reader(row) == {"local_only": True}, reader
        assert reader(row) is not reader(row), "a fresh dict every read (a writer may change it)"
    for empty in ("", None, "   "):
        assert S._setup(types.SimpleNamespace(setup_json=empty)) == {}
    assert S._setup(types.SimpleNamespace(setup_json='{"model": "m"}')) == {"model": "m"}


async def test_the_cloud_reviewer_is_never_called_on_findings_of_a_damaged_local_only_session(plat, tmp_path):
    """``team_notes.any_local_only`` (its docstring: 'True when unsure') read
    a damaged setup through the lenient reader as NOT Local only, so the
    reviewer's cloud model was sent the session's findings."""
    from tests.test_team_notes_v14230 import _finding, _review, _seed, _thread

    _seed(plat, tmp_path, n_per=(2,))
    thread = _thread(plat, tmp_path / "lo", local_only=True)
    _damage_session(plat.engine, thread)
    scope = f"build:{thread}"
    rev = _review(plat, scope, "r-lo")
    _finding(plat, scope, rev, 1, what=f"{SESSION_SECRET} is wrong")
    _finding(plat, scope, rev, 2)
    plat.agents_registry.register("rev", "You are rev.", [], provider="anthropic", model="claude-x",
                                  roles=["review"])

    out = await TN.distill(plat, "qwen")

    assert out.reason == TN.REASON_LOCAL_ONLY
    assert plat.router.calls == []


async def test_a_role_brief_is_never_proposed_from_a_damaged_local_only_sessions_findings(tmp_path):
    """The role-brief proposal rides EVERY helper of the role, cloud ones
    too: a habit cited from a Local only session's findings is never put in
    one (``any_local_only``), a damaged setup included."""
    from fastapi.testclient import TestClient

    from iron_jarvis.harness import library
    from tests.test_team_notes_v14230 import HABIT, WORKER, _accepted, _app, _seed

    app, p = _app(tmp_path)
    p.agents_registry.register("kimi", "You are kimi.", [], provider="ollama", model="kimi", roles=["code"])
    threads = _seed(p, tmp_path)
    _damage_session(p.engine, threads[0], '{"local_only": true, "git": {"checkout": "x')
    client = TestClient(app)
    _accepted(p, "kimi", "Run the tests before reporting a piece as done")
    (row,) = (await TN.distill(p, WORKER)).minted

    r = client.post(f"/coach/proposals/{row.id}/accept")

    assert r.status_code == 200, r.text
    view = library.view(p.engine, str(tmp_path / "ws1"))
    assert [e for e in view["proposals"] if e["kind"] == "layer_edit"] == [], view["proposals"]
    assert not (tmp_path / "ws1" / ".ironjarvis" / "harness" / "sub_agents" / "code.md").exists()
    assert HABIT  # the habit itself was accepted for its member (team notes), not for the role


async def test_follow_up_suggestions_of_a_damaged_local_only_session_never_reach_a_cloud_model(tmp_path):
    """``harness/followups.suggest`` sends the session's last exchange to its
    model; a damaged setup lost the session's own (local) model, so the
    default (a cloud model) was asked, outside Local only."""
    from iron_jarvis.daemon.routes import followups as F
    from iron_jarvis.harness import followups
    from iron_jarvis.harness import sessions as S
    from iron_jarvis.platform import build_platform
    from tests.test_team_notes_v14230 import FakeRouter

    p = build_platform(str(tmp_path / "home"))
    p.config.chat_followups = True
    p.config.default_provider, p.config.default_model = "anthropic", "claude-x"
    p.router = FakeRouter(text="1. Next?\n")
    (tmp_path / "w").mkdir()
    tid = S.create(p.engine, str(tmp_path / "w"), "s", {"local_only": True, "provider": "ollama",
                                                         "model": "qwen3:8b"}).id
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.messages_json = json.dumps([{"role": "user", "content": f"sum {SESSION_SECRET}"},
                                        {"role": "assistant", "content": "The sum is 42."}])
        db.add(row)
        db.commit()
    _damage_session(p.engine, tid)

    got = await followups.suggest(p, tid)

    assert got["reason"] == F.LOCAL_ONLY_REASON, got
    assert p.router.calls == []


async def test_a_council_reviewer_never_reads_the_attempts_of_a_damaged_local_only_session(tmp_path):
    """``harness/council.review_gate`` (through ``routes/build._setup_of``):
    its docstring says 'a session that cannot be read is unsure, and unsure
    never reaches a reviewer', yet a damaged setup read as an ordinary one,
    so a cloud reviewer was let read every attempt's change."""
    from iron_jarvis.harness import council as C
    from iron_jarvis.harness import sessions as S
    from iron_jarvis.platform import build_platform

    p = build_platform(str(tmp_path / "home"))
    (tmp_path / "w").mkdir()
    tid = S.create(p.engine, str(tmp_path / "w"), "s", {"local_only": True}).id
    _damage_session(p.engine, tid)
    seat = C.ReviewerSeat(label="Claude", provider="claude-cli", model="sonnet", where="cloud", cost="plan")
    plan = types.SimpleNamespace(council=types.SimpleNamespace(reviewer=seat), local_only=False, thread_id=tid)

    words, local_only = await C.review_gate(p, plan)

    assert local_only is True
    assert words == C.REVIEWER_LOCAL_ONLY.format(label="Claude"), words


def test_a_damaged_chat_setup_written_by_the_phone_or_the_sidebar_stays_local_only(tmp_path):
    """Two writers that merged into a chat's setup and saved it read a setup
    that cannot be read as {}, so their write made the chat an ordinary one."""
    from iron_jarvis.browser.panel_chat import _without_open
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.platform import build_platform

    p = build_platform(str(tmp_path / "home"))
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id="c1", setup_json=DAMAGED, messages_json="[]"))
        db.add(ChatThreadRecord(id="c2", setup_json=DAMAGED, messages_json="[]"))
        db.commit()
    store = CommThreadStore(p.engine)

    assert store.set_report_out("c1", "rec-1", "changed")[0] is True
    assert store.set_setup_value("c2", "title_hint", "x") is True

    for tid in ("c1", "c2"):
        assert json.loads(_stored_setup(p.engine, tid))["local_only"] is True, tid
    assert json.loads(_without_open(DAMAGED)) == {"local_only": True}


# borrowed from the file that pins team notes
from iron_jarvis.agents import team_notes as TN  # noqa: E402
from tests.test_team_notes_v14230 import plat  # noqa: E402,F401


# --------------------------------------------------------------------------- #
# 3. 43-c: a desk's answer with a bad server id (peers/library_door.server_of)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad", ["../../peer/v1/pair", "box/../x", "", "a" * 40, "Box", "x?y=1", "-lead"])
async def test_a_server_the_desk_names_by_a_bad_id_is_dropped_and_never_put_in_a_request_path(
        tmp_path, monkeypatch, bad):
    from iron_jarvis.peers import model_relay as MR
    from tests.test_next_leaps_43c_remote_library import _desk_answers, _OnePeerStore

    def server(sid: str) -> dict:
        return {"id": sid, "label": f"desk {sid}", "kind": "ollama", "downloads": True,
                "actions": {"load": True, "unload": True, "remove": True, "why": ""}}

    answer = (200, json.dumps({"servers": [server(bad), server("box")]}))
    d, LD, asked = _desk_answers(tmp_path, monkeypatch, [answer, (200, "{}"), (200, "{}")])

    assert await LD.refresh(d, _OnePeerStore.peer) == "shared"

    assert [s["id"] for s in d.peer_libraries["p1"]["servers"]] == ["box"]
    # A press on the dropped server finds nothing to ask: no request names it.
    bad_node = MR.peer_node_id("p1", bad)
    try:
        await LD.view(d, bad_node, "")
    except Exception:  # noqa: BLE001 — a refusal in words is fine; a request is not
        pass
    await LD.downloads(d, read={})
    allowed = {f"GET {LD.HARDWARE_PATH}", f"GET {LD.LIBRARY_PATH}/box", f"GET {LD.DOWNLOADS_PATH}"}
    assert asked and set(asked) <= allowed, asked


# --------------------------------------------------------------------------- #
# 4. 39-c: a record whose NAME stays home is never named on the phone
#    (comm/report_phone._local_only, its name_home check on its own)
# --------------------------------------------------------------------------- #
def test_a_report_whose_name_stays_home_is_never_sent_even_without_words_home(phone):
    from iron_jarvis.agents import chat_delivery as cd
    from iron_jarvis.comm import report_phone as RP

    s = phone
    CommThreadStore(s.p.engine).set_report_out(s.tid, f"schedule:{s.rid}", RP.SAID_YES)
    line = cd.report_line({"kind": "schedule", "name": "Budget for the Smiths", "id": s.rid, "words": "ok",
                           "outcome": "Done", "key": "schedule:test:2"})
    assert line is not None
    source = {**line["reportFrom"], cd.REPORT_NAME_HOME: True}
    assert not source.get(cd.REPORT_WORDS_HOME) and not source.get("local_only")

    out = RP.write(s.p.engine, s.p.event_bus, s.tid, line, source, platform=s.p)

    assert out["appended"] == 1 and out["phone"] == "local_only", out
    assert list(s.fake.texts) == []


from tests.test_leap39c_phone_report import phone  # noqa: E402,F401 — the 39-c phone chat


# --------------------------------------------------------------------------- #
# 5. H-15: acting._within itself; 10-c: a rule POSTed without the switch
# --------------------------------------------------------------------------- #
#: Look-alike sibling folders the disk keeps apart and pathlib's str.lower
#: reads as one (H-15's list).
LOOK_ALIKES = [("\u03b8eta", "\u03f4eta"), ("\U00010428ork", "\U00010400ork"),
               ("\u00dfig", "\u1e9eig"), ("\u03c9hm", "\u2126hm"), ("work", "wor\u212a")]


@pytest.mark.parametrize(("name", "look_alike"), LOOK_ALIKES)
def test_acting_within_refuses_a_look_alike_sibling_of_the_folder(tmp_path, name, look_alike):
    """``desktop/acting._within`` (the Save box's folder-inside test) reads
    names as the disk does: a sibling folder whose name only case-folds to
    the chat folder's is OUTSIDE it (pathlib's ``is_relative_to`` on Windows
    read it as the folder itself)."""
    from iron_jarvis.desktop import acting

    chat, sibling = tmp_path / name, tmp_path / look_alike
    chat.mkdir()
    sibling.mkdir()

    assert acting._within(sibling, chat) is False  # noqa: SLF001
    assert acting._within(sibling / "x.txt", chat) is False  # noqa: SLF001
    assert acting._within(chat / "a" / "x.txt", chat) is True  # noqa: SLF001
    assert acting._within(chat, chat) is True  # noqa: SLF001


def test_a_rule_posted_without_send_its_files_to_my_phone_is_stored_off(chat_app):
    """10-c: the rule POST's 'Send its files to my phone' starts off
    (``schemas.ReflexRuleBody.send_files`` False), on an agent rule too."""
    engine, c = chat_app
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.reflex.models import ReflexRule

    made = c.post("/reflex/rules", json={"name": "ag", "source": "comm", "match": "sheet", "action": "session"})

    assert made.status_code == 200, made.text
    assert made.json()["send_files"] is False
    with session_scope(engine) as db:
        assert db.get(ReflexRule, made.json()["id"]).send_files is False


async def test_the_phone_cannot_say_it_turned_off_a_chat_whose_setup_is_not_a_setup(chat_app):
    """A saved setup that is JSON but not an object (``[1]``) cannot be read,
    so H-17's phone guard refuses the phone's save that would make the chat
    ordinary (403) and the stored row is left as it was, whatever the phone
    says it turned off (11-a: turned off on the PC only)."""
    import httpx

    from iron_jarvis.phone.context import as_phone

    engine, c = chat_app
    tid = _damaged_chat(engine, "[1]")
    body = {"messages": [{"role": "user", "content": "x"}],
            "setup": {"provider": "claude-cli", "local_only": False, "local_only_turned_off": True}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.app), base_url="http://testserver") as ac:
        with as_phone("phone-1", "Pocket", True):
            r = await ac.put(f"/chat/threads/{tid}", json=body)

    assert r.status_code == 403, r.text
    assert _stored_setup(engine, tid) == "[1]"


def test_the_local_only_set_holds_a_chat_whose_setup_is_json_but_not_a_setup(chat_app):
    """H-18 review: one meaning of 'cannot be read' in the Local only set
    too. A saved setup that is valid JSON but not an object (``[1]``,
    ``null``) is IN ``egress.local_only_thread_ids`` (it used to pass the SQL
    ``json_valid`` filter and be left out), so every caller keeps it home."""
    from iron_jarvis.providers import egress

    engine, _c = chat_app
    odd = {raw: _damaged_chat(engine, raw) for raw in ("[1]", "null", "5", '"x"', "  [1, 2]")}
    plain = _damaged_chat(engine, '{"provider": "ollama"}')
    empty = _damaged_chat(engine, "")

    got = egress.local_only_thread_ids(engine)

    assert got is not None
    assert set(odd.values()) <= got, {raw: tid in got for raw, tid in odd.items()}
    assert plain not in got and empty not in got


def test_the_strict_reader_takes_json_that_is_not_a_setup_as_unread():
    """H-18: one meaning of 'cannot be read' everywhere: JSON that is not an
    object is no setup, so H-14's and H-17's readers fail closed on it too."""
    from iron_jarvis.providers import egress

    for raw in ("[1]", "5", '"x"', "null", DAMAGED):
        assert egress.setup_unread(raw) is True, raw
        assert egress.setup_local_only_read(raw) is None, raw
        assert egress.setup_local_only_or_unread(raw) is True, raw
    for raw in ("", None, "{}", '{"model": "m"}'):
        assert egress.setup_unread(raw) is False
        assert egress.setup_local_only_read(raw) is False


@pytest.mark.parametrize("raw", [DAMAGED_SESSION, "[1]", "null", "nonsense", '{"local_only": true}'])
def test_the_records_reader_of_a_sessions_setup_reads_one_that_cannot_be_read_as_local_only(raw):
    """``settings/records_build._local_only_session`` decides whether a Local
    only session's title goes into a turn that may reach a cloud model (the
    no-match list, the spend card, the sealed-room reply). JSON that is not a
    setup (``[1]``, ``null``) read as NOT Local only there (H-18 review)."""
    from iron_jarvis.settings import records_build as RB

    assert RB._local_only_session(types.SimpleNamespace(setup_json=raw)) is True  # noqa: SLF001
    for ordinary in ("", None, "{}", '{"local_only": false}', '{"model": "m"}'):
        assert RB._local_only_session(types.SimpleNamespace(setup_json=ordinary)) is False, ordinary  # noqa: SLF001


@pytest.mark.parametrize("raw", [DAMAGED, "[1]"])
async def test_the_chat_tool_and_its_undo_read_a_chat_whose_setup_cannot_be_read_as_local_only(tmp_path, raw):
    """``records_history._chat_state`` read a damaged chat as NOT Local only
    (H-18 review): the chat tool said "This chat is not Local only." (untrue
    on every other door), "turn it on" snapped the state before as off, and
    its Undo then wrote Local only off: an ordinary chat through an Undo of a
    turn-on."""
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.providers import egress
    from iron_jarvis.settings import records_history as H
    from iron_jarvis.tools.base import ToolContext

    p = create_app(str(tmp_path / "home")).state.platform
    tid = _damaged_chat(p.engine, raw)
    tool = H.ChatLocalOnlyTool(p)
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat",
                      config=p.config, event_bus=p.event_bus, engine=p.engine, thread_id=tid)

    on = await tool.execute({"on": True}, ctx)
    off = await tool.execute({"on": False}, ctx)  # no card was shown: nothing may turn it off
    prior = H.snap_chat_local_only(p, tid)
    said = H.restore_chat_local_only(p, tid, prior)

    assert on.ok is False and on.error == "This chat is already Local only.", on
    assert off.ok is False and "needs the user's OK on a card" in off.error, off
    assert prior == {"local_only": True}
    assert said == "undo: Local only is on for this chat again"
    assert egress.setup_local_only_or_unread(_stored_setup(p.engine, tid)) is True
