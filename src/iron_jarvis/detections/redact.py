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
#: up to three words ("the password for the portal is X").
_SAID_SEP = re.compile(
    r"(?:\s{1,8}(?:for|of|on|to|at|in|with|from)(?:\s{1,8}[^\s:=]{1,40}){1,3}?)?"
    r"(?:\s{0,8}(?P<sym>->|=>|[:=])|\s{1,8}(?P<dash>[-–—])(?=\s)|\s{1,8}(?P<word>is|was|are|were)\b)"
    r"\s{0,8}",
    re.IGNORECASE,
)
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
    "different saved stored encrypted hidden visible needed new old same unknown blank empty".split()
)
#: The space between a label and the word straight after it.
_GAP = re.compile(r"[ \t]{1,8}")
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


def said_secrets(value: str) -> tuple[str, bool]:
    """H-28: ``(text, unjudged)``: *value* (text :func:`mask` has read) with
    what a person SAYS is a password or a key hidden as ``***`` too, and
    whether a label was followed by a word these rules cannot judge.

    * A label (:data:`_SAID_LABEL`) then ``:`` ``=`` ``->`` ``=>`` or a dash:
      the next word is hidden, whatever it is, unless it is a function word
      ("password: the …" cannot be judged).
    * A label then "is" / "was" / "are" (after up to three words such as
      "for the portal"): the next word is hidden, unless it is a function
      word: then, after a password label (:data:`_STRONG`), it cannot be
      judged ("my password is the name of my dog").
    * A label then a word straight after: hidden when it looks like a value
      (a digit, a sign, a capital inside: :func:`_value_shaped`); a function
      word or a thing a password has ("password manager") is left as it is;
      any other plain word after a password label cannot be judged
      ("password sunshine"); after key, pin, login, token, secret or
      credentials it is an ordinary phrase ("key points").
    * A run of 12 or more letters, digits and signs that is key-shaped
      (:func:`key_shaped`) is hidden whole, wherever it is.

    A value already masked is left. Linear in the text. Pure."""
    if not isinstance(value, str) or not value:
        return (value if isinstance(value, str) else ""), False
    text = value
    spans: list[tuple[int, int]] = []
    unjudged = False
    for m in _SAID_LABEL.finditer(text):
        label = " ".join(m.group(1).casefold().split())
        strong = label.rstrip("s") in _STRONG or label in _STRONG
        sep = _SAID_SEP.match(text, m.end())
        if sep is not None:
            if label == "pass" and not sep.group("sym"):
                continue  # "pass is …": the verb, not a label
            got = _value_at(text, sep.end())
            if got is None:
                if strong and not sep.group("sym"):
                    unjudged = True  # "my password is" and nothing after it
                continue
            start, end, word = got
            if MASK in word:
                continue
            folded = word.casefold()
            if folded in _FUNCTION_WORDS:
                if strong or sep.group("sym") or sep.group("dash"):
                    unjudged = True
                continue
            if sep.group("word") and not _value_shaped(word) and folded in _THING_WORDS:
                continue  # "my password is expired", "the token is invalid"
            spans.append((start, end))
            continue
        if label == "pass" or label.endswith("s"):
            # "pass" (the verb) or a plural said straight before a word is an
            # ordinary phrase ("pass the salt", "the keys go back").
            continue
        gap = _GAP.match(text, m.end())
        if gap is None:
            continue
        got = _value_at(text, gap.end())
        if got is None:
            continue
        start, end, word = got
        if MASK in word:
            continue
        if _value_shaped(word):
            spans.append((start, end))
            continue
        folded = word.casefold().strip("'’")
        if folded in _FUNCTION_WORDS or folded in _THING_WORDS or _SAID_LABEL.fullmatch(word):
            continue
        if strong:
            unjudged = True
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
