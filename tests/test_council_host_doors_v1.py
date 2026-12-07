"""Next leaps 23-c review 1 — A COUNCIL HOST HAS NO DOOR OF ITS OWN
(``harness/council_hosts``: ``addresses``, ``notice_fields``, ``is_hidden``).

The council a Build › Code session asks runs on that session's hidden HOST (a
Chat › Code session in the same folder). Every place that names or opens a
Chat › Code session sends a host's line to the Build › Code session it serves,
or leaves the host out; nothing ever runs on the host but the council its
Build › Code session's own route starts.

Driven through the REAL app factory, routes, durable turn registry, notice
functions and work record, with the stand-in Build › Code service of
``test_council_build_code_v1`` (no real coding tool or model is started).

Pinned:
* Running now (``GET /chat/turns/running``), the bell's waiting rows
  (``GET /chat/approvals/pending``), the finish, stall and account-limit
  notices name the Build › Code session (its id, its title, ``surface:
  "build_app"``), never the host; an ordinary Chat › Code session keeps its
  own line;
* the work record, the chat's session finder (by id, by title, as "this
  session") leave the host out;
* a message, a "Try on…" and Chat › Code's council start on the host are
  refused in words with nothing written; the host's own page names the
  Build › Code session (``council_of``);
* the tray's stall notice for a council opens Build › Code.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import sessions as S
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_build_code_v1 import codex_session, host_tools
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    _isolated,
    app,
    fake,
    post_stream,
    repo,
)
from tests.test_desktop_reliability_v1249 import _lift, _run, requires_node

pytestmark = pytest.mark.timeout(180)


def _scene(app, repo) -> tuple[Any, Any, Any]:
    """A Build › Code session on Codex ("Shop work"), its council host, and
    an ordinary Chat › Code session in the same folder."""
    svc = host_tools(app)
    row = codex_session(app, svc, repo)
    host = H.host_for(app.state.platform.engine, row)
    plain = S.create(app.state.platform.engine, str(repo), title="Shop work by hand")
    return row, host, plain


def _hold(app, thread_id: str, turn_id: str) -> tuple[Any, asyncio.Event]:
    """A Chat › Code reply running on ``thread_id`` in the durable registry
    (its frames wait on the returned event)."""
    from iron_jarvis.daemon.routes.chat import _turn_logs

    gate = asyncio.Event()

    async def frames():
        await gate.wait()
        if False:  # an async generator that yields nothing
            yield ""

    lg = _turn_logs(SimpleNamespace(platform=app.state.platform)).start(turn_id, thread_id, frames())
    lg.surface = "build"
    return lg, gate


async def _let_go(*gates: asyncio.Event) -> None:
    for g in gates:
        g.set()
    await asyncio.sleep(0.05)


# --------------------------------------------------------------------------- #
# Running now and the bell's waiting rows
# --------------------------------------------------------------------------- #


async def test_running_now_names_the_build_code_session_never_the_host(app, repo):
    row, host, plain = await asyncio.to_thread(_scene, app, repo)
    _lh, g1 = _hold(app, host.id, "bt_host_running")
    _lp, g2 = _hold(app, plain.id, "bt_plain_running")
    try:
        status, body = await asgi(app, "GET", "/chat/turns/running")
        assert status == 200, body
        by_turn = {r["turn_id"]: r for r in body["replies"]}
        council = by_turn["bt_host_running"]
        assert (council["thread_id"], council["surface"], council["title"], council["council"]) == (
            row.id, "build_app", "Shop work", True)
        assert council["harness"] == ""
        # An ordinary Chat › Code session keeps its own line.
        own = by_turn["bt_plain_running"]
        assert (own["thread_id"], own["surface"], own["title"]) == (plain.id, "build", "Shop work by hand")
        assert "council" not in own
        assert host.id not in json.dumps(body)
    finally:
        await _let_go(g1, g2)


async def test_a_waiting_council_is_its_build_code_sessions_row_in_the_bell(app, repo, monkeypatch):
    from iron_jarvis.core.turns import TURNS

    row, host, plain = await asyncio.to_thread(_scene, app, repo)
    _lh, g1 = _hold(app, host.id, "bt_host_waiting")
    _lp, g2 = _hold(app, plain.id, "bt_plain_waiting")
    monkeypatch.setattr(TURNS, "thread_states", lambda: {host.id: {"waiting": True}, plain.id: {"waiting": True}})
    try:
        status, body = await asgi(app, "GET", "/chat/approvals/pending")
        assert status == 200, body
        rows = body["approvals"]
        council = [r for r in rows if r.get("council") is True]
        assert len(council) == 1, rows
        assert (council[0]["surface"], council[0]["app_session"], council[0]["harness"]) == (
            "build_app", row.id, "")
        own = [r for r in rows if r.get("thread_id") == plain.id]
        assert len(own) == 1 and own[0]["surface"] == "build" and "council" not in own[0]
        # The host is never named; its row is answered on the council's card.
        assert all(r.get("app_session") != host.id for r in rows)
        assert host.id not in json.dumps([{k: v for k, v in r.items() if k not in ("id", "thread_id")}
                                          for r in rows])
    finally:
        await _let_go(g1, g2)


# --------------------------------------------------------------------------- #
# the finish, stall and account-limit notices
# --------------------------------------------------------------------------- #


async def test_the_notices_of_a_council_open_the_build_code_session(app, repo, monkeypatch):
    from iron_jarvis.daemon.routes.build import (
        _announce_turn_finished,
        _announce_turn_stalled,
        _publish_account_limit,
    )

    row, host, plain = await asyncio.to_thread(_scene, app, repo)
    platform = app.state.platform
    sent: list[tuple[str, dict, dict]] = []

    async def publish(kind, payload, **kw):
        sent.append((str(getattr(kind, "value", kind)), dict(payload), kw))

    monkeypatch.setattr(platform.event_bus, "publish", publish)
    limit = {"account_name": "Work account", "vendor": "anthropic", "kind": "five_hour"}
    for thread in (host.id, plain.id):
        await _announce_turn_finished(platform, thread, "bt_n1", "done", 400.0)
        await _announce_turn_stalled(platform, thread, "bt_n1", {"words": "Waiting on a command", "minutes": 12})
        await _publish_account_limit(platform, thread, "The council for Shop work", limit, waiting=False)
    assert [k for k, _p, _kw in sent] == ["build.turn_finished", "build.turn_stalled", "build.account_limit"] * 2

    for _kind, payload, kw in sent[:3]:
        assert (payload["thread_id"], payload["title"], payload["surface"], payload["council"]) == (
            row.id, "Shop work", "build_app", True), payload
        assert kw["session_id"] == f"build_app:{row.id}"
        assert host.id not in json.dumps([payload, kw])
    for _kind, payload, kw in sent[3:]:
        assert payload["thread_id"] == plain.id and "surface" not in payload and "council" not in payload
        assert kw["session_id"] == S.session_id_for(plain.id)


@requires_node
def test_the_tray_stall_notice_of_a_council_opens_build_code(tmp_path):
    script = """
__LIFTED__
const cases = JSON.parse(process.argv[2]);
process.stdout.write(JSON.stringify({ out: cases.map((c) => runOutcomeNotice(c)) }) + "\\n");
""".replace("__LIFTED__", _lift("function runOutcomePlainText", "function runOutcomeNotice"))
    out = _run(script, tmp_path, "stall", json.dumps([
        {"id": "s1", "type": "build.turn_stalled", "session_id": "build_app:app_7", "ts": "2026-12-07T10:00:00",
         "payload": {"thread_id": "app_7", "surface": "build_app", "council": True, "title": "Shop work",
                     "words": "Waiting on a command", "minutes": 12}},
        # No thread id on the payload: the session id names it.
        {"id": "s2", "type": "build.turn_stalled", "session_id": "build_app:app_6", "ts": "2026-12-07T10:00:00",
         "payload": {"title": "Shop work", "words": "Waiting on a command"}},
        # A Chat › Code stall keeps its own link.
        {"id": "s3", "type": "build.turn_stalled", "session_id": "build:bs_2", "ts": "2026-12-07T10:00:00",
         "payload": {"thread_id": "bs_2", "title": "Shop work", "words": "Waiting on a command"}},
    ]))["out"]
    assert out[0]["href"] == "/terminals?view=code&code=app_7"
    assert out[1]["href"] == "/terminals?view=code&code=app_6"
    assert out[2]["href"] == "/chat?view=code&session=bs_2"


# --------------------------------------------------------------------------- #
# the work record and the chat's session finder
# --------------------------------------------------------------------------- #


async def test_the_work_record_and_the_finder_leave_the_host_out(app, repo):
    from iron_jarvis.settings import records_build as RB
    from iron_jarvis.workmap.index import work_map

    row, host, plain = await asyncio.to_thread(_scene, app, repo)
    platform = app.state.platform

    def replied(*tids: str) -> None:
        """A question and its reply on each (the record lists a session once
        it has replied: the host would be a row of its own otherwise)."""
        from iron_jarvis.core.db import session_scope
        from iron_jarvis.core.models import ChatThreadRecord

        pair = [{"role": "user", "content": "fix the add function"}, {"role": "assistant", "content": "Fixed."}]
        with session_scope(platform.engine) as db:
            for tid in tids:
                rec = db.get(ChatThreadRecord, tid)
                rec.messages_json = json.dumps(pair)
                db.add(rec)
            db.commit()

    await asyncio.to_thread(replied, host.id, plain.id)

    def refs() -> list[str]:
        wm = work_map(platform.engine, platform.config.home)
        wm.refresh(force=True)
        return [r["ref"] for r in wm._rows()]  # noqa: SLF001

    got = await asyncio.to_thread(refs)
    assert plain.id in got and host.id not in got

    def find(ref: str, here: str = "") -> Any:
        return RB.coding_session(platform, SimpleNamespace(thread_id=here), ref)

    # By its title's words ("Shop work" is in both titles: the host is not
    # one of them), by a word only its title holds, by its id, as "this one".
    assert (await asyncio.to_thread(find, "Shop work")).id == plain.id
    assert await asyncio.to_thread(find, "council") is None
    assert await asyncio.to_thread(find, host.id) is None
    assert await asyncio.to_thread(find, "", host.id) is None
    assert (await asyncio.to_thread(find, plain.id)).id == plain.id


# --------------------------------------------------------------------------- #
# nothing runs on the host but its Build › Code session's council
# --------------------------------------------------------------------------- #


async def test_a_message_and_a_try_on_on_the_host_are_refused_and_nothing_is_written(app, repo):
    row, host, _plain = await asyncio.to_thread(_scene, app, repo)
    status, said = await post_stream(app, f"/build/sessions/{host.id}/turn", {"text": "and also add a test"},
                                     timeout=60)
    assert status == 409 and json.loads(said)["detail"] == H.MESSAGE_ON_HOST, said
    # "Continue from where it stopped" is the same door.
    status, said = await post_stream(app, f"/build/sessions/{host.id}/turn", {"continue_turn": "bt_gone"},
                                     timeout=60)
    assert status == 409 and json.loads(said)["detail"] == H.MESSAGE_ON_HOST, said
    picks = [{"provider": "ollama", "model": "glm-local"}, {"provider": "ollama", "model": "glm-other"}]
    status, said = await post_stream(app, f"/build/sessions/{host.id}/turn",
                                     {"text": "fix the add function", "try_on": picks}, timeout=60)
    assert status == 409 and json.loads(said)["detail"] == H.ASK_FROM_ITS_SESSION, said
    again = await asyncio.to_thread(S.get_row, app.state.platform.engine, host.id)
    assert S._messages(again) == []  # noqa: SLF001

    # Its page names the Build › Code session (the dashboard opens that one).
    status, view = await asgi(app, "GET", f"/build/sessions/{host.id}")
    assert status == 200 and view["council_of"] == row.id
    status, view = await asgi(app, "GET", f"/build/sessions/{_plain.id}")
    assert status == 200 and "council_of" not in view
