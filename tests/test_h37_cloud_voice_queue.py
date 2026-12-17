"""H-37 part F (37-d): no sentence of a chat that is Local only when it reaches
the FRONT of the queue is sent to OpenAI.

The 37-d pin read the chat's switch through a stand-in that answered "not
Local only" once and "Local only" after, and nothing waited behind anything.
Here the queue is real: sentence 1 is with OpenAI (held there), sentence 2 of
the same chat waits its turn, and the chat is switched Local only through the
page's own save (``PUT /chat/threads/{id}``, a real row write). When OpenAI
lets sentence 1 go, sentence 2 reaches the front, the switch is read again
there, and it is refused (409 ``local_only``) and never sent: OpenAI is asked
exactly once. The control: with the switch left off, both are sent.
"""

from __future__ import annotations

import asyncio
import json
import threading

import httpx
import pytest

from iron_jarvis import voice_speak as S
from tests import test_leap37d_cloud_voice as _base
from tests.test_leap37d_cloud_voice import _REAL_CLIENT, _key, _pick, _wait_until, _wav

client = _base.client  # the 37-d fixture, used by name


def _held_cloud(monkeypatch):
    """OpenAI as a stand-in that holds the sentence starting "First" until
    `hold` is set; every sentence it is asked for is recorded."""
    hold = threading.Event()
    asked = threading.Event()
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["input"]
        calls.append(text)
        if text.startswith("First"):
            asked.set()
            await asyncio.to_thread(hold.wait, 10)
        return httpx.Response(200, content=_wav())

    def factory(*args, **kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(handler), timeout=15.0)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return hold, asked, calls


@pytest.mark.parametrize("switch", [True, False])
def test_a_sentence_reaching_the_front_once_its_chat_turned_local_only_is_never_sent(client, monkeypatch, switch):
    _key(client)
    _pick(client)
    made = client.put("/chat/threads/new", json={
        "messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Two sentences."}],
        "setup": {"local_only": False},
    })
    assert made.status_code == 200, made.text
    tid = made.json()["id"]
    hold, asked, calls = _held_cloud(monkeypatch)
    svc = S.service_for(client.app.state.platform.config.home)
    got: dict = {}

    def speak(name: str, text: str) -> None:
        got[name] = client.post("/voice/speak", json={
            "text": text, "reply": "reading-1", "engine": "openai", "thread_id": tid, "local_only": False,
        })

    # One event loop for every request, as in the daemon (the sentences'
    # turn is one per loop).
    with client:
        one = threading.Thread(target=speak, args=("one", "First sentence."))
        one.start()
        assert asked.wait(10)
        two = threading.Thread(target=speak, args=("two", "Second sentence."))
        two.start()
        assert _wait_until(lambda: svc._in_hand == 2)  # sentence 2 waits its turn
        if switch:
            saved = client.put(f"/chat/threads/{tid}", json={
                "messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Two sentences."}],
                "setup": {"local_only": True},
            })
            assert saved.status_code == 200, saved.text
        hold.set()
        one.join(30)
        two.join(30)
    assert got["one"].status_code == 200, got["one"].text  # already with OpenAI when the switch turned
    if switch:
        assert got["two"].status_code == 409, got["two"].text
        assert got["two"].json().get("code") == "local_only", got["two"].text
        assert calls == ["First sentence."], "a sentence of a Local only chat was sent to OpenAI"
    else:
        assert got["two"].status_code == 200, got["two"].text
        assert calls == ["First sentence.", "Second sentence."]
