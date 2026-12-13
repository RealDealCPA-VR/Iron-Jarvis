"""Secrets never leave a finding (v1.290.0 review).

A rule that catches a credential being SENT fires on a command that carries
the credential — ``curl -H "Authorization: Bearer ghp_…" -d password=…`` —
so the evidence of a finding is exactly where a secret sits. Everything a
finding hands out (``Finding.to_dict`` → ``GET /detections/findings``, the
history route's findings) goes through :func:`mask` first; the bell's
``detection.finding`` event carries no command / url / text at all
(``bell.bell_payload``).

:func:`mask` replaces the VALUE and keeps the shape, so a reader still sees
what kind of thing was sent: ``Authorization: Bearer ***``, ``password=***``,
``-u me:***``, ``https://me:***@host``, ``ghp_***``, ``AKIA***``.
"""

from __future__ import annotations

import re

MASK = "***"

_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # v1.532.0 (D2): a PEM private key block, header through END line. FIRST,
    # so no later rule masks a piece of the body and stops this one short. The
    # body is base64 and spaces only (no `-`), so it stops at the END line, or
    # at the first other character when the block was cut (still masked); one
    # pass over each body, linear. A certificate or a PUBLIC key is left.
    (
        re.compile(
            r"""(-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----)(?![*]{3})[A-Za-z0-9+/=\s\\]*(-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----)?"""
        ),
        r"\1" + MASK + r"\2",
    ),
    # Authorization: Bearer <v> / Basic <v> / Token <v> / <v>
    (
        re.compile(
            r"""(\bauthorization["']?\s*[:=]\s*["']?(?:(?:bearer|basic|token)\s+)?)[^\s"',;]+""",
            re.IGNORECASE,
        ),
        r"\1" + MASK,
    ),
    # key = value / "key": "value" for secret-named keys (refresh_token=…, pwd:…)
    #
    # v1.349.0: no `\b[\w.-]*` prefix. It only moved where a match STARTS (a
    # keyword followed by `=`/`:` always sits at, or after, a word boundary in
    # its own run), the replacement keeps that prefix as text either way, and
    # it made every start inside a long `a.a.a…` / base64url run rescan the
    # run: QUADRATIC (50 KB took 61 s on the event loop). Same output on
    # 200,000 fuzzed strings; linear (tests/test_redact_linear_v1349.py).
    (
        re.compile(
            r"""((?:api[_-]?key|access[_-]?key|private[_-]?key|secret[_-]?key|account[_-]?key|client[_-]?secret|token|password|passwd|secret|pwd)["']?\s*[=:]\s*["']?)(?![*]{3})[^\s"'&,;}]+""",
            re.IGNORECASE,
        ),
        r"\1" + MASK,
    ),
    # curl -u user:pass / --user user:pass
    (
        re.compile(r"""((?:^|\s)(?:-u|--user)[\s=]+["']?[^\s:"']+:)[^\s"']+"""),
        r"\1" + MASK,
    ),
    # scheme://user:pass@host
    #
    # v1.349.0: a match starts only where a run of scheme characters STARTS
    # (the lookbehind), and the lookahead asks for the old rule's own start (a
    # letter at a word boundary) inside that run. The old `\b[a-z]…` start
    # retried at every boundary of a long `a.a.a…` run and rescanned it each
    # time (quadratic); this reads each run once. Group 1 is kept as text, so
    # where the match starts never shows: same output on 200,000 fuzzed
    # strings (tests/test_redact_linear_v1349.py).
    (
        re.compile(
            r"""((?<![a-z0-9+.-])(?=[a-z0-9+.-]*?\b[a-z])[a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(@)""",
            re.IGNORECASE,
        ),
        r"\1" + MASK + r"\2",
    ),
    # known token shapes
    (
        re.compile(r"""\b(ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|sk-ant-|sk-|xox[abprs]-)[A-Za-z0-9_\-]{6,}"""),
        r"\1" + MASK,
    ),
    (re.compile(r"""\b(AKIA|ASIA)[0-9A-Z]{16}\b"""), r"\1" + MASK),
    # v1.532.0 (D2): the failure words' own shapes (providers/failure_words
    # `_FAILURE_MASKS`, verbatim, same order) — a bare `Bearer <value>` (needs a
    # digit and 12+ characters, so "Bearer authentication failed" stays),
    # Google `AIza…`, xAI `xai-…`, Groq `gsk_…`, Hugging Face `hf_…`.
    (
        re.compile(r"(\bbearer:?\s+)(?![*]{3})(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        r"\1" + MASK,
    ),
    (re.compile(r"\b(AIza)[0-9A-Za-z_-]{30,}"), r"\1" + MASK),
    (re.compile(r"\b(xai-|gsk_|hf_)[A-Za-z0-9]{20,}"), r"\1" + MASK),
    # v1.532.0 (D2): Stripe secret / restricted keys, live and test.
    (re.compile(r"\b((?:sk|rk)_(?:live|test)_)[A-Za-z0-9]{16,}"), r"\1" + MASK),
    # GitLab personal access token, Google OAuth client secret.
    (re.compile(r"\b(glpat-|GOCSPX-)[A-Za-z0-9_-]{20,}"), r"\1" + MASK),
    # npm access token (30+ letters and digits: "npm_install" stays).
    (re.compile(r"\b(npm_)[A-Za-z0-9]{30,}"), r"\1" + MASK),
    # A JWT: three base64url parts split by dots, the first starting `eyJ`. A
    # match starts only where a run of base64url characters starts (the
    # lookbehind), so a long `eyJa-eyJa-…` run is read once, not from each
    # `eyJ` in it; the parts cannot hold a dot, so each is read once.
    (
        re.compile(r"(?<![A-Za-z0-9_-])(eyJ)[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
        r"\1" + MASK,
    ),
    # An Entra (Azure AD) client secret pasted bare: three characters, a digit,
    # `Q~`, then 31-34 more (37-40 in all), standing alone (nothing of the
    # same characters on either side). Narrow on purpose: the `<digit>Q~` mark
    # is what tells it from an ordinary word. All of it is masked (its first
    # characters are secret too).
    (
        re.compile(r"(?<![A-Za-z0-9_~.-])[A-Za-z0-9_~.]{3}\dQ~[A-Za-z0-9_~.-]{31,34}(?![A-Za-z0-9_~-])"),
        MASK,
    ),
)


def mask(value):
    """*value* with every secret-looking VALUE replaced by ``***``. Non-strings
    pass through untouched."""
    if not isinstance(value, str) or not value:
        return value
    for pattern, repl in _RULES:
        value = pattern.sub(repl, value)
    return value


# --------------------------------------------------------------------------- #
# H-28: what a person SAYS is a password or a key (text copied out of the PC)
# --------------------------------------------------------------------------- #
# :func:`mask` reads a value by its SHAPE or after a label with ``:`` / ``=``
# ("password: X", "pwd=X", "token: X"). A person also says it in words ("my
# password is X", "PIN: X", "the api key X") or pastes a key bare. These rules
# are the STRICTER level for text made to be copied out of the PC (20-c's
# note for the makers): :func:`said_secrets` runs on text :func:`mask` has
# already read, and :func:`mask` itself, which every other surface uses, is
# unchanged. Every pattern is bounded, so a read is linear in the text.

#: The labels a person writes before a password or a key, singular or
#: plural, as a whole word (so "passport" and "keyboard" are not labels).
#: Longer labels first ("api key" before "key", "pin code" before "pin").
_SAID_LABEL = re.compile(
    r"(?<![^\W_])("
    r"api[ _-]?keys?|access[ _-]?(?:keys?|codes?|tokens?)|secret[ _-]?keys?|private[ _-]?keys?"
    r"|security[ _-]?codes?|pin[ _-]?(?:codes?|numbers?)"
    r"|passwords?|passwd|passcodes?|passphrases?|pwd|pw|pass"
    r"|pins?|secrets?|tokens?|keys?|log-?ins?|logons?|credentials?"
    r"|passwort|kennwort|contrase(?:ñ|n)as?|senhas?|mot de passe"
    r")(?![^\W_])",
    re.IGNORECASE,
)
#: Labels that name nothing BUT a password ("password sunshine" may well be
#: one): after them a plain word that is not a function word or a thing a
#: password has (:data:`_THING_WORDS`) cannot be judged. After the others
#: (key, pin, login, token, secret, credentials) a plain word is an ordinary
#: phrase ("key points", "pin this", "login page").
_STRONG = frozenset({
    "password", "passwd", "passcode", "passphrase", "pwd", "pw", "passwort", "kennwort", "contrasena",
    "contraseña", "senha", "mot de passe", "api key", "apikey", "api-key", "api_key", "secret key",
    "secret-key", "secret_key", "private key", "private-key", "private_key", "access key", "access-key",
    "access_key", "access code", "access-code", "access_code", "access token", "access-token", "access_token",
    "security code", "security-code", "security_code", "pin code", "pin-code", "pin_code", "pincode",
    "pin number", "pin-number", "pin_number",
})
#: What may stand between a label and its value: ``:`` ``=`` ``->`` ``=>`` a
#: dash between spaces, or "is" / "was" / "are" / "were" ("my password is
#: X"), after an optional "for / of / on / to / at / in / with / from" and
#: up to three words ("the password for the portal is X"). H-28 review round
#: 2: "'s" straight after the label is read as "is" ("my password's X"), and
#: "is" / "was" followed by ``:`` ``=`` or a dash ("the PIN is: X") is read
#: as ``:`` (the value is hidden after every label, whatever it is).
_SAID_SEP = re.compile(
    r"(?:\s{1,8}(?:for|of|on|to|at|in|with|from)(?:\s{1,8}[^\s:=]{1,40}){1,3}?)?"
    r"(?:\s{0,8}(?P<sym>->|=>|[:=])|\s{1,8}(?P<dash>[-–—])(?=\s)"
    r"|(?:\s{1,8}(?P<word>is|was|are|were)\b|(?P<poss>['’]s)\b)(?:[ \t]{0,8}(?P<wsym>[:=]|[-–—](?=\s)))?)"
    r"\s{0,8}",
    re.IGNORECASE,
)
#: H-28 review round 2: a label, then words of a verb, then "to" / "be" and
#: the value ("I set my password to X", "my password was changed to X", "the
#: PIN is set to X", "the password should be X", "the new password will be
#: X", "the password has been reset to X"). ``mid``: up to four of these
#: words; ``term``: what the value follows. "be" and "as" count only after
#: a word of ``mid`` ("should be", "saved as").
_SAID_VERB = re.compile(
    r"(?P<mid>(?:[ \t]{1,8}(?:is|was|are|were|has|have|had|been|will|would|should|must|shall|can|could|may|"
    r"might|needs?|needed|got|gets|now|just|then|already|also|still|currently|temporarily|always|soon|going|"
    r"set|reset|changed|updated|rotated|saved)\b){0,4})"
    r"[ \t]{1,8}(?P<term>to[ \t]{1,8}be|to|be|become|becomes|became|equals|as)\b"
    r"(?:[ \t]{0,8}(?P<sym>[:=]))?[ \t]{0,8}",
    re.IGNORECASE,
)
#: Words of ``_SAID_VERB``'s ``mid`` that say the value was SET ("changed
#: to", "is set to"): after them "to" introduces the value for every label.
_SET_MID = frozenset({"set", "reset", "changed", "updated", "rotated", "saved"})
#: A word of setting up to four words BEFORE a label ("I set my portal
#: password to X", "set the PIN to X", "change my login to X"): then "to"
#: after the label introduces the value for every label (without it, "the
#: key to success" and "login to the portal" are ordinary phrases). Read on
#: at most :data:`_SET_BEFORE_CHARS` characters before the label.
_SET_BEFORE = re.compile(
    r"\b(?:set|sets|setting|change|changes|changed|changing|reset|resets|resetting|update|updates|updated|"
    r"updating|make|makes|made|switch|switched|rotate|rotated|choose|chose|chosen|pick|picked)\b"
    r"(?:[ \t]{1,8}[^\s]{1,30}){0,4}[ \t]{1,8}\Z",
    re.IGNORECASE,
)
_SET_BEFORE_CHARS = 200
#: H-28 review round 2: a password label followed by one of these on the same
#: line with no value the rules can read ("the password will remain X", "my
#: password should work") cannot be judged.
_MODAL_AFTER = re.compile(r"[ \t]{1,8}(?:should|will|must|would|shall|to)\b", re.IGNORECASE)
#: The value after a label: one run of non-space characters (an opening
#: quote or bracket left out), at most 200.
_SAID_VALUE = re.compile(r"[\"'“‘(\[<]?(?P<x>[^\s\"'”’)\]>,;]{1,200})")
#: Signs that, inside a word, make it look like a value ("pa$$word").
_VALUE_SIGNS = frozenset("!@#$%^&*+=~_/\\|<>{}[]")
#: Words that are never a value: what a sentence is made of.
_FUNCTION_WORDS = frozenset(
    "a an the my your our their his her its this that these those it i me we you they he she us them "
    "to for of on in at by with from into onto about as and or but so if then than not no nor too also "
    "please now here there just only still every each all any some same other another one none "
    "is are was were be been being am do does did done have has had get gets got can could will would "
    "shall should may might must what which who whom whose when where why how up down out off over "
    "under again ok okay yes keeps keep kept goes go went work works worked working".split()
)
#: Things a password HAS, said after the label ("password manager",
#: "password reset"): a plain word among them is not taken for a password.
_THING_WORDS = frozenset(
    "manager managers reset resets change changes changed changing protect protects protected "
    "protecting protection field fields prompt prompts box page pages screen screens form forms "
    "policy policies rule rules requirement requirements strength hint hints recovery vault vaults "
    "generator generators list lists expired expiry expires expiration management sharing safe storage "
    "holder holders entry entries keeper app apps tool tools file files setting settings update "
    "updates reminder reminders length check checks checker history lock locked locks required "
    "problem problems issue issues error errors help support login logins rotation usage limit limits "
    "access permission permissions scope scopes setup set creation generation complexity format formats "
    "example examples template templates input inputs encryption hash hashes hashing expire expires expiring "
    "login sign signin sharing share shared protected rules "
    # what is said of one with "is" / "was" ("my password is expired")
    "wrong incorrect invalid valid broken lost forgotten stolen weak strong correct right missing "
    "different saved stored encrypted hidden visible needed new old same unknown blank empty "
    # H-28 review round 2: said with "should be" / "will be" ("passwords
    # should be rotated", "the token will be revoked")
    "rotated renewed revoked updated unique long longer short shorter secure complex".split()
)
#: H-28 review: words that follow key, pin, token, secret, login or
#: credentials in an ordinary phrase ("key points", "token count", "secret
#: sauce"): after those labels a plain word NOT among these (nor a function
#: word or a thing word) is hidden, so this list only keeps ordinary words.
_FOLLOWER_WORDS = frozenset(
    "point points takeaway takeaways idea ideas feature features term terms date dates "
    "finding findings metric metrics figure figures fact facts step "
    "steps part parts area areas question questions people person player players factor factors moment "
    "moments item items topic topics theme themes lesson lessons result results goal goals element elements "
    "component components insight insights highlight highlights decision decisions event events task tasks "
    "concept concepts message messages sauce santa menu recipe recipes ingredient ingredients "
    "count counts budget budgets cost costs price prices spend spending pad pads board boards button buttons "
    "link links flow flows portal portals method methods process attempt "
    "attempts window windows url urls site sites website websites tab tabs session sessions card cards chain "
    "chains ring rings fob fobs role roles shortcut shortcuts combination combinations press presses stroke "
    "strokes binding bindings frame frames map maps drop drops location locations store stores time times "
    "difference differences reason reasons thing things".split()
)
#: H-28 review: words that, said after a label, name the value that follows
#: ("login name X", "the secret word is X", "login details: X"): the label
#: and the word are read as one label.
_COMPOUND_WORDS = frozenset(
    "id ids name names email emails detail details info information number numbers code codes value values "
    "word words phrase phrases".split()
)
#: The space between a label and the word straight after it: spaces and
#: tabs, or (H-28 review) up to three line breaks, as in a pasted block
#: with the label on one line and the value on the next.
_GAP = re.compile(r"[ \t]{1,8}(?:\r?\n[ \t]{0,8}){0,3}|(?:\r?\n[ \t]{0,8}){1,3}")
#: H-28 review: a clause between a label and its "is" / ":" that the
#: separator does not know ("the password I use for the portal is X"): up
#: to six words on the same line, none ending in a sentence mark or a comma.
#: H-28 review round 2: or its "should be" / "will be" / "must be", or its
#: "is set to" / "was changed to" / "has been reset to" ("the password we use
#: should be X", "the password I had was changed to X").
_SAID_CLAUSE = re.compile(
    r"(?:[ \t]{1,8}[^\s:=]{0,39}[^\s:=.!?;,]){1,6}?"
    r"(?:[ \t]{0,8}(?P<sym>[:=])"
    r"|[ \t]{1,8}(?P<verb>(?:should|will|must|would|shall)[ \t]{1,8}be"
    r"|(?:is|was|has[ \t]{1,8}been)[ \t]{1,8}(?:set|reset|changed|updated)[ \t]{1,8}to)\b"
    r"|[ \t]{1,8}(?P<word>is|was|are|were)\b)[ \t]{0,8}",
    re.IGNORECASE,
)
#: A run that may be a key pasted bare: letters, digits and signs, 12 or
#: more (a run of 11 or fewer is read again from each of its characters at
#: most, so a search is linear).
_KEY_RUN = re.compile(r"[A-Za-z0-9+=~!@#$%^&*._-]{12,}")
#: Signs a word or a file name does not hold: one of them in a run of 12 or
#: more with letters or digits makes it key-shaped ("pa$$w0rd!!xyz").
_KEY_SIGNS = frozenset("+=~!@#$%^&*")
_KEY_PIECES = re.compile(r"[._-]+")
#: A piece of plain words: lower case, Capitalised or camelCase words, or
#: CAPITALS ("getElementById", "PDF"). Each capital starts a word, so the
#: split is unique (no backtracking blow-up).
_WORDISH = r"(?:[A-Z]?[a-z]*(?:[A-Z][a-z]+)*|[A-Z]+)"
#: A piece with a dictionary shape: words then a number ("invoice2024",
#: "Windows11"), a number then a word ("1040ez", "2ND"), words, or a number.
_PLAIN_PIECE = re.compile(rf"{_WORDISH}\d*|\d+(?:[a-z]+|[A-Z]+)")
_HEX = re.compile(r"[0-9a-fA-F]{24,}")


def _value_shaped(word: str) -> bool:
    """Does *word* look like a value rather than a word: a digit, a sign, or
    a capital after its first letter ("zq8841plum", "pa$$", "sunShine")?"""
    return (any(c.isdigit() for c in word) or any(c in _VALUE_SIGNS for c in word)
            or re.search(r"[a-z][A-Z]", word) is not None)


def key_shaped(run: str) -> bool:
    """H-28: is *run* (letters, digits and signs, no space) a key pasted
    bare? 12 or more characters (signs at its ends aside), not already
    masked, and: a sign no word holds (``+ = ~ ! @ # $ % ^ & *``) with
    letters or digits; or a piece (split at ``.`` ``_`` ``-``) of 24 or more
    hex characters; or a piece mixing letters and digits with no dictionary
    shape (:data:`_PLAIN_PIECE`: "ljoQoaF1Llqs" is a key, "invoice2024" and
    "lopez_maria_1040.pdf" are not); or a piece of 16 or more letters that
    are not plain words ("QWxhZGRpbjpvcGVu"). Pure."""
    core = run.strip("._-")
    if len(core) < 12 or MASK in core:
        return False
    if any(c in _KEY_SIGNS for c in core) and any(c.isalnum() for c in core):
        return True
    for piece in _KEY_PIECES.split(core):
        if not piece:
            continue
        digits = any(c.isdigit() for c in piece)
        letters = any(c.isalpha() for c in piece)
        if _HEX.fullmatch(piece) and digits and letters:
            return True
        if digits and letters and not _PLAIN_PIECE.fullmatch(piece):
            return True
        if letters and not digits and len(piece) >= 16 and not re.fullmatch(_WORDISH, piece):
            return True
    return False


def _value_at(text: str, at: int) -> "tuple[int, int, str] | None":
    """``(start, end, value)`` of the value that starts at *at* (trailing
    sentence marks left out), or None when none does."""
    m = _SAID_VALUE.match(text, at)
    if m is None:
        return None
    start, value = m.start("x"), m.group("x")
    trimmed = value.rstrip(".:!?")
    if not trimmed:
        return None
    return start, start + len(trimmed), trimmed


def _judged(text: str, at: int, strong: bool, *, sym: bool, dash: bool,
            word: bool) -> "tuple[tuple[int, int] | None, bool]":
    """``(span to hide, unjudged)`` for the value that starts at *at*, after
    a label and its separator (*sym*: ``:`` ``=`` ``->`` ``=>``; *dash*; *word*:
    is / was / are / were)."""
    got = _value_at(text, at)
    if got is None:
        return None, strong and not sym  # "my password is" and nothing after it
    start, end, value = got
    if MASK in value:
        return None, False
    folded = value.casefold()
    if folded in _FUNCTION_WORDS:
        return None, strong or sym or dash
    if word and not _value_shaped(value) and (
            folded in _THING_WORDS or (not strong and folded in _FOLLOWER_WORDS)):
        return None, False  # "my password is expired", "the token is invalid", "the key's location"
    return (start, end), False


def _said_verb(text: str, label_at: int, end: int, strong: bool) -> "tuple[re.Match[str], bool] | None":
    """H-28 review round 2: ``(match, set)`` of :data:`_SAID_VERB` after a
    label that ends at *end*, or None when it does not apply; *set*: the
    value was SET ("changed to", "set my password to"). "be" and "as" need a
    word before them ("should be"). A bare "to" after a label that is not a
    password label needs a word of setting before the label (:data:`_SET_BEFORE`:
    "set the PIN to X"; "the key to success" is not a value)."""
    v = _SAID_VERB.match(text, end)
    if v is None:
        return None
    mid = v.group("mid").casefold().split()
    term = v.group("term").casefold().split()
    if term[0] in ("be", "as") and not mid:
        return None
    setting = any(w in _SET_MID for w in mid)
    if term == ["to"] and not setting:
        setting = _SET_BEFORE.search(text[max(0, label_at - _SET_BEFORE_CHARS):label_at]) is not None
        if not strong and not setting:
            return None
    return v, setting or term != ["to"]


def _verb_judged(text: str, v: "re.Match[str]", strong: bool,
                 setting: bool) -> "tuple[tuple[int, int] | None, bool]":
    """``(span to hide, unjudged)`` for the value after :func:`_said_verb`'s
    match: hidden unless it is a function word (after a password label that
    was SET, or "should be", it cannot be judged: "change my password to the
    one we use"; after a bare "to" it is an ordinary phrase: "send the
    password to my accountant") or a thing said of one ("should be reset")."""
    got = _value_at(text, v.end())
    if got is None:
        return None, strong  # "change my password to" and nothing after it
    start, end, value = got
    if MASK in value:
        return None, False
    folded = value.casefold()
    if folded in _FUNCTION_WORDS:
        return None, strong and (setting or v.group("sym") is not None)
    if not _value_shaped(value) and (folded in _THING_WORDS or (not strong and folded in _FOLLOWER_WORDS)):
        return None, False
    return (start, end), False


def said_secrets(value: str) -> tuple[str, bool]:
    """H-28: ``(text, unjudged)``: *value* (text :func:`mask` has read) with
    what a person SAYS is a password or a key hidden as ``***`` too, and
    whether a label was followed by a word these rules cannot judge.

    * A label (:data:`_SAID_LABEL`) then ``:`` ``=`` ``->`` ``=>`` or a dash:
      the next word is hidden, whatever it is, unless it is a function word
      ("password: the …" cannot be judged).
    * A label then "is" / "was" / "are" (after up to three words such as
      "for the portal"; H-28 review: or, when a function word follows the
      label, after up to six words on the same line, :data:`_SAID_CLAUSE`,
      "the password I use for the portal is X"): the next word is hidden,
      unless it is a function word: then, after a password label
      (:data:`_STRONG`), it cannot be judged ("my password is the name of
      my dog"). H-28 review round 2: "'s" is read as "is" ("my password's
      X"), "is:" / "was:" as ``:`` ("the PIN is: X").
    * H-28 review round 2: a label then "to" or "should / will / must be"
      (:data:`_SAID_VERB`, after up to four words such as "was changed" or
      "is set"; or, after a clause, :data:`_SAID_CLAUSE`'s "should be" and
      "was changed to"): the next word is hidden, unless it is a function
      word (after a password label that was SET or "should be", it cannot
      be judged) or a thing said of a password ("should be reset"). A bare
      "to" after a label that is not a password label counts only after a
      word of setting before the label ("set the PIN to X", never "the key
      to success"). A password label followed on its line by should / will
      / must / would / shall / to with no value read cannot be judged ("the
      password will remain X").
    * A label then a word straight after (spaces, or up to three line
      breaks: a pasted block): hidden when it looks like a value (a digit, a
      sign, a capital inside: :func:`_value_shaped`); a function word, a
      thing a password has ("password manager") or an ordinary follower
      ("key points", :data:`_FOLLOWER_WORDS`) is left as it is; a word that
      names the value ("login name", :data:`_COMPOUND_WORDS`) is read as part
      of the label; any other plain word cannot be judged after a singular
      password label ("password sunshine") and is HIDDEN after every other
      label (H-28 review: "PIN sunshine", "login jdoe", "token sunshine",
      "credentials jdoe", "passwords sunshine").
    * A run of 12 or more letters, digits and signs that is key-shaped
      (:func:`key_shaped`) is hidden whole, wherever it is.

    A value already masked is left. Linear in the text (each label reads a
    bounded stretch after it). Pure."""
    if not isinstance(value, str) or not value:
        return (value if isinstance(value, str) else ""), False
    text = value
    spans: list[tuple[int, int]] = []
    unjudged = False
    for m in _SAID_LABEL.finditer(text):
        label = " ".join(m.group(1).casefold().split())
        strong = label.rstrip("s") in _STRONG or label in _STRONG
        plural = label.endswith("s")
        end = m.end()
        # Twice at most: the label, then the label with a word that names
        # the value ("login name", "the secret word").
        for again in (False, True):
            span: "tuple[int, int] | None" = None
            unsure = False
            sep = _SAID_SEP.match(text, end)
            # H-28 review round 2: "to" / "should be" after the label ("set my
            # password to X", "my password was changed to X"); "pass" is a
            # label only before ":" or "=".
            verb = _said_verb(text, m.start(), end, strong) if label != "pass" else None
            if sep is not None or verb is not None:
                if sep is not None:
                    if label == "pass" and not sep.group("sym"):
                        break  # "pass is …": the verb, not a label
                    span, unsure = _judged(text, sep.end(), strong,
                                           sym=sep.group("sym") is not None or sep.group("wsym") is not None,
                                           dash=sep.group("dash") is not None,
                                           word=sep.group("word") is not None or sep.group("poss") is not None)
                if verb is not None:
                    # Both are read: "my password was updated to X" hides
                    # "updated" (after "was") and X (after "to"); the verb's
                    # reading decides whether the label could be judged.
                    if span is not None:
                        spans.append(span)
                    span, unsure = _verb_judged(text, verb[0], strong, verb[1])
            elif label != "pass":  # "pass" is a label only before ":" or "=" ("pass the salt")
                gap = _GAP.match(text, end)
                got = _value_at(text, gap.end()) if gap is not None else None
                if got is not None and MASK not in got[2]:
                    start, stop, word = got
                    folded = word.casefold().strip("'’")
                    if _value_shaped(word):
                        span = (start, stop)
                    elif folded in _FUNCTION_WORDS:
                        clause = _SAID_CLAUSE.match(text, end)
                        if clause is not None:
                            span, unsure = _judged(text, clause.end(), strong,
                                                   sym=clause.group("sym") is not None, dash=False,
                                                   word=clause.group("word") is not None
                                                   or clause.group("verb") is not None)
                        if span is None and not unsure and strong and _MODAL_AFTER.match(text, end):
                            # H-28 review round 2: "the password will remain
                            # X", "my password should work": not read, so
                            # not judged (fail closed).
                            unsure = True
                    elif folded in _COMPOUND_WORDS and not again:
                        end = stop
                        continue  # "login name …": read on from the word
                    elif folded in _THING_WORDS or folded in _FOLLOWER_WORDS or _SAID_LABEL.fullmatch(word):
                        pass  # "password manager", "key points", "pin code"
                    elif strong and not plural:
                        unsure = True  # "password sunshine": it may be the password
                    else:
                        span = (start, stop)  # "PIN sunshine", "login jdoe"
            if span is not None:
                spans.append(span)
            unjudged = unjudged or unsure
            break
    for m in _KEY_RUN.finditer(text):
        if key_shaped(m.group(0)):
            core = m.group(0).strip("._-")
            start = m.start() + m.group(0).index(core)
            spans.append((start, start + len(core)))
    if not spans:
        return text, unjudged
    spans.sort()
    out: list[str] = []
    at = 0
    for start, end in spans:
        if end <= at:
            continue
        start = max(start, at)
        out.append(text[at:start])
        out.append(MASK)
        at = end
    out.append(text[at:])
    return "".join(out), unjudged


def mask_said(value):
    """H-28: :func:`mask`, then :func:`said_secrets`: the stricter level for
    text copied out of the PC. Non-strings pass through untouched."""
    if not isinstance(value, str) or not value:
        return value
    return said_secrets(mask(value))[0]


#: The evidence fields that can carry a secret.
MASKED_FIELDS = ("command", "url", "text", "path")


def mask_event(event: dict) -> dict:
    """A copy of *event* with its free-text fields masked."""
    out = dict(event)
    for key in MASKED_FIELDS:
        if key in out:
            out[key] = mask(out[key])
    return out
