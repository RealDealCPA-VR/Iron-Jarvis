"""H-23, item 4: a live Office change lands ONLY on the document its look
read, in PowerPoint and in Word, carded or not.

32-b's validator: two decks open with the same slides, the look read one,
the other came to the front before the change, and a one-shape change (no
card) landed in the one in front. The card's own target was worked out from
"whichever is in front" when the card was planned, so every call that showed
no card, or planned after the user switched, went to the wrong deck.

Now each look remembers, per conversation, the document it read (its full
place, and whether it was "the one in front"); a change names it to the child
(``looked``) and the child changes only that one: gone, or (a look of the one
in front) no longer in front, it refuses before anything is changed and the
reply leads "NOTHING WAS CHANGED". A change with no look in the chat asks for
one. Through the daemon's REAL tools talking to the child's REAL logic
(``office_worker.answer``) in this process, over the suite's stand-in deck and
document (``FakePres``, ``FakeDoc``): never real Office, never a child.

Also two breaks that stayed green in 32-b: the child is asked OFF the event
loop (``office_live.ask``), and a change tool's answer is fenced as outside
text (it quotes the document's words).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis import office_worker as W
from iron_jarvis.documents import office_live as O

from tests.test_leap32a_word_live import TEXT, FakeDoc
from tests.test_leap32b_slides_live import BODY_OLD, SET_BODY, FakePres, _App, _ctx

#: Places spelled for the computer the test runs on (C:\Work\... on Windows,
#: /Work/... on Linux).
WORK = Path(os.path.abspath(os.sep)) / "Work"
DECK, DECK_V2 = str(WORK / "Deck.pptx"), str(WORK / "Deck v2.pptx")
LETTER, LETTER_V2 = str(WORK / "Letter.docx"), str(WORK / "Letter v2.docx")
BODY_NOW = BODY_OLD.replace("\n", "\r")
P2_OLD = "We are writing about the schedule."
REWRITE_P2 = {"op": "replace_range", "start": 17, "end": 51, "expect": P2_OLD, "text": "The schedule moved."}


def _windows(monkeypatch):
    """The child's ``answer`` as it runs on Windows, with a stand-in for its
    COM bridge, so it reads the same on every computer the suite runs on."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(W, "_com", lambda: (SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None), None))


def _child(monkeypatch) -> "list[dict]":
    asked: list[dict] = []

    def child(request, timeout):
        asked.append(json.loads(json.dumps(request)))
        return json.loads(json.dumps(W.answer(json.loads(json.dumps(request)))))

    monkeypatch.setattr(O, "_ask_worker", child)
    return asked


def _decks(monkeypatch, order: list) -> "list[dict]":
    """PowerPoint with the decks in ``order``, front-most first, read afresh
    on every request (the user can bring another to the front between them)."""
    _windows(monkeypatch)
    monkeypatch.setattr(W, "_ppt", lambda: (_App(), list(order), []))
    return _child(monkeypatch)


class _Doc(FakeDoc):
    def __init__(self, full: str) -> None:
        super().__init__(TEXT, full)
        self.Name = full.replace("\\", "/").rsplit("/", 1)[-1]
        self.ActiveWindow = SimpleNamespace(Selection=SimpleNamespace(Start=17, End=51))


def _docs(monkeypatch, order: list) -> "list[dict]":
    _windows(monkeypatch)
    monkeypatch.setattr(W, "_docs", lambda: ([(d.Application, d) for d in order], [], True))
    return _child(monkeypatch)


async def _change(tool, args, ctx):
    """A change as the registry makes it: card check, undo record, change."""
    check = await tool.spend_check(args, ctx)
    await tool.capture_undo(args, ctx)
    return check, await tool.execute(args, ctx)


def _body_of(p) -> str:
    return p.shape(2, 2).chars.text


# --------------------------------------------------------------- PowerPoint --


async def test_a_one_shape_change_never_lands_on_the_deck_that_came_to_the_front(monkeypatch, tmp_path):
    """The validator's probe, now refused: the look read Deck, Deck v2 (the
    same slides) came to the front, a one-shape change (no card): NEITHER deck
    changes and the reply says why. Looked at again, the change lands on the
    deck the new look read. MUTATION (red): the child finds the deck as
    before (``_deck_of`` -> ``_find_deck``); the daemon plans for "the one in
    front" (``looked`` dropped from the request)."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    order = [mine, copy]
    asked = _decks(monkeypatch, order)
    ctx = _ctx(tmp_path)
    assert (await O.SlidesLiveLookTool().execute({"slide": 2}, ctx)).ok
    order.reverse()  # the user brings Deck v2 to the front before the change
    tool = O.SlidesLiveEditTool()
    check, res = await _change(tool, {"ops": [dict(SET_BODY)]}, ctx)
    assert check is None, "a one-shape change shows no card"
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD), res
    assert "'Deck.pptx', the deck the look read, is no longer the one in front in PowerPoint" in res.error, res.error
    assert "'Deck v2.pptx' is in front now" in res.error
    assert _body_of(mine) == _body_of(copy) == BODY_NOW, "neither deck changed"
    assert all(r["looked"] == {"path": DECK, "name": "Deck.pptx", "front": True}
               for r in asked if r["op"] in ("plan", "apply")), asked

    assert (await O.SlidesLiveLookTool().execute({"slide": 2}, ctx)).ok
    _check, res = await _change(tool, {"ops": [dict(SET_BODY)]}, ctx)
    assert res.ok, res.error
    assert _body_of(copy) != BODY_NOW and _body_of(mine) == BODY_NOW, "only the deck the second look read"


async def test_a_carded_removal_from_a_deck_no_longer_in_front_gets_no_card_and_removes_nothing(monkeypatch, tmp_path):
    """Carded or not: a removal (always carded) from the deck the look read,
    now behind another, shows no card (it would be refused however long the
    card waited) and removes nothing from either deck."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    order = [mine, copy]
    _decks(monkeypatch, order)
    ctx = _ctx(tmp_path)
    await O.SlidesLiveLookTool().execute({"slide": 3}, ctx)
    order.reverse()
    check, res = await _change(O.SlidesLiveEditTool(), {"ops": [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}]}, ctx)
    assert check is None and not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD), (check, res)
    assert mine.ids() == copy.ids() == [256, 257, 258] and not mine.copies and not copy.copies


async def test_the_card_names_the_deck_the_look_read_and_the_change_lands_there(monkeypatch, tmp_path):
    """A removal looked at while Deck was in front: the card names Deck, and
    the change, made while it is still in front, removes the slide from Deck
    only."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    _decks(monkeypatch, [mine, copy])
    ctx = _ctx(tmp_path)
    await O.SlidesLiveLookTool().execute({}, ctx)
    check, res = await _change(O.SlidesLiveEditTool(), {"ops": [{"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}]}, ctx)
    assert check.ask and check.words.startswith("In Deck.pptx, open in PowerPoint: this removes slide 3"), check
    assert res.ok, res.error
    assert mine.ids() == [256, 257] and copy.ids() == [256, 257, 258]


async def test_a_deck_moved_behind_while_the_card_waited_is_not_changed(monkeypatch, tmp_path):
    """The child checks again when it CHANGES, not only when it plans: the
    plan behind the card found Deck in front, the user brought Deck v2 to the
    front while the card waited, and the change (its plan reused) changes
    neither deck. MUTATION (red): the change's request without ``looked``
    (it then goes to Deck by its place though Deck is no longer in front)."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    order = [mine, copy]
    asked = _decks(monkeypatch, order)
    ctx = _ctx(tmp_path)
    await O.SlidesLiveLookTool().execute({"slide": 2}, ctx)
    tool = O.SlidesLiveEditTool()
    args = {"ops": [dict(SET_BODY)]}
    assert await tool.spend_check(args, ctx) is None
    order.reverse()  # while the card (here: the ordinary approval) waits
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert [r["op"] for r in asked] == ["look", "plan", "apply"], "the plan was reused; the change checked again"
    assert not res.ok and "no longer the one in front" in res.error, res
    assert _body_of(mine) == _body_of(copy) == BODY_NOW


async def test_a_closed_deck_is_never_replaced_by_the_one_open_now(monkeypatch, tmp_path):
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    order = [mine, copy]
    _decks(monkeypatch, order)
    ctx = _ctx(tmp_path)
    await O.SlidesLiveLookTool().execute({}, ctx)
    order.remove(mine)  # the user closed the deck the look read
    _check, res = await _change(O.SlidesLiveEditTool(), {"ops": [dict(SET_BODY)]}, ctx)
    assert not res.ok and "'Deck.pptx', the deck the look read, is no longer open in PowerPoint" in res.error, res
    assert _body_of(copy) == BODY_NOW


async def test_a_deck_the_look_named_is_changed_though_another_is_in_front(monkeypatch, tmp_path):
    """The look NAMED its deck (it did not read "the one in front"): the
    change lands on that deck, by its place, wherever it is in the order. A
    change naming a deck no look read asks for a look."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    _decks(monkeypatch, [copy, mine])
    ctx = _ctx(tmp_path)
    await O.SlidesLiveLookTool().execute({"presentation": "Deck.pptx"}, ctx)
    _check, res = await _change(O.SlidesLiveEditTool(), {"presentation": "Deck.pptx", "ops": [dict(SET_BODY)]}, ctx)
    assert res.ok, res.error
    assert _body_of(mine) != BODY_NOW and _body_of(copy) == BODY_NOW
    _check, res = await _change(O.SlidesLiveEditTool(), {"presentation": "Deck v2.pptx", "ops": [dict(SET_BODY)]}, ctx)
    assert not res.ok and "'Deck v2.pptx' is not a deck a look read in this chat" in res.error, res
    assert _body_of(copy) == BODY_NOW


async def test_a_change_with_no_look_in_the_chat_asks_nothing_of_powerpoint(monkeypatch, tmp_path):
    """MUTATION (red): fall back to "the one in front" when no look was
    made. A look in ANOTHER chat is not this chat's look."""
    mine = FakePres(DECK)
    asked = _decks(monkeypatch, [mine])
    other_chat = _ctx(tmp_path)
    other_chat.thread_id = "another chat"
    await O.SlidesLiveLookTool().execute({}, other_chat)
    asked.clear()
    check, res = await _change(O.SlidesLiveEditTool(), {"ops": [dict(SET_BODY)]}, _ctx(tmp_path))
    assert check is None and not res.ok and res.error == f"{O.SLIDES_UNCHANGED_LEAD} {O.NO_LOOK_WORDS['deck']}", res
    assert asked == [] and _body_of(mine) == BODY_NOW


# --------------------------------------------------------------------- Word --


async def test_a_word_change_never_lands_on_the_document_that_came_to_the_front(monkeypatch, tmp_path):
    """The same in Word: two letters with the same words, the look read
    Letter, Letter v2 came to the front: neither changes. Looked at again, the
    change lands on the one the new look read. MUTATION (red): the child finds
    the document as before (``_doc_of`` -> ``_find_doc``)."""
    mine, copy = _Doc(LETTER), _Doc(LETTER_V2)
    order = [mine, copy]
    asked = _docs(monkeypatch, order)
    ctx = _ctx(tmp_path)
    assert (await O.WordLiveLookTool().execute({}, ctx)).ok
    order.reverse()
    tool = O.WordLiveEditTool()
    check, res = await _change(tool, {"ops": [dict(REWRITE_P2)]}, ctx)
    assert check is None and not res.ok and res.error.startswith(O.UNCHANGED_LEAD), res
    assert "'Letter.docx', the document the look read, is no longer the one in front in Word" in res.error, res.error
    assert mine.text == copy.text == TEXT
    assert all(r["looked"]["path"] == LETTER for r in asked if r["op"] in ("plan", "apply"))

    await O.WordLiveLookTool().execute({}, ctx)
    _check, res = await _change(tool, {"ops": [dict(REWRITE_P2)]}, ctx)
    assert res.ok, res.error
    assert "The schedule moved." in copy.text and mine.text == TEXT


async def test_a_closed_word_document_is_never_replaced_and_no_look_asks_nothing(monkeypatch, tmp_path):
    mine, copy = _Doc(LETTER), _Doc(LETTER_V2)
    order = [mine, copy]
    asked = _docs(monkeypatch, order)
    check, res = await _change(O.WordLiveEditTool(), {"ops": [dict(REWRITE_P2)]}, _ctx(tmp_path))
    assert check is None and res.error == f"{O.UNCHANGED_LEAD} {O.NO_LOOK_WORDS['document']}" and asked == [], res
    await O.WordLiveLookTool().execute({}, _ctx(tmp_path))
    order.remove(mine)
    _check, res = await _change(O.WordLiveEditTool(), {"ops": [dict(REWRITE_P2)]}, _ctx(tmp_path))
    assert not res.ok and "'Letter.docx', the document the look read, is no longer open in Word" in res.error, res
    assert copy.text == TEXT


async def test_a_document_the_look_named_is_changed_though_another_is_in_front(monkeypatch, tmp_path):
    """Review 3 (the Handbook said bringing another document to the front
    stops every change): a look that NAMED its document read that one, not
    "the one in front", so a change naming none lands there wherever it sits;
    only closing it stops the change. MUTATION (red): ``note_look`` records
    ``front`` for a named look too."""
    mine, copy = _Doc(LETTER), _Doc(LETTER_V2)
    order = [mine, copy]
    _docs(monkeypatch, order)
    ctx = _ctx(tmp_path)
    assert (await O.WordLiveLookTool().execute({"document": "Letter.docx"}, ctx)).ok
    order.reverse()
    _check, res = await _change(O.WordLiveEditTool(), {"ops": [dict(REWRITE_P2)]}, ctx)
    assert res.ok, res.error
    assert "The schedule moved." in mine.text and copy.text == TEXT
    order.remove(mine)
    _check, res = await _change(O.WordLiveEditTool(), {"ops": [dict(REWRITE_P2)]}, ctx)
    assert not res.ok and "'Letter.docx', the document the look read, is no longer open in Word" in res.error, res
    assert copy.text == TEXT


async def test_a_word_document_moved_behind_while_the_card_waited_is_not_changed(monkeypatch, tmp_path):
    """MUTATION (red): Word's change request without ``looked``."""
    mine, copy = _Doc(LETTER), _Doc(LETTER_V2)
    order = [mine, copy]
    asked = _docs(monkeypatch, order)
    ctx = _ctx(tmp_path)
    await O.WordLiveLookTool().execute({}, ctx)
    tool = O.WordLiveEditTool()
    args = {"ops": [dict(REWRITE_P2)]}
    await tool.spend_check(args, ctx)
    order.reverse()
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert [r["op"] for r in asked] == ["look", "plan", "apply"]
    assert not res.ok and "no longer the one in front" in res.error and mine.text == copy.text == TEXT, res


async def test_a_change_is_refused_when_a_look_after_its_check_read_another_document(monkeypatch, tmp_path):
    """Review 2: the check was worked out for the document the last look had
    read (Letter); a look of ANOTHER document (Letter v2) ran after the check.
    The lanes check a round's cards before it runs and then run its calls in
    order, so that look is one the model placed right before the change in
    its own round. The change lands on NEITHER document and says why (it used
    to land on Letter, the older look's). MUTATION (red): ``_looked_as_checked``
    returns the check's document without comparing it with the one the looks
    name now."""
    mine, copy = _Doc(LETTER), _Doc(LETTER_V2)
    asked = _docs(monkeypatch, [mine, copy])
    ctx = _ctx(tmp_path)
    await O.WordLiveLookTool().execute({}, ctx)
    tool = O.WordLiveEditTool()
    args = {"ops": [dict(REWRITE_P2)]}
    await tool.spend_check(args, ctx)
    await O.WordLiveLookTool().execute({"document": "Letter v2.docx"}, ctx)
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert not res.ok and res.error.startswith(O.UNCHANGED_LEAD), res
    assert "checked for 'Letter.docx', and a look made after that read 'Letter v2.docx'" in res.error, res.error
    assert mine.text == copy.text == TEXT, "neither document changed"
    assert "apply" not in [r["op"] for r in asked]


async def test_a_name_a_look_after_the_check_made_shared_is_never_guessed(monkeypatch, tmp_path):
    """Review 2: the check found ONE looked 'Letter.docx'; a look made after
    it (in the change's round) read another 'Letter.docx' in another folder.
    The change naming 'Letter.docx' changes neither and asks for the full
    path, never lands on the one its check found. MUTATION (red): in
    ``_looked_as_checked``, a name the looks no longer resolve returns the
    check's document."""
    other = str(Path(os.path.abspath(os.sep)) / "Other" / "Letter.docx")
    mine, theirs = _Doc(LETTER), _Doc(other)
    _docs(monkeypatch, [mine, theirs])
    ctx = _ctx(tmp_path)
    await O.WordLiveLookTool().execute({"document": LETTER}, ctx)
    tool = O.WordLiveEditTool()
    args = {"document": "Letter.docx", "ops": [dict(REWRITE_P2)]}
    await tool.spend_check(args, ctx)
    await O.WordLiveLookTool().execute({"document": other}, ctx)
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert not res.ok and "More than one document a look read in this chat is called 'Letter.docx'" in res.error, res
    assert mine.text == theirs.text == TEXT


async def test_a_name_two_looked_documents_share_is_never_guessed(monkeypatch, tmp_path):
    """Two letters called Letter.docx in two folders, both looked at: a change
    naming "Letter.docx" changes neither and asks for the full path; naming
    the full path changes only that one."""
    other = str(Path(os.path.abspath(os.sep)) / "Other" / "Letter.docx")
    mine, theirs = _Doc(LETTER), _Doc(other)
    _docs(monkeypatch, [mine, theirs])
    ctx = _ctx(tmp_path)
    await O.WordLiveLookTool().execute({"document": other}, ctx)
    await O.WordLiveLookTool().execute({"document": LETTER}, ctx)
    _check, res = await _change(O.WordLiveEditTool(), {"document": "Letter.docx", "ops": [dict(REWRITE_P2)]}, ctx)
    assert not res.ok and "More than one document a look read in this chat is called 'Letter.docx'" in res.error, res
    assert mine.text == theirs.text == TEXT
    _check, res = await _change(O.WordLiveEditTool(), {"document": other, "ops": [dict(REWRITE_P2)]}, ctx)
    assert res.ok and "The schedule moved." in theirs.text and mine.text == TEXT, res


async def test_an_answer_for_another_document_than_the_look_read_is_refused(monkeypatch, tmp_path):
    """A belt beside the child's own check: a plan answered for another place
    than the look read is never followed by a change."""
    asked: list[str] = []
    look = {"ok": True, "word_open": True, "protected_view": [], "documents": [],
            "selection": {"document": "Letter.docx", "path": LETTER, "start": 17, "end": 51, "text": P2_OLD}}
    plan = {"ok": True, "document": "Letter v2.docx", "path": LETTER_V2, "paragraphs": 1, "steps": []}

    def child(request, timeout):
        asked.append(request["op"])
        return json.loads(json.dumps(look if request["op"] == "look" else plan))

    monkeypatch.setattr(O, "_ask_worker", child)
    await O.WordLiveLookTool().execute({}, _ctx(tmp_path))
    res = await O.WordLiveEditTool().execute({"ops": [dict(REWRITE_P2)]}, _ctx(tmp_path))
    assert not res.ok and "Word answered for 'Letter v2.docx', not 'Letter.docx'" in res.error, res
    assert "apply" not in asked


# ------------------------------------- a change runs only as it was checked --
#
# Review 1: the lanes check every call of a round (its card) BEFORE the round
# runs, then run the calls in the model's order. A round [look, change] with no
# look kept yet (after any restart: looks live in memory) checked the change
# against no look, so no card, and the change then found the look that had
# just run and landed: a removal with no card. A change now runs only against
# what its check decided: checked before any look, it is refused; a change its
# plan says asks on a card (a removal, more than three paragraphs or shapes)
# runs only when its own check gave that card.

REMOVE_3 = {"op": "delete_slide", "slide": 3, "id": 258, "expect": "Thanks"}


async def test_a_removal_checked_before_any_look_never_runs_after_a_look_in_the_same_round(monkeypatch, tmp_path):
    """The reviewer's probe: the round's cards are worked out first (no look
    kept: no card), then the look runs, then the removal: nothing is removed
    and nothing is asked of PowerPoint for it. Asked again (checked after the
    look), the removal is carded and runs. MUTATION (red): keep no decision
    when the check finds no look (execute then finds the look made after it)."""
    mine = FakePres(DECK)
    asked = _decks(monkeypatch, [mine])
    ctx = _ctx(tmp_path)
    tool = O.SlidesLiveEditTool()
    args = {"ops": [dict(REMOVE_3)]}
    check = await tool.spend_check(args, ctx)  # the round's cards, before the round runs
    assert (await O.SlidesLiveLookTool().execute({}, ctx)).ok  # then the round, in the model's order
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert check is None, check
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD), res
    assert "checked before a look in this chat had read the deck" in res.error, res.error
    assert mine.ids() == [256, 257, 258] and not mine.copies, "nothing was removed"
    assert [r["op"] for r in asked] == ["look"], "nothing was asked of PowerPoint for the removal"

    again = {"ops": [dict(REMOVE_3)]}
    check, res = await _change(tool, again, ctx)
    assert check.ask and check.once_only and check.irreversible, check
    assert res.ok and mine.ids() == [256, 257], res.error

    # A one-shape change (no card either way) in another chat's first round
    # [look, change] is refused the same way: it never lands unchecked.
    other = _ctx(tmp_path)
    other.thread_id = "another chat"
    words = {"ops": [dict(SET_BODY)]}
    assert await tool.spend_check(words, other) is None
    assert (await O.SlidesLiveLookTool().execute({"slide": 2}, other)).ok
    await tool.capture_undo(words, other)
    res = await tool.execute(words, other)
    assert not res.ok and "checked before a look in this chat had read the deck" in res.error, res
    assert _body_of(mine) == BODY_NOW, "the words were not changed"


async def test_a_one_shape_change_never_lands_on_an_older_looks_deck_after_its_round_looked_at_another(monkeypatch, tmp_path):
    """Review 2's probe: earlier in the chat a look read Deck v2 BY NAME; the
    user has Deck in front and asks to change it. The round is [look (no
    name: Deck, the one in front), change of one shape naming no deck]. Its
    cards are worked out first (the last look then: Deck v2), then its calls
    run in order. The change lands on NEITHER deck and says why (it used to
    land on Deck v2, behind); asked again, it lands on Deck. A change that
    NAMES the deck its check found still lands there. MUTATION (red):
    ``_looked_as_checked`` returns the check's deck without comparing it with
    the one the looks name now."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    asked = _decks(monkeypatch, [mine, copy])
    ctx = _ctx(tmp_path)
    assert (await O.SlidesLiveLookTool().execute({"presentation": "Deck v2.pptx", "slide": 2}, ctx)).ok
    tool = O.SlidesLiveEditTool()
    args = {"ops": [dict(SET_BODY)]}
    check = await tool.spend_check(args, ctx)  # the round's cards, before the round runs
    assert (await O.SlidesLiveLookTool().execute({"slide": 2}, ctx)).ok  # then the round, in order
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert check is None, "a one-shape change shows no card"
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD), res
    assert "checked for 'Deck v2.pptx', and a look made after that read 'Deck.pptx'" in res.error, res.error
    assert _body_of(mine) == _body_of(copy) == BODY_NOW, "neither deck changed"
    assert "apply" not in [r["op"] for r in asked], "nothing was asked of PowerPoint for the change"

    _check, res = await _change(tool, {"ops": [dict(SET_BODY)]}, ctx)
    assert res.ok, res.error
    assert _body_of(mine) != BODY_NOW and _body_of(copy) == BODY_NOW, "only Deck, the deck the round's look read"

    # Named: [look of Deck (in front), change naming Deck v2] lands on Deck v2,
    # the deck its check found by that name.
    named = {"presentation": "Deck v2.pptx", "ops": [dict(SET_BODY)]}
    assert await tool.spend_check(named, ctx) is None
    assert (await O.SlidesLiveLookTool().execute({"slide": 2}, ctx)).ok
    await tool.capture_undo(named, ctx)
    res = await tool.execute(named, ctx)
    assert res.ok and _body_of(copy) != BODY_NOW, res.error


async def test_a_word_change_checked_before_any_look_never_runs_after_a_look_in_the_same_round(monkeypatch, tmp_path):
    """The Word twin (Word's more-than-three-paragraphs card was lost the same
    way): a change checked before any look is refused after the look; checked
    again, it lands. MUTATION (red): Word's check keeps no decision."""
    mine = _Doc(LETTER)
    asked = _docs(monkeypatch, [mine])
    ctx = _ctx(tmp_path)
    tool = O.WordLiveEditTool()
    args = {"ops": [dict(REWRITE_P2)]}
    assert await tool.spend_check(args, ctx) is None
    assert (await O.WordLiveLookTool().execute({}, ctx)).ok
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert not res.ok and res.error.startswith(O.UNCHANGED_LEAD), res
    assert "checked before a look in this chat had read the document" in res.error, res.error
    assert mine.text == TEXT and [r["op"] for r in asked] == ["look"]

    _check, res = await _change(tool, {"ops": [dict(REWRITE_P2)]}, ctx)
    assert res.ok and "The schedule moved." in mine.text, res.error


async def test_a_removal_whose_check_showed_no_card_never_runs_when_its_deck_comes_back(monkeypatch, tmp_path):
    """The check found the looked deck behind another (no card: it would be
    refused), the user brought it back to the front, and the plan behind the
    check is older than its 20 s: the removal still never runs without its
    card. MUTATION (red): drop the "asks on a card, none shown" refusal in
    ``SlidesLiveEditTool.execute``."""
    mine, copy = FakePres(DECK), FakePres(DECK_V2)
    order = [mine, copy]
    _decks(monkeypatch, order)
    ctx = _ctx(tmp_path)
    assert (await O.SlidesLiveLookTool().execute({}, ctx)).ok
    order.reverse()
    tool = O.SlidesLiveEditTool()
    args = {"ops": [dict(REMOVE_3)]}
    assert await tool.spend_check(args, ctx) is None, "no card for a removal from a deck behind another"
    order.reverse()  # Deck is in front again
    tool._plans.clear()  # the plan behind the check is older than its 20 s
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD), res
    assert "no card was shown for this call" in res.error, res.error
    assert mine.ids() == copy.ids() == [256, 257, 258] and not mine.copies


async def test_a_removal_no_check_ever_saw_is_refused(monkeypatch, tmp_path):
    """A removal run with no check of its own (a copy of its arguments made
    between the check and the run, or a door that checks nothing) is refused,
    never made unasked. MUTATION (red): the same refusal dropped."""
    mine = FakePres(DECK)
    asked = _decks(monkeypatch, [mine])
    ctx = _ctx(tmp_path)
    assert (await O.SlidesLiveLookTool().execute({}, ctx)).ok
    res = await O.SlidesLiveEditTool().execute({"ops": [dict(REMOVE_3)]}, ctx)
    assert not res.ok and "Removing a slide is asked on a card of its own" in res.error, res
    assert mine.ids() == [256, 257, 258] and "apply" not in [r["op"] for r in asked]


async def test_a_change_the_check_could_not_plan_never_skips_the_card_its_run_would_need(monkeypatch, tmp_path):
    """Word did not answer the check's plan (no card), and the run's plan
    replaces 4 paragraphs: refused, never made without the card. The same in
    PowerPoint with the words of 4 shapes. MUTATION (red): drop the refusal
    in ``WordLiveEditTool.execute`` (Word half) or in
    ``SlidesLiveEditTool.execute`` (PowerPoint half)."""
    from tests.test_leap32a_word_live import EDIT as WORD_EDIT
    from tests.test_leap32a_word_live import FakeChild as WordChild
    from tests.test_leap32b_slides_live import EDIT as SLIDES_EDIT
    from tests.test_leap32b_slides_live import FakeChild as SlidesChild

    word = WordChild()
    monkeypatch.setattr(O, "_ask_worker", word)
    ctx = _ctx(tmp_path)
    assert (await O.WordLiveLookTool().execute({}, ctx)).ok
    tool = O.WordLiveEditTool()
    args = json.loads(json.dumps(WORD_EDIT))
    word.plan = {"ok": False, "code": "busy", "error": "Word is busy"}
    assert await tool.spend_check(args, ctx) is None
    word.plan = dict(WordChild().plan, paragraphs=4)
    tool._plans.clear()
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert not res.ok and res.error.startswith(O.UNCHANGED_LEAD), res
    assert "more than 3 paragraphs is asked on a card first" in res.error, res.error
    assert "apply" not in [r["op"] for r in word.asked]

    deck = SlidesChild()
    monkeypatch.setattr(O, "_ask_worker", deck)
    assert (await O.SlidesLiveLookTool().execute({}, ctx)).ok
    tool = O.SlidesLiveEditTool()
    args = json.loads(json.dumps(SLIDES_EDIT))
    deck.plan = {"ok": False, "code": "busy", "error": "PowerPoint is busy"}
    assert await tool.spend_check(args, ctx) is None
    deck.plan = dict(SlidesChild().plan, texts=4)
    tool._plans.clear()
    await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert not res.ok and res.error.startswith(O.SLIDES_UNCHANGED_LEAD), res
    assert "more than 3 shapes is asked on a card first" in res.error, res.error
    assert "apply" not in deck.ops()


# ------------------------------------------------------- the two green breaks --


async def test_the_child_is_asked_off_the_event_loop(monkeypatch):
    """``ask`` hands the child's request to a worker thread: on the loop, a
    request waits up to its time limit and freezes the daemon. MUTATION
    (red): ``return _ask_worker(request, timeout)`` straight from ``ask``."""
    seen: list[bool] = []

    def child(request, timeout):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        return {"ok": True}

    monkeypatch.setattr(O, "_ask_worker", child)
    assert await O.ask({"op": "look"}, 1.0) == {"ok": True}
    assert seen == [False], "the child was asked on the event loop"


@pytest.mark.parametrize("tool", [O.WordLiveEditTool(), O.SlidesLiveEditTool()], ids=["word", "powerpoint"])
async def test_a_change_tools_answer_is_fenced_as_outside_text(tool):
    """The answer quotes the document's own words (before -> after), so the
    chat lanes fence it like any outside text (``_fence_tool_output``).
    MUTATION (red): drop ``returns_untrusted_content`` from the tool."""
    from iron_jarvis.daemon.chat_turn import _fence_tool_output

    answer = "Changed Deck.pptx.\nwhat changed (before -> after):\n  slide 2: Grow the list -> Grow it"
    fenced = await _fence_tool_output(None, {}, {}, tool.name, tool, answer)
    assert fenced != answer and answer in fenced, fenced
