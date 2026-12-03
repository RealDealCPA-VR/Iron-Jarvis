"""Next leaps 04-c (build-out plan R3.37, idea 04 "Pick up where you left
off"): a client's whole picture (``docs/next-leaps/01-comes-to-you-and-
scroll-back.md``).

A client's page opens with "Where things stand" (``GET /clients/{id}``'s
``where_things_stand``, ``workmap/standing.for_client``): for each folder of
the client holding earlier work, the last piece of work there and every open
item there, with Continue per folder (03-a's new-chat door). A Project's
Activity shows the open items of its folder (``GET
/projects/{id}/open-items``). Pinned here:

* a client with two folders shows both folders' open items on one page (the
  phase's "done when");
* only that client's CONFIRMED folders count: another client's folder (even
  one inside this client's folder), and a folder that only names the client,
  never appear; a name still waiting for a yes, and a client that became Not
  a client, show nothing and read nothing;
* a forgotten folder stays forgotten;
* a failed read says so in words, never "nothing here" (one folder, the
  folders' list, the client map);
* Continue is 03-a's door, built by its own constant;
* what a chat or a model is told does not change: the page is the owner's
  screen only (the work block and the client block a turn gets are the same
  before and after the page is read, no prompt seam reads it, and a
  project's recent activity lines carry no open item).

Made-up names and folders only; nothing is looked up on disk.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import new_id, utcnow
from iron_jarvis.core.models import ChatThreadRecord, Project
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.projects import recent_activity as RA
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import keys, pickup, standing
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap.clients import ClientsUnreadable, names, store
from iron_jarvis.workmap.clients import block as CB
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkClient, WorkClientFolder, WorkForgotten, WorkRecap

HART = r"D:\Work\Hartleys"
HART_YEAR = HART + r"\2026"
SCANS = r"E:\Scans\Hartleys"
SMITH = r"D:\Work\Smith"
DOWNLOADS = r"C:\Users\Pat\Downloads"
INNER = HART + r"\Lee"  # inside Hartleys' folder, but Lee's own folder

#: The 03-a door, as the dashboard accepts it (lib/improvements.ts NOTICE_DOOR).
DOOR_RX = re.compile(r"^/chat\?new=1&folder=[A-Za-z0-9%._~-]{1,1200}$")
SRC = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_turn, "GROUNDING_SOFT_S", 60.0)
    monkeypatch.setitem(store._LOOP, "loop", None)
    app = create_app(str(tmp_path / "home"))

    class Scene:
        pass

    s = Scene()
    s.app, s.client, s.platform = app, TestClient(app), app.state.platform
    s.engine = s.platform.engine
    s.wm = work_map(s.engine, s.platform.config.home)
    return s


def _chat(s, folder, title, *, hours_ago=1.0, local_only=False) -> str:
    setup: dict = {"workspace_dir": folder}
    if local_only:
        setup["local_only"] = True
    messages = [{"role": "user", "content": "please"}, {"role": "assistant", "content": "done"}]
    with session_scope(s.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages), setup_json=json.dumps(setup),
                               updated_at=utcnow() - timedelta(hours=hours_ago))
        db.add(rec)
        db.commit()
        return rec.id


def _recap(s, tid, *lines):
    # Kept at its conversation's last change (an injected time, so the items
    # of several recaps keep the order of their work, never a coarse clock's).
    with session_scope(s.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT, text="\n".join(lines),
                         source_updated=R.stamp_of(rec.updated_at), created_at=rec.updated_at))
        db.commit()


def _client(s, folder, name) -> str:
    r = s.client.post("/clients", json={"folder": folder, "name": name})
    assert r.status_code == 200, r.text
    return r.json()["client"]["id"]


def _built(s):
    s.wm.refresh(force=True)


def _two_folders(s):
    """Hartleys (two folders, work in a year folder under the first), Smith,
    and a Downloads chat that only names Hartleys."""
    hid = _client(s, HART, "Hartleys")
    assert s.client.post(f"/clients/{hid}/folders", json={"folder": SCANS}).status_code == 200
    sid = _client(s, SMITH, "Smith")
    t1 = _chat(s, HART_YEAR, "Plan the spring catalogue", hours_ago=1)
    t2 = _chat(s, SCANS, "Sort the scanned letters", hours_ago=3, local_only=True)
    t3 = _chat(s, SMITH, "Smith newsletter", hours_ago=2)
    t4 = _chat(s, DOWNLOADS, "Hartleys letter draft", hours_ago=4)
    _built(s)
    _recap(s, t1, "Done: Drafted the cover", "Decided: Use the blue cover", "Open: Ask Ann about the print run")
    _recap(s, t2, "Open: Send the signed letter back to Tom")
    _recap(s, t3, "Open: Smith wants the logo in green")
    _recap(s, t4, "Open: Reply to the Hartleys letter")
    return hid, sid, (t1, t2, t3, t4)


def _stand(s, cid):
    r = s.client.get(f"/clients/{cid}")
    assert r.status_code == 200, r.text
    return r.json()["where_things_stand"]


def _by_folder(stand):
    return {f["folder"]: f for f in stand["folders"]}


# --------------------------------------------------------------------------- #
# the picture
# --------------------------------------------------------------------------- #
def test_a_client_with_two_folders_shows_both_folders_open_items_on_one_page(scene):
    hid, _sid, (t1, t2, _t3, _t4) = _two_folders(scene)
    stand = _stand(scene, hid)
    assert stand["unreadable"] is False and stand["more"] == 0
    got = _by_folder(stand)
    assert set(got) == {HART_YEAR, SCANS}
    # Newest work first.
    assert [f["folder"] for f in stand["folders"]] == [HART_YEAR, SCANS]
    year, scans = got[HART_YEAR], got[SCANS]
    assert [i["text"] for i in year["open"]] == ["Ask Ann about the print run"]
    # The owner's own Local only work is on the owner's own page.
    assert [i["text"] for i in scans["open"]] == ["Send the signed letter back to Tom"]
    assert stand["open_count"] == 2 and year["open_count"] == 1
    # The last work in each folder, with where it opens.
    assert year["last"]["title"] == "Plan the spring catalogue" and year["last"]["link"].endswith(t1)
    assert scans["last"]["title"] == "Sort the scanned letters" and scans["last"]["link"].endswith(t2)
    assert year["label"] == "Hartleys › 2026" and year["name"] == "2026"
    for f in (year, scans):
        assert f["unreadable"] is False
        # Each item names the work it came from.
        assert all(i["id"].startswith("open_") and i["entry_id"] and i["title"] for i in f["open"])
    # Exactly the folder's own card: a new chat there shows the same items.
    card = pickup.pick_up(scene.platform, HART_YEAR, local=True)
    assert [i["id"] for i in card["open"]] == [i["id"] for i in year["open"]]
    assert card["last"]["id"] == year["last"]["id"]


def test_continue_is_the_new_chat_door_03a_built(scene):
    hid, *_ = _two_folders(scene)
    from iron_jarvis.motivation.notices import CHAT_DOOR

    for f in _stand(scene, hid)["folders"]:
        assert f["door"] == CHAT_DOOR + quote(f["folder"], safe="")
        assert f["door"].startswith("/chat?new=1&folder=") and DOOR_RX.match(f["door"])
    assert standing.chat_door("") == ""


def test_the_page_and_a_new_chats_card_name_work_by_the_same_ids(scene):
    """Review 1 of 04-c: the page reads a folder as a Local only chat would,
    a new chat that is not Local only reads less. Continue's ask carries the
    page's last-work id and open-item ids, and the new chat sends only when
    its own card (``GET /work-record/pick-up``) shows the same ones
    (``dashboard/lib/pickUp.askMatches``). Pinned: those ids are one
    vocabulary, so the same work compares equal and different work does not."""
    hid = _client(scene, HART, "Hartleys")
    shared = _chat(scene, HART_YEAR, "Older shared work", hours_ago=5)
    private = _chat(scene, HART_YEAR, "Newer private work", hours_ago=1, local_only=True)
    _built(scene)
    _recap(scene, shared, "Open: Shared item")
    _recap(scene, private, "Open: Private item")
    year = _by_folder(_stand(scene, hid))[HART_YEAR]
    shown = {"last": year["last"]["id"], "open": [i["id"] for i in year["open"]]}
    assert year["last"]["title"] == "Newer private work"

    def card(local: bool) -> dict:
        r = scene.client.get("/work-record/pick-up", params={"folder": HART_YEAR, **({"local": "true"} if local else {})})
        assert r.status_code == 200, r.text
        return r.json()

    def matches(c: dict) -> bool:  # lib/pickUp.askMatches, word for word
        here = {i["id"] for i in c.get("open") or []}
        return bool(shown["last"]) and c["last"]["id"] == shown["last"] and all(i in here for i in shown["open"])

    local_card, plain_card = card(True), card(False)
    # A Local only chat sees what the page showed: Continue sends there.
    assert matches(local_card)
    # A chat that is not Local only sees the older shared work only: nothing is sent.
    assert plain_card["last"]["title"] == "Older shared work"
    assert [i["text"] for i in plain_card["open"]] == ["Shared item"]
    assert not matches(plain_card)


# --------------------------------------------------------------------------- #
# one wall: only this client's confirmed folders
# --------------------------------------------------------------------------- #
def test_no_other_clients_work_or_open_item_ever_appears(scene):
    hid, sid, _ = _two_folders(scene)
    text = json.dumps(_stand(scene, hid))
    for other in ("Smith wants the logo in green", "Smith newsletter", SMITH.replace("\\", "\\\\"),
                  "Reply to the Hartleys letter", "Hartleys letter draft", DOWNLOADS.replace("\\", "\\\\")):
        assert other not in text
    # And Smith's page holds only Smith's.
    smith = _stand(scene, sid)
    assert [f["folder"] for f in smith["folders"]] == [SMITH]
    assert [i["text"] for i in smith["folders"][0]["open"]] == ["Smith wants the logo in green"]
    assert "print run" not in json.dumps(smith)


def test_a_folder_inside_the_clients_folder_that_is_another_clients_own_is_never_read(scene):
    hid, *_ = _two_folders(scene)
    # Lee's own folder sits inside Hartleys' (written straight into the record,
    # as an older build may have left it): the ONE resolver gives it to Lee.
    lid = new_id("client")
    with session_scope(scene.engine) as db:
        db.add(WorkClient(id=lid, name="Lee", name_key=names.name_key("Lee"), signature=names.signature("Lee"),
                          status="confirmed", how="added", confirmed_at=utcnow(), decided_at=utcnow()))
        db.add(WorkClientFolder(folder_key=keys.folder_key(INNER), client_id=lid, folder=INNER, how="added"))
        db.commit()
    store.bump_version()
    tid = _chat(scene, INNER, "Lee's garden plan", hours_ago=0.5)
    _built(scene)
    _recap(scene, tid, "Open: Lee wants the hedge moved")
    stand = _stand(scene, hid)
    assert INNER not in _by_folder(stand)
    assert "Lee wants the hedge moved" not in json.dumps(stand)
    assert set(_by_folder(stand)) == {HART_YEAR, SCANS}
    # Lee's page has it.
    assert [i["text"] for i in _stand(scene, lid)["folders"][0]["open"]] == ["Lee wants the hedge moved"]


def test_a_name_still_waiting_for_a_yes_shows_nothing_and_reads_nothing(scene, monkeypatch):
    hid, *_ = _two_folders(scene)
    wid = new_id("client")
    lee = r"D:\Clients\Lee"
    evidence = {"rule": "under_clients", "homes": [{"folder": lee, "key": keys.folder_key(lee), "work": 1,
                                                     "last_at": None, "local": False}],
                "work": 1, "folders": 1}
    with session_scope(scene.engine) as db:
        db.add(WorkClient(id=wid, name="Lee", name_key=names.name_key("Lee"), signature=names.signature("Lee"),
                          status="proposed", evidence_json=json.dumps(evidence)))
        # Even with a folder row of its own, a waiting name shows nothing.
        db.add(WorkClientFolder(folder_key=keys.folder_key(lee), client_id=wid, folder=lee, how="found"))
        db.commit()
    store.bump_version()
    tid = _chat(scene, lee, "Lee's garden plan")
    _built(scene)
    _recap(scene, tid, "Open: Lee wants the hedge moved")
    calls = []
    real = pickup.pick_up
    monkeypatch.setattr(pickup, "pick_up", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    body = scene.client.get(f"/clients/{wid}").json()
    assert body["client"]["status"] == "proposed"
    assert body["where_things_stand"] is None
    assert calls == []
    # A client still has its picture.
    assert _stand(scene, hid)["folders"]


def test_a_client_that_became_not_a_client_shows_nothing(scene, monkeypatch):
    hid, *_ = _two_folders(scene)
    assert _stand(scene, hid)["folders"]
    assert scene.client.post(f"/clients/{hid}/decline", json={"expect": "confirmed"}).status_code == 200
    calls = []
    real = pickup.pick_up
    monkeypatch.setattr(pickup, "pick_up", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    body = scene.client.get(f"/clients/{hid}").json()
    assert body["client"]["status"] == "declined"
    assert body["where_things_stand"] is None and calls == []
    # Its folder rows are kept (they claim nothing) and still nothing is read.
    assert [f["folder"] for f in body["folders"]] == [HART, SCANS]


def test_a_forgotten_folder_stays_forgotten(scene):
    hid, *_ = _two_folders(scene)
    assert scene.wm.forget(HART)["ok"] is True
    stand = _stand(scene, hid)
    assert set(_by_folder(stand)) == {SCANS}
    assert "print run" not in json.dumps(stand) and "spring catalogue" not in json.dumps(stand)
    # New work there is still not read.
    _chat(scene, HART_YEAR, "Plan the summer catalogue", hours_ago=0.2)
    _built(scene)
    assert set(_by_folder(_stand(scene, hid))) == {SCANS}


def test_a_folder_forgotten_while_its_rows_were_still_on_record_is_never_read(scene):
    # The forget's own write takes the folder's work with it; here the
    # forgotten row lands while that work is still on record (a read on its
    # way): the picture still never reads a forgotten folder, or one under it.
    hid, *_ = _two_folders(scene)
    assert HART_YEAR in _by_folder(_stand(scene, hid))
    with session_scope(scene.engine) as db:
        db.add(WorkForgotten(folder_key=keys.folder_key(HART_YEAR), folder=HART_YEAR))
        db.commit()
    stand = _stand(scene, hid)
    assert set(_by_folder(stand)) == {SCANS}
    assert "print run" not in json.dumps(stand)


# --------------------------------------------------------------------------- #
# a failed read says so
# --------------------------------------------------------------------------- #
def test_a_folder_whose_card_cannot_be_read_says_so_in_words(scene, monkeypatch):
    hid, *_ = _two_folders(scene)
    real = pickup.pick_up

    def flaky(platform, folder, *a, **k):
        if folder == SCANS:
            raise pickup.Unreadable("the open items could not be read")
        return real(platform, folder, *a, **k)

    monkeypatch.setattr(pickup, "pick_up", flaky)
    got = _by_folder(_stand(scene, hid))
    assert got[SCANS]["unreadable"] is True
    assert got[SCANS]["words"] == standing.FOLDER_UNREADABLE_WORDS
    assert got[SCANS]["open"] == [] and got[SCANS]["last"] is None
    # The other folder still stands.
    assert [i["text"] for i in got[HART_YEAR]["open"]] == ["Ask Ann about the print run"]


def test_folders_that_cannot_be_listed_say_so_and_the_page_still_opens(scene, monkeypatch):
    hid, *_ = _two_folders(scene)

    def boom(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(standing, "_work_folders", boom)
    body = scene.client.get(f"/clients/{hid}").json()
    stand = body["where_things_stand"]
    assert stand["unreadable"] is True and stand["folders"] == []
    assert stand["words"] == standing.UNREADABLE_WORDS != standing.NOTHING_WORDS
    assert body["entries"]  # the rest of the page stands


def test_a_client_map_that_cannot_be_read_shows_nothing_and_says_so(scene, monkeypatch):
    hid, *_ = _two_folders(scene)

    def unreadable(_engine):
        raise ClientsUnreadable()

    monkeypatch.setattr(store, "load_map", unreadable)
    stand = scene.client.get(f"/clients/{hid}").json()["where_things_stand"]
    assert stand["unreadable"] is True and stand["folders"] == []
    assert "print run" not in json.dumps(stand)


def test_a_client_with_no_earlier_work_says_so_plainly(scene):
    hid = _client(scene, HART, "Hartleys")
    stand = _stand(scene, hid)
    assert stand == {"folders": [], "more": 0, "open_count": 0, "unreadable": False,
                     "words": standing.NOTHING_WORDS}


def test_many_folders_read_those_with_open_items_first_and_count_the_rest(scene, monkeypatch):
    monkeypatch.setattr(standing, "FOLDERS_READ", 2)
    hid = _client(scene, HART, "Hartleys")
    old = _chat(scene, HART + r"\2024", "Plan the 2024 catalogue", hours_ago=900)
    for i in range(3):
        _chat(scene, HART + rf"\Draft {i}", f"Sketch {i}", hours_ago=1 + i)
    _built(scene)
    _recap(scene, old, "Open: Return the borrowed samples")
    stand = _stand(scene, hid)
    shown = [f["folder"] for f in stand["folders"]]
    assert HART + r"\2024" in shown and len(shown) == 2
    assert stand["more"] == 2
    assert "Return the borrowed samples" in json.dumps(stand)


def test_a_folder_with_an_open_item_is_read_however_old_its_work(scene, monkeypatch):
    # Only the newest folders are listed from the work; a folder holding an
    # open item counts however far down that list its work is.
    monkeypatch.setattr(standing, "FOLDERS_LISTED", 1)
    hid = _client(scene, HART, "Hartleys")
    old = _chat(scene, HART + r"\2019", "Plan the 2019 catalogue", hours_ago=9000)
    _chat(scene, HART + r"\Sketches", "Sketch the cover", hours_ago=1)
    _built(scene)
    _recap(scene, old, "Open: Return the borrowed samples")
    got = _by_folder(_stand(scene, hid))
    assert [i["text"] for i in got[HART + r"\2019"]["open"]] == ["Return the borrowed samples"]
    assert HART + r"\Sketches" in got


# --------------------------------------------------------------------------- #
# what a chat is told does not change
# --------------------------------------------------------------------------- #
def test_what_a_chat_or_a_model_is_told_does_not_change(scene):
    hid, *_ = _two_folders(scene)

    def told():
        out = {}
        for folder in (HART_YEAR, SCANS, HART):
            out[folder] = (B.work_block(scene.platform, folder=folder, query="where were we"),
                           CB.client_block(scene.platform, folder=folder, local=False),
                           CB.client_block(scene.platform, folder=folder, local=True))
        return out

    before = told()
    assert _stand(scene, hid)["folders"]
    assert told() == before
    # A turn in one of the client's folders is never told the other folder's
    # open items (the record's own rule, unchanged by the client's page).
    year_block = before[HART_YEAR][0]
    assert "Ask Ann about the print run" in year_block
    assert "Send the signed letter back to Tom" not in year_block
    assert all("Where things stand" not in part for parts in before.values() for part in parts)


def test_no_prompt_seam_reads_where_things_stand():
    seams = [
        "daemon/chat_turn.py", "daemon/routes/chat.py", "workmap/block.py", "workmap/clients/block.py",
        "workmap/lookup.py", "workmap/open_item_tools.py", "agents/runtime.py", "projects/recent_activity.py",
        "settings/records_clients.py",
    ]
    reads = re.compile(
        r"workmap[./]standing|from\s+\.+(?:workmap)?\s+import\s+[^\n]*\bstanding\b"
        r"|\bstanding\.(?:under|for_client|chat_door)\b"
        r"|where_things_stand|open_items_on_screen"
    )
    for rel in seams:
        text = (SRC / rel).read_text(encoding="utf-8").replace("\r\n", "\n")
        if rel == "projects/recent_activity.py":
            # The owner-screen read lives here, after the lines a turn is told.
            head, _sep, tail = text.partition("class ProjectNotFound")
            assert "def recent_lines" in head and "def recent_lines" not in tail
            text = head
        assert not reads.search(text), rel


# --------------------------------------------------------------------------- #
# a Project's folder
# --------------------------------------------------------------------------- #
def _project(s, root) -> str:
    with session_scope(s.engine) as db:
        p = Project(name="Spring catalogue", root=root)
        db.add(p)
        db.commit()
        return p.id


def test_a_projects_activity_shows_the_open_items_of_its_folder_and_tells_no_chat(scene):
    _two_folders(scene)
    pid = _project(scene, HART_YEAR)
    r = scene.client.get(f"/projects/{pid}/open-items")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["folder"] == HART_YEAR
    stand = body["where_things_stand"]
    assert [f["folder"] for f in stand["folders"]] == [HART_YEAR]
    assert [i["text"] for i in stand["folders"][0]["open"]] == ["Ask Ann about the print run"]
    text = json.dumps(body)
    assert "Send the signed letter back to Tom" not in text and "Smith" not in text
    # The project's recent activity, as every chat and run in it is told, has
    # no open item: byte-identical to its lines before.
    lines = RA.recent_lines(scene.engine, pid, [], platform=scene.platform)
    assert not any("print run" in line for line in lines)
    assert all("Still open" not in line for line in lines)


def test_a_project_route_is_a_plain_def_and_says_404_and_503_in_words(scene, monkeypatch):
    import inspect

    found = [rt for rt in scene.app.routes if getattr(rt, "path", "") == "/projects/{project_id}/open-items"]
    assert found and not inspect.iscoroutinefunction(found[0].endpoint)
    r = scene.client.get("/projects/nope/open-items")
    assert r.status_code == 404 and r.json()["detail"]
    pid = _project(scene, HART_YEAR)

    def boom(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(standing, "_work_folders", boom)
    body = scene.client.get(f"/projects/{pid}/open-items").json()
    assert body["where_things_stand"]["unreadable"] is True
    assert body["where_things_stand"]["words"] == standing.UNREADABLE_WORDS
    # A project that cannot be read says so too (never a 500, never "nothing").
    monkeypatch.setattr(RA, "session_scope", boom)
    r = scene.client.get(f"/projects/{pid}/open-items")
    assert r.status_code == 200
    assert r.json() == {"folder": "", "where_things_stand": standing.unreadable()}


def test_a_project_with_no_folder_has_nothing_to_show(scene):
    pid = _project(scene, "")
    body = scene.client.get(f"/projects/{pid}/open-items").json()
    assert body["folder"] == "" and body["where_things_stand"]["folders"] == []
