"""A request to put several documents "into one PDF" reaches the PDF merge tool
(v1.656.0).

THE REPORT. The owner asked a local model, in a chat with a folder: "combine
all the documents in this folder into one PDF that reads October Management
Report. ..." and was told "I can't merge the PDFs itself: I have no shell/PDF
merger tool armed in this chat". The reply was honest and the tool exists
(``pdf_arrange``): the chat was never GIVEN it.

THE CAUSE, measured on v1.655.0 with the sentence itself::

    select_auto_tools(<the sentence>, cap=40)
    -> ['file_search', 'read_document', 'list_folder', 'list_files']

The page rule in ``tools/autoselect._RULES`` wants its verb within 40
characters of "pdf"/"page"/"scan". Between "combine" and "PDF" this sentence
has 43 (" all the documents in this folder into one "), so the rule missed by
three characters and only the folder rule fired. The rows below are that
sentence and its everyday neighbours; none of them names a page and most of
them put the whole object between the verb and the destination.

THE RULE reads the DESTINATION instead of a distance: a gathering verb in
imperative position, then "(in)to | in | as" + "one | a single" + "pdf" inside
the same sentence (or "make one PDF from/out of ..."). It awards ``pdf_arrange``
only: ``pdf_split`` cuts one PDF into several, which is the opposite job.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.chat_turn import _resolve_armed_tools
from iron_jarvis.tools.autoselect import select_auto_tools

#: The owner's message, whole, as it was typed (the typo and the cut-off last
#: word included).
OWNERS_MESSAGE = (
    "combine all the documents in this folder into one PDF that reads October "
    "Management Report. Let me know if there is anything i need to clear up "
    "with the business owner and make sure to preserve the originals. Since "
    "this is in October lets also do a projection out and name any pending "
    "items to make this concrete in an e-mail i can send to her with the "
    "attachment of the management repor"
)

#: Everyday ways of asking for one PDF out of several documents.
ASKS = [
    OWNERS_MESSAGE,
    "combine all the documents in this folder into one PDF",
    "put all the documents in this folder into one PDF",
    "please merge everything in the Downloads folder into a single PDF",
    "join the bank statements for March, April and May into one PDF file",
    "bundle the engagement letter and the three signed forms into a single pdf",
    "can you put the invoices from the Acme folder together in one PDF?",
    "make one PDF out of all the files in this folder",
    "create a single PDF from the scans in the Receipts folder",
    "Here are the files.\nCombine the statements and the cover letter into one combined PDF",
    "save all of the reports in this folder as one PDF",
]

#: Sentences that hold the same words and ask for no merge: a question about
#: one, an instruction not to, a report about one, and gathering that does not
#: end in a PDF.
NOT_ASKS = [
    "why did you combine all the documents in this folder into one PDF?",
    "do not combine the documents in this folder into one PDF",
    "explain how to combine several documents into one PDF",
    "the client asked whether we should merge the statements into one PDF",
    "combine these two columns into one total",
    "put my notes from the call into one paragraph",
    "make one copy of the report for each partner",
    "which one PDF in this folder is the newest?",
    # The verb and the destination are in two sentences: the second is a
    # report, and the first asks for something else.
    "Put the kettle on. The scans all went into one PDF last week",
]


def _deps(platform):
    return SimpleNamespace(platform=platform)


def _body(text: str):
    return SimpleNamespace(
        tools=[], skill="", auto_tools=True,
        messages=[SimpleNamespace(role="user", content=text)],
        attachments=[],
    )


@pytest.mark.parametrize("msg", ASKS)
def test_one_pdf_out_of_several_documents_is_given_the_merge_tool(msg):
    """The merge tool is among the first three: the smallest number of tools a
    measured local model is given (``envelope`` band 3), so it is there for
    the model that was refused."""
    picked = select_auto_tools(msg, cap=3)
    assert "pdf_arrange" in picked, f"{msg!r} gave {picked}"


@pytest.mark.parametrize("msg", ASKS)
def test_the_chat_lane_gives_it_too(platform, msg):
    """Through the arming both chat lanes call, where the owner was standing."""
    armed, _ = _resolve_armed_tools(_deps(platform), _body(msg))
    assert "pdf_arrange" in armed, f"{msg!r} armed {armed}"


def test_the_owners_message_still_reads_and_lists_the_folder():
    """The rest of the job needs its tools too: finding the documents and
    reading them (the reply's "anything to clear up" part). Nothing the
    message already had is pushed out at the default width."""
    picked = select_auto_tools(OWNERS_MESSAGE)
    for tool in ("pdf_arrange", "read_document", "list_folder", "file_search"):
        assert tool in picked, picked
    assert picked[0] == "pdf_arrange", picked


def test_the_owners_message_keeps_a_reader_at_the_narrowest_width():
    picked = select_auto_tools(OWNERS_MESSAGE, cap=3)
    assert "pdf_arrange" in picked and "read_document" in picked, picked


def test_one_pdf_is_a_merge_and_never_a_split():
    """``pdf_split`` cuts one PDF into several files: the opposite job. On a
    sentence only this rule reads, it takes no place."""
    for msg in ("put all the documents in this folder into one PDF",
                "make one PDF out of all the files in this folder"):
        assert "pdf_split" not in select_auto_tools(msg, cap=40), msg


@pytest.mark.parametrize("msg", NOT_ASKS)
def test_the_same_words_that_ask_for_no_merge_give_no_merge_tool(msg):
    picked = select_auto_tools(msg, cap=40)
    assert "pdf_arrange" not in picked, f"{msg!r} gave {picked}"


def test_the_pinned_merge_sentences_are_unchanged():
    """The sentences ``tests/test_autoselect_gaps_v1196.py`` pins in order."""
    assert select_auto_tools("merge these pdfs into one file") == [
        "pdf_arrange", "pdf_split", "file_search", "read_document"]
    assert select_auto_tools("convert these documents to pdf") == [
        "convert_document", "read_document", "file_search"]
