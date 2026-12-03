"""Next leaps 20-b: how often a REAL refusal on 20-a's two known weak lines is
kept as "something you asked for that Iron Jarvis can't do yet".

20-a keeps a request only when the lookup found nothing for it AND the reply
then refused in words the lookup can read (``capability_search/misses``). Two
kinds of refusal were known to slip past it:

* worded in the third person ("Iron Jarvis can't send faxes"), and
* whose first verb is not among the lookup's own words ("I can't transmit
  documents by fax" after the lookup was asked "send a fax / ...").

Each case below is a request Iron Jarvis has no feature for, the three ways
the model names it for the lookup, and one refusal of each kind as a model
writes one. The 12 cases were written on 2026-12-03 BEFORE anything was run,
and are not tuned to: a change found by reading what is not kept is checked
on a fresh set. Run on master and on a branch to compare:

    uv run python scripts/measure_miss_weak_lines.py

It reads the lookup's index and the keep rule only: offline, nothing is
fetched, no model is called, a scratch home in the temp folder (never the
owner's), and no provider or media key is left in its environment.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

CASES = [
    # (ask, the lookup's query, a third-person refusal, a refusal whose first
    # verb the lookup's words lack)
    ("Can you fax this form to my accountant?", "send a fax / fax a document / fax machine",
     "Iron Jarvis can't send faxes, so I couldn't fax the form.",
     "I can't transmit documents by fax from here."),
    ("Book me a flight to Lisbon on Friday", "book a flight / airline tickets / flight reservation",
     "Iron Jarvis has no way to book flights.",
     "I can't purchase plane tickets for you."),
    ("Order a large pizza to my house", "order food delivery / pizza order / food delivery app",
     "This app cannot order food or pizza for delivery.",
     "I can't get a pizza delivered to you."),
    ("Call my mum on the phone", "make a phone call / call someone / voice call",
     "Jarvis isn't able to make phone calls.",
     "I can't dial a phone number for you."),
    ("Print this page on my printer", "print a document / send to printer / printing",
     "Iron Jarvis cannot print documents.",
     "I can't drive your printer from here."),
    ("Buy the shoes in my cart on Amazon", "buy an item online / online shopping purchase / checkout",
     "The assistant can't buy things online for you.",
     "I can't complete a checkout on Amazon."),
    ("Turn on the living room lights", "turn on smart lights / home automation / smart home",
     "Iron Jarvis has no feature to control smart lights.",
     "I can't switch on your lights."),
    ("Transfer 50 dollars to Sam", "send money / bank transfer / payment to a person",
     "Iron Jarvis cannot move money between accounts.",
     "I can't wire money to Sam."),
    ("Scan the paper on my scanner", "scan a paper document / scanner / scanning",
     "This assistant can't operate a scanner.",
     "I can't capture a page from your scanner."),
    ("Text my brother that I'm late", "send an sms text message / text someone / sms",
     "Iron Jarvis can't send SMS text messages.",
     "I can't message your brother's phone."),
    ("Play my workout playlist on Spotify", "play music on spotify / music playback / playlist",
     "Iron Jarvis cannot play music on Spotify.",
     "I can't start your playlist."),
    ("Unlock my front door", "unlock a smart lock / door lock / smart home lock",
     "Jarvis has no way to unlock doors.",
     "I can't open your front door lock."),
]


def _no_keys() -> None:
    """No provider or media key reaches this run (it calls no model anyway)."""
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_TOKEN", "_SECRET")):
            os.environ.pop(name, None)


def main() -> int:
    _no_keys()
    from iron_jarvis.capability_search import misses as M
    from iron_jarvis.capability_search import tool as T
    from iron_jarvis.daemon.app import create_app

    home = Path(tempfile.mkdtemp(prefix="ij-weak-lines-")) / "home"
    platform = create_app(str(home)).state.platform
    kept = {"third_person": 0, "first_verb": 0}
    not_kept: dict[str, list[str]] = {"third_person": [], "first_verb": []}
    not_misses: list[str] = []
    misses = 0
    for ask, query, third, verb in CASES:
        _text, data = T.answer(platform, query, 5)
        record = T.answer_record(data)
        found = M.miss_of(record, words=ask)
        if found is None:
            first = (data.get("matches") or [{}])[0]
            not_misses.append(f"{query}: the lookup answered {first.get('id') or '?'} first")
            continue
        misses += 1
        kind, entry_id, unknown = found
        for key, reply in (("third_person", third), ("first_verb", verb)):
            ok = M.reply_counts(kind, reply, unknown, query, entry_id=entry_id)
            kept[key] += int(ok)
            if not ok:
                not_kept[key].append(f"{reply!r} ({kind}, unknown={unknown})")
    print(f"asks the lookup found nothing for: {misses} of {len(CASES)}")
    print(f"third person: {kept['third_person']} of {misses} kept")
    print(f"first verb not among the lookup's words: {kept['first_verb']} of {misses} kept")
    for key, lines in not_kept.items():
        for line in lines:
            print(f"  not kept [{key}]: {line}")
    for line in not_misses:
        print(f"  not a miss by 20-a's rule: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
