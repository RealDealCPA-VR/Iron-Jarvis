"""Next leaps 07-b: a recorded task runs in the Jarvis browser BY CODE.

* The steps run in order on a site that stands in for a real one; each
  element is found again by its role and name.
* A renamed button stops the run at that step, and says which; so do two
  buttons with the recorded name (it never guesses which).
* A "Pay" button parks the run as "Needs you": the risk door flags it and
  nothing is clicked.
* A password field the recording types into is never typed into.
* A sign-in page where a recorded page should be ends the run "Needs you:
  sign in to <site>".
* A Deny on ``browser_click`` refuses the whole replay through the REAL
  registry (``acts_through``), before anything is opened.
* A step that raises is a failed step with its number, and the run still
  writes its result.

Only Edge is a stand-in (``tests/_fakes/jarvis_page_host``).
"""

from __future__ import annotations

import pytest

from iron_jarvis.browser import replay as RP

from ._fakes.jarvis_page_host import button, textbox
from ._fakes.jarvis_replay import (
    EXPORT, ORDERS, default_pages, default_steps, fire, ops, setup, target,
)


@pytest.fixture
def jarvis(platform):
    yield platform
    platform.jarvis_browser.backend.shutdown()


def test_the_steps_run_in_order_found_again_by_role_and_name(jarvis):
    host = setup(jarvis)
    status, words, row = fire(jarvis)
    assert status == RP.DONE, words
    assert [c[1] for c in ops(host, "goto")] == [ORDERS, EXPORT]
    clicked = [c[1]["target"] for c in ops(host, "click")]
    assert clicked == [{"element_id": "e1"}, {"element_id": "e3"}]
    typed = ops(host, "type_text")
    assert len(typed) == 1 and typed[0][1]["target"] == {"element_id": "e2"}
    assert row["status"] == RP.DONE and row["steps_done"] == 5
    # The tab the run opened is closed after its picture.
    assert [p.url for p in host.pages()] == ["about:blank"]


def test_a_renamed_button_stops_at_that_step_and_says_which(jarvis):
    pages = default_pages()
    pages[ORDERS] = ("Orders", "Your weekly report.", [button("e1", "Export all")])
    host = setup(jarvis, pages=pages)
    status, words, row = fire(jarvis)
    assert status == RP.FAILED
    assert "Step 2 did not match" in words and "Export" in words
    assert row["step"] == 2
    assert ops(host, "click") == []


def test_two_elements_with_the_recorded_name_stop_the_run(jarvis):
    pages = default_pages()
    pages[ORDERS] = ("Orders", "Your weekly report.", [button("e1", "Export"), button("e5", "Export")])
    host = setup(jarvis, pages=pages)
    status, words, row = fire(jarvis)
    assert status == RP.FAILED and words.startswith("Step 2 did not match: more than one button")
    assert ops(host, "click") == []


def test_a_pay_button_parks_the_run_and_nothing_is_clicked(jarvis):
    steps = default_steps()[:1] + [{"kind": "click", "target": target("button", "Pay now")}]
    pages = {ORDERS: ("Orders", "Your weekly report.", [button("e9", "Pay now")])}
    host = setup(jarvis, steps=steps, pages=pages)
    status, words, row = fire(jarvis)
    assert status == RP.NEEDS_YOU, words
    assert words.startswith("Needs you: step 2") and "Nothing was done to the page" in words
    assert ops(host, "click") == []


def test_a_password_field_is_never_typed_into(jarvis):
    steps = default_steps()[:1] + [
        {"kind": "type", "target": target("textbox", "Name", tag="input"), "placeholder": "n", "fixed": "Ada"},
    ]
    pages = {ORDERS: ("Orders", "Hi.", [textbox("e7", "Name", field_type="password")])}
    host = setup(jarvis, steps=steps, pages=pages)
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU and "Nothing was typed" in words
    assert ops(host, "type_text") == []


def test_a_sign_in_page_where_a_recorded_page_should_be_needs_you(jarvis):
    pages = default_pages()
    pages[ORDERS] = ("Sign in", "Sign in to continue.", [
        textbox("e8", "Email"), textbox("e9", "Password", field_type="password"), button("e10", "Sign in"),
    ])
    host = setup(jarvis, pages=pages)
    status, words, row = fire(jarvis)
    assert status == RP.NEEDS_YOU
    assert words == "Needs you: sign in to reports.example"
    # It never types a password and never presses Sign in.
    assert ops(host, "type_text") == [] and ops(host, "click") == []


def test_a_denied_browser_click_refuses_the_whole_replay_through_the_registry(jarvis):
    host = setup(jarvis)
    jarvis.config.permissions["browser_click"] = "deny"
    jarvis.permissions._base["browser_click"] = "deny"
    status, words, row = fire(jarvis)
    assert status == RP.FAILED
    assert words.startswith("Clicking in the browser is set to Deny") and "browser_" not in words
    assert host.calls == [] and host.started == 0


def test_a_step_that_raises_is_a_failed_step_and_the_run_writes_its_result(jarvis, monkeypatch):
    host = setup(jarvis)
    real = host.page_call

    async def boom(page, op, params):
        if op == "type_text":
            raise RuntimeError("the page went away")
        return await real(page, op, params)

    monkeypatch.setattr(host, "page_call", boom)
    status, words, row = fire(jarvis)
    assert status == RP.FAILED and words.startswith("Step 4 could not be done")
    runs = RP.last_runs(jarvis.engine, ["weekly-export"])
    assert runs["weekly-export"]["status"] == RP.FAILED and runs["weekly-export"]["step"] == 4


ELSEWHERE = "https://elsewhere.example/report"


def _two_sites(jarvis, *, last_step: bool = False, unattended: bool = False):
    """A click that leads to a site the recording never opens, then an
    element step there (or, ``last_step``, the checks)."""
    steps = default_steps()[:2]
    if not last_step:
        steps.append({"kind": "click", "target": target("button", "Open report")})
    pages = default_pages()
    pages[ELSEWHERE] = ("Report", "Saved", [button("e7", "Open report"), button("e4", "Download")])
    host = setup(jarvis, steps=steps, pages=pages)
    host.click_goes = {"e1": ELSEWHERE}
    # The other site may be acted on in the Jarvis browser, even with its own
    # nobody-there yes: this recording never named it, so it is not used.
    jarvis.jarvis_browser.sites.set_access("elsewhere.example", "act")
    jarvis.jarvis_browser.sites.set_unattended("elsewhere.example", unattended)
    return host


@pytest.mark.parametrize("unattended", [False, True])
def test_a_click_that_leads_to_another_site_acts_on_nothing_there(jarvis, unattended):
    host = _two_sites(jarvis, unattended=unattended)
    status, words, row = fire(jarvis)
    assert status == RP.FAILED, words
    assert words.startswith("Step 3 was on elsewhere.example, a site this task was not allowed to use")
    assert [c[1]["target"] for c in ops(host, "click")] == [{"element_id": "e1"}]
    assert row["step"] == 3


def test_the_checks_are_not_read_on_a_site_the_task_may_not_use(jarvis):
    host = _two_sites(jarvis, last_step=True)
    status, words, row = fire(jarvis)
    assert status == RP.FAILED, words
    assert "checks were not read" in words and row["checks"] == []
    assert [c[1]["target"] for c in ops(host, "click")] == [{"element_id": "e1"}]


def test_a_click_that_leads_to_iron_jarvis_own_page_stops_there(jarvis):
    own = "http://127.0.0.1:8788/settings"
    steps = default_steps()[:2] + [{"kind": "click", "target": target("button", "Save")}]
    pages = default_pages()
    pages[own] = ("Settings", "", [button("e3", "Save")])
    host = setup(jarvis, steps=steps, pages=pages)
    host.click_goes = {"e1": own}
    status, words, row = fire(jarvis)
    # The page read itself refuses Iron Jarvis's own page (07-a, B10).
    assert status == RP.FAILED and words.startswith("Step 3 could not be done: That page is Iron Jarvis's own app")
    assert [c[1]["target"] for c in ops(host, "click")] == [{"element_id": "e1"}]


def test_a_recorded_password_step_parks_in_its_own_words(jarvis):
    steps = default_steps()[:1] + [
        {"kind": "type", "target": target("textbox", "Code", tag="input"), "placeholder": "code", "sensitive": True},
    ]
    pages = {ORDERS: ("Orders", "Hi.", [textbox("e7", "Code")])}
    host = setup(jarvis, steps=steps, pages=pages)
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU
    assert words == (
        "Needs you: step 2 is a password, payment or file field, which only you fill in. Nothing was typed."
    )
    assert ops(host, "type_text") == []
