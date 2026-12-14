"""Seed a scratch home for ``e2e/desktop-task-fit.spec.ts`` (next leaps 35-c).

What a person has after doing a task in a program's window in a chat and
saving it, written through the daemon's OWN code into the scratch home the
spec's daemon serves (never a real program, never a real window):

* one program Jarvis may read and act in (``DesktopPrograms.answer`` +
  ``switch``, as the person's own answers write them), at a made-up path;
* a saved task, "Weekly note", noted step by step and written by
  ``recording.save_task`` (a typing step with the text it types every time,
  then a menu item);
* one earlier run of its schedule that stopped "Needs you" at its typing
  step (the box held other text), with long words and a picture name
  (``desktop/replay.DesktopReplayRun``), so the row shows its longest parts.

The schedule itself is added by the spec through the daemon's own route.
Nothing here starts a child, reads a window or touches anything outside the
home it is given.

Usage: ``python e2e/desktop-task-seed.py <home>`` (the daemon's state home:
``<root>/.ironjarvis``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

PROGRAM = {
    "id": "201",
    "path": "C:\\Programs\\Notepad\\notepad.exe",
    "title": "Weekly notes - Notepad",
    "product": "Notepad",
    "publisher": "Example Software",
    "pid": 5151,
}
TASK = "Weekly note"
SCHEDULE = "weekly-note"
ALWAYS = "Weekly note for the team, with the dates of the week ahead and who is away"


def main() -> None:
    home = Path(sys.argv[1]).resolve()
    from iron_jarvis.core.db import make_engine
    from iron_jarvis.desktop import recording, replay
    from iron_jarvis.desktop.programs import DesktopPrograms

    engine = make_engine(home / "ironjarvis.db")
    programs = DesktopPrograms(engine)
    if programs.get(PROGRAM["path"]) is None:
        programs.answer(
            PROGRAM["path"], name=PROGRAM["product"], publisher=PROGRAM["publisher"], access="read", expect=None,
        )
    programs.switch(PROGRAM["path"], "act", answers_act=True)

    ctx = SimpleNamespace(thread_id="e2e-35c", turn_id="e2e-35c-turn", workspace=str(home / "work"))
    recording.note(
        ctx, PROGRAM, {"depth": 1, "role": "document", "name": "Text editor", "aid": "15"}, "set_value",
    )
    recording.note(ctx, PROGRAM, {"depth": 1, "role": "menu item", "name": "Word wrap", "aid": "wrap"}, "press")
    saved = recording.save_task(
        home, recording.chat_key(ctx), ctx, name=TASK,
        checks=[{"kind": "text_present", "value": "note for the team"},
                {"kind": "title_contains", "value": "Notepad"}],
        always_type={"1": ALWAYS},
        replace=True,
    )

    replay.DesktopReplayRun.__table__.create(engine, checkfirst=True)  # type: ignore[attr-defined]
    said = recording.step_words(saved.steps[0], with_text=True)
    words = replay.after_done(
        replay.BOX_HOLDS.format(n=1, said=said), n=1, done=0, total=2, name=PROGRAM["product"],
    )
    from sqlmodel import Session

    with Session(engine) as db:
        if db.get(replay.DesktopReplayRun, "e2e-35c-run") is None:
            db.add(replay.DesktopReplayRun(
                id="e2e-35c-run", schedule=SCHEDULE, task=TASK, steps_hash="e2e", status="needs_you",
                words=words, step=1, steps_done=0, checks_json="[]",
                picture_path=str(home / "artifacts" / "desktop-task-e2e.png"),
                picture_name="desktop-task-e2e.png",
            ))
            db.commit()
    engine.dispose()
    print(json.dumps({"task": saved.name, "path": str(saved.path), "words": words}, ensure_ascii=False))


if __name__ == "__main__":
    main()
