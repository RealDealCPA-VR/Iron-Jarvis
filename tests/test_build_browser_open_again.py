"""A browser's first open that never started is tried once more, in a fresh browser.

Seen twice on GitHub's runners (Tests 45864719940 and 45854898879): the
agent's Edge was up in 2.5 and 6.9 s, the machine was about 17% busy, and the
FIRST open "did not finish within 45 s". The product's own line said how far
it got: "Edge never started the page's request (the rules were never asked)".
Both times a fresh Edge opened the same page at once (the test's retry). Why
Edge sat there is not known.

What is built on that: an open that ran out of its time before Edge asked for
the page at all has asked nothing of the page or its server, and a browser
whose first open it was holds nothing (no page, no sign-in). So that browser
is closed, a fresh one is started, and the open is tried ONCE more. The answer
says it was the second try. Nothing else is ever tried again: not an open
whose request had started, not a later open of a browser that holds
something, not a second time.

Through the real manager (``AgentBrowsers``), the real tool, and the stand-in
browser of ``test_build_browser_v1376.py``; the backend's own reading of "never
started" through the stand-in page of ``test_build_browser_slow_open.py``.
"""

from __future__ import annotations

import logging

import pytest

from iron_jarvis.harness import page_act as PA
from iron_jarvis.harness import page_browser as PB
from iron_jarvis.harness import preview as PV
from tests.test_build_browser_slow_open import (  # noqa: F401 — `_facts_have_time` is a fixture
    LOGGER,
    PlaywrightTimeout,
    _backend,
    _facts_have_time,
    _Page,
    _slow_open_lines,
)
from tests.test_build_browser_v1376 import (  # noqa: F401 — `fake` is a fixture
    CART,
    DEV,
    FakeBackend,
    ctx,
    fake,
    preview,
)

KEY = "build:s1"
#: The addresses as the browser's words say them.
AT_DEV, AT_CART, AT_LOCAL = PB.where(DEV), PB.where(CART), PB.where("http://127.0.0.1:5173/")


def _script(monkeypatch, *moves: str) -> list[tuple[int, str]]:
    """What each open does, in order, whichever browser it reaches: ``never``
    (it ran out of time and Edge never asked for the page), ``late`` (it ran
    out of time after the request had started), ``refused`` (nothing answers
    there) or ``ok``; then ``ok``. Returns ``(which browser, the move)`` per
    open, the browsers counted in the order they were made."""
    real = FakeBackend.goto
    left = list(moves)
    seen: list[tuple[int, str]] = []
    order: list[FakeBackend] = []
    opens: dict[int, int] = {}

    async def goto(self, url, timeout_s):
        if self not in order:
            order.append(self)
        opens[id(self)] = opens.get(id(self), 0) + 1
        move = left.pop(0) if left else "ok"
        seen.append((order.index(self) + 1, move))
        slow = f"Opening {PB.where(url)} did not finish within {timeout_s:g} s."
        if move == "never":
            raise PB.OpenNeverStarted(slow, fresh=opens[id(self)] == 1)
        if move == "late":
            raise PB.BrowserProblem(slow)
        if move == "refused":
            raise PB.BrowserProblem(f"Opening {PB.where(url)} failed: nothing answered there (ERR_CONNECTION_REFUSED).")
        return await real(self, url, timeout_s)

    monkeypatch.setattr(FakeBackend, "goto", goto)
    return seen


def _again_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == LOGGER and "a fresh one opens the page once more" in r.getMessage()]


# --------------------------------------------------------------------------- #
# the second try
# --------------------------------------------------------------------------- #
async def test_a_first_open_that_never_started_opens_in_a_fresh_browser_and_says_so(fake, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    seen = _script(monkeypatch, "never")
    out = await fake.open(KEY, DEV, preview=DEV)
    assert seen == [(1, "never"), (2, "ok")]
    first, second = fake.made
    assert first.closed and first.killed, "the browser that never began was left running"
    assert second.started and not second.closed and not second.killed
    assert out.url == DEV and out.title == "Shop" and "Add to cart" in out.text
    assert out.did == f"Opened {AT_DEV} {PB.SECOND_TRY_OPENED}"
    (line,) = _again_lines(caplog)
    assert "did not finish within 45 s" in line and "never asked for the page" in line
    # The fresh browser is the session's browser from here on: one browser, and it acts.
    assert fake.open_keys() == [KEY]
    assert (await fake.click(KEY, "Add to cart", preview=DEV)).url == CART
    assert second.clicks == ["Add to cart"] and first.clicks == []
    # Its later opens are ordinary ones (nothing says "second try" again).
    assert (await fake.open(KEY, DEV, preview=DEV)).did == f"Opened {AT_DEV}"
    assert len(fake.made) == 2


async def test_the_tool_says_it_was_the_second_try(tmp_path, fake, monkeypatch):
    seen = _script(monkeypatch, "never")
    token = preview(DEV)
    try:
        res = await PA.PageOpenTool().execute({"url": DEV}, ctx(tmp_path))
    finally:
        PV.reset_preview(token)
    assert res.ok and seen == [(1, "never"), (2, "ok")]
    assert PB.SECOND_TRY_OPENED in res.output, res.output


async def test_a_second_browser_that_never_starts_either_is_closed_and_there_is_no_third(fake, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    seen = _script(monkeypatch, "never", "never", "never")
    with pytest.raises(PB.BrowserProblem) as said:
        await fake.open(KEY, DEV, preview=DEV)
    assert seen == [(1, "never"), (2, "never")], "a third browser was started"
    words = str(said.value)
    assert words.startswith(f"Opening {AT_DEV} did not finish within 45 s.")
    assert words.endswith(f"{PB.SECOND_TRY_FAILED} {PB.SECOND_TRY_CLOSED}")
    assert len(_again_lines(caplog)) == 1
    assert len(fake.made) == 2 and all(b.closed and b.killed for b in fake.made)
    assert fake.open_keys() == [], "a browser that never began was kept for the next open"
    # The next page_open is a first open again: a new browser, and its own one more try.
    seen.clear()
    out = await fake.open(KEY, DEV, preview=DEV)
    assert seen == [(3, "never"), (4, "ok")] and out.did.endswith(PB.SECOND_TRY_OPENED)


async def test_a_second_try_that_fails_another_way_says_its_own_words_and_that_it_was_the_second(fake, monkeypatch):
    seen = _script(monkeypatch, "never", "refused")
    with pytest.raises(PB.BrowserProblem) as said:
        await fake.open(KEY, DEV, preview=DEV)
    assert seen == [(1, "never"), (2, "refused")]
    assert not isinstance(said.value, PB.OpenNeverStarted)
    assert str(said.value) == (f"Opening {AT_DEV} failed: nothing answered there (ERR_CONNECTION_REFUSED). "
                               + PB.SECOND_TRY_FAILED)
    # That browser began (it asked and was refused): it stays, as after any failed open.
    assert fake.open_keys() == [KEY] and not fake.made[1].closed


# --------------------------------------------------------------------------- #
# what is never tried again
# --------------------------------------------------------------------------- #
async def test_an_open_whose_request_had_started_is_not_tried_again(fake, monkeypatch, caplog):
    """The page or its server may have been asked: asking twice is not safe to assume."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    seen = _script(monkeypatch, "late")
    with pytest.raises(PB.BrowserProblem) as said:
        await fake.open(KEY, DEV, preview=DEV)
    assert seen == [(1, "late")] and len(fake.made) == 1
    assert str(said.value) == f"Opening {AT_DEV} did not finish within 45 s."
    assert _again_lines(caplog) == [] and not fake.made[0].closed


async def test_a_browser_that_has_opened_a_page_is_never_closed_for_a_later_open(fake, monkeypatch, caplog):
    """It holds the user's page (a sign-in, a filled form): a later open that
    never started fails in its own words and the browser stays."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    seen = _script(monkeypatch, "ok", "never")
    assert (await fake.open(KEY, DEV, preview=DEV)).did == f"Opened {AT_DEV}"
    with pytest.raises(PB.OpenNeverStarted) as said:
        await fake.open(KEY, CART, preview=DEV)
    assert seen == [(1, "ok"), (1, "never")] and len(fake.made) == 1
    assert str(said.value) == f"Opening {AT_CART} did not finish within 45 s."
    assert said.value.fresh is False and _again_lines(caplog) == []
    assert not fake.made[0].closed and fake.made[0].url() == DEV


async def test_any_other_first_failure_is_not_tried_again(fake, monkeypatch):
    seen = _script(monkeypatch, "refused")
    with pytest.raises(PB.BrowserProblem, match="ERR_CONNECTION_REFUSED") as said:
        await fake.open(KEY, DEV, preview=DEV)
    assert seen == [(1, "refused")] and len(fake.made) == 1
    assert PB.SECOND_TRY_FAILED not in str(said.value)


# --------------------------------------------------------------------------- #
# the real backend's reading of "never started"
# --------------------------------------------------------------------------- #
async def test_the_backend_names_an_open_that_ran_out_of_time_before_edge_asked(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    b = _backend(tmp_path)
    b._page = _Page(b, [], PlaywrightTimeout("Timeout 45000ms exceeded."))
    with pytest.raises(PB.OpenNeverStarted) as first:
        await b.goto("http://127.0.0.1:5173/", 45.0)
    assert first.value.fresh is True and str(first.value) == f"Opening {AT_LOCAL} did not finish within 45 s."
    # The same browser's NEXT open that never starts is not a first open.
    with pytest.raises(PB.OpenNeverStarted) as later:
        await b.goto("http://127.0.0.1:5173/", 45.0)
    assert later.value.fresh is False
    assert len(_slow_open_lines(caplog)) == 2, "the line that says how far the open got is still written"


@pytest.mark.parametrize("steps", [["route"], ["route", "response"], ["route", "response", "arrived"]],
                         ids=["asked", "answered", "arrived"])
async def test_an_open_that_ran_out_of_time_after_edge_asked_is_an_ordinary_failure(tmp_path, steps):
    b = _backend(tmp_path)
    b._page = _Page(b, steps, PlaywrightTimeout("Timeout 45000ms exceeded."))
    with pytest.raises(PB.BrowserProblem) as said:
        await b.goto("http://127.0.0.1:5173/", 45.0)
    assert not isinstance(said.value, PB.OpenNeverStarted)


async def test_an_open_that_fails_at_once_is_an_ordinary_failure(tmp_path):
    b = _backend(tmp_path)
    b._page = _Page(b, [], RuntimeError("net::ERR_CONNECTION_REFUSED at http://127.0.0.1:5173/"))
    with pytest.raises(PB.BrowserProblem, match="ERR_CONNECTION_REFUSED") as said:
        await b.goto("http://127.0.0.1:5173/", 45.0)
    assert not isinstance(said.value, PB.OpenNeverStarted)
