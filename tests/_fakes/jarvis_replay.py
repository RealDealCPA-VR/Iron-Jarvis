"""A recorded task and its schedule for the 07-b tests (next leaps 07-b).

Only the page host is a stand-in (``jarvis_page_host.FakePageHost``, for
Edge): the recording is saved by ``browser/recording.save_recording``, the
schedule by the real scheduler, the consent by ``browser/replay.
allow_schedule``, and a run goes through the real registry, permission
engine, standing OKs and risk door.
"""

from __future__ import annotations

import asyncio
from typing import Any

from .jarvis_page_host import FakePageHost, button, install, textbox

ORDERS = "https://reports.example/weekly"
EXPORT = "https://reports.example/weekly/export"
NAME = "Export my weekly report"
SCHEDULE = "weekly-export"


def target(role: str, name: str, **kw: Any) -> dict[str, Any]:
    return {"role": role, "name": name, "text": "", "tag": kw.get("tag", "button"),
            "input_type": kw.get("input_type", ""), "css": "", "unique_name": True}


def default_steps() -> list[dict[str, Any]]:
    return [
        {"kind": "navigate", "url": ORDERS},
        {"kind": "click", "target": target("button", "Export")},
        {"kind": "arrive", "url": EXPORT},
        {"kind": "type", "target": target("textbox", "Note", tag="input"), "placeholder": "note", "fixed": "weekly"},
        {"kind": "click", "target": target("button", "Save")},
    ]


def default_proof() -> list[dict[str, Any]]:
    return [
        {"kind": "text_present", "value": "Saved"},
        {"kind": "element_present", "value": "Download", "role": "button"},
    ]


def default_pages() -> dict[str, tuple[str, str, list[dict[str, Any]]]]:
    return {
        ORDERS: ("Orders", "Your weekly report.", [button("e1", "Export")]),
        EXPORT: ("Export", "Export your report. Saved", [
            textbox("e2", "Note"), button("e3", "Save"), button("e4", "Download"),
        ]),
    }


async def _no_pause(_s: float) -> None:
    return None


def setup(platform: Any, *, steps=None, proof=None, pages=None, name: str = NAME,
          schedule: str = SCHEDULE, allow: bool = True) -> FakePageHost:
    """The Jarvis browser on a fake Edge, a saved recording, its schedule,
    and (``allow``) the person's yes naming every site."""
    from iron_jarvis.browser import recording as R
    from iron_jarvis.browser import replay as RP

    runtime = platform.jarvis_browser
    host = FakePageHost(pages if pages is not None else default_pages())
    host.click_goes = {"e1": EXPORT}
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    R.save_recording(platform, {
        "name": name,
        "steps": steps if steps is not None else default_steps(),
        "proof": proof if proof is not None else default_proof(),
    })
    tool = platform.registry.get(RP.REPLAY_TOOL)
    tool._pause = _no_pause
    platform.scheduler.add_task(
        schedule, "0 7 * * 1", kind="task",
        payload={"task": f"Run “{name}” in the Jarvis browser", "browser": "jarvis", "replay": name},
    )
    if allow:
        rec = R.load_recording(platform, name)
        RP.allow_schedule(platform, schedule, rec.hosts)
    return host


def fire(platform: Any, schedule: str = SCHEDULE) -> tuple[str, str, dict[str, Any]]:
    """One run of the schedule's recorded task (``replay.fire``)."""
    from iron_jarvis.browser import replay as RP

    task = platform.scheduler.get(schedule)
    return asyncio.run(RP.fire(platform, schedule, task.decoded_payload()))


def fire_schedule(platform: Any, schedule: str = SCHEDULE) -> Any:
    """One fire through the platform's schedule door (``_run_scheduled``):
    the row, the notice and the bell, as a scheduled time would."""
    task = platform.scheduler.get(schedule)
    asyncio.run(platform.scheduler.run_callback(task))
    return platform.scheduler.get(schedule)


def ops(host: FakePageHost, op: str) -> list[Any]:
    return [c for c in host.calls if c[0] == op]
