"""Problem reports, Phase 2a: "Copy as a fix request" names each failed call
by its cause, and says how many it could not classify.

* a traceback from Iron Jarvis's own code -> "A fault in Iron Jarvis's own code";
* "is not supported" -> "Something a tool does not support yet";
* anything the classifier cannot place stays "A tool call that failed", and
  the header counts it: "Could not classify: N failed calls", so the owner
  sees a gap in the classifier in the report they already use.
"""

from __future__ import annotations

from datetime import timedelta

from iron_jarvis.core.db import session_scope

from tests.test_fix_request_v14230 import HELPER, T0, _call, _engine, _helper_session, _report, _thread

FAULT = (
    "Traceback (most recent call last):\n"
    '  File "C:/app/iron_jarvis/tools/web.py", line 12, in run\n'
    "KeyError: 'url'"
)


def _seed(engine, rows):
    m = lambda n: T0 + timedelta(minutes=n)  # noqa: E731
    with session_scope(engine) as db:
        _thread(db)
        _helper_session(db)
        for i, (tool, output) in enumerate(rows):
            _call(db, iid=f"c{i}", sid=HELPER, tool=tool, ok=False, at=m(2 + i), args={}, output=output)
        db.commit()


def test_each_failed_call_is_named_by_its_cause(tmp_path):
    engine = _engine(tmp_path)
    _seed(engine, [
        ("web_fetch", FAULT),
        ("excel_live_edit", "function XLOOKUP is not supported by the checker"),
        ("calculate", "the numbers did not add up in an odd way"),
    ])
    text = _report(engine)["text"]
    assert "A fault in Iron Jarvis's own code: web_fetch" in text
    assert "Something a tool does not support yet: excel_live_edit" in text
    assert "A tool call that failed: calculate" in text
    assert "A tool call that failed: web_fetch" not in text
    assert "A tool call that failed: excel_live_edit" not in text
    assert '- Could not classify: 1 failed call (listed as "A tool call that failed"' in text


def test_no_could_not_classify_line_when_every_call_was_placed(tmp_path):
    engine = _engine(tmp_path)
    _seed(engine, [("web_fetch", FAULT)])
    text = _report(engine)["text"]
    assert "A fault in Iron Jarvis's own code: web_fetch" in text
    assert "Could not classify" not in text
