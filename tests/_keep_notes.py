"""Shared by the keep-notes tests (v1.630.0): a stand-in for a model server
of the user's own that behaves like the one measured, and a chat driven
through both real lanes against it.

The stand-in keeps exactly ONE request, the most recent. It reuses a request
only when the new one starts with the WHOLE previous one, and then reports
the reuse in its own token count; any other request reuses nothing. It judges
by its own reading of what it was sent (never by the app's own digests).

As measured on the real server (2026-11-29): the Feature lookup's small
routing question, sent beside a reply, does NOT take the chat's place (the
stand-in answers it and keeps what it held); every other request does,
the side question a reply is asked after its answer included.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from iron_jarvis.context import prefix as P
from iron_jarvis.envelope import outcomes as O
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse, ToolCall
from tests.test_intel_07_stable_prefix import Chat, _app, _ledger

MODEL = "keeper:30b"
OTHER = "other:7b"
#: The second model server of the user's own (another provider).
SECOND = "second:9b"
ADDRESS = "http://127.0.0.1:9"
#: A word planted in what the memory answers, so it rides in every block.
BLOCK_MARK = "ZQXKEPTBLOCK"
#: The headings of the app's own sections that do not follow a message's words.
STANDING_HEADS = ("# Tools\n", "# What I can remember", "# Who can take this work")


def wire(system, messages, tools) -> str:
    """One request as the stand-in reads it: the instructions, the tool
    definitions, then every message, each with its own end mark."""
    return (
        str(system or "") + "\x1e"
        + json.dumps([json.dumps(t, sort_keys=True, default=str) for t in (tools or [])]) + "\x1e"
        + "".join(f"{m.role}\x1f{m.content}\x1e" for m in messages)
    )


def tokens(text: str) -> int:
    return len(text) // 4


class Server(LLMAdapter):
    """A model server on this network (see the module docstring).

    ``kind``: "one" (reuses only a whole repeated previous request), "shares"
    (reuses whatever two requests in a row begin with alike), "silent"
    (reports no count at all) or "forgetful" (reports that it reused
    nothing, every time)."""

    provider = "ollama"

    def __init__(self, model: str = MODEL, *, kind: str = "one", provider: str = "ollama") -> None:
        self.model = model
        self.provider = provider
        self.kind = kind
        self.previous = ""
        self.seen: list[dict] = []
        #: The Feature lookup's routing questions (answered; they do not take
        #: the chat's place, as measured).
        self.routes: list[str] = []
        #: A tool this server calls on the first round of each reply ("" = none).
        self.calls_a_tool = ""
        #: Raised instead of answering (a server that answers with an error).
        self.fails: "Exception | None" = None
        #: Raised ONCE instead of answering (the next request is answered).
        self.fails_once: "Exception | None" = None
        #: Called once, while the next request is being answered.
        self.on_call = None

    async def complete(self, *, system, messages, tools, **kw):
        text = wire(system, messages, tools)
        if str(system or "").startswith("You route one message"):
            self.routes.append(text)
            return LLMResponse(text="[]", usage={"input_tokens": tokens(text), "output_tokens": 1})
        if self.fails is not None:
            raise self.fails
        if self.fails_once is not None:
            once, self.fails_once = self.fails_once, None
            raise once
        if self.on_call is not None:
            hook, self.on_call = self.on_call, None
            hook()
        if self.kind == "one":
            reused = tokens(self.previous) - 1 if self.previous and text.startswith(self.previous) else 0
        elif self.kind == "shares":
            reused = tokens(text[: P.shared_prefix(self.previous, text)])
        else:
            reused = 0
        self.previous = text
        usage = {"input_tokens": tokens(text), "output_tokens": 2}
        if self.kind != "silent":
            usage["cache_read_input_tokens"] = max(0, reused)
        names = [P.spec_name(t) for t in (tools or [])]
        self.seen.append({
            "system": system,
            "messages": [(m.role, m.content) for m in messages],
            "tools": [json.dumps(t, sort_keys=True, default=str) for t in (tools or [])],
            "names": names,
            "wire": text, "tokens": tokens(text), "reused": max(0, reused),
            "model": self.model, "provider": self.provider,
            "pictures": sum(len(getattr(m, "images", None) or []) for m in messages),
            "marks": [(int(getattr(m, "kept_chars", 0) or 0), getattr(m, "kept_for", None)) for m in messages],
        })
        if self.calls_a_tool and self.calls_a_tool in names and messages and messages[-1].role == "user":
            return LLMResponse(
                text="", usage=usage,
                tool_calls=[ToolCall(id=f"call-{len(self.seen)}", name=self.calls_a_tool, arguments={"path": "."})],
            )
        return LLMResponse(text=f"Answer number {len(self.seen)}.", usage=usage)


class OwnChat(Chat):
    """One chat on a model server of the user's own, through a real lane."""

    def __init__(self, home: Path, lane: str, *, kind: str = "one", thread: str = "t-keep",
                 plant: str = BLOCK_MARK) -> None:
        self.server = Server(kind=kind)
        self.other = Server(OTHER, kind=kind)
        self.second = Server(SECOND, kind=kind, provider="custom")
        # ONE list for every model of the stand-in, so "the first call of
        # this reply" is found whichever model answered.
        self.other.seen = self.second.seen = self.server.seen
        self.other.routes = self.second.routes = self.server.routes
        super().__init__(home, lane, thread=thread, plant=plant)

    def open(self) -> None:
        self.app = _app(self.home, plant=self.plant)
        self.point(ADDRESS)
        self.platform.providers.register(
            "ollama", lambda model=None: self.other if model == OTHER else self.server)
        self.platform.providers.register("custom", lambda model=None: self.second)
        self.seen = self.server.seen
        self.client = TestClient(self.app)
        self.ledger = _ledger(self.app)

    def point(self, address: str, model: str = MODEL) -> None:
        """Where the two servers are (ports nothing listens on: the stand-ins
        have no address of their own, so nothing is ever called there; the
        address only makes each "connected") and the first one's default model."""
        self.platform.config.ollama_base_url = address
        self.platform.config.custom_base_url = ADDRESS + "/second/v1"
        self.platform.providers.configure_local(
            ollama_base_url=address, ollama_model=model,
            custom_base_url=ADDRESS + "/second/v1", custom_model=SECOND,
        )

    @property
    def platform(self):
        return self.app.state.platform

    @property
    def store(self):
        from iron_jarvis.daemon import chat_notes

        return chat_notes.store_for(self.platform.engine)

    def server_id(self, model: str = MODEL) -> "tuple[str, str, str]":
        """The first server as the app names it: provider, model, address."""
        from iron_jarvis.providers.egress import server_of

        pm = self.platform.providers
        return server_of(pm.get("ollama", model), pm)

    def say(self, text: str, **more) -> dict:
        more.setdefault("provider", "ollama")
        more.setdefault("model", MODEL)
        return super().say(text, **more)

    def record(self, model: str = MODEL) -> O.OutcomeLedger:
        return O.OutcomeLedger.load(self.platform.config.home, "ollama", model)

    def context(self) -> dict:
        """The newest reply's ``context`` report (the fullness gauge reads it)."""
        r = self.replies[-1]
        if self.lane == "/chat":
            return r.json()["context"]
        frames = []
        for block in r.text.split("\n\n"):
            lines = block.strip().splitlines()
            if lines and lines[0] == "event: done":
                frames.append(json.loads("".join(ln[6:] for ln in lines[1:] if ln.startswith("data: "))))
        assert frames, r.text[-800:]
        return frames[-1]["context"]


def switch_on(platform, model: str = MODEL, provider: str = "ollama") -> None:
    """The model's own counts, as four later replies it reused nothing of."""
    pm = platform.providers
    for _ in range(O.NOTES_MISS_RUN):
        pm.note_reply_reuse(provider, model, sent=5_000, reused=0, later=True)
    assert pm.keeps_notes(provider, model)


def blocks_in(call: dict) -> "list[int]":
    """Which messages of a request carry a block of the app's (by index)."""
    return [i for i, (_r, c) in enumerate(call["messages"]) if ("\n\n" + P.ONCE_TOP) in c]


def user_at(call: dict, n: int) -> str:
    """The content of the n-th user message (1-based) of a request."""
    users = [c for r, c in call["messages"] if r == "user"]
    return users[n - 1]


def whole(call: dict) -> str:
    """Everything one request says: the instructions and every message."""
    return call["system"] + "".join(c for _r, c in call["messages"])


def home_free(text: str, *homes: Path) -> str:
    for h in homes:
        text = text.replace(str(h), "HOME")
    return text
