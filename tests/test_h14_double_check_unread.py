"""H-14 (closing the kind H-12 found): a double-check never sends a reply's
files to a second model when, at its last look before the request, whether
the reply's chat is Local only cannot be read.

The double-check asks the chat's switch again just before it sends the
files' text (``still_home``, review 5 of 05-b). It read through
``checks/turn._is_local_only``, which answers "no" in any doubt: right where
"no" keeps words home (whose rows a chat may read), wrong here, where "no"
sends. It now reads ``checks/turn.sends_nothing_now`` (fail closed).

Through the real daemon and both chat lanes' real turn (the fixtures of
``tests/test_intel_05b_double_check.py``: a reply that writes a real
workbook, the second model a recording double); the read fails inside the
real reader (H-12's own way) while the files are read, after the reply.
"""

from __future__ import annotations

import pytest

from iron_jarvis.checks import second as S
from iron_jarvis.providers import egress
from tests.test_intel_05b_double_check import (  # noqa: F401 — the shared fixtures
    MODELS,
    TWO,
    _Accounts,
    _accounts,
    _file_turn,
    _fresh,
    _rows,
    _wait,
    _yes,
    client,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]


@pytest.mark.parametrize("lane", ["post", "stream"])
def test_a_double_check_sends_nothing_when_the_chats_switch_cannot_be_read_at_its_last_look(
        client, monkeypatch, lane):  # noqa: F811
    _accounts(client, monkeypatch, TWO)
    _yes(client)
    client.log.hold_open = True
    real_texts = S._file_texts

    def unreadable(_setup_json):
        raise OSError("the database could not be read")

    def read_then_fail(docs):
        # After the reply: from here the chat's switch cannot be read.
        monkeypatch.setattr(egress, "setup_says_local_only", unreadable)
        assert egress.thread_local_only(None, "x") is False
        return real_texts(docs)

    monkeypatch.setattr(S, "_file_texts", read_then_fail)
    try:
        body = _file_turn(client, monkeypatch, lane, thread_id="thread-h14")
        got = _wait(client, body["double_check"]["token"])["checked"]
    finally:
        client.log.release.set()
    assert client.log.calls == [], "the files' text went to the second model"
    assert got["line"].endswith(f"({S.WHY_LOCAL})."), got


async def test_a_runs_double_check_sends_nothing_when_its_chats_switch_cannot_be_read_at_its_last_look(
        platform, monkeypatch, tmp_path):
    """The run path's own last look (``for_run``), as chat's."""
    import asyncio

    from iron_jarvis.checks import record as R
    from iron_jarvis.checks import turn as T

    monkeypatch.setattr(S, "_vendor_model", lambda vendor: MODELS.get(vendor, ""))
    monkeypatch.setattr(platform, "iron_proxy", _Accounts(TWO))
    platform.config.double_check = "acct-work|claude-cli|claude-sonnet-4-5"
    made = tmp_path / "a.txt"
    made.write_text("hello", encoding="utf-8")
    session = type("S", (), {"id": "ses-h14", "task": "t", "provider": "claude-cli", "model": "claude-sonnet-4-5"})()
    monkeypatch.setattr(T, "run_owner", lambda engine, s: {"thread_id": "chat_h14", "kept_home": False})
    asked: list = []

    async def never(*a, **k):
        asked.append(a)
        return '{"verdict": "fine"}'

    monkeypatch.setattr(S, "_ask", never)

    def unreadable(_setup_json):
        raise OSError("the database could not be read")

    monkeypatch.setattr(egress, "setup_says_local_only", unreadable)
    assert T._is_local_only(platform.engine, "chat_h14") is False, "the old look: 'not Local only'"
    assert await S.for_run(platform, session, [str(made)]) is True
    await asyncio.gather(*list(S._TASKS))
    rows = [r for r in _rows(platform, session_id="ses-h14") if r.check == R.DOUBLE_CHECK]
    assert [(r.result, r.detail) for r in rows] == [(R.NOT_CHECKED, S.WHY_LOCAL)]
    assert asked == [], "the run's files went to the second model"
