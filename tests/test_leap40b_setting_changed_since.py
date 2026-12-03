"""Next leaps 40-b review: a settings Undo never writes over a change made
since — Undo all's "a change that was edited again since is left as it is,
and named" holds for a setting as it does for a file.

A ``setting_restore`` row keeps ``after`` (the values the change left); the
Undo (``routes/undo._restore_settings``) refuses by the setting's name when a
LATER recorded change to it is still in effect (even one that set it back to
the same value) or when it holds something else now. Pinned through the real
daemon (``create_app``), the real chat lane with a scripted model (never the
demo), the Settings page's own route and the one Undo:

* a reply's setting changed again since on the Settings page (to another
  value, or off and on again) is named and left as the person set it, while
  the reply's file still goes back;
* the Settings page's own changes undo newest first: the older one is
  refused while the newer stands, and goes back once that one is undone;
* a change no record shows (the value moved under the row) is caught by the
  value the change left; the row keeps names and values only for its own
  settings;
* a row written before ``after`` existed is still refused over a later
  recorded change, and still goes back when nothing changed since;
* a later call that changed nothing ("was already on") is no change made
  since.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from tests.test_leap40b_turn_changes import _app, _ask, _changes, _edit, _rows

DRY_RUN = "autonomy_dry_run"
#: The setting's own name on screen (``settings/schema``).
LABEL = "Only suggest, never act"


def _put(client: TestClient, value: bool) -> str:
    r = client.put("/settings/values", json={"values": {DRY_RUN: value}})
    assert r.status_code == 200, r.text
    return r.json()["action_id"]


def _envelope(p, action_id: str) -> dict:
    with session_scope(p.engine) as db:
        j = db.get(UndoJournal, action_id)
        assert j is not None and j.kind == "setting_restore", j
        return json.loads(j.pre_inline)


def _strip_after(p, action_id: str) -> None:
    """The row as a version before the review wrote it: no ``after``."""
    with session_scope(p.engine) as db:
        j = db.get(UndoJournal, action_id)
        meta = json.loads(j.pre_inline)
        meta.pop("after", None)
        j.pre_inline = json.dumps(meta)
        db.add(j)
        db.commit()


@pytest.mark.parametrize("since", [[False], [False, True]], ids=["another-value", "off-and-on-again"])
def test_a_replys_setting_changed_again_since_is_named_and_left_as_the_person_set_it(tmp_path, since):
    app, p, ws = _app(tmp_path)
    (ws / "note.txt").write_text("n0\n", encoding="utf-8")
    p.config.autonomy_dry_run = False
    out = _ask(app, "stream", "turn-set", [("config_set", {"key": DRY_RUN, "value": "on"}),
                                           _edit("note.txt", "n0", "n1")])
    assert {"config_set", "edit_file"} <= set(out["tools_used"]), out["tools_used"]
    assert p.config.autonomy_dry_run is True
    client = TestClient(app)
    rows = _rows(_changes(client, "turn-set"))
    (setting,) = [r for r in rows if r["kind"] == "setting"]
    # The reply's row keeps the value its call left, beside the one before.
    meta = _envelope(p, setting["id"])
    assert meta["prior"] == {DRY_RUN: False} and meta["after"] == {DRY_RUN: True}, meta

    for value in since:  # the person, on the Settings page, after the reply
        _put(client, value)
    person = p.config.autonomy_dry_run

    body = client.post("/changes/undo", json={"action_ids": [r["id"] for r in rows]}).json()
    assert [x["target"] for x in body["reverted"]] == ["note.txt"], body
    (skip,) = body["skipped"]
    assert skip["id"] == setting["id"] and "changed again since" in skip["reason"], skip
    assert "Not put back:" in body["words"], body["words"]
    assert p.config.autonomy_dry_run is person, "the person's later change stands"
    assert (ws / "note.txt").read_text(encoding="utf-8") == "n0\n"
    # The refusal names the setting (the single Undo says it whole).
    r = client.post(f"/undo/{setting['id']}")
    assert r.status_code == 409 and LABEL in r.json()["detail"] and "changed since" in r.json()["detail"], r.text


def test_the_settings_pages_changes_undo_newest_first(tmp_path):
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    p.config.autonomy_dry_run = False
    first = _put(client, True)
    second = _put(client, False)

    r = client.post(f"/undo/{first}")
    assert r.status_code == 409 and LABEL in r.json()["detail"], r.text
    assert p.config.autonomy_dry_run is False, "nothing was put back"

    assert client.post(f"/undo/{second}").status_code == 200
    assert p.config.autonomy_dry_run is True
    r = client.post(f"/undo/{first}")
    assert r.status_code == 200, r.text
    assert p.config.autonomy_dry_run is False


def test_a_change_no_record_shows_is_caught_by_the_value_the_change_left(tmp_path):
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    p.config.autonomy_dry_run = False
    made = _put(client, True)
    meta = _envelope(p, made)
    assert meta["after"] == {DRY_RUN: True} and set(meta["after"]) == set(meta["prior"]), meta
    p.config.autonomy_dry_run = False  # moved under the row, with no record of it
    r = client.post(f"/undo/{made}")
    assert r.status_code == 409 and LABEL in r.json()["detail"], r.text
    with session_scope(p.engine) as db:
        assert db.get(ToolInvocation, made).undone_at is None, "a refused Undo is not an Undo"


def test_a_row_from_before_is_still_refused_over_a_later_change_and_goes_back_when_none(tmp_path):
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    p.config.autonomy_dry_run = False
    first = _put(client, True)
    second = _put(client, False)
    for made in (first, second):
        _strip_after(p, made)
    r = client.post(f"/undo/{first}")
    assert r.status_code == 409 and LABEL in r.json()["detail"], r.text
    assert p.config.autonomy_dry_run is False
    assert client.post(f"/undo/{second}").status_code == 200
    assert client.post(f"/undo/{first}").status_code == 200, "nothing changed since: today's Undo"
    assert p.config.autonomy_dry_run is False


def test_a_later_call_that_changed_nothing_is_no_change_made_since(tmp_path):
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    p.config.autonomy_dry_run = False
    made = _put(client, True)
    out = _ask(app, "stream", "turn-same", [("config_set", {"key": DRY_RUN, "value": "on"})],
               words="turn on dry run mode for autonomy")
    assert "config_set" in out["tools_used"], out
    with session_scope(p.engine) as db:
        same = [i for i in db.exec(select(ToolInvocation).where(ToolInvocation.turn_id == "turn-same"))
                if i.tool == "config_set"]
    assert same and "already" in (same[0].output or ""), [i.output for i in same]
    later = _envelope(p, same[0].id)  # it kept an Undo row all the same
    assert later["after"] == later["prior"] == {DRY_RUN: True}, later
    r = client.post(f"/undo/{made}")
    assert r.status_code == 200, r.text
    assert p.config.autonomy_dry_run is False


def test_a_devices_setting_changed_on_another_device_is_no_change_made_since(tmp_path):
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    key = "device.read_aloud"

    def put(device: str, value: bool) -> str:
        r = client.put("/settings/values", json={"values": {key: value}, "device_id": device})
        assert r.status_code == 200, r.text
        return r.json()["action_id"]

    def now(device: str):
        return p.config_writer.current(key, device_id=device)

    mine = put("device-mine", True)
    put("device-other", True)  # another PC's screen: not this one's setting
    assert client.post(f"/undo/{mine}").status_code == 200
    assert not now("device-mine") and now("device-other") is True

    again = put("device-mine", True)
    put("device-mine", False)  # the same screen, later: a change made since
    r = client.post(f"/undo/{again}")
    assert r.status_code == 409 and "Read replies aloud" in r.json()["detail"], r.text
    assert now("device-mine") is False
