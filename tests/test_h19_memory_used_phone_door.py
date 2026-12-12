"""H-19, item 3 (15-c): "what did you use for that?" asked on a messaging
service never sends a Local only run's file names there.

A run that keeps its words on this PC (a Local only run:
``agents/chat_delivery.keeps_words_home``) gives its "From memory" list to a
chat only when that chat is Local only itself (``memory/fix
._asked_run_items``). Before H-19, a phone chat on a messaging service that
was Local only got the list's labels, file names and all, in the answer that
service carries off this PC. Now the phone's answer for such a run says how
many of each kind it was given, and no label: no file name, no folder, no
client's name the phone did not type. An ordinary run's answer is unchanged.

Through the REAL phone door: the daemon's inbound poller reading a fake
Telegram, the real chat turn and the real ``memory_used``; only the model
(a script) and Telegram's far end are stand-ins.
"""

from __future__ import annotations

import json

import pytest
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentType, ChatThreadRecord, Session
from iron_jarvis.memory import used as U
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.settings import records_memory as RM

from ._fakes.phone_files import FakeTelegram, message, telegram
from .test_next_leaps_14d_phone_folder import _door, _poll

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

#: Made-up names: a file, the folder it is in, and a client.
FILE = "Harbor Bakery payroll March.xlsx"
FOLDER = "Harbor Bakery"
CLIENT = "Harbor Bakery Ltd"
ASK = "what did you use for that?"


def _script(platform, monkeypatch):
    """The model: "what did you use" calls memory_used, then answers. What
    the tool told it is kept in ``told``."""
    told: list[str] = []

    async def fake_complete(*, system, messages, tools=None, **kw):
        names = {t.get("name") for t in (tools or []) if isinstance(t, dict)}
        users = [str(getattr(m, "content", "")) for m in messages if getattr(m, "role", "") == "user"]
        after_user = []
        for m in reversed(messages):
            if getattr(m, "role", "") == "user":
                break
            after_user.append(m)
        tool_lines = [str(getattr(m, "content", "")) for m in after_user if getattr(m, "role", "") == "tool"]
        if users and ASK in users[-1] and not tool_lines and "memory_used" in names:
            resp = LLMResponse(text="", tool_calls=[ToolCall(id="mu1", name="memory_used", arguments={})],
                               usage={"input_tokens": 3, "output_tokens": 1})
            return RouteResult(resp, "mock", "mock")
        told.extend(tool_lines)
        text = tool_lines[-1] if tool_lines else "Hello."
        return RouteResult(LLMResponse(text=text, usage={"input_tokens": 3, "output_tokens": 1}), "mock", "mock")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    return told


def _say(d, texts: list[str], first: int) -> list[dict]:
    fake = FakeTelegram([message(first + n, text=t) for n, t in enumerate(texts)])
    poll = d.inbound_poller
    poll.notifier.add_channel("tg", telegram(fake))
    rows = [r for r in _poll(poll) if r.get("channel") == "tg"]
    assert rows and all(r["status"] == "chat" for r in rows), rows
    return rows


def _local_only(engine, tid: str) -> None:
    with session_scope(engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        setup = json.loads(rec.setup_json or "{}") if rec.setup_json else {}
        setup["local_only"] = True
        rec.setup_json = json.dumps(setup)
        db.add(rec)
        db.commit()


def _handed_over(engine, tid: str, *, local_only: bool) -> str:
    """An agent run handed over from chat ``tid`` whose row holds a list: a
    file (its name and folder in the label) and a client's preference."""
    items = U.finish([
        U.make("file", "f1", f"{FOLDER}/{FILE}"),
        U.make("client_preference", "cp1", f"{CLIENT}: pays on the 5th", fix=U.CHANGE_FIXES),
        U.make("work", "w1", f"Payroll for {FOLDER}"),
    ])
    options = {"chat_thread_id": tid, **({"local_only": True} if local_only else {})}
    with session_scope(engine) as db:
        row = Session(task="do the payroll", agent_type=AgentType.BUILDER, workspace_path=".",
                      options_json=json.dumps(options), used_json=U.run_record(items))
        db.add(row)
        db.commit()
        sid = row.id
    U.remember_run(tid, sid)
    return sid


@pytest.fixture()
def door(tmp_path, monkeypatch):
    U.forget_turns()
    d, app = _door(tmp_path, monkeypatch)
    told = _script(d.platform, monkeypatch)
    yield d, told
    U.forget_turns()


def test_a_local_only_runs_list_reaches_the_phone_as_counts_only(door):
    """MUTATION (red): drop the kept-home branch in ``MemoryUsedTool
    .execute`` -> the phone is told the file's name, its folder and the
    client's name."""
    d, told = door
    first = _say(d, ["hello"], 10)
    tid = first[0]["thread_id"]
    _local_only(d.platform.engine, tid)
    _handed_over(d.platform.engine, tid, local_only=True)
    _say(d, [ASK], 20)
    said = "\n".join(told)
    assert said, "memory_used was not called"
    assert RM.PHONE_RUN_HOME_LEAD in said, said
    for gone in (FILE, "payroll", FOLDER, CLIENT, "pays on the 5th", "Harbor"):
        assert gone not in said, (gone, said)
    assert "- File: 1" in said and "- Kept for this client: 1" in said and "- Earlier work: 1" in said, said


def test_an_ordinary_runs_list_reaches_the_phone_as_before(door):
    """The control: a run that does not keep its words home is answered in
    plain lines with its labels (paths cut to their last part), as 15-c."""
    d, told = door
    first = _say(d, ["hello"], 10)
    tid = first[0]["thread_id"]
    _handed_over(d.platform.engine, tid, local_only=False)
    _say(d, [ASK], 20)
    said = "\n".join(told)
    assert RM.PHONE_RUN_LEAD in said and RM.PHONE_RUN_HOME_LEAD not in said, said
    assert FILE in said and f"- Kept for this client: {CLIENT}: pays on the 5th" in said, said


# --------------------------------------------------------------------------- #
# Local only work as the phone's other rules read it: the chat's own switch
# too (``comm/files_back.work_is_local_only``, D-10.3's files line and the
# phone's reports), not only the run's row.
# --------------------------------------------------------------------------- #


def _items() -> list[dict]:
    return U.finish([
        U.make("file", "f2", f"{FOLDER}/{FILE}"),
        U.make("client_preference", "cp2", f"{CLIENT}: pays on the 5th", fix=U.CHANGE_FIXES),
    ])


def test_a_local_only_chats_own_reply_list_reaches_the_phone_as_counts_only(door):
    """The last reply's own list in a phone chat that is Local only.
    MUTATION (red): read only the run's row in ``records_memory._kept_home``
    (the reply's list is then sent with its labels)."""
    d, told = door
    first = _say(d, ["hello"], 10)
    tid = first[0]["thread_id"]
    _local_only(d.platform.engine, tid)
    U.remember_turn("t-h19-local-reply", tid, _items())
    _say(d, [ASK], 20)
    said = "\n".join(told)
    assert RM.PHONE_HOME_LEAD in said, said
    for gone in (FILE, "payroll", FOLDER, CLIENT, "pays on the 5th", "Harbor"):
        assert gone not in said, (gone, said)
    assert "- File: 1" in said and "- Kept for this client: 1" in said, said


def test_an_ordinary_chats_own_reply_list_reaches_the_phone_as_before(door):
    """The control for the reply's list: a chat that is not Local only."""
    d, told = door
    first = _say(d, ["hello"], 10)
    tid = first[0]["thread_id"]
    U.remember_turn("t-h19-plain-reply", tid, _items())
    _say(d, [ASK], 20)
    said = "\n".join(told)
    assert RM.PHONE_LEAD in said and RM.PHONE_HOME_LEAD not in said, said
    assert FILE in said, said


def test_a_run_in_a_chat_switched_to_local_only_reaches_the_phone_as_counts_only(door):
    """A run NOT made Local only, asked about from its chat after that chat
    was switched to Local only: the phone's reports would no longer carry
    that run (``report_phone._local_only``), so its list goes as counts too.
    MUTATION (red): read only the run's row in ``records_memory._kept_home``."""
    d, told = door
    first = _say(d, ["hello"], 10)
    tid = first[0]["thread_id"]
    _handed_over(d.platform.engine, tid, local_only=False)
    _local_only(d.platform.engine, tid)
    _say(d, [ASK], 20)
    said = "\n".join(told)
    assert RM.PHONE_RUN_HOME_LEAD in said, said
    for gone in (FILE, "payroll", FOLDER, CLIENT, "pays on the 5th", "Harbor"):
        assert gone not in said, (gone, said)
    assert "- File: 1" in said and "- Kept for this client: 1" in said and "- Earlier work: 1" in said, said
