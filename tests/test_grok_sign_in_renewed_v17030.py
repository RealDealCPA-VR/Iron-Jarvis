"""v1.703.0 (a USER BUG): a session moved to Grok said "needs to sign in again"
on an account that was signed in, did not notice a sign-in made at the user's
own terminal, and then asked for a model xAI had retired.

What the owner's own records showed:

* Grok's key lasts SIX HOURS and the Grok program renews it whenever it
  starts. Iron Jarvis only read the file, so the account was "not logged in"
  six hours after Grok last ran (its adopted account had served 0 calls).
* The owner opened Grok in a terminal; the sign-in file was rewritten 9
  seconds later; the next two tries were still refused, because the account
  manager is only told to look while the Connections page shows a sign-in.
* After a sign-in on the Connections page the reply asked for ``grok-build``
  (the fixed default) and xAI answered 404: it lists grok-4.7 … grok-4.5.

Everything here is offline: the Grok program is a stand-in function, the
account manager a small in-memory class, the transport a fake.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from iron_jarvis.iron_proxy import accounts
from iron_jarvis.iron_proxy import pin as P
from iron_jarvis.iron_proxy.client import IronProxyError
from iron_jarvis.iron_proxy.service import PINNED_PICK_FEATURE
from iron_jarvis.providers import cli_detect, failure_words, grok_renew
from iron_jarvis.providers.adapters import grok_cli
from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError

PAST = "2000-01-01T00:00:00Z"
FUTURE = "2999-01-01T00:00:00Z"


def _write(home: Path | str, key: str, expires: str, renewal: str | None = "renewal-1") -> None:
    entry = {"key": key, "expires_at": expires}
    if renewal:
        entry["refresh_token"] = renewal
    Path(home).mkdir(parents=True, exist_ok=True)
    Path(home, "auth.json").write_text(json.dumps({"issuer::client": entry}), encoding="utf-8")


def _touch_later(path: Path, seconds: int) -> None:
    """Move the file's date on (a sign-in rewrites it): an explicit date,
    never a wait for the clock to tick."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def _user() -> LLMMessage:
    return LLMMessage(role="user", content="hi")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    grok_renew.forget()
    accounts.forget_sign_in_rechecks()
    cli_detect.forget_detection_memos()
    monkeypatch.setattr(accounts, "_NOTED", set())
    monkeypatch.setattr(cli_detect, "_grok_binary", lambda: "grok-stand-in")
    previous = accounts.set_client_source(lambda: None)
    yield
    accounts.set_client_source(previous)
    grok_renew.forget()
    accounts.forget_sign_in_rechecks()
    cli_detect.forget_detection_memos()


def _renewing(calls: list, key: str = "tok-new"):
    def run(exe: str, home: Path) -> None:
        calls.append((exe, str(home)))
        _write(home, key, FUTURE)

    return run


# --------------------------------------------------------------------------- #
# 1. the renewal itself
# --------------------------------------------------------------------------- #
def test_the_suite_never_starts_the_real_grok_program(tmp_path):
    """``tests/conftest.py`` takes the runner away for the whole session."""
    assert grok_renew._RUNNER is None
    _write(tmp_path, "tok-old", PAST)
    assert grok_renew.renew(tmp_path) is False
    assert grok_renew.state(tmp_path) == grok_renew.EXPIRED


def test_an_expired_key_with_a_renewal_token_is_renewed_by_one_run(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(grok_renew, "_RUNNER", _renewing(calls))
    _write(tmp_path, "tok-old", PAST)
    assert grok_renew.renewable(tmp_path) is True
    assert grok_renew.renew(tmp_path) is True
    assert calls == [("grok-stand-in", str(tmp_path))]
    assert grok_renew.state(tmp_path) == grok_renew.LIVE
    assert grok_renew.renew(tmp_path) is True and len(calls) == 1, "a live key runs nothing"


@pytest.mark.parametrize("case", ["no renewal token", "no sign-in file", "signed out", "no grok program"])
def test_nothing_to_renew_runs_nothing(tmp_path, monkeypatch, case):
    calls: list = []
    monkeypatch.setattr(grok_renew, "_RUNNER", _renewing(calls))
    if case == "no renewal token":
        _write(tmp_path, "tok-old", PAST, renewal=None)
    elif case == "signed out":
        Path(tmp_path, "auth.json").write_text("{}", encoding="utf-8")
    elif case == "no grok program":
        _write(tmp_path, "tok-old", PAST)
        monkeypatch.setattr(cli_detect, "_grok_binary", lambda: None)
    assert grok_renew.renew(tmp_path) is False
    assert calls == []


def test_a_renewal_that_did_not_work_waits_for_the_file_to_change(tmp_path, monkeypatch):
    calls: list = []
    works = {"on": False}

    def run(exe: str, home: Path) -> None:
        calls.append(str(home))
        if works["on"]:
            _write(home, "tok-new", FUTURE)

    monkeypatch.setattr(grok_renew, "_RUNNER", run)
    _write(tmp_path, "tok-old", PAST)
    assert grok_renew.renew(tmp_path) is False
    assert grok_renew.renew(tmp_path) is False
    assert len(calls) == 1, "the same expired file is not tried twice in a row"
    works["on"] = True
    _touch_later(Path(tmp_path, "auth.json"), 5)  # a sign-in made anywhere rewrites it
    assert grok_renew.renew(tmp_path) is True
    assert len(calls) == 2


def test_a_runner_that_raises_is_a_failed_renewal_never_a_crash(tmp_path, monkeypatch):
    def run(exe: str, home: Path) -> None:
        raise OSError("no such program")

    monkeypatch.setattr(grok_renew, "_RUNNER", run)
    _write(tmp_path, "tok-old", PAST)
    assert grok_renew.renew(tmp_path) is False


def test_two_replies_at_once_share_one_run(tmp_path, monkeypatch):
    started, release, second = threading.Event(), threading.Event(), threading.Event()
    calls: list = []

    def run(exe: str, home: Path) -> None:
        calls.append(str(home))
        if len(calls) > 1:
            second.set()
            return
        started.set()
        assert release.wait(10)
        _write(home, "tok-new", FUTURE)

    monkeypatch.setattr(grok_renew, "_RUNNER", run)
    _write(tmp_path, "tok-old", PAST)
    results: list = []
    one = threading.Thread(target=lambda: results.append(grok_renew.renew(tmp_path)))
    two = threading.Thread(target=lambda: results.append(grok_renew.renew(tmp_path)))
    one.start()
    assert started.wait(10)
    two.start()
    assert not second.wait(0.5), "the second reply waits for the first run instead of starting its own"
    release.set()
    one.join(10)
    two.join(10)
    assert results == [True, True] and len(calls) == 1


def test_the_grok_program_runs_in_that_home_without_the_daemons_keys(tmp_path, monkeypatch):
    """The child's environment: THIS home, and no provider key from the
    daemon's own environment (a made-up value, not shaped like a real key)."""
    monkeypatch.setenv("XAI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("GROK_API_KEY", "not-a-real-key")
    env = grok_renew._child_env(tmp_path)
    assert env.get("GROK_HOME") == str(tmp_path)
    assert "XAI_API_KEY" not in env and "GROK_API_KEY" not in env


# --------------------------------------------------------------------------- #
# the account manager, in memory
# --------------------------------------------------------------------------- #
VAR_OF = {"anthropic": "CLAUDE_CONFIG_DIR", "openai": "CODEX_HOME", "xai": "GROK_HOME"}


class Proxy:
    """Iron-Proxy's pick / signal / re-check, in memory. An account is handed
    out only while its status is ``ready``; ``refresh`` is its sign-in check
    (``on_refresh`` stands in for the vendor program's status command)."""

    features = [PINNED_PICK_FEATURE]

    def __init__(self, homes: dict[str, str], provider: str = "xai"):
        self.provider = provider
        self.homes = {k: str(v) for k, v in homes.items()}
        self.status = {pid: "ready" for pid in homes}
        self.picks: list[str | None] = []
        self.signals: list[dict] = []
        self.refreshes: list[str | None] = []
        self.done: list[str] = []
        self.on_refresh = lambda pid: None

    def profiles(self):
        return [{"id": pid, "title": f"Title {pid}", "provider": self.provider, "lane": "cli",
                 "order": i, "enabled": True, "cli": {"home": home}}
                for i, (pid, home) in enumerate(self.homes.items())]

    def states(self):
        return {pid: {"profileId": pid, "status": st} for pid, st in self.status.items()}

    def refresh(self, profile_id=None, timeout=None):
        self.refreshes.append(profile_id)
        self.on_refresh(profile_id)
        return [{"profileId": profile_id, "status": self.status[profile_id]}]

    def pick(self, provider, lane="cli", profile_id=None, pinned=False):
        assert provider == self.provider and lane == "cli"
        self.picks.append(profile_id)
        for pid in [profile_id] if profile_id else list(self.homes):
            if self.status[pid] in ("ready", "active"):
                return {"profile": {"id": pid, "title": f"Title {pid}", "provider": provider},
                        "env": {"set": {VAR_OF[provider]: self.homes[pid]}, "unset": []}}
        last = profile_id or list(self.homes)[-1]
        raise IronProxyError("AUTH_REQUIRED", "This account needs to log in again.", status=401,
                             details={"profileId": last, "title": f"Title {last}"})

    def signal(self, pid, status=None, headers=None, text=None):
        self.signals.append({"id": pid, "status": status, "text": text})
        if "not logged in" in (text or ""):
            self.status[pid] = "unauthenticated"
            return {"parked": True, "signal": {"kind": "auth-expired"}, "state": {}}
        return {"parked": False}

    def finished(self, pid, usage=None, duration_ms=None, model=None):
        self.done.append(pid)
        return {"ok": True}


def _use(client) -> None:
    accounts.set_client_source(lambda: client)


class Resp:
    def __init__(self, status: int, text: str = "", payload=None):
        self.status_code, self.text, self._payload, self.headers = status, text, payload, {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    async def aread(self):
        return b""

    async def aiter_lines(self):
        for line in self.text.splitlines():
            yield line


def _ok() -> Resp:
    events = [{"type": "response.output_text.delta", "delta": "hi"},
              {"type": "response.completed", "response": {
                  "output": [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}],
                  "usage": {"input_tokens": 4, "output_tokens": 2}}}]
    return Resp(200, "".join(f"data: {json.dumps(e)}\n\n" for e in events))


class HTTP:
    """Answers by the key the request carried, and records each key and model."""

    def __init__(self, by_token: dict[str, Resp], streams: bool = False, post_too: bool = False):
        self.by_token, self.streams, self.post_too = by_token, streams, post_too
        self.tokens: list[str] = []
        self.models: list[str] = []
        self.streamed = 0

    def _take(self, headers, body) -> Resp:
        token = headers["Authorization"].split(" ", 1)[1]
        self.tokens.append(token)
        self.models.append(body["model"])
        return self.by_token[token]

    async def post(self, url, *, headers=None, json=None):
        if self.streams and not self.post_too:
            pytest.fail("the streamed reply fell back to the whole-reply call")
        return self._take(headers, json)

    def stream(self, method, url, *, headers=None, json=None):
        if not self.streams:
            raise AttributeError("no streaming here")
        resp = self._take(headers, json)
        self.streamed += 1

        class _Ctx:
            async def __aenter__(self):
                return resp

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


# --------------------------------------------------------------------------- #
# 2. a reply on an expired key
# --------------------------------------------------------------------------- #
async def test_a_reply_on_an_expired_key_renews_it_and_is_sent_with_the_new_key(tmp_path, monkeypatch):
    home = tmp_path / "A"
    _write(home, "tok-old", PAST)
    calls: list = []
    monkeypatch.setattr(grok_renew, "_RUNNER", _renewing(calls))
    client = Proxy({"A": home})
    _use(client)
    http = HTTP({"tok-new": _ok()})
    resp = await grok_cli.GrokCliAdapter(http=http).complete(system="", messages=[_user()], tools=[])
    assert resp.text == "hi"
    assert http.tokens == ["tok-new"], "the expired key is never sent"
    assert calls == [("grok-stand-in", str(home))]
    assert client.signals == [], "the account manager is never told it is signed out"
    assert client.done == ["A"]


async def test_a_streamed_reply_on_an_expired_key_renews_it_too(tmp_path, monkeypatch):
    home = tmp_path / "A"
    _write(home, "tok-old", PAST)
    monkeypatch.setattr(grok_renew, "_RUNNER", _renewing([]))
    client = Proxy({"A": home})
    _use(client)
    http = HTTP({"tok-new": _ok()}, streams=True)
    frames = [f async for f in grok_cli.GrokCliAdapter(http=http).stream(
        system="", messages=[_user()], tools=[])]
    assert [f["text"] for f in frames if f["type"] == "text"] == ["hi"]
    assert http.tokens == ["tok-new"] and client.signals == []


async def test_a_key_that_cannot_be_renewed_is_still_a_sign_in(tmp_path, monkeypatch):
    home = tmp_path / "A"
    _write(home, "tok-old", PAST)
    monkeypatch.setattr(grok_renew, "_RUNNER", lambda exe, home: None)  # the renewal did not work
    client = Proxy({"A": home})
    _use(client)
    http = HTTP({})
    with pytest.raises(ProviderError) as info:
        await grok_cli.GrokCliAdapter(http=http).complete(system="", messages=[_user()], tools=[])
    assert "needs to sign in again" in str(info.value)
    assert info.value.no_failover is True
    assert http.tokens == [], "nothing was sent on an expired key"
    assert [s["id"] for s in client.signals] == ["A"]


async def test_without_several_accounts_this_pcs_own_grok_login_is_renewed(tmp_path, monkeypatch):
    home = tmp_path / "own"
    _write(home, "tok-old", PAST)
    monkeypatch.setenv("GROK_HOME", str(home))
    calls: list = []
    monkeypatch.setattr(grok_renew, "_RUNNER", _renewing(calls))
    http = HTTP({"tok-new": _ok()})
    resp = await grok_cli.GrokCliAdapter(http=http).complete(system="", messages=[_user()], tools=[])
    assert resp.text == "hi" and http.tokens == ["tok-new"]
    assert calls == [("grok-stand-in", str(home))]


# --------------------------------------------------------------------------- #
# 3. a sign-in made somewhere else
# --------------------------------------------------------------------------- #
VENDORS = [
    ("grok-cli", "xai", "auth.json"),
    ("claude-cli", "anthropic", ".credentials.json"),
    ("codex-cli", "openai", "auth.json"),
]


def _pinned(ij_provider: str, pid: str = "A"):
    return P.set_pin(P.AccountPin(profile_id=pid, ij_provider=ij_provider, title=f"Title {pid}"))


@pytest.mark.parametrize("ij_provider, proxy_provider, sign_in_file", VENDORS)
def test_a_sign_in_made_in_the_users_own_terminal_is_noticed_on_the_next_try(
    tmp_path, ij_provider, proxy_provider, sign_in_file,
):
    home = tmp_path / "A"
    home.mkdir()
    (home / sign_in_file).write_text("{}", encoding="utf-8")  # the terminal's sign-in wrote it
    client = Proxy({"A": home}, proxy_provider)
    client.status["A"] = "unauthenticated"
    client.on_refresh = lambda pid: client.status.update({pid: "ready"})  # its status command agrees
    _use(client)
    token = _pinned(ij_provider)
    try:
        got = accounts.lease(ij_provider)
    finally:
        P.reset_pin(token)
    assert got is not None and got.profile_id == "A"
    assert client.refreshes == ["A"], "that ONE account is asked, once"
    assert client.picks == ["A", "A"]


def test_an_account_whose_sign_in_file_did_not_change_is_not_asked_again(tmp_path):
    home = tmp_path / "A"
    _write(home, "tok-old", PAST)
    client = Proxy({"A": home})
    client.status["A"] = "unauthenticated"  # and its status command keeps saying so
    _use(client)
    token = _pinned("grok-cli")
    try:
        for _ in range(3):
            with pytest.raises(ProviderError) as info:
                accounts.lease("grok-cli")
            assert 'The Grok account "Title A" needs to sign in again' in str(info.value)
        assert client.refreshes == ["A"], "one look after a start, then only when the file changes"
        _touch_later(home / "auth.json", 5)  # the user signed in somewhere
        client.on_refresh = lambda pid: client.status.update({pid: "ready"})
        got = accounts.lease("grok-cli")
    finally:
        P.reset_pin(token)
    assert got is not None and got.profile_id == "A"
    assert client.refreshes == ["A", "A"]


async def test_the_refusal_just_reported_is_not_asked_about_again(tmp_path, monkeypatch):
    """The account was set aside by THIS reply (its key could not be renewed):
    the file as it is then is noted, so the pick that follows does not ask
    the account manager to look at the very same file."""
    home = tmp_path / "A"
    _write(home, "tok-old", PAST)
    monkeypatch.setattr(grok_renew, "_RUNNER", lambda exe, home: None)
    client = Proxy({"A": home})
    _use(client)
    with pytest.raises(ProviderError):
        await grok_cli.GrokCliAdapter(http=HTTP({})).complete(system="", messages=[_user()], tools=[])
    assert client.status["A"] == "unauthenticated" and client.refreshes == []
    # ...and a sign-in made afterwards (the file changes) IS noticed.
    _write(home, "tok-new", FUTURE)
    _touch_later(home / "auth.json", 5)
    client.on_refresh = lambda pid: client.status.update({pid: "ready"})
    http = HTTP({"tok-new": _ok()})
    resp = await grok_cli.GrokCliAdapter(http=http).complete(system="", messages=[_user()], tools=[])
    assert resp.text == "hi" and client.refreshes == ["A"]


def test_a_file_that_keeps_changing_is_asked_about_twelve_times_an_hour_at_most(tmp_path):
    home = tmp_path / "A"
    _write(home, "tok-old", PAST)
    client = Proxy({"A": home})
    client.status["A"] = "unauthenticated"
    _use(client)
    token = _pinned("grok-cli")
    try:
        for n in range(accounts.RECHECK_MAX + 3):
            _touch_later(home / "auth.json", 5)
            with pytest.raises(ProviderError):
                accounts.lease("grok-cli")
    finally:
        P.reset_pin(token)
    assert len(client.refreshes) == accounts.RECHECK_MAX == 12


def test_an_account_with_no_sign_in_file_is_never_asked(tmp_path):
    home = tmp_path / "A"
    home.mkdir()
    client = Proxy({"A": home})
    client.status["A"] = "unauthenticated"
    _use(client)
    token = _pinned("grok-cli")
    try:
        with pytest.raises(ProviderError):
            accounts.lease("grok-cli")
    finally:
        P.reset_pin(token)
    assert client.refreshes == []


def test_a_chat_with_no_account_of_its_own_notices_the_sign_in_too(tmp_path):
    home = tmp_path / "A"
    _write(home, "tok-new", FUTURE)
    client = Proxy({"A": home})
    client.status["A"] = "unauthenticated"
    client.on_refresh = lambda pid: client.status.update({pid: "ready"})
    _use(client)
    got = accounts.lease("grok-cli")
    assert got is not None and got.profile_id == "A"
    assert client.refreshes == ["A"] and client.picks == [None, None]


def test_an_account_manager_that_cannot_be_asked_leaves_the_refusal_as_it_was(tmp_path):
    home = tmp_path / "A"
    _write(home, "tok-new", FUTURE)
    client = Proxy({"A": home})
    client.status["A"] = "unauthenticated"

    def boom(pid):
        raise IronProxyError("UNREACHABLE", "no answer")

    client.on_refresh = boom
    _use(client)
    token = _pinned("grok-cli")
    try:
        with pytest.raises(ProviderError) as info:
            accounts.lease("grok-cli")
    finally:
        P.reset_pin(token)
    assert "needs to sign in again" in str(info.value)


# --------------------------------------------------------------------------- #
# 4. the model when none was chosen
# --------------------------------------------------------------------------- #
def _models(home: Path, ids: list[str], hidden: tuple[str, ...] = ()) -> None:
    home.mkdir(parents=True, exist_ok=True)
    doc = {"models": {i: {"info": {"id": i, "name": i.title(), "hidden": i in hidden}} for i in ids}}
    (home / "models_cache.json").write_text(json.dumps(doc), encoding="utf-8")


LISTED = ["grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5"]


def test_no_model_chosen_is_the_first_model_grok_lists(tmp_path, monkeypatch):
    _models(tmp_path, LISTED)
    monkeypatch.setenv("GROK_HOME", str(tmp_path))
    cli_detect.forget_detection_memos()
    assert cli_detect.grok_default_model() == "grok-4.7"
    assert grok_cli.GrokCliAdapter().model == "grok-4.7"
    assert grok_cli.GrokCliAdapter(model="grok-4.5").model == "grok-4.5", "a chosen model is kept"

    from iron_jarvis.providers.manager import ProviderManager

    assert ProviderManager._make_grok_cli(object(), None).model == "grok-4.7"
    assert ProviderManager._make_grok_cli(object(), "grok-4.6").model == "grok-4.6"


def test_groks_own_default_setting_wins_while_grok_still_lists_it(tmp_path):
    _models(tmp_path, LISTED)
    (tmp_path / "config.toml").write_text('[models]\ndefault = "grok-4.5"\n', encoding="utf-8")
    assert cli_detect.grok_default_model(tmp_path) == "grok-4.5"
    cli_detect.forget_detection_memos()
    (tmp_path / "config.toml").write_text('[models]\ndefault = "grok-build"\n', encoding="utf-8")
    assert cli_detect.grok_default_model(tmp_path) == "grok-4.7", "a retired default is not asked for"


def test_a_model_grok_hides_is_never_the_default(tmp_path):
    _models(tmp_path, LISTED, hidden=("grok-4.7",))
    assert cli_detect.grok_default_model(tmp_path) == "grok-4.7-build-fast"


def test_a_home_with_no_model_list_falls_back_and_a_broken_one_never_raises(tmp_path):
    assert cli_detect.grok_default_model(tmp_path) == cli_detect.GROK_LAST_RESORT_MODEL
    cli_detect.forget_detection_memos()
    (tmp_path / "models_cache.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "config.toml").write_text("[models\n", encoding="utf-8")
    assert cli_detect.grok_default_model(tmp_path) == cli_detect.GROK_LAST_RESORT_MODEL


# --------------------------------------------------------------------------- #
# 5. a model Grok does not serve
# --------------------------------------------------------------------------- #
GONE = ("The model grok-build does not exist or your team 00000000-team does not have access "
        "to it. If you believe this is a mistake, please contact support.")


@pytest.mark.parametrize("streams", [False, True])
async def test_a_model_grok_does_not_serve_is_one_plain_sentence(tmp_path, streams):
    home = tmp_path / "A"
    _write(home, "tok-a", FUTURE)
    _models(home, LISTED)
    _use(Proxy({"A": home}))
    # A streamed reply that fails before its first words is asked again whole
    # (the adapter's own rule), so the streamed case answers both ways.
    http = HTTP({"tok-a": Resp(404, payload={"error": {"message": GONE}})}, streams=streams,
                post_too=True)
    adapter = grok_cli.GrokCliAdapter(model="grok-build", http=http)
    with pytest.raises(ProviderError) as info:
        if streams:
            [f async for f in adapter.stream(system="", messages=[_user()], tools=[])]
        else:
            await adapter.complete(system="", messages=[_user()], tools=[])
    err = info.value
    words = failure_words.worded_message(err)
    assert words == (
        'Grok does not offer the model "grok-build" on this account. Pick another Grok model '
        "for this session: grok-4.7, grok-4.7-build-fast, grok-4.6, grok-4.5."
    )
    assert "team" not in str(err), "xAI's own text (it carries the account's team id) is not repeated"
    assert err.status_code == 404 and err.transient is False
    assert http.streamed == (1 if streams else 0)


async def test_any_other_404_keeps_its_own_words(tmp_path):
    home = tmp_path / "A"
    _write(home, "tok-a", FUTURE)
    _use(Proxy({"A": home}))
    http = HTTP({"tok-a": Resp(404, payload={"error": {"message": "no such route"}})})
    with pytest.raises(ProviderError) as info:
        await grok_cli.GrokCliAdapter(model="grok-4.7", http=http).complete(
            system="", messages=[_user()], tools=[])
    assert "no such route" in str(info.value)
    assert getattr(info.value, "plain_words", False) is False


# --------------------------------------------------------------------------- #
# 6. a wait for a sign-in is looked at often enough to feel like "by itself"
# --------------------------------------------------------------------------- #
def test_a_wait_for_a_sign_in_is_looked_at_every_15_seconds_at_first():
    from iron_jarvis.daemon.routes import build as B

    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    fresh = {"armed_at": now.isoformat()}
    old = {"armed_at": (now - timedelta(seconds=B.WAIT_SIGN_IN_FAST_FOR_S + 1)).isoformat()}
    assert B.recheck_after({"kind": "signin"}, fresh, now) == B.WAIT_SIGN_IN_RECHECK_S == 15.0
    assert B.recheck_after({"kind": "signin"}, old, now) == B.WAIT_RECHECK_S
    assert B.recheck_after({"kind": "usage"}, fresh, now) == B.WAIT_RECHECK_S
    assert B.recheck_after({"kind": "signin"}, {}, now) == B.WAIT_RECHECK_S


def test_the_wait_loop_wakes_for_the_soonest_wait(monkeypatch):
    from iron_jarvis.daemon.routes import build as B

    monkeypatch.setattr(B, "_NEXT_DUE", {})
    assert B.next_pass_in() == B.WAIT_TICK_S
    B._note_due(500.0)
    assert B.next_pass_in() == B.WAIT_TICK_S, "never slower than a tick"
    B._note_due(15.0)
    B._note_due(40.0)
    assert B.next_pass_in() == 15.0, "the soonest wait decides"
    B._note_due(0.1)
    assert B.next_pass_in() == B.WAIT_MIN_TICK_S, "never a busy loop"
