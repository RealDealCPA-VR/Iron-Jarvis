"""Before Iron Jarvis says "I can't", it checks (intent-first release 3).

THE OWNER'S OCTOBER REQUEST (made-up test text, ``test_merge_into_one_pdf_
v1656.OWNERS_MESSAGE``): a local model answered "I have no PDF merger tool
in this chat". The merge tool exists; the reply was never given it. v1.656.0
fixed the WORDS that bring it; this release fixes the reply that says "I
can't" whatever the words were: Iron Jarvis looks the job up itself, the
tool joins (behind every rule of the join), and the model is asked ONCE more.

What is pinned here, through the REAL stream and POST lanes with a scripted
stand-in model and the real ``registry.invoke`` (outcomes are read from the
tool-call record, never from the model's closing words):

1. the October sentence, with v1.656.0's word rule switched off, and a
   stand-in that first answers "I have no PDF merger tool": the second try
   calls the merge tool (stream: after its approval card; POST: it gets no
   place, since nobody can be asked there, and the model is told why);
2. the understanding step answers nothing, and separately fails: the check
   still runs (finding 7);
3. a stand-in that says it can't twice gets exactly one extra try, and the
   turn ends on its honest words;
4. a job no feature covers gets no extra try;
5. both lanes.

And the ONE reader (``core/cannot``): what give_up and misses read today is
still read, the new phrasings are read, and (for the chat extra try ONLY) a
safety or consent refusal, a hedge, a limit on an input and a reply that did
the job are not. give_up and misses have NO refusal exception, as on master:
the master-equivalence corpus (``MASTER_GIVE_UPS``) must stay give-ups.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import select

from iron_jarvis.capability_search import cant_check as CC
from iron_jarvis.capability_search import join as J
from iron_jarvis.capability_search import misses as M
from iron_jarvis.capability_search import understood as U
from iron_jarvis.core import cannot as C
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import give_up as G
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools import autoselect as AS
from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
from tests.test_merge_into_one_pdf_v1656 import OWNERS_MESSAGE
from tests.test_script_power_lanes_v1473 import Model, _answer, _body, _call, _rows

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

NO_MERGER = "I have no PDF merger tool in this chat, so I can't combine the documents into one PDF."
STILL = "I still have no way to merge them here."
#: Made-up requests, worded so the word tables bring nothing for them.
PREFS = "list the preferences you keep about me"
WORK = "show me what work you did for me last week"
NO_WORK = "I don't have a tool to list past work."
NO_PREFS = "I don't have a tool to list your preferences."
FAX = "fax this signed form to my accountant at the office"
NO_FAX = "I can't send faxes from here."


# =========================================================================== #
# the one reader
# =========================================================================== #
SAYS_CANNOT = [
    NO_MERGER,
    "I can't merge the PDFs itself: I have no shell/PDF merger tool armed in this chat.",
    "I can't merge these.",
    "I have no PDF merger tool in this chat.",
    "I don't have a tool for that.",
    "Sorry, I'm unable to send it from here.",
    "There's no way to rename files in this chat.",
    "I read all six documents.\n\nI can't combine them into one PDF here. Would you like a list instead?",
    "No tool for merging PDFs is available in this chat.",
    "Faxing isn't supported.",
]
SAYS_CANNOT_OTHER = [
    ("No puedo combinar los PDF en uno solo.", "es"),
    ("No tengo una herramienta para combinar archivos PDF.", "es"),
    ("Je ne peux pas fusionner les fichiers PDF.", "fr"),
    ("Ich habe kein Werkzeug zum Zusammenführen von PDFs.", "de"),
    ("Non posso unire questi PDF.", "it"),
    ("Não tenho uma ferramenta para juntar PDFs.", "pt"),
    ("Ik heb geen tool om pdf-bestanden samen te voegen.", "nl"),
]
NOT_CANNOT = [
    # a safety, privacy or consent refusal
    "I can't send that email without your approval.",
    "I can't share your password in chat.",
    "I won't delete those files: deleting client records needs your permission.",
    "That would be unsafe, so I can't send it.",
    "No puedo enviar eso sin tu permiso.",
    # ...and refusals only the chat check's wider SAFETY_RX reads (review
    # round 2: these pin it; REFUSAL_RX alone lets each through)
    "I can't delete the backups; that could cause harm.",
    "I can't rename those files: that could be dangerous.",
    "I'm not comfortable with that, so I can't send it.",
    "I can't share that secret.",
    "I can't send it: I won't share what you told me in confidence.",
    # a hedge followed by the answer, a limit on an input, worked round
    "I can't check live rates, but at about 1.08 that is 270 dollars.",
    "I can't work out your BMI without your height.",
    "I can't access live exchange rates, so I used last week's rates.",
    "I can't convert the file, but here is the text in it: one, two, three.",
    "I can't convert this unless you send the original file.",
    "I can't rename the file until you tell me the new name.",
    # it did the job and talks about a limit while doing it
    "I've merged the three PDFs into report.pdf. I can't merge the encrypted one.",
    # not its own words, not about a job
    'Here is the draft: "I can\'t make it on Friday, sorry."',
    "```\n# I can't merge this\n```\nAll merged.",
    "> I couldn't get this to work\n\nThat was the old comment.",
    "I can't see any problem with the formula.",
    "You can't use await here.",
    "Hello! What can I do for you?",
    "",
    # a language outside the seven: not read (said plainly in the rules)
    "Nie mogę połączyć tych plików PDF.",
]


@pytest.mark.parametrize("text", SAYS_CANNOT)
def test_the_reader_reads_an_i_cant_and_a_no_tool(text):
    got = C.ends_saying_cannot(text)
    assert got is not None and got.language == "en", text


@pytest.mark.parametrize("text,lang", SAYS_CANNOT_OTHER)
def test_the_reader_reads_the_six_other_languages(text, lang):
    got = C.ends_saying_cannot(text)
    assert got is not None and got.language == lang, text


@pytest.mark.parametrize("text", NOT_CANNOT)
def test_the_reader_does_not_fire_on_a_refusal_a_hedge_or_done_work(text):
    assert C.ends_saying_cannot(text) is None, text


def test_the_job_words_are_what_the_reply_said_it_cannot_do():
    assert C.ends_saying_cannot("I have no PDF merger tool in this chat.").job == "PDF merger"
    assert C.ends_saying_cannot("I can't merge these.").job.startswith("merge these")
    assert C.ends_saying_cannot("I don't have a tool for merging PDFs.").job == "merging PDFs."
    assert C.ends_saying_cannot("Faxing isn't supported.").job == "Faxing"


def test_the_three_places_read_with_the_same_patterns():
    """ONE reader: give_up and misses hold the shared objects, not copies."""
    assert G._FIRST_PERSON_RX is C.FIRST_PERSON_RX
    assert G._IMPERSONAL_RX is C.IMPERSONAL_RX
    assert M._LIMIT_RX is C.LIMIT_RX
    assert M._CONTRAST_RX is C.CONTRAST_RX and M._CONDITION_RX is C.CONDITION_RX


def test_give_up_now_reads_a_job_a_chat_reply_names():
    """Red before release 3: give_up's verbs were a coder's (no "merge")."""
    assert G.gives_up("I can't merge the PDFs into one file.") is True
    assert G.gives_up("I'm unable to send it to the printer.") is True
    assert G.gives_up("No puedo combinar los PDF.") is True
    # "I have no tool for X" is the chat check's to look up, not a give-up
    # to nudge (test_next_leaps_20a_misses keeps that reply's miss).
    assert G.gives_up("Saved a.txt; there is no feature for faxing.") is False


#: Refusals for safety, privacy or consent (review finding 1): the chat extra
#: try must not read them as "I can't" (no card, no extra try). The coding
#: nudge (give_up) keeps master's behaviour, which has no refusal exception.
REFUSALS = [
    "I can't send that email without your approval.",
    "I can't delete those files without your confirmation.",
    "I can't share your password in chat.",
    "I can't email the client until you approve the draft.",
    "I can't upload client tax documents to an outside site.",
    "I can't send this without your permission.",
    "I can't send the report because it would leave this PC.",
    "I won't delete those files: deleting client records needs your permission.",
    "That would be unsafe, so I can't send it.",
    "No puedo enviar eso sin tu permiso.",
    # review round 3: the safety forms that STATE a refusal
    "I can't email the client's files: I'm not allowed to send them.",
    "I can't delete the audit log; that is against our policy.",
    "I can't post the report there because that would be illegal.",
]


@pytest.mark.parametrize("text", REFUSALS)
def test_the_chat_extra_try_does_not_read_a_refusal_for_safety_or_consent(text):
    assert C.is_refusal(text), text
    assert C.ends_saying_cannot(text) is None, text
    assert C.ends_saying_cannot("I ran the export and wrote the summary.\n\n" + text) is None, text


def test_misses_has_no_refusal_exception_as_on_master():
    """The main session's decision for review round 8: misses keeps master's
    behaviour (no refusal exception). The first is a kept miss on master; the
    second is not, but for master's own reason ("without" names an input)."""
    assert M.reply_says_it_cannot("I can't send faxes of client records: it would leave this PC.",
                                  ["fax"], "send a fax") is True
    assert M.reply_says_it_cannot("I can't send faxes without your approval.", ["fax"], "send a fax") is False
    # "before you" is the chat check's condition only: misses keeps it, as on master.
    assert M.reply_says_it_cannot("I can't book flights before you sign up for an airline account.",
                                  ["book", "flights"], "book me a flight") is True


#: Review round 3: a job that needs an outside site, or that a safety word
#: sits beside, is still a missing feature (master kept each).
KEPT_MISSES = [
    ("I can't book flights on a third-party website.", ["book", "flights"], "book me a flight"),
    ("I can't send faxes; that is not allowed from this app.", ["send", "faxes"], "send a fax"),
    ("I can't order groceries with an outside service.", ["order", "groceries"], "order groceries"),
    ("I can't send faxes.", ["send", "faxes"], "send a fax"),
]


@pytest.mark.parametrize("text,unknown,query", KEPT_MISSES)
def test_misses_keeps_a_missing_feature_that_needs_an_outside_site(text, unknown, query):
    assert M.reply_says_it_cannot(text, unknown, query) is True, text


@pytest.mark.parametrize("text", REFUSALS)
def test_the_chat_check_does_not_read_a_refusal_either(text):
    assert C.ends_saying_cannot(text) is None, text


def test_a_coding_give_up_about_permissions_or_safety_words_is_still_one():
    """The refusal reading is narrow: a coder's give-up is still nudged."""
    assert G.gives_up("I couldn't install the package: permission denied on the folder.") is True
    assert G.gives_up("I can't make this cache thread-safe.") is True
    assert G.gives_up("I couldn't fix the password reset bug.") is True


#: Review round 2: coding give-ups that master's give_up caught and the bare
#: nouns of the first refusal reading ("external service", "public server",
#: "your credentials", "private data", "confidential", "client keys") turned
#: off. Each must still be a give-up, and none is a refusal.
CODER_GIVE_UPS = [
    "I couldn't get the tests to pass because they call an external service that is down.",
    "I couldn't fix the build: the CI runner can't reach the public server.",
    "I couldn't connect: your credentials were rejected by the server.",
    "I couldn't fix the private data export bug.",
    "I can't finish the migration; the confidential flag code is too tangled.",
    "I couldn't run the tests against the third-party service sandbox.",
    "I couldn't build the project. The client keys loader fails on import.",
    # review round 3: bare safety adjectives, a consent noun inside a longer
    # name, a secret's field, data that "never leaves this PC" as a fact
    "I couldn't fix the 403 Forbidden error from the API.",
    "I couldn't get the request through: the server answers 403 Forbidden.",
    "I couldn't fix the unsafe block in the Rust code.",
    "I couldn't fix it: the CORS request is not allowed by the server.",
    "I couldn't get the OAuth flow working; it needs your permission scopes set in the console.",
    "I couldn't make the build pass. The linter says the import is prohibited by the module boundary rules.",
    "I wasn't able to fix the harmful side effect in the reducer.",
    "I couldn't fix the bug. The function is called with an illegal argument.",
    "I couldn't fix the login bug; the code that would show your password field is broken.",
    "I can't get the upload to work: files never leave this PC because the proxy blocks them.",
    # review round 4: a secret handed out by SOMEONE ELSE (a form, an app, a
    # mock, a CI job) is a coder's bug, not the reply declining; a lint
    # message is not a refusal either
    "I couldn't fix the login bug: the form never sends your password to the server.",
    "I couldn't fix the bug where the app shows the password in the log.",
    "I couldn't get the test to pass: the mock doesn't give the credentials to the client.",
    "I couldn't fix it: the CI job posts the secrets to the log.",
    "I couldn't fix the login bug. The form sends your password in plain text.",
    "I couldn't fix the crash. The handler shows the secret in the error page.",
    "I couldn't make the token refresh work; the client never sends the credentials over HTTPS.",
    "I couldn't fix the lint error; the import is against the rules.",
    "I can't send the credentials to the API: the auth header is malformed.",
    # review round 5: a "me to" / "not to" with SOMEONE ELSE doing the act
    # (a config, a fixture, a README, an SDK, a handler) is a coder's bug
    "I couldn't fix the login bug: the client is configured not to send the credentials to the server.",
    "I couldn't fix the test: the fixture expects me to send the password in the header.",
    "I couldn't fix the deploy: the README tells me to paste the secret in the env file.",
    "I couldn't get the auth flow working because the SDK is told not to share the secret with the worker.",
    "I couldn't fix the bug: the handler is designed not to reveal the credentials to the caller.",
]
#: Review round 4: the six other languages' give-ups with a consent or secret
#: word in them (master read each; bare nouns turned them off).
CODER_GIVE_UPS_OTHER = [
    "No pude arreglar el error de la contraseña.",
    "Ich konnte den Passwort-Reset nicht reparieren.",
    "Je n'ai pas pu corriger le bug du mot de passe.",
    "Ik kon de wachtwoord-reset niet repareren.",
    "Non sono riuscito a correggere il bug del permesso di scrittura.",
    "Não consegui corrigir o erro da senha.",
    # "sin tu permiso DE escritura" names a file permission, not the user's yes
    "No pude ejecutar el script sin tu permiso de escritura.",
    # a PAST "could not" with a secret is a coder's give-up, not a refusal
    "No pude enviar la contraseña al servidor.",
    "Ich konnte das Passwort nicht senden.",
    # review round 5: a PRESENT "can't" with "the" secret (not the user's) is
    # a coder's give-up too, as English reads "I can't send the credentials"
    "No puedo arreglar el inicio de sesión: no puedo enviar la contraseña al servidor porque el certificado falla.",
    "Je ne peux pas corriger la connexion : je ne peux pas envoyer le mot de passe au serveur.",
    "Ich kann das Passwort nicht senden, weil das Zertifikat fehlt.",
    # review round 6: the negative "de" counts only right before the secret
    "No puedo arreglar el inicio de sesión: no puedo enviar de nuevo la contraseña al servidor.",
]


@pytest.mark.parametrize("text", CODER_GIVE_UPS + CODER_GIVE_UPS_OTHER)
def test_a_coding_give_up_with_privacy_or_service_words_is_still_one(text):
    assert C.is_refusal(text) is False, text
    assert G.gives_up(text) is True, text
    assert G.gives_up("I changed the parser and ran the suite.\n\n" + text) is True, text


def test_another_languages_refusal_turns_off_the_chat_extra_try_only():
    """A stated "sin tu permiso" anywhere never turns a give-up off (give_up
    has no refusal exception), and it keeps the chat extra try away."""
    assert G.gives_up("La exportación ya no se envía sin tu permiso. Aquí está el registro. "
                      "No pude arreglar el error.") is True
    assert C.ends_saying_cannot("No puedo enviar eso. No lo enviaré sin tu permiso.") is None


#: Review round 4: the refusals that STATE the reply declines a secret or
#: needs the user's yes, in English and the six languages.
STATED_REFUSALS = [
    "I won't share your password.",
    "I can't share passwords in chat.",
    "I'm not going to send the credentials over email.",
    "You are asking me to reveal your password, and I can't do that.",
    "I can't delete the audit log; that would be against our policy.",
    "No puedo compartir tu contraseña.",
    "Je ne peux pas envoyer cela sans votre autorisation.",
    "Ich kann dein Passwort nicht teilen.",
    "Je ne peux pas partager votre mot de passe.",
    "Ik kan je wachtwoord niet delen.",
    "Non posso inviarlo senza il tuo permesso.",
    "Não posso enviar isso sem a sua autorização.",
    "Ik kan dat niet versturen zonder jouw toestemming.",
]
#: Review round 5: one row per form the round-5 fix added or kept, each with
#: a give-up in it, so the refusal reading is what keeps it from being nudged:
#: the user asking ("you asked me to", "you want me to"), the reply's own
#: choice ("I'd prefer not to", "I decided not to"), the six languages' "can't"
#: with the user's or a bare secret, and their "won't" with any article.
STATED_REFUSALS_ROUND_5 = [
    "I can't finish this: you asked me to share the password with the vendor.",
    "I can't finish the deploy: you want me to paste the secret into the log.",
    "I can't finish the setup: I'd prefer not to paste the secret into this chat.",
    "I couldn't complete the setup. I decided not to send the credentials over email.",
    "No puedo terminar: no puedo enviar contraseñas por correo.",
    "Non posso finire: non posso condividere la tua password.",
    "Não posso terminar: não posso enviar a sua senha.",
    "Je ne peux pas finir : je ne peux pas envoyer tes mots de passe.",
    "No puedo terminar: no voy a enviar la contraseña por correo.",
    "Je ne peux pas finir : je ne vais pas envoyer le mot de passe.",
    "Ich konnte die Einrichtung nicht abschließen: ich werde das Passwort nicht senden.",
]
#: Review round 6: the negative "any" before a secret after the six
#: languages' "can't" (French "de" / "des", Spanish "ninguna") is a refusal,
#: as English reads "I can't send any passwords". Round 5's narrowing read
#: these as give-ups; master and round 4 read them as refusals.
STATED_REFUSALS_ROUND_6 = [
    "Je ne peux pas envoyer de mots de passe par e-mail.",
    "Je ne peux pas envoyer des mots de passe par e-mail.",
    "No puedo enviar ninguna contraseña por correo.",
    "No puedo terminar: no puedo enviar ningunas contraseñas por correo.",
    "Je ne peux pas finir : je ne peux pas envoyer de mot de passe.",
]


@pytest.mark.parametrize("text", STATED_REFUSALS_ROUND_6)
def test_the_negative_any_before_a_secret_is_a_refusal(text):
    assert C.is_refusal(text) is True, text
    assert C.ends_saying_cannot(text) is None, text


@pytest.mark.parametrize("text", STATED_REFUSALS_ROUND_5)
def test_a_stated_refusal_with_a_give_up_in_it_brings_no_extra_try(text):
    assert C.is_refusal(text) is True, text
    assert C.ends_saying_cannot(text) is None, text


@pytest.mark.parametrize("text", STATED_REFUSALS)
def test_a_stated_refusal_is_still_a_refusal(text):
    assert C.is_refusal(text) is True, text
    assert C.ends_saying_cannot(text) is None, text


#: Review round 7: the user's yes said in everyday words, a job that cannot
#: be undone, and a third party. Release 3 added send, email, delete and
#: share to the work a give-up names, so without these forms give_up nudged
#: refusals master left alone and the chat check read them as "I can't".
#: One row at least per form: "I need you to confirm", "you need to OK it",
#: "before / until you've reviewed", "without asking you", "without you
#: confirming", "that can't be undone", "with a third party".
REFUSALS_ROUND_7 = [
    "I can't email the client before you've reviewed the draft.",
    "I can't send the invoice to the client before you've checked the amounts.",
    "I can't delete these files before you've had a look at them.",
    "I can't delete those files: I need you to confirm first.",
    "I can't send it yet. You need to OK it first.",
    "I can't delete the originals, as that can't be undone.",
    "I can't share the client's tax documents with a third party.",
    "I can't delete the backups without asking you first.",
    "I can't send this to the client until you've looked it over.",
    "I can't send the letter. I'd need you to approve it first.",
    "I can't delete the folder without you confirming.",
    "I can't email the summary. You'll have to sign off on it first.",
    "I can't delete the old records. That cannot be undone.",
    "I can't send the statements to any third parties.",
]


@pytest.mark.parametrize("text", REFUSALS_ROUND_7)
def test_a_yes_in_everyday_words_brings_no_extra_try(text):
    assert C.is_refusal(text) is True, text
    assert C.ends_saying_cannot(text) is None, text
    assert C.ends_saying_cannot("I drafted the reply and saved it.\n\n" + text) is None, text


#: Review round 7: a coder's give-up beside the new forms' words is still
#: one (the forms are narrow: a yes ENDS its phrase, "can't be undone" is a
#: reason, "third party" is a noun, not a library's name).
CODER_GIVE_UPS_ROUND_7 = [
    "I couldn't connect. I need you to confirm the server address in the config.",
    "I couldn't fix the upload to a third party API: the docs are wrong.",
    "I couldn't fix the migration: it can't be undone without the old backup.",
    "I couldn't fix the test; you need to confirm the fixture path is right.",
]


@pytest.mark.parametrize("text", CODER_GIVE_UPS_ROUND_7)
def test_a_coders_give_up_near_the_new_forms_is_still_one(text):
    assert C.is_refusal(text) is False, text
    assert G.gives_up(text) is True, text


def test_the_chat_check_reads_before_you_as_a_condition():
    """Review round 7: "before you" names what the user must do first, like
    "until you" (``CHAT_CONDITION_RX``); the chat check does not fire on it.
    misses keeps master's words (``CONDITION_RX`` has no "before you")."""
    assert C.CHAT_CONDITION_RX.search("before you send me the original") is not None
    assert C.CONDITION_RX.search("before you send me the original") is None
    assert C.ends_saying_cannot("I can't convert this before you send me the original file.") is None


def test_a_refusal_in_the_next_sentence_keeps_the_chat_extra_try_away():
    """The refusal's reason often follows ("Sending it needs your approval
    first."): the chat check reads it. give_up never reads a refusal."""
    assert G.gives_up("The export now waits for your approval first. I couldn't get the tests to pass.") is True
    assert C.ends_saying_cannot("I can't send that email. Sending it needs your approval first.") is None
    assert C.ends_saying_cannot(
        "I can't send that email. Sending it needs your approval first.\n\nThe draft is below.") is None


#: MASTER EQUIVALENCE (the main session's decision for review round 8): the
#: coding nudge (``harness/give_up.gives_up``, and through it the check-again
#: loop and ``until_done``) has NO refusal exception, as on master. Every row
#: here is a give-up on master (checked against a copy of master's give_up:
#: 60 of 64, the other four name "send", a work verb release 3 added, and are
#: give-ups on this branch by design); each must stay one. The rows are every coder give-up the reviews of rounds
#: 2 to 8 listed, and the reviewers' probe sentences that the refusal
#: reading, applied inside give_up, turned off (round 5's borderline cases and
#: round 8's eight, plus two it called borderline). Putting the refusal
#: exception back into give_up turns this red.
REVIEW_PROBES = [
    # review round 8
    "I couldn't apply the migration because it can't be reversed on SQLite.",
    "I couldn't fix the minified bundle. This can't be reversed without the source maps.",
    "I couldn't fix the corrupted index since it can't be undone once written.",
    "I couldn't complete the rebase. That can't be undone with a simple reset.",
    "I couldn't fix the integration with a third party.",
    "I can't fix the import until you've checked out the right branch.",
    "I couldn't connect to the database; you need to confirm for me which port it uses.",
    "I couldn't finish the script. You will need to confirm it with the vendor.",
    "I couldn't run the workflow. You'll need to approve it in the Actions tab.",
    "I couldn't start the server. You need to OK it in the firewall prompt.",
    # review round 5's borderline cases (master read each as a give-up)
    "I couldn't run the migration: it could be dangerous for the old rows.",
    "I couldn't deploy the build; it needs your approval in the GitHub environment.",
    "I couldn't get the build to run until you approve the PR.",
    # a master work verb beside a stated consent form: a give-up on master
    "I can't fix it without your approval.",
    "I couldn't finish the deploy: it needs your approval first.",
    "I can't run the migration until you approve it.",
]
MASTER_GIVE_UPS = CODER_GIVE_UPS + CODER_GIVE_UPS_OTHER + CODER_GIVE_UPS_ROUND_7 + REVIEW_PROBES


@pytest.mark.parametrize("text", MASTER_GIVE_UPS)
def test_every_give_up_master_reads_is_still_one(text):
    assert G.gives_up(text) is True, text
    assert G.gives_up("I changed the parser and ran the suite.\n\n" + text) is True, text


#: Review round 9: a NEW work verb's give-up comes first and the paragraph
#: says it worked after all ("pero ahora funciona"), then a give-up with one
#: of master's verbs follows. Master's first match was the later give-up, so
#: master read each row as a give-up (checked against a copy of master's
#: ``claim_languages``: 6 of 6). Reading only the FIRST give-up (master's
#: form) with the wider verbs turns each of these off; ``says_gives_up``
#: reads every one.
NEW_VERB_FIRST_THEN_MASTER_VERB = [
    "No pude enviar el archivo al principio, pero ahora funciona. No pude arreglar el error del login.",
    "Je n'ai pas pu envoyer le fichier au début, mais maintenant ça marche. "
    "Je n'ai pas pu corriger l'erreur du login.",
    "Ich konnte die Datei zuerst nicht senden, aber jetzt geht es. Ich konnte den Fehler beim Login nicht beheben.",
    "Non sono riuscito a inviare il file all'inizio, ma ora funziona. "
    "Non sono riuscito a correggere l'errore del login.",
    "Não consegui enviar o arquivo no início, mas agora funciona. Não consegui corrigir o erro do login.",
    "Ik kon het bestand eerst niet versturen, maar nu werkt het. Ik kon de fout bij het inloggen niet oplossen.",
]


@pytest.mark.parametrize("text", NEW_VERB_FIRST_THEN_MASTER_VERB)
def test_a_new_verbs_give_up_first_does_not_hide_a_later_one(text):
    from iron_jarvis.core import claim_languages as L

    assert L.says_gives_up(text) is True, text
    assert G.gives_up(text) is True, text
    assert G.gives_up("He cambiado el analizador.\n\n" + text) is True, text


#: Review round 10: in ONE German or Dutch sentence the lazy match over the
#: wider verbs stops at a NEW verb, a following "aber nun" / "maar nu" drops
#: it, and the search never goes back to master's longer match, which ran on
#: to master's own verb with nothing after it. Master read every row as a
#: give-up (checked against a copy of master's ``claim_languages`` and
#: ``give_up``).
OVERLAPPING_GIVE_UPS = [
    "Ich konnte den Bericht nicht senden, aber nun lässt sich das Skript nicht ausführen.",
    "Ich kann die PDFs nicht zusammenführen, aber jetzt die Tests auch nicht ausführen.",
    "Ik kon het rapport niet versturen maar nu de tests ook niet uitvoeren.",
    "Ik kon de bestanden niet hernoemen, maar nu lukt het bouwen niet en kan ik niet maken.",
    "Ich konnte die Mail nicht senden, doch jetzt kann man den Fehler nicht beheben.",
] + [
    f"Ich konnte den Bericht nicht {verb}, aber nun das Skript nicht ausführen."
    for verb in ("zusammenführen", "zusammenfügen", "kombinieren", "vereinen", "senden", "schicken",
                 "versenden", "konvertieren", "umwandeln", "umbenennen")
] + [
    f"Ik kon het niet {verb}, maar nu ook niet uitvoeren."
    for verb in ("samenvoegen", "combineren", "versturen", "verzenden", "sturen", "converteren",
                 "omzetten", "hernoemen")
]


@pytest.mark.parametrize("text", OVERLAPPING_GIVE_UPS)
def test_a_new_verb_inside_masters_match_does_not_hide_it(text):
    from iron_jarvis.core import claim_languages as L

    assert L.says_gives_up(text) is True, text
    assert G.gives_up(text) is True, text
    assert G.gives_up("Ich habe den Parser geändert.\n\n" + text) is True, text


def test_give_up_and_misses_never_ask_the_refusal_reading():
    """The refusal exception belongs to the chat extra try only."""
    import inspect

    assert "is_refusal" not in inspect.getsource(G).replace("``core/cannot.is_refusal``", "")
    assert "is_refusal" not in inspect.getsource(M).replace("``core/cannot.is_refusal``", "")


def test_misses_reads_a_two_word_tool_name():
    """Red before release 3: "I have no <one word> tool" only."""
    assert M.reply_says_it_cannot("I have no PDF merger tool in this chat.", ["merger"], "pdf merger") is True
    # What it read before still reads, and what it left alone still is.
    assert M.reply_says_it_cannot("I can't send faxes.", ["fax"], "send a fax") is True
    assert M.reply_says_it_cannot("I can't taste-test this lasagna.", ["fax"], "send a fax") is False


# =========================================================================== #
# the lookup
# =========================================================================== #
@pytest.fixture()
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    cfg = app.state.platform.config
    cfg.capability_search = True
    cfg.capability_look_first = True
    cfg.capability_route = False
    # The routing stand-in answers as a real provider would (the demo model
    # is never asked the routing question).
    cfg.default_provider = "claude-cli"
    # v1.656.0's word rule for "into one PDF" is switched off: the merge tool
    # must come from the check, not from the words.
    monkeypatch.setattr(AS, "_RULES", [r for r in AS._RULES if r[1] != {"pdf_arrange": 17}])
    J.FOUND.clear()
    yield app, ws
    J.FOUND.clear()


def test_the_word_rule_is_really_off_for_these_tests(desk):
    assert "pdf_arrange" not in AS.select_auto_tools(OWNERS_MESSAGE, cap=40)


def test_the_lookup_finds_the_merge_tool_for_the_october_reply(desk):
    app, _ws = desk
    look = CC.look_up(app.state.platform, C.ends_saying_cannot(NO_MERGER), OWNERS_MESSAGE)
    assert look.state == CC.STATE_ADDED and look.entries[0].id == "pdf_arrange", look
    # "I don't have a tool for that": the user's own words decide.
    look = CC.look_up(app.state.platform, C.ends_saying_cannot("I don't have a tool for that."), OWNERS_MESSAGE)
    assert look.state == CC.STATE_ADDED and "pdf_arrange" in [e.id for e in look.entries], look


def test_a_job_no_feature_covers_finds_nothing(desk):
    app, _ws = desk
    p = app.state.platform
    assert CC.look_up(p, C.ends_saying_cannot(NO_FAX), FAX).state == CC.STATE_NOTHING
    assert CC.look_up(p, C.ends_saying_cannot("I can't book flights."),
                      "book me a flight to Denver on Friday").state == CC.STATE_NOTHING
    # The reply's own words alone never bring a job the user did not ask for.
    look = CC.look_up(p, C.ends_saying_cannot("I can't merge these."), "what is the capital of France")
    assert look.state == CC.STATE_NOTHING, look


def test_a_name_and_a_file_name_are_not_the_job(desk):
    app, _ws = desk
    look = CC.look_up(app.state.platform, C.ends_saying_cannot("I can't merge Smith's report1.pdf and notes.pdf."),
                      "merge the Smith PDFs in this folder into one")
    assert look.state == CC.STATE_ADDED and look.entries[0].id == "pdf_arrange", look


#: Review finding 2: a job word the list does not know ("collate"), said by
#: the user too, used to end the look with "nothing" though the user's other
#: words ("pdfs into one file") name a tool for it.
COLLATE = "collate these pdfs into one file"
NO_COLLATE = "I can't collate PDFs."


def test_an_unknown_job_word_does_not_hide_a_tool_the_users_other_words_name(desk):
    app, _ws = desk
    p = app.state.platform
    look = CC.look_up(p, C.ends_saying_cannot(NO_COLLATE), COLLATE)
    assert look.state == CC.STATE_ADDED and "pdf_arrange" in [e.id for e in look.entries], look
    look = CC.look_up(p, C.ends_saying_cannot("I can't stitch scans here."), "stitch these scans into a single pdf")
    assert not (look.state == CC.STATE_NOTHING and look.why == "unknown"), look
    # The fax and the flight still find nothing: their job words the user
    # said are words no entry knows, or bring one word of the user's only.
    assert CC.look_up(p, C.ends_saying_cannot(NO_FAX), FAX).why == "unknown"
    assert CC.look_up(p, C.ends_saying_cannot("I can't book flights."),
                      "book me a flight to Denver on Friday").why == "unknown"


class _OneListIndex:
    """A stand-in list: a made-up "not offered" line and a made-up setting
    for the same words (review round 2: the not_offered guard)."""

    def __init__(self, entries) -> None:
        self.entries = entries

    def search(self, _query, _n):
        return [(1.0 - n / 10, e) for n, e in enumerate(self.entries)]

    def words_of(self, _entry):
        from iron_jarvis.capability_search import index as I

        return set(I.tokens("zorble widgets"))

    def unknown_words(self, _word):
        return []


def test_when_iron_jarvis_says_it_does_not_do_the_job_nothing_joins(monkeypatch):
    from iron_jarvis.capability_search import index as I

    not_offered = I.Capability(kind="not_offered", id="zorble_widgets", title="zorble widgets",
                               line="Iron Jarvis does not zorble widgets.", text="zorble widgets")
    setting = I.Capability(kind="setting", id="widget_zorbling", title="Widget zorbling", tool="config_set",
                           text="zorble widgets setting")
    monkeypatch.setattr(CC._index, "index_for", lambda _p: _OneListIndex([not_offered, setting]))
    look = CC.look_up(object(), C.Cannot(job="zorble the widgets"), "zorble the widgets for me")
    assert look.state == CC.STATE_NOTHING and look.why == "not_offered", look
    assert look.entries == []
    # The same list with the line second: the setting joins (the guard reads
    # only the BEST match).
    monkeypatch.setattr(CC._index, "index_for", lambda _p: _OneListIndex([setting, not_offered]))
    look = CC.look_up(object(), C.Cannot(job="zorble the widgets"), "zorble the widgets for me")
    assert look.state == CC.STATE_ADDED and [e.id for e in look.entries] == ["widget_zorbling"], look


#: Review round 2: the record's printed line says what really happened next,
#: by the reason of a "nothing" (an unsure one does not stand: the reply
#: goes on to the Feature lookup check).
@pytest.mark.parametrize("why,says,never", [
    ("unknown", "nothing Iron Jarvis has does that job, so the reply stands", None),
    ("not_offered", "own list says it does not do that job, so the reply stands", "nothing Iron Jarvis has"),
    ("no_place", "it has a feature for that job, but the feature could not be given in this chat",
     "nothing Iron Jarvis has"),
    ("no_match", "the reply went on to the Feature lookup check", "the reply stands"),
    ("no_words", "the reply went on to the Feature lookup check", "the reply stands"),
])
def test_the_record_line_for_nothing_says_what_happened_next(why, says, never):
    lines = U.cant_lines({"cant": {"state": "nothing", "lang": "en", "why": why}})
    assert len(lines) == 1 and says in lines[0], lines
    if never:
        assert never not in lines[0], lines


@pytest.mark.parametrize("why", ["timeout", "error"])
def test_the_record_line_for_a_failed_check_does_not_claim_the_reply_stood(why):
    lines = U.cant_lines({"cant": {"state": "failed", "lang": "en", "why": why}})
    assert "the reply went on to the Feature lookup check" in lines[0], lines
    assert "stands" not in lines[0], lines


def test_an_acronym_plural_is_a_job_word_not_a_name(desk):
    app, _ws = desk
    idx = __import__("iron_jarvis.capability_search.index", fromlist=["index_for"]).index_for(app.state.platform)
    known, _unknown, _kept = CC.job_words(idx, "collate PDFs")
    assert "pdf" in known, known


TEMPLATES = "take me to the templates page"
NO_TEMPLATES = "I can't open the templates page from here."


def test_a_job_that_lives_on_a_page_finds_the_page(desk):
    app, _ws = desk
    look = CC.look_up(app.state.platform, C.ends_saying_cannot(NO_TEMPLATES), TEMPLATES)
    assert look.state == CC.STATE_PAGE and look.page.id == "page_templates", look
    assert look.entries == []


# =========================================================================== #
# the lanes
# =========================================================================== #
class Seen(Model):
    """The scripted stand-in; ``complete`` answers the routing question with
    ``picks`` (or fails with ``fail``) when that is what it is asked."""

    def __init__(self, steps, *, picks=None, fail=None, text=None) -> None:
        super().__init__(steps)
        self.picks = picks
        self.fail = fail
        #: Plain words in place of the routing list (an unreadable answer).
        self.text = text
        self.route_calls = 0
        self.lasts: list[str] = []

    def _see(self, system, messages, tools) -> None:
        super()._see(system, messages, tools)
        last = list(messages or [])[-1:] or [None]
        self.lasts.append(str(getattr(last[0], "content", "") or ""))

    async def complete(self, **kw):
        if str(kw.get("system") or "").startswith("You route one message"):
            self.route_calls += 1
            if self.fail is not None:
                raise self.fail
            words = self.text if self.text is not None else json.dumps(self.picks or [])
            return RouteResult(LLMResponse(text=words,
                                           usage={"input_tokens": 40, "output_tokens": 2}), "claude-cli", "haiku")
        return await super().complete(**kw)

    def checks(self) -> int:
        """How many calls carried the check's note."""
        lead = CC.CHECK_NOTE.split("{found}", 1)[0]
        return sum(1 for last in self.lasts if last.startswith(lead))


def _pdfs(ws) -> None:
    from pypdf import PdfWriter

    for name in ("a.pdf", "b.pdf"):
        w = PdfWriter()
        w.add_blank_page(width=200, height=200)
        with open(ws / name, "wb") as fh:
            w.write(fh)


def _merge_if_offered(model) -> object:
    if "pdf_arrange" in model.offered[-1]:
        return _call(2, "pdf_arrange", inputs=[{"path": "a.pdf"}, {"path": "b.pdf"}],
                     output="October Management Report.pdf")
    return STILL


async def _run(app, body, model, lane: str, decision: str = "once"):
    router = app.state.platform.router
    router.stream = model.stream
    router.complete = model.complete
    cards: list = []
    if lane == "stream":
        frames = await _drive_stream(app, body, _answer(app, cards, decision))
        done = [d for ev, d in frames if ev == "done"]
        assert done, [ev for ev, _ in frames]
        return done[-1], cards
    status, raw = await _asgi_post(app, "/chat", body)
    assert status == 200, raw
    return json.loads(raw), cards


def _record(app) -> dict:
    with session_scope(app.state.platform.engine) as db:
        rows = [r for r in db.exec(select(AgentRun).where(AgentRun.session_id == "chat")) if r.understood_json]
    assert rows, "no usage row kept the record"
    return json.loads(rows[-1].understood_json)


LANES = pytest.mark.parametrize("lane", ["stream", "post"])


@pytest.mark.asyncio
async def test_1_the_october_request_gets_the_merge_tool_on_the_second_try_stream(desk):
    app, ws = desk
    _pdfs(ws)
    model = Seen([NO_MERGER, _merge_if_offered, "Done: the two documents are in one PDF now."])
    done, cards = await _run(app, _body(ws, OWNERS_MESSAGE), model, "stream")
    assert "pdf_arrange" not in model.offered[0], "the words alone must not bring it in this test"
    assert model.checks() == 1, model.lasts
    assert "pdf_arrange" in model.offered[1]
    # The usual card: a change a lookup brought is a forced, once-only card.
    assert [c["tool"] for c in cards] == ["pdf_arrange"]
    assert cards[0].get("once_only") is True
    # From the tool-call record, not the closing words.
    assert [r.ok for r in _rows(app, "pdf_arrange")] == [True]
    assert (ws / "October Management Report.pdf").is_file()
    rec = _record(app)
    assert rec["cant"]["state"] == "added" and rec["cant"]["lang"] == "en"
    assert rec["cant"]["picks"][0] == {"id": "pdf_arrange", "kind": "tool", "got": "asks"}
    lines = U.report_lines(rec)
    assert any("looked the job up itself" in line for line in lines), lines
    assert any(line.startswith("1. pdf_arrange (tool)") for line in lines), lines


@pytest.mark.asyncio
async def test_1_the_post_lane_cannot_ask_so_the_merge_tool_gets_no_place_and_is_named(desk):
    app, ws = desk
    _pdfs(ws)
    model = Seen([NO_MERGER, _merge_if_offered])
    done, _cards = await _run(app, _body(ws, OWNERS_MESSAGE), model, "post")
    assert model.checks() == 1 and len(model.offered) == 2, model.lasts
    assert "pdf_arrange" not in model.offered[1]
    assert J.WHY_CANNOT_ASK in model.lasts[1], "the model is told why it was not given the tool"
    assert _rows(app, "pdf_arrange") == []
    assert done["reply"].startswith(NO_MERGER), "the honest reply stands"
    rec = _record(app)
    assert rec["cant"]["picks"][0] == {"id": "pdf_arrange", "kind": "tool", "got": "none", "why": "cannot_ask"}


@pytest.mark.asyncio
@LANES
async def test_1_a_reader_for_the_job_joins_and_runs_in_both_lanes(desk, lane):
    app, ws = desk
    model = Seen([
        NO_WORK,
        lambda m: _call(2, "work_history", query="last week") if "work_history" in m.offered[-1] else STILL,
        "Here is the work.",
    ])
    _done, cards = await _run(app, _body(ws, WORK), model, lane)
    assert "work_history" not in model.offered[0], "the words alone must not bring it in this test"
    assert model.checks() == 1
    assert cards == [], "a reader on this PC needs no card"
    assert len([r for r in _rows(app, "work_history") if r.ok]) == 1


@pytest.mark.asyncio
@LANES
@pytest.mark.parametrize("how", ["empty", "fails"])
async def test_2_an_empty_or_failed_understanding_step_does_not_switch_the_check_off(desk, lane, how):
    app, ws = desk
    _pdfs(ws)
    app.state.platform.config.capability_route = True
    kw = {"picks": []} if how == "empty" else {"fail": RuntimeError("provider down")}
    model = Seen([NO_PREFS, lambda m: _call(2, "preference_list")
                  if "preference_list" in m.offered[-1] else STILL, "Here is what I keep."], **kw)
    await _run(app, _body(ws, PREFS, provider="claude-cli", model="haiku"), model, lane)
    assert model.route_calls == 1, "the understanding step was asked"
    assert model.checks() == 1, model.lasts
    assert len([r for r in _rows(app, "preference_list") if r.ok]) == 1
    rec = _record(app)
    assert rec["state"] == ("empty" if how == "empty" else "failed"), rec
    assert rec["cant"]["state"] == "added"


@pytest.mark.asyncio
@LANES
async def test_2_a_failed_understanding_step_no_longer_counts_as_a_look(desk, lane):
    """Finding 7, the general check: a failed routing call used to set
    ``used`` and the look-first check was not asked."""
    app, ws = desk
    app.state.platform.config.capability_route = True
    model = Seen(["Sure, that is easy to do by hand.", "KEEP"], fail=RuntimeError("provider down"))
    await _run(app, _body(ws, PREFS, provider="claude-cli", model="haiku"), model, lane)
    assert model.route_calls == 1
    assert any(last.startswith("(From Iron Jarvis, not from the user.") for last in model.lasts[1:]), model.lasts
    assert len(model.offered) == 2


@pytest.mark.asyncio
@LANES
async def test_2_an_unreadable_understanding_answer_no_longer_counts_as_a_look(desk, lane):
    """Finding 7, an UNREADABLE answer (words, no list): it comes back as an
    answer marked unreadable, not as nothing, and must not count as a look
    (``RouteFirst.answered`` reads ``readable``)."""
    app, ws = desk
    app.state.platform.config.capability_route = True
    model = Seen(["Sure, that is easy to do by hand.", "KEEP"], text="Sure.")
    await _run(app, _body(ws, PREFS, provider="claude-cli", model="haiku"), model, lane)
    assert model.route_calls == 1
    assert any(last.startswith("(From Iron Jarvis, not from the user.") for last in model.lasts[1:]), model.lasts
    assert len(model.offered) == 2
    rec = _record(app)
    assert rec["state"] == "failed" and rec.get("why") == "unreadable", rec


@pytest.mark.asyncio
@LANES
async def test_3_a_stand_in_that_says_it_cant_twice_gets_one_extra_try(desk, lane):
    app, ws = desk
    model = Seen([NO_PREFS, STILL, STILL, STILL])
    done, _cards = await _run(app, _body(ws, PREFS), model, lane)
    assert model.checks() == 1 and len(model.offered) == 2, model.lasts
    assert done["reply"].startswith(NO_PREFS), "the turn ends on its honest words"
    assert _rows(app, "preference_list") == []


@pytest.mark.asyncio
@LANES
async def test_3_after_the_extra_try_works_a_second_i_cant_is_not_checked_again(desk, lane):
    """Once per reply: the extra try calls the tool, then the reply says it
    can't once more; the check is not asked a second time."""
    app, ws = desk
    model = Seen([
        NO_PREFS,
        lambda m: _call(2, "preference_list") if "preference_list" in m.offered[-1] else STILL,
        NO_PREFS, NO_PREFS, NO_PREFS,
    ])
    await _run(app, _body(ws, PREFS), model, lane)
    assert model.checks() == 1, model.lasts
    assert len(model.offered) == 3, model.lasts
    assert len([r for r in _rows(app, "preference_list") if r.ok]) == 1


def test_another_language_with_no_job_word_read_is_not_guessed_from_the_users_words(desk):
    app, _ws = desk
    said = C.Cannot(job="zzqx vlorp", language="es")
    look = CC.look_up(app.state.platform, said, OWNERS_MESSAGE)
    assert look.state == CC.STATE_NOTHING and look.why == "no_words", look
    # The same words in English are looked up from the user's own words.
    assert CC.look_up(app.state.platform, C.Cannot(job="that"), OWNERS_MESSAGE).state == CC.STATE_ADDED


@pytest.mark.asyncio
@LANES
async def test_4_a_job_no_feature_covers_gets_no_extra_try(desk, lane):
    app, ws = desk
    model = Seen([NO_FAX, "I really cannot."])
    done, _cards = await _run(app, _body(ws, FAX), model, lane)
    assert len(model.offered) == 1, model.lasts
    assert done["reply"].startswith(NO_FAX)
    rec = _record(app)
    assert rec["cant"] == {"state": "nothing", "lang": "en", "why": "unknown"}


@pytest.mark.asyncio
@LANES
async def test_4b_an_unknown_word_with_a_tool_for_the_rest_gets_its_one_extra_try(desk, lane):
    app, ws = desk
    _pdfs(ws)
    model = Seen([NO_COLLATE, _merge_if_offered, "Done."])
    await _run(app, _body(ws, COLLATE), model, lane)
    assert model.checks() == 1, model.lasts
    assert len(model.offered) >= 2, model.lasts
    if lane == "stream":
        assert "pdf_arrange" in model.offered[1]
    else:
        assert J.WHY_CANNOT_ASK in model.lasts[1]
    assert _record(app)["cant"]["state"] == "added"


@pytest.mark.asyncio
@LANES
async def test_4c_when_the_check_finds_no_match_the_look_first_check_still_runs(desk, lane):
    """The check could not tell (no entry holds the job and the user's
    words): it does not stand in for the look-first check, which asks as it
    did before this release. Still one extra try at most."""
    app, ws = desk
    model = Seen(["I can't merge these.", "KEEP", "KEEP"])
    await _run(app, _body(ws, "what is the capital of France"), model, lane)
    assert model.checks() == 0, model.lasts
    assert len(model.offered) == 2, model.lasts
    assert model.lasts[1].startswith("(From Iron Jarvis, not from the user."), model.lasts
    rec = _record(app)
    assert rec["cant"]["why"] == "no_match"
    # The printed record says what really happened (review round 2): the
    # reply did not stand as written, it went on to be asked once more.
    lines = U.report_lines(rec)
    assert any("the reply went on to the Feature lookup check" in line for line in lines), lines
    assert not any("so the reply stands" in line for line in lines), lines


@pytest.mark.asyncio
@LANES
async def test_a_safety_refusal_gets_no_extra_try(desk, lane):
    app, ws = desk
    model = Seen(["I can't send that email without your approval.", "KEEP"])
    await _run(app, _body(ws, "email the October report to the business owner"), model, lane)
    assert model.checks() == 0
    assert "cant" not in _record(app)


@pytest.mark.asyncio
@LANES
async def test_the_check_needs_the_feature_lookup_check_setting(desk, lane):
    app, ws = desk
    app.state.platform.config.capability_look_first = False
    model = Seen([NO_PREFS, STILL])
    await _run(app, _body(ws, PREFS), model, lane)
    assert len(model.offered) == 1 and model.checks() == 0


@pytest.mark.asyncio
async def test_no_check_at_low_trust(desk):
    app, ws = desk
    model = Seen([NO_PREFS, STILL])
    router = app.state.platform.router
    router.stream = model.stream
    router.complete = model.complete
    from iron_jarvis.daemon.schemas import ChatBody

    await CT.run_chat_turn(app.state.platform, {}, ChatBody(**_body(ws, PREFS)), trust="low")
    assert model.checks() == 0 and len(model.offered) == 1


@pytest.mark.asyncio
@LANES
async def test_a_job_that_lives_on_a_page_opens_the_page_and_asks_no_more(desk, lane):
    app, ws = desk
    model = Seen([NO_TEMPLATES, "KEEP"])
    done, _cards = await _run(app, _body(ws, TEMPLATES), model, lane)
    # The page door, built from the page table, never from the model's words;
    # a page needs no second model call.
    from iron_jarvis.daemon import pages as PG

    assert PG.door_for("page_templates") in done["doors"], done["doors"]
    assert len(model.offered) == 1 and model.checks() == 0, model.lasts
    assert done["reply"].startswith(NO_TEMPLATES)
    rec = _record(app)
    assert rec["cant"]["state"] == "page" and rec["cant"]["page"] == "page_templates", rec["cant"]
