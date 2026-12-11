"""Next leaps 07-c: record a task in the Jarvis browser itself.

The add-on's recorder (``content/recorder.ts``) runs in the Jarvis browser's
page reader (``content/managed.ts``) and sends each step to Iron Jarvis as it
happens; ``ManagedBackend`` keeps the list (``browser/jarvis_recorder``) and
Stop hands it back for review; it is saved through the same door as a
recording made in the sidebar (``POST /browser/recordings``).

Driven through the REAL ``ManagedBackend`` on its own thread and the real
routes; only Edge (``FakePageHost``) is a double, the person's steps arriving
the way the page reader sends them (the binding, or ``record_take``).

* Start opens a window the person sees; nothing else is done in it until Stop
  (every command refused in words, the sign-in window too), and the idle close
  never closes it.
* The steps come back in order with the pages the window moved to: a page
  typed into the address bar is "navigate", a page a click led to is "arrive".
* A step with no binding to go to is taken on the next look.
* A step is kept only in a step's shape (untrusted page input); junk is
  dropped, and no typed text exists to keep.
* A window the person closed ends the recording; Stop still hands back what
  was kept, and the next task starts a browser of its own.
* Refused while the Jarvis browser is off, and in Local only work.
* The steps save as a recorded task through ``POST /browser/recordings``.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.browser import jarvis_recorder as JR
from iron_jarvis.browser import protocol as P
from iron_jarvis.browser.errors import BrowserError
from iron_jarvis.browser.managed_backend import LOCAL_ONLY, RECORDING_OPEN, WINDOW_OPEN
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers import egress

from ._fakes.jarvis_page_host import FakePageHost, button, install, textbox

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

START = "https://reports.example/start"
REPORT = "https://reports.example/weekly"
DONE = "https://reports.example/weekly/done"

SITES = {
    START: ("Reports", "Pick a report.", [button("e1", "Weekly report")]),
    REPORT: ("Weekly", "The weekly report.", [textbox("t1", "Week"), button("e2", "Export")]),
    DONE: ("Exported", "Your report is ready.", []),
}


def _click(name: str) -> dict:
    return {"kind": "click", "target": {"role": "button", "name": name, "tag": "button", "css": "", "text": "",
                                        "input_type": "", "unique_name": True}}


def _type(name: str) -> dict:
    return {"kind": "type", "target": {"role": "textbox", "name": name, "tag": "input", "css": "", "text": "",
                                       "input_type": "text", "unique_name": True}}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def desk(tmp_path):
    client = TestClient(create_app(str(tmp_path / "home")))
    platform = client.app.state.platform
    backend = platform.jarvis_browser.backend
    host = FakePageHost(SITES)
    install(backend, host)
    clock = Clock()
    backend._clock = clock

    async def _never(_s):
        await asyncio.Event().wait()

    # The pump's own loop waits for ever: each test takes its looks itself.
    backend.record_wait = _never
    platform.config.jarvis_browser_access = "interactive"
    yield client, platform, backend, host, clock
    backend.shutdown()


def _pump(backend) -> None:
    asyncio.run(backend._thread.run(backend.pump_recording()))


def test_start_opens_a_window_the_person_sees_and_nothing_else_runs_in_it(desk):
    """MUTATION (red): drop the recording look in ``refusal_now`` -> the
    navigate runs in the person's window."""
    client, _platform, backend, host, _clock = desk
    res = client.post("/browser/jarvis/record/start")
    assert res.status_code == 200 and res.json() == {"recording": True, "already": False}, res.text
    assert host.visible is True and host.started == 1
    assert client.post("/browser/jarvis/record/start").json() == {"recording": True, "already": True}
    state = client.get("/browser/jarvis").json()
    assert state["recording"] is True and state["recorded_steps"] == 0
    # The tools read this before any card or site question.
    assert backend.refusal_now() == RECORDING_OPEN
    assert backend.refusal_now(P.METHOD_CLICK, {}) == RECORDING_OPEN
    with pytest.raises(BrowserError) as err:
        asyncio.run(backend.command(P.METHOD_NAVIGATE, {"url": START}))
    assert err.value.message == RECORDING_OPEN
    assert "goto" not in [c[0] for c in host.calls]
    with pytest.raises(BrowserError) as err:
        asyncio.run(backend.open_window())
    assert err.value.message == RECORDING_OPEN
    # The idle close never closes the window under the person.
    backend._clock.now += backend.idle_s + 10
    assert backend.close_if_idle() is False


def test_a_command_is_refused_under_the_lock_too(desk):
    """The look in ``command`` comes before the browser's lock; the same look
    is taken again under it. MUTATION (red): drop the recording look in
    ``_command`` -> the navigate runs."""
    client, _platform, backend, host, _clock = desk
    assert client.post("/browser/jarvis/record/start").status_code == 200
    with pytest.raises(BrowserError) as err:
        asyncio.run(backend._thread.run(backend._command(P.METHOD_NAVIGATE, {"url": START}, 5.0)))
    assert err.value.message == RECORDING_OPEN
    assert "goto" not in [c[0] for c in host.calls]


def test_the_steps_come_back_in_order_with_the_pages(desk):
    """MUTATION (red): treat every page as "navigate" in
    ``JarvisRecording.add_page`` -> the click's result is a step to open."""
    client, _platform, backend, host, clock = desk
    assert client.post("/browser/jarvis/record/start").status_code == 200
    host.person_goes(START)          # the person types the address
    _pump(backend)
    clock.now += 2
    host.person(_click("Weekly report"))
    clock.now += 1
    host.person_goes(REPORT)         # the click's result
    _pump(backend)
    clock.now += 30
    host.person(_type("Week"), binding=False)   # no binding: taken on the next look
    _pump(backend)
    clock.now += 2
    host.person(_click("Export"))
    assert client.get("/browser/jarvis").json()["recorded_steps"] == 5
    res = client.post("/browser/jarvis/record/stop")
    assert res.status_code == 200, res.text
    out = res.json()
    kinds = [(s["kind"], s.get("url") or (s.get("target") or {}).get("name")) for s in out["steps"]]
    assert kinds == [
        ("navigate", START), ("click", "Weekly report"), ("arrive", REPORT), ("type", "Week"), ("click", "Export"),
    ], kinds
    assert out["ended"] == "" and out["dropped"] == 0
    # The window is closed, and the Jarvis browser is free again.
    assert host.closed >= 1 and backend.recording() is False
    assert [c for c in host.calls if c[0] == "record_stop"]


def test_a_step_is_kept_only_in_a_steps_shape(desk):
    """Page input is untrusted: an unknown kind and junk are dropped, a
    value a page put on a step is not kept, words are bounded."""
    client, _platform, backend, host, _clock = desk
    assert client.post("/browser/jarvis/record/start").status_code == 200
    host.person_goes(REPORT)
    _pump(backend)
    sink = host._record_sinks[id(host.pages()[0])]
    sink("not json")
    sink(json.dumps({"step": {"kind": "run_script", "target": {"name": "x"}}, "url": REPORT}))
    long_name = "n" * 900
    sink(json.dumps({"step": {"kind": "type", "value": "typed words", "text": "typed words",
                              "target": {"role": "textbox", "name": long_name, "value": "typed words"}},
                     "url": REPORT}))
    out = client.post("/browser/jarvis/record/stop").json()
    assert [s["kind"] for s in out["steps"]] == ["navigate", "type"]
    typed = out["steps"][1]
    assert "typed words" not in json.dumps(typed)
    assert len(typed["target"]["name"]) == 200


def test_a_window_the_person_closed_ends_the_recording(desk):
    """MUTATION (red): drop the closed-window end in ``pump_recording`` ->
    the Jarvis browser stays held by a recording nobody can stop."""
    client, _platform, backend, host, _clock = desk
    assert client.post("/browser/jarvis/record/start").status_code == 200
    host.person_goes(START)
    _pump(backend)
    host._alive = False              # the person closed the window
    _pump(backend)
    assert backend.recording() is False
    state = client.get("/browser/jarvis").json()
    assert state["recording"] is False and state["recording_ended"] == JR.ENDED_WINDOW
    out = client.post("/browser/jarvis/record/stop").json()
    assert out["ended"] == JR.ENDED_WINDOW and [s["kind"] for s in out["steps"]] == ["navigate"]
    # The next task starts a browser of its own, not the person's window.
    asyncio.run(backend.command(P.METHOD_NAVIGATE, {"url": START}))
    assert host.visible is False


def test_refused_while_off_while_signing_in_and_in_local_only_work(desk):
    client, platform, backend, host, _clock = desk
    platform.config.jarvis_browser_access = "off"
    res = client.post("/browser/jarvis/record/start")
    assert res.status_code == 409 and "The Jarvis browser is off" in res.json()["detail"]
    platform.config.jarvis_browser_access = "interactive"
    asyncio.run(backend.open_window())
    res = client.post("/browser/jarvis/record/start")
    assert res.status_code == 409 and res.json()["detail"] == WINDOW_OPEN
    asyncio.run(backend.close_window())
    token = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=True))
    try:
        with pytest.raises(BrowserError) as err:
            asyncio.run(backend.start_recording())
    finally:
        egress.LOCAL_ONLY.reset(token)
    assert err.value.message == LOCAL_ONLY
    assert host.started == 0


def test_the_steps_save_as_a_recorded_task(desk):
    """The review saves through the sidebar's door: a skill made by
    recording, with its check of what shows it worked."""
    client, platform, backend, host, clock = desk
    assert client.post("/browser/jarvis/record/start").status_code == 200
    host.person_goes(REPORT)
    _pump(backend)
    clock.now += 1
    host.person(_type("Week"))
    clock.now += 1
    host.person(_click("Export"))
    steps = client.post("/browser/jarvis/record/stop").json()["steps"]
    res = client.post("/browser/recordings", json={
        "name": "Export the weekly report", "steps": steps,
        "proof": [{"kind": "text_present", "value": "Your report is ready"}],
    })
    assert res.status_code == 200, res.text
    from iron_jarvis.browser.recording import load_recording

    rec = load_recording(platform, "Export the weekly report")
    assert [s["kind"] for s in rec.steps] == ["navigate", "type", "click"], rec.steps
    assert rec.proof == [{"kind": "text_present", "value": "Your report is ready"}]


def test_the_recording_list_keeps_its_cap():
    rec = JR.JarvisRecording(0.0)
    for i in range(P.RECORDING_MAX_STEPS + 3):
        rec.add_step(_click(f"b{i}"), float(i))
    out = rec.result()
    assert len(out["steps"]) == P.RECORDING_MAX_STEPS and out["dropped"] == 3
