"""H-31 part A: the note for the makers (a fix release for the H-28
validator's findings of 2026-12-14, their probes
``_state/validate/V1/H28``).

A1. A label and its sign followed by ANY run of spaces, tabs and line breaks
    before the value ("PIN:" and ten spaces, "passcode:" then a new line and
    spaces, "my PIN is" and ten spaces) hides the value: the rules read 8
    spaces at most, so the value reached the copied note and, through Build
    it tonight, the night task's prompt. A label followed by something the
    rules cannot read leaves the ask unjudged (fail closed).

Real app factory, real routes. Every value is built from pieces at run time:
no literal here is shaped like a credential.
"""

from __future__ import annotations

import pytest

from iron_jarvis.capability_search import misses as M
from iron_jarvis.detections import redact as R
from iron_jarvis.improve import self_fix as SF
from tests.test_next_leaps_20c_note import (  # noqa: F401 — fixtures
    FAX_ASKS,
    FAX_QUERIES,
    _clean,
    _copy,
    _fixes,
    _last_row,
    _noted,
    _ready,
    _tasks,
    desk,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

#: A plain password-like value with no shape the mask knows (the probe's).
VAL = "zq" + "8841" + "plum"
#: A PIN of digits only (the probe's).
PIN = "44" + "179"


def _kept(engine, words: str, query: str, *, seen=()) -> str:
    """Two clean fax asks noted, then ONE more ask kept through the real
    ``keep`` with the owner's *words* and the lookup's *query*."""
    gid = _noted(engine, FAX_ASKS[:2], FAX_QUERIES[:2])
    assert M.keep(engine, seen=seen, words=words, query=query, kind="unknown", unknown=["fax"]) == gid
    return gid


def _note(client, gid: str) -> str:
    got = _copy(client, gid)
    assert got.status_code == 200, got.text
    return got.json()["text"]


# --------------------------------------------------------------------------- #
# A1. any run of spaces, tabs and line breaks between a label and its value
# --------------------------------------------------------------------------- #
#: ``(lead, value, after)``: the validator's five shapes, then the same with
#: tabs, many line breaks, spaces of other kinds and a run far longer.
WIDE_GAPS = [
    ("PIN:" + " " * 10, PIN, ""),
    ("Passcode:" + " " * 10, VAL, ""),
    ("API key:" + " " * 12, VAL, ""),
    ("passcode:\n" + " " * 10, VAL, ""),
    ("my PIN is" + " " * 10, PIN, " for the gate"),
    ("PIN:" + "\t" * 12, PIN, ""),
    ("PIN =" + " " * 40, PIN, " please"),
    ("password:" + "\n" * 6, VAL, ""),
    ("the password for the portal is" + " " * 12, VAL, ""),
    ("my password is\n\n\n\n\n\n" + " " * 9, VAL, ""),
    ("set the PIN to" + " " * 15, PIN, " for the gate"),
    ("PIN:" + " " * 11, PIN, ""),
    ("PIN:" + "　" * 10, PIN, ""),
    ("PIN:" + " ​" * 9, PIN, ""),
    ("passcode\n" + " " * 30, VAL, ""),
    ("PIN:" + " " * 3000, PIN, ""),
    ("PIN:\r\n" + " \t" * 20, PIN, " for the gate"),
]


#: Short names for the shapes above (a run of 3,000 spaces is no test id).
GAP_IDS = [f"gap{k:02d}" for k in range(len(WIDE_GAPS))]


@pytest.mark.parametrize("lead,value,after", WIDE_GAPS, ids=GAP_IDS)
def test_a_value_after_any_run_of_spaces_or_line_breaks_is_hidden(lead, value, after):
    """The rules themselves: the value is hidden (never left as it is with
    the label judged)."""
    text = "fax the lease to the county.\n" + lead + value + after
    out, unjudged = R.said_secrets(text)
    assert value not in out, (lead, out)
    assert R.MASK in out, (lead, out)
    assert unjudged is False, (lead, out)


@pytest.mark.parametrize("lead,value,after", WIDE_GAPS[:11], ids=GAP_IDS[:11])
def test_a_value_after_a_wide_gap_never_reaches_the_note(desk, lead, value, after):
    """The validator's P1: the lookup repeated the value as a way of its own
    ("44179 gate"); ``keep`` hides it in the query and the words before they
    are kept, and the note never holds it."""
    app, client = desk
    engine = app.state.platform.engine
    words = "fax the lease to the county.\n" + lead + value + after
    gid = _kept(engine, words, f"send a fax / {value} gate / fax machine")
    row = _last_row(engine, gid)
    assert value not in row.query and value not in row.words, (lead, row.query, row.words)
    assert row.query == "send a fax / *** gate / fax machine", (lead, row.query)
    text = _note(client, gid)
    assert value not in text, (lead, text)


def test_a_value_after_a_wide_gap_never_reaches_build_it_tonight(desk, tmp_path):
    """The validator's probe (c): Build it tonight put the value in the
    night task's prompt to the coding tool. Through ``build_from_note``
    itself: the prompt, the fix's title and the commit subject."""
    app, _client = desk
    engine = app.state.platform.engine
    _ready(app, tmp_path)
    gid = _kept(engine, "fax the lease to the county.\nPIN:" + " " * 10 + PIN,
                f"send a fax / {PIN} gate / fax machine")
    got = SF.build_from_note(engine, app.state.platform.config, gid)
    assert got["status"] == SF.FIX_QUEUED, got
    (task,) = _tasks(engine)
    (fix,) = _fixes(engine)
    assert "*** gate" in task.words, task.words
    assert PIN not in task.words, task.words
    assert PIN not in fix.title and PIN not in fix.report_md, (fix.title, fix.report_md)
    assert PIN not in SF.commit_words({"source": task.source, "words": task.words})


@pytest.mark.parametrize("lead", [
    "PIN: )", "PIN:" + " " * 10 + ")", "my PIN is ;", "the api key: ,", "passcode = ]", "set the PIN to )",
])
def test_a_label_followed_by_what_the_rules_cannot_read_fails_closed(desk, lead):
    """Fail closed: a label and its sign followed by a sign no value starts
    with is not judged, so the ask is not vouched for and none of its ways
    reaches the note."""
    app, client = desk
    engine = app.state.platform.engine
    _out, unjudged = R.said_secrets("fax it " + lead + PIN + " for the gate")
    assert unjudged is True, lead
    gid = _kept(engine, "fax it " + lead + PIN + " for the gate", f"send a fax / {PIN} gate / fax machine")
    assert _last_row(engine, gid).secrets_checked is False
    text = _note(client, gid)
    assert PIN not in text, (lead, text)


@pytest.mark.parametrize("text", [
    "fax it, my PIN:", "fax it, PIN:   ", "fax the key:\n\n", "the password is", "PIN = \n\n",
])
def test_a_label_with_nothing_after_it_hides_nothing_and_only_a_password_label_is_unjudged(text):
    """The guard for the test above: a label and its sign at the end of the
    text hide nothing; only "the password is" and nothing after it stays
    unjudged, as before."""
    out, unjudged = R.said_secrets(text)
    assert R.MASK not in out, text
    assert unjudged is (text == "the password is"), text
