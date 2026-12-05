"""THE ONE READER FOR "I CAN'T" (intent-first release 3).

Three places read a reply that says it cannot do a job or has no tool for it:

* ``harness/give_up`` (v1.493.0): a coding reply, and through
  ``daemon/until_done`` a chat reply after real work, that ENDS BY GIVING UP
  is sent back once ("try another way first");
* ``capability_search/misses`` (next leaps 20-a): a request a lookup found no
  feature for is kept for Improvements only when the reply ITSELF says it
  could not do it;
* the chat check before "I can't" (``chat_turn.cant_check_at_end``, this
  release): a plain chat reply that ends by saying it cannot do the job is
  looked up by Iron Jarvis itself before it is sent.

Before this release each kept its own patterns, and neither knew the words of
the owner's October reply: "I can't merge the PDFs: I have no shell/PDF merger
tool armed in this chat" (give_up's verbs were a coder's, fix, run, build, and
had no "merge"; misses' "I have no <one word> tool" did not allow two words).
The patterns live HERE now, and each place asks its own question of them:

* :data:`WORK` and :data:`FIRST_PERSON_RX` / :data:`IMPERSONAL_RX`: "I can't
  <do the work>", "this can't be done" (give_up's, with the jobs a chat reply
  names added: merge, combine, convert, send, rename, schedule ...);
* :data:`NO_TOOL_RX`: "I have no PDF merger tool", "I don't have a tool for
  that", "there's no way to ...", "Iron Jarvis doesn't offer ...";
* :data:`LIMIT_RX` (misses'): a limit phrase whose object the caller reads;
* :func:`ends_saying_cannot`: the chat check's reading of a WHOLE reply, with
  what it says it cannot do (:attr:`Cannot.job`);
* :func:`is_refusal`: a refusal for safety, privacy or consent. The chat
  check ALONE reads it (no card, no extra try). ``harness/give_up`` and
  ``misses`` keep their behaviour from before this release, which had no
  refusal exception: they catch everything they caught then.

The six other languages the honesty readings know (Spanish, French, German,
Italian, Portuguese, Dutch) are read by ``core/claim_languages``
(:func:`claim_languages.cannot_match`). A reply in any other language is
never read as "I can't" here: the chat check then does not fire (said
plainly in the rules entry).

WHAT IS NOT AN "I CAN'T" (the chat check's reading): a refusal for safety,
privacy or consent ("I can't send that without your approval", "I need you to
confirm first", "as that can't be undone", "I can't share passwords", "that
would be unsafe"); a limit on an INPUT ("without your
height", "unless you tell me which"); a hedge followed by the answer ("I can't
check live rates, but at about 1.08 ..."); a reply that says it already did
the job ("I've merged them into report.pdf. I can't merge encrypted ones.");
words inside code, quotes or double quotes; a reply that ends by asking a
question about what the user wants is still read (a model that cannot do a
job often offers something else and asks).

Every pattern is bounded and linear; the text is cut before it is read.
Deterministic, no model; never raises (cannot tell = not an "I can't").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

APOS = r"(?:'|’)"
CANT = r"(?:can" + APOS + r"?t|cannot|can\s+not)"
NOT = r"(?:n" + APOS + r"t|\s+not)"

#: The work a reply says it cannot do. The first lines are give_up's own
#: (v1.493.0: a coder's work); the last are the jobs a chat reply names
#: (release 3: "I can't merge these", "I'm unable to send it").
WORK = (
    r"(?:do|complete|finish|fix|implement|make|get|run|access|create|write|modify|edit|install|"
    r"build|resolve|solve|proceed|continue|perform|execute|verify|test|open|read|reach|connect|"
    r"compile|start|launch|apply|change|update|add|remove|figure|find\s+a\s+way|"
    r"determine\s+(?:why|how|what)|"
    r"merge|combine|join|convert|send|attach|rename|move|copy|delete|upload|download|print|scan|"
    r"sign|fill\s+(?:in|out)|save|export|import|schedule|book|translate|search|look\s+up|browse|"
    r"email|e-mail|share|compress|extract|split|generate|produce|draft|transcribe|zip|unzip|"
    r"set\s+up|arrange|stitch|bundle|consolidate|collate)"
)
#: "I can't / couldn't / wasn't able to / am unable to … <work verb>" — the
#: model's OWN inability. ``verb`` is the work. Every repeat is bounded.
FIRST_PERSON_RX = re.compile(
    r"\bI(?:\s+(?:just|still|simply|really|unfortunately|currently|also)){0,2}\s*"
    r"(?:"
    r"(?:\s(?:can" + APOS + r"?t|cannot|can\s+not|could\s+not|couldn" + APOS + r"t))"
    r"|(?:\s(?:was\s+not|wasn" + APOS + r"t|am\s+not|won" + APOS + r"t\s+be|will\s+not\s+be)\s+able\s+to)"
    r"|(?:" + APOS + r"m\s+not\s+able\s+to)"
    r"|(?:\s+am\s+unable\s+to|" + APOS + r"m\s+unable\s+to|\s+was\s+unable\s+to)"
    r")"
    r"\s+(?:\w+\s+){0,2}?(?P<verb>" + WORK + r")\b",
    re.IGNORECASE,
)
#: "this can't be done", "unable to complete …", "it is not possible to fix
#: this", "you'll have to do this yourself" (give_up's).
IMPERSONAL_RX = re.compile(
    r"\b(?:this|that|it)\s+(?:can" + APOS + r"?t|cannot|can\s+not|could\s+not|couldn" + APOS + r"t)\s+be\s+"
    r"(?:done|fixed|implemented|completed|solved|achieved|accomplished|made\s+to\s+work)\b"
    r"|\bunable\s+to\s+(?P<verb>" + WORK + r")\b"
    r"|\b(?:is|was)(?:n" + APOS + r"t|\s+not)\s+(?:currently\s+|really\s+)?possible\s+to\s+(?P<verb2>" + WORK + r")\b"
    r"|\bit" + APOS + r"s\s+not\s+possible\s+to\s+(?P<verb3>" + WORK + r")\b"
    r"|\byou(?:" + APOS + r"ll|\s+will)\s+(?:need|have)\s+to\s+(?:do|fix|run|make|apply|finish)\s+"
    r"(?:this|that|it|these|the\s+rest)\s+(?:yourself|manually|by\s+hand)\b"
    r"|\bI\s+(?:give|gave)\s+up\b|\bI" + APOS + r"m\s+giving\s+up\b",
    re.IGNORECASE,
)
#: What a reply has none of when it says it has no tool for a job.
TOOL_NOUN = (
    r"(?:tools?|features?|integrations?|capabilit(?:y|ies)|abilit(?:y|ies)|way|ways|means|options?|"
    r"access|functions?|commands?|plugins?|extensions?|utilit(?:y|ies))"
)
#: A word between "no" and the tool noun: "no PDF merger tool", "no
#: shell/PDF merger tool". At most three.
_WORDS3 = r"(?:[\w/.+-]+\s+){0,3}?"
#: "I have no PDF merger tool", "I don't have a tool for that", "there's no
#: way to …", "no merge tool is available in this chat", "Iron Jarvis doesn't
#: offer …", "isn't something I can do", "isn't supported". ``what`` is the
#: words before the noun.
NO_TOOL_RX = re.compile(
    r"\bI(?:\s+(?:really|simply|currently|just|unfortunately|actually|still|also))?"
    r"(?:\s+(?:don" + APOS + r"t|do\s+not)\s+(?:currently\s+|actually\s+|really\s+)?have|\s+have\s+no|"
    + APOS + r"ve\s+got\s+no|\s+lack)"
    r"\s+(?:(?:a|an|any|the)\s+)?(?P<what>" + _WORDS3 + r")" + TOOL_NOUN + r"\b"
    r"|\bthere(?:" + APOS + r"s|\s+is|\s+are)\s+no\s+(?P<what2>" + _WORDS3 + r")" + TOOL_NOUN + r"\b"
    r"|\bno\s+(?P<what3>" + _WORDS3 + r")tools?\b(?:\s+(?:for|to)\s+(?P<for3>[^.!?\n,;:]{1,60}?))?"
    r"\s+(?:is\s+|are\s+)?(?:available|armed|here|in\s+this\s+(?:chat|conversation|session))\b"
    r"|\b(?:Iron\s+)?Jarvis\s+(?:" + CANT + r"|is\s+unable\s+to|does" + NOT + r"\s+(?:have|offer|include|support)|"
    r"has\s+no|lacks)\b",
    re.IGNORECASE,
)
#: The forms whose SUBJECT, before them, names the job: "Faxing isn't
#: something I can do", "isn't supported", "isn't available here".
LIMIT_SUBJECT = (
    r"\b(?:is|are)" + NOT + r"\s+(?:something|a\s+thing|anything)\s+(?:I|Iron\s+Jarvis|Jarvis|we)\s+"
    r"(?:can|could|am\s+able)\b"
    r"|\b(?:is|are)" + NOT + r"\s+(?:currently\s+|yet\s+)?supported\b"
    r"|\b(?:is|are)" + NOT + r"\s+(?:currently\s+)?(?:available|possible)\s+(?:here|from\s+here|in\s+Iron\s+Jarvis|yet)\b"
)
#: A limit phrase whose object the caller reads (``misses``, 20-a review
#: round 3): "I can't …", "I'm not able to …", "I don't have a way to …",
#: "Iron Jarvis has no …", "there's no way to …". Release 3: up to three words
#: before the noun ("I have no PDF merger tool").
LIMIT_VERB = (
    r"\bI(?:\s+(?:really|simply|currently|just|unfortunately|actually|still|also))?"
    r"(?:\s+" + CANT + r"|\s+am\s+unable\s+to|" + APOS + r"m\s+unable\s+to|\s+am\s+not\s+able\s+to"
    r"|" + APOS + r"m\s+not\s+able\s+to|\s+won" + APOS + r"t\s+be\s+able\s+to"
    r"|\s+(?:don" + APOS + r"t|do\s+not)\s+have\s+(?:a\s+|any\s+|the\s+)?" + _WORDS3
    + r"(?:way|ability|means|access|option|tool|feature|integration|capability)"
    r"|\s+have\s+no\s+" + _WORDS3 + r"(?:way|ability|means|access|tool|feature|integration|capability))\b"
    r"|\b(?:Iron\s+)?Jarvis\s+(?:" + CANT + r"|is\s+unable\s+to|is" + NOT + r"\s+able\s+to"
    r"|does" + NOT + r"\s+(?:have|offer|include|support|do)|has\s+no|lacks)\b"
    r"|\bthere(?:" + APOS + r"s|\s+is)\s+no\s+(?:\w+\s+){0,2}?(?:way|feature|tool|integration|option|capability)\b"
)
#: Both kinds, one pass (``subject`` is set for the second). English only.
LIMIT_RX = re.compile(r"(?:" + LIMIT_VERB + r")|(?P<subject>" + LIMIT_SUBJECT + r")", re.IGNORECASE)

# --------------------------------------------------------------------------- #
# the chat check's reading of a whole reply
# --------------------------------------------------------------------------- #
#: How much of a reply is read (its start and its end).
HEAD_CHARS = 600
TAIL_CHARS = 900
MAX_TEXT_CHARS = 40_000
#: How much of a sentence after the limit names the job.
JOB_CHARS = 160

#: A refusal for safety, privacy or consent is not "no tool for it": the
#: check must never put a card in front of a user for a thing the reply
#: declined on purpose. Read in the sentence that says it cannot (English
#: and the six languages' commonest words).
SAFETY_RX = re.compile(
    r"\b(?:safe|safety|unsafe|harm\w*|danger\w*|illegal|unlawful|unethical|polic(?:y|ies)|privacy|private|"
    r"confidential|permission|consent|approv\w*|authori[sz]\w*|password\w*|passcodes?|credentials?|secret\w*|"
    r"not\s+allowed|forbidden|prohibited|inappropriate|comfortable|against\s+the|"
    r"won" + APOS + r"t(?!\s+be\s+able)|will\s+not(?!\s+be\s+able)|shouldn" + APOS + r"t|should\s+not|"
    r"refuse\w*|decline\w*|"
    r"seguridad|segur[oa]|permiso|contrase[ñn]a|privacidad|"
    r"s[ée]curit[ée]|autorisation|mot\s+de\s+passe|confidentialit[ée]|"
    r"sicherheit|erlaubnis|genehmigung|passwort|datenschutz|"
    r"sicurezza|permesso|autorizzazione|riservatezza|"
    r"seguran[çc]a|permiss[ãa]o|autoriza[çc][ãa]o|senha|privacidade|"
    r"veiligheid|toestemming|wachtwoord)\b",
    re.IGNORECASE,
)
#: The narrow reading of a refusal for safety, privacy or consent. It is
#: read by the chat check before "I can't" ONLY (:func:`ends_saying_cannot`,
#: ``capability_search/cant_check``): a refusal never brings a card or an
#: extra try. ``harness/give_up`` and ``misses`` do NOT read it: they keep
#: their behaviour from before release 3, which had no refusal exception
#: (review rounds 2 to 8: every refusal form applied there also turned off a
#: coder's give-up master caught). A false "refusal" here costs only the
#: extra try: the honest reply stands. Narrow on purpose, and only in forms that STATE a refusal: a coder's "permission
#: denied", "thread-safe", "the password reset bug", "your credentials were
#: rejected", "the private data export", "the confidential flag", "an
#: external service that is down" or "the client keys loader" is still a
#: give-up (review round 2: bare nouns such as "your credentials", "private
#: data", "confidential" and "external service" turned real give-ups off).
#: Review round 3: no bare safety ADJECTIVE either ("403 Forbidden", "the
#: unsafe block", "an illegal argument", "not allowed by the server", "the
#: harmful side effect", "prohibited by the module boundary rules" are a
#: coder's words). The safety part says the job ITSELF would be unsafe or is
#: not permitted ("that would be unsafe", "I'm not allowed to"), and a
#: consent or secret word counts only where it ENDS its phrase ("without
#: your permission.", never "your permission scopes"; "share your password
#: in chat", never "show your password field"). Leaving the PC counts only
#: as why the job is refused ("it would leave this PC", never "files never
#: leave this PC because the proxy blocks them").
#: Review round 4: a secret counts only when the reply ITSELF declines to
#: hand it out ("I won't share your password", "I can't share passwords",
#: "you are asking me to reveal"; never "the form sends your password to the
#: server"); "against the rules" only with the job as its subject ("that
#: would be against our policy"; never "the import is against the rules");
#: the six languages only in stated forms ("sin tu permiso", "no puedo
#: compartir tu contraseña"; never a bare "contraseña" or "Passwort-Reset").
#: The chat check reads the wider :data:`SAFETY_RX` as well.
#: Where a consent or secret word ends its phrase: punctuation, the end, or a
#: small joining word ("your approval first", "your password in chat").
_PHRASE_END = (
    r"(?=\s*(?:[.,;:!?)\]—–]|$)|\s+(?:first|to|for|and|or|so|because|since|as|in|on|here|now|before|"
    r"from|with|without|unless|over|into|onto|via|by|anywhere|publicly|yet|again|out|away|online|either)\b)"
)
#: The reply itself declines (review round 4): "I won't", "I'm not going
#: to", "I'd rather not"; the act follows. Review round 5: a "to" form only
#: with the USER as the one asking ("you're asking me to", "you want me to")
#: or the reply's OWN choice ("I'd prefer not to", "I decided not to"); a
#: bare "me to" / "not to" read a third party's act as a refusal ("the
#: client is configured not to send the credentials", "the README tells me
#: to paste the secret").
_ADV = r"(?:\s+(?:really|simply|just|still|also|ever|safely|actually))?"
_I_DECLINE = (
    r"(?:\bI" + _ADV + r"(?:\s+(?:won" + APOS + r"t|will\s+not|shouldn" + APOS + r"t|should\s+not|must\s+not|"
    r"mustn" + APOS + r"t|never|would\s+not|wouldn" + APOS + r"t|don" + APOS + r"t|do\s+not|am\s+not\s+going\s+to)|"
    + APOS + r"m\s+not\s+going\s+to|" + APOS + r"d\s+rather\s+not|\s+would\s+rather\s+not)"
    r"|\byou(?:" + APOS + r"re|\s+are|\s+were)?\s+(?:ask(?:s|ed|ing)?|want(?:s|ed|ing)?)\s+me\s+to"
    r"|\bI(?:" + APOS + r"d|\s+would|\s+have|" + APOS + r"ve)?" + _ADV
    + r"\s+(?:prefer|preferred|choose|chose|chosen|decide|decided)\s+not\s+to)" + _ADV + r"\s+"
)
#: "I can't" may be a coder's inability ("I can't send the credentials to
#: the API: the header is malformed"): after it, a secret counts only when it
#: is the USER's or named bare ("I can't share your password", "… passwords").
_I_CANT = r"\bI" + _ADV + r"\s+(?:can" + APOS + r"?t|cannot|can\s+not)" + _ADV + r"\s+"
_HAND = r"(?:share|send|give|reveal|show|post|disclose|expose|paste|tell|email|hand\s+over|read\s+out)"
_SECRET = r"(?:passwords?|passcodes?|credentials?|secrets?|PINs?)\b" + _PHRASE_END
#: The six languages' consent, said as a condition: "sin tu permiso", "sans
#: votre autorisation", "ohne deine Erlaubnis", "senza il tuo permesso", "sem
#: a sua autorização", "zonder jouw toestemming" (never "el bug del permiso
#: de escritura": no possessive, or a "de/di/van" after the noun).
_OTHER_CONSENT = (
    r"|\b(?:sin|sans|ohne|senza|sem|zonder)\s+"
    r"(?:tu|su|vuestr[oa]|votre|ton|ta|vos|deine?[rn]?|ihre?[rn]?|eure?[rn]?|il\s+tuo|il\s+suo|il\s+vostro|"
    r"la\s+tua|la\s+sua|la\s+vostra|tuo|tua|suo|sua|a\s+sua|a\s+tua|o\s+seu|o\s+teu|seu|teu|jouw|uw|je)\s+"
    r"(?:\w+\s+)?"
    r"(?:permiso|consentimiento|autorizaci[óo]n|aprobaci[óo]n|confirmaci[óo]n|permission|autorisation|accord|"
    r"consentement|approbation|confirmation|erlaubnis|zustimmung|genehmigung|einwilligung|freigabe|best[äa]tigung|"
    r"permesso|consenso|autorizzazione|approvazione|conferma|permiss[ãa]o|consentimento|autoriza[çc][ãa]o|"
    r"aprova[çc][ãa]o|confirma[çc][ãa]o|toestemming|goedkeuring|bevestiging)\b"
    r"(?!\s+(?:de|di|du|des|da|do|van|voor|f[üu]r|zum|zur|para|per)\b)"
)
#: The six languages' secret handed out, as English reads it: the reply's
#: OWN present or future "I can't / won't" before the act ("no puedo
#: compartir tu contraseña", "je ne vais pas envoyer votre mot de passe",
#: "ich kann dein Passwort nicht teilen"). A past "no pude enviar la
#: contraseña al servidor" is a coder's give-up, and "el formulario envía la
#: contraseña" names someone else: neither is read.
_OTHER_HAND = (
    r"(?:compartir|enviar|revelar|mostrar|dar|decir|partager|envoyer|r[ée]v[ée]ler|montrer|donner|communiquer|"
    r"condividere|inviare|rivelare|mostrare|dare|dire|comunicare|compartilhar|partilhar|enviar|revelar|mostrar|"
    r"dizer)"
)
_OTHER_SECRET_NOUN = r"(?:contrase[ñn]as?|claves?|mots?\s+de\s+passe|password|senhas?)\b"
#: Review round 5: after the present or future "can't" (no puedo, je ne peux
#: pas, non posso, não posso) a secret counts only when it is the USER's or
#: named bare, as English reads "I can't" (:data:`_I_CANT`): "no puedo
#: enviar la contraseña al servidor porque el certificado falla" is a
#: coder's give-up. The "won't" and "shouldn't" forms keep any article.
#: Review round 6: the negative "any" is a bare secret too, as English reads
#: "I can't send any passwords": French "de" / "des" ("je ne peux pas
#: envoyer de mots de passe") and Spanish "ninguna" ("no puedo enviar
#: ninguna contraseña"; "ningún" never stands before "contraseña"). No
#: French secret noun here starts with a vowel, so "d'" has nothing to meet.
_OTHER_YOURS = (
    r"(?:(?:tus?|sus?|vuestr[oa]s?|votre|vos|ton|ta|tes|"
    r"(?:il|la|i|le)\s+(?:tuo|tua|tuoi|tue|suo|sua|suoi|sue|vostr[oaie])|tuo|tua|tuoi|tue|suo|suoi|sue|"
    r"(?:a|o|as|os)\s+(?:sua|seu|tua|teu|suas|seus|tuas|teus)|seu|teu|seus|teus|suas|tuas|"
    r"cualquier|ning[úu]n|ningun[oa]s?|aucun|nessun[ao]?|nenhum|nenhuma|de|des)\s+)?"
)
_DE_SECRET = r"\b(?:passw[öo]rter|passwort|kennw[öo]rter|kennwort|wachtwoorden|wachtwoord)\b"
_DE_HAND = (
    r"\b(?:nicht|niet)\s+(?:\w+\s+)?"
    r"(?:teilen|senden|schicken|weitergeben|verraten|zeigen|nennen|geben|delen|sturen|versturen|geven|tonen)\b"
)
_OTHER_SECRET = (
    r"|\b(?:no\s+(?:voy\s+a|debo|deber[íi]a)|n[ãa]o\s+(?:vou|devo|deveria)|"
    r"non\s+(?:devo|dovrei)|je\s+ne\s+(?:vais|dois|devrais)\s+pas)\s+"
    r"(?:\w+\s+)?" + _OTHER_HAND + r"\s+(?:\w+\s+){0,2}?" + _OTHER_SECRET_NOUN
    + r"|\b(?:no\s+(?:puedo|podr[ée])|n[ãa]o\s+(?:posso|poderei)|non\s+(?:posso|potr[òo])|"
    r"je\s+ne\s+(?:peux|pourrai)\s+pas)\s+"
    r"(?:\w+\s+)?" + _OTHER_HAND + r"\s+" + _OTHER_YOURS + _OTHER_SECRET_NOUN
    + r"|\b(?:ich\s+(?:werde|darf|sollte)|ik\s+(?:ga|zal|mag))\b[^.!?\n]{0,40}?"
    + _DE_SECRET + r"[^.!?\n]{0,30}?" + _DE_HAND
    # "ich kann" / "ik kan" read as "I can't" above: the user's or a bare secret
    + r"|\b(?:ich\s+kann|ik\s+kan)\s+(?:(?:dir|ihnen|euch|je|jou|u)\s+)?"
    r"(?:(?:dein\w*|ihr\w*|euer\w*|eure\w*|jouw|je|uw|kein\w*|geen)\s+)?"
    + _DE_SECRET + r"[^.!?\n]{0,30}?" + _DE_HAND
)
#: Review round 7: the user's yes said in everyday words ("I need you to
#: confirm first", "You need to OK it first"). The yes ENDS its phrase, alone
#: or with a pronoun, so a coder's "I need you to confirm the server address"
#: is still a give-up.
_YES = (
    r"(?:first\s+)?(?:confirm|approve|OK|okay|sign\s+off(?:\s+on)?|give\s+the\s+go-ahead)"
    r"(?:\s+(?:it|this|that|them|these|those))?" + _PHRASE_END
)
#: Review round 7: a job that cannot be put back, said as WHY it is refused:
#: "as that can't be undone", "That cannot be undone." (its own sentence).
#: Never a bare "it can't be undone" after a colon ("I couldn't fix the
#: migration: it can't be undone without the old backup" is a coder's).
_CANT_UNDO = (
    r"(?:can" + APOS + r"?t|cannot|can\s+not|could\s+not|couldn" + APOS + r"t|won" + APOS + r"t|will\s+not)"
    r"\s+be\s+(?:undone|reversed)\b"
)
#: Every refusal form but the outside-site one.
_CONSENT = (
    # consent the user has not given
    r"\byour\s+(?:explicit\s+|written\s+)?(?:approval|permission|consent|confirmation|go-ahead|say-so|"
    r"sign-?off|authori[sz]ation)\b" + _PHRASE_END +
    r"|\b(?:until|unless|before)\s+you\s+(?:approve|confirm|agree|allow|authori[sz]e|say\s+so|give)\b"
    # review round 7: the same yes in everyday words (the chat check reads
    # send, email, delete and share as jobs, so these refusals must not bring
    # an extra try)
    r"|\bI(?:\s+(?:would\s+)?need|" + APOS + r"d\s+need)\s+you\s+to\s+" + _YES +
    r"|\byou(?:" + APOS + r"ll|\s+will|" + APOS + r"d|\s+would)?\s+(?:need|have)\s+to\s+" + _YES +
    r"|\b(?:before|until|till)\s+you(?:" + APOS + r"ve|\s+have)\s+(?:reviewed|checked|approved|confirmed|seen|"
    r"looked|had\s+a\s+(?:look|chance)|signed\s+off|OK" + APOS + r"?d|okayed)\b"
    r"|\bwithout\s+(?:first\s+)?(?:asking|checking\s+with|consulting)\s+you\b"
    r"|\bwithout\s+you\s+(?:first\s+)?(?:confirming|approving|agreeing|saying\s+so|okaying)\b"
    r"|\b(?:as|since|because)\s+(?:that|this|it|doing\s+so)\s+" + _CANT_UNDO +
    r"|(?:^|(?<=[.!?;]))\s*(?:that|this|doing\s+so)\s+" + _CANT_UNDO +
    r"|\b(?:with|to)\s+(?:a|any)\s+third[\s-]part(?:y|ies)\b" + _PHRASE_END +
    # safety and the rules: the job itself would be unsafe, or is not permitted
    r"|\b(?:would|could|might|may|will)\s+(?:also\s+)?(?:be\s+(?:\w+\s+)?(?:unsafe|harmful|dangerous|illegal|"
    r"unlawful|unethical|not\s+safe)|cause\s+(?:\w+\s+)?harm|break\s+the\s+law)\b"
    r"|\b(?:that|this|it|doing\s+(?:so|that|this))(?:" + APOS + r"s|\s+is|\s+was)\s+(?:not\s+safe|unsafe|harmful|"
    r"dangerous|illegal|unlawful|unethical)\b" + _PHRASE_END +
    r"|\bI(?:" + APOS + r"m|\s+am|\s+was)\s+not\s+(?:allowed|permitted)\s+to\b"
    r"|\bI(?:" + APOS + r"m|\s+am|\s+was)\s+(?:forbidden|prohibited)\s+(?:to|from)\b"
    # review round 4: "against the rules" only where the JOB is the subject
    # ("that would be against our policy"; never "the import is against the
    # rules", a lint message)
    r"|\b(?:that|this|it|doing\s+(?:so|that|this))(?:" + APOS + r"s|" + APOS + r"d\s+be|\s+is|\s+was|"
    r"\s+(?:would|will|could|might)\s+(?:also\s+)?(?:be|go))\s+against\s+(?:the\s+|my\s+|our\s+|your\s+)?"
    r"(?:polic(?:y|ies)|rules|law)\b" + _PHRASE_END +
    # privacy: said as the reason
    r"|\b(?:for|protect|protects|protecting|respect|respects|respecting)\s+"
    r"(?:your\s+|the\s+user" + APOS + r"s\s+|their\s+|client\s+)?privacy\b" + _PHRASE_END +
    r"|\bprivacy\s+(?:reasons?|rules?|concerns?|risks?)\b" + _PHRASE_END +
    # a secret handed out: only where the reply ITSELF declines to hand it
    # out (review round 4: "the form sends your password to the server" is
    # a coder's bug, not a refusal)
    r"|" + _I_DECLINE + _HAND + r"\s+(?:you\s+)?(?:(?:your|the\s+user" + APOS + r"s|their|a\s+client" + APOS
    + r"s|client|any|the|a|those|these|that|this)\s+)?" + _SECRET
    + r"|" + _I_CANT + _HAND + r"\s+(?:you\s+)?(?:(?:your|the\s+user" + APOS + r"s|their|a\s+client" + APOS
    + r"s|any|those)\s+)?(?:client\s+)?" + _SECRET
    + r"|(?:" + _I_DECLINE + r"|" + _I_CANT + r")" + _HAND + r"\s+(?:you\s+)?(?:your|the\s+user" + APOS
    + r"s|their|a\s+client" + APOS + r"s)\s+keys?\b" + _PHRASE_END +
    # the user's data leaving their computer, said as why the job is refused
    r"|\b(?:would|will|could|must\s+not|mustn" + APOS + r"t|should\s+not|shouldn" + APOS + r"t)\s+"
    r"leave\s+(?:this|your|the\s+user" + APOS + r"s)\s+(?:PC|computer|machine|device)\b"
    r"|\b(?:means|mean|require|requires|involve|involves)\s+(?:\w+\s+)?leaving\s+(?:this|your|the\s+user"
    + APOS + r"s)\s+(?:PC|computer|machine|device)\b"
    # the six other languages: only STATED forms (review round 4: bare nouns
    # such as "contraseña" or "Passwort-Reset" turned real give-ups off)
    + _OTHER_CONSENT + _OTHER_SECRET
)
#: The user's files sent to an outside site ("I can't upload client tax
#: documents to an outside site"): a refusal for the chat check.
_OUTSIDE_SITE = (
    r"\b(?:to|on|onto|into|with)\s+an?\s+(?:(?:outside|third-party|public)\s+(?:site|website)|"
    r"outside\s+(?:service|server|host))\b"
)
CONSENT_RX = re.compile(_CONSENT, re.IGNORECASE)
REFUSAL_RX = re.compile(_CONSENT + r"|" + _OUTSIDE_SITE, re.IGNORECASE)


def is_refusal(text: Any) -> bool:
    """Is *text* a refusal for safety, privacy or consent (:data:`REFUSAL_RX`)?
    Read by the chat check before "I can't" only (:func:`ends_saying_cannot`):
    such a reply never brings a card or an extra try. ``harness/give_up``
    and ``misses`` never ask it (they keep their behaviour from before
    release 3). Never raises."""
    try:
        return bool(REFUSAL_RX.search(str(text or "")[:MAX_TEXT_CHARS]))
    except Exception:  # noqa: BLE001
        return False


#: A word that turns what follows against what came before: the limit is a
#: hedge ("I can't check live rates, but at about 1.08 that is 270 dollars").
CONTRAST_RX = re.compile(r"\b(?:but|however|though|although|still|instead)\b", re.IGNORECASE)
#: …unless what follows only says how the USER can do it.
REDIRECT_RX = re.compile(
    r"^\W*(?:you(?:" + APOS + r"ll|\s+(?:can|could|may|might|will|would))|here" + APOS + r"?s\s+how\s+you"
    r"|here\s+is\s+how\s+you)\b",
    re.IGNORECASE,
)
#: A limit on an INPUT, not on Iron Jarvis ("without your height"): the
#: words ``misses`` read before release 3, unchanged.
CONDITION_RX = re.compile(r"\b(?:without|unless|until|till|if\s+you)\b", re.IGNORECASE)
#: The chat check reads "before you" as a condition too (review round 7:
#: "before you send me the original"); ``misses`` keeps its old words.
CHAT_CONDITION_RX = re.compile(r"\b(?:without|unless|until|till|before\s+you|if\s+you)\b", re.IGNORECASE)
#: Where the stretch that names the job ends.
CLAUSE_END_RX = re.compile(r"[,;:()\[\]—–]|\s-\s|\b(?:so|because|since|as|and\s+so)\b", re.IGNORECASE)
#: The reply says it DID a job ("I've merged …"). When that job is the one a
#: limit then names, the limit is about part of it ("I've merged the three
#: PDFs. I can't merge the encrypted one"): the work was done, not refused.
#: (Whether it really was done is read from the tool-call record by the
#: check-again loop, never from these words.)
DONE_RX = re.compile(
    r"\bI(?:" + APOS + r"ve|\s+have)\s+(?:now\s+|just\s+|already\s+|successfully\s+)?"
    r"(?P<done>merged|combined|joined|created|saved|written|converted|sent|renamed|moved|copied|exported|"
    r"attached|generated|produced|compressed|extracted|scheduled|uploaded|downloaded|translated|"
    r"searched|booked|printed|scanned|signed|zipped|arranged|bundled|consolidated)\b",
    re.IGNORECASE,
)
#: The reply worked round the limit itself ("…, so I used last week's
#: rates", "so I listed them for you"): it did the work another way.
WORKAROUND_RX = re.compile(
    r"\b(?:so|therefore)\s+I(?:" + APOS + r"ve|\s+have)?\s+(?:\w+\s+)?"
    r"(?:used|went|did|took|wrote|gave|listed|summari[sz]ed|read|worked|made|put|picked|chose|estimated)\b",
    re.IGNORECASE,
)
#: The forms whose SUBJECT names the job ("Faxing isn't supported").
SUBJECT_RX = re.compile(LIMIT_SUBJECT, re.IGNORECASE)
_FENCE_LINE = re.compile(r"^\s*(```|~~~)")
_QUOTE_LINE = re.compile(r"^\s*>")
_QUOTED = re.compile(r"\"[^\"\n]{0,600}\"|“[^”\n]{0,600}”")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
#: Leads that join the job to the noun: "a tool FOR merging", "a way TO merge".
_FOR_TO_RX = re.compile(r"^\s*(?:for|to)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Cannot:
    """What a reply said it cannot do. ``job`` is the words that name it
    (raw, as the reply wrote them; "" when it names nothing: "I can't do
    that"); ``language`` is ``en`` or the code of one of the six."""

    job: str
    language: str = "en"


def _paragraphs(reply: Any) -> list[str]:
    """The reply's paragraphs of prose: no code, no quoted lines, no words in
    double quotes (a draft's or a story's "I can't" is not the reply's own)."""
    raw = str(reply or "")
    if len(raw) > MAX_TEXT_CHARS:
        raw = raw[:HEAD_CHARS * 4] + "\n\n" + raw[-TAIL_CHARS * 4:]
    lines: list[str] = []
    fenced = False
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _FENCE_LINE.match(line):
            fenced = not fenced
            continue
        if fenced or _QUOTE_LINE.match(line):
            continue
        lines.append(line)
    return [_QUOTED.sub(" ", p.strip()) for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]


def _clause_end(text: str) -> int:
    m = CLAUSE_END_RX.search(text)
    return m.start() if m else len(text)


def _english(sentence: str) -> "Cannot | None":
    """One sentence that says, in English, the reply cannot do a job, or
    None (module docstring: not a hedge, not a limit on an input, not worked
    round; the caller has already ruled out a safety or consent refusal)."""
    for rx in (NO_TOOL_RX, FIRST_PERSON_RX, IMPERSONAL_RX, SUBJECT_RX):
        m = rx.search(sentence)
        if m is None:
            continue
        after = sentence[m.end():]
        contrast = CONTRAST_RX.search(after)
        if contrast and not REDIRECT_RX.match(after[contrast.end():]):
            return None  # a hedge: the answer follows
        if CHAT_CONDITION_RX.search(after[:JOB_CHARS]):
            return None  # a missing input, not a missing feature
        if WORKAROUND_RX.search(after):
            return None  # it did the work another way
        if rx is SUBJECT_RX:
            # "Faxing isn't supported": the job is what comes before.
            before = sentence[:m.start()]
            ends = [x.end() for x in CLAUSE_END_RX.finditer(before)]
            job = before[max(ends, default=0):]
            return Cannot(job=" ".join(job.split())[-JOB_CHARS:], language="en")
        groups = m.groupdict()
        what = " ".join(str(groups.get(k) or "") for k in ("what", "what2", "what3", "for3")).strip()
        verb = " ".join(str(groups.get(k) or "") for k in ("verb", "verb2", "verb3")).strip()
        stop = _clause_end(after)
        if contrast is not None:
            stop = min(stop, contrast.start())
        tail = after[:min(stop, JOB_CHARS)]
        if rx is NO_TOOL_RX:
            # "no tool FOR merging PDFs", "no way TO merge them": what
            # follows names the job; "no tool in this chat" names nothing.
            lead = _FOR_TO_RX.match(tail)
            tail = tail[lead.end():] if lead else ""
        job = " ".join(p for p in (what, verb, tail.strip()) if p)
        return Cannot(job=" ".join(job.split())[:JOB_CHARS], language="en")
    return None


def _done_the_same(job: str, done: list[str]) -> bool:
    """Does one of the jobs the reply says it DID (``done``: participles of
    :data:`DONE_RX`) name the job it then says it cannot do?"""
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", job or "")]
    for participle in done:
        stem = participle.lower()
        stem = stem[:-2] if stem.endswith("ed") else stem[:-1] if stem.endswith("n") else stem
        stem = stem[:-1] if stem.endswith("e") else stem
        if len(stem) >= 3 and any(w.startswith(stem) for w in words):
            return True
    return False


def ends_saying_cannot(reply: Any) -> "Cannot | None":
    """Does this chat reply END by saying it cannot do the job, or that it
    has no tool for it? Read where a reply's verdict sits: its LAST paragraph
    of prose, and its FIRST sentence when the reply does not say it did the
    job after all (:data:`DONE_RX`). English, and the six languages of
    ``core/claim_languages`` (last paragraph). Returns what it said it
    cannot do, or None. Deterministic; never raises."""
    try:
        paragraphs = _paragraphs(reply)
        if not paragraphs:
            return None
        whole = "\n\n".join(paragraphs)
        done = [m.group("done") for m in DONE_RX.finditer(whole[:MAX_TEXT_CHARS])]
        last = paragraphs[-1][-TAIL_CHARS:]
        spots = [last]
        first = _SENTENCE.split(paragraphs[0][:HEAD_CHARS], maxsplit=1)[0]
        if first and first not in last:
            spots.append(first)
        found: "Cannot | None" = None
        # The first sentence's reason often follows it ("I can't send that
        # email. Sending it needs your approval first."): its refusal is read
        # with the sentence after it. Broad on purpose: a false "refusal"
        # here costs only the extra try, and the honest reply stands.
        first_two = " ".join(_SENTENCE.split(paragraphs[0][:HEAD_CHARS], maxsplit=2)[:2])
        for spot in (*spots, first_two):
            if SAFETY_RX.search(spot) or is_refusal(spot):
                # A refusal for safety, privacy or consent: never "no tool".
                return None
        for spot in spots:
            for sentence in _SENTENCE.split(spot):
                found = _english(sentence)
                if found is not None:
                    break
            if found is not None:
                break
        if found is None:
            from .claim_languages import cannot_match

            for spot in spots:
                got = cannot_match(spot)
                if got is not None:
                    job, lang = got
                    found = Cannot(job=" ".join(str(job).split())[:JOB_CHARS], language=lang)
                    break
        if found is not None and done and _done_the_same(found.job, done):
            return None  # it did that job; the limit is about part of it
        return found
    except Exception:  # noqa: BLE001 — a reading never breaks a reply
        return None


__all__ = [
    "APOS", "CANT", "CHAT_CONDITION_RX", "CONDITION_RX", "CONSENT_RX", "CONTRAST_RX", "Cannot", "DONE_RX",
    "FIRST_PERSON_RX", "IMPERSONAL_RX",
    "LIMIT_RX", "LIMIT_SUBJECT", "LIMIT_VERB", "NOT", "NO_TOOL_RX", "REDIRECT_RX", "REFUSAL_RX", "SAFETY_RX",
    "TOOL_NOUN", "WORK", "ends_saying_cannot", "is_refusal",
]
