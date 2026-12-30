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
from bisect import bisect_right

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


# C11-C1: Passwords containing one or more '@' characters (e.g.
# `https://alice:myP@ss@host/v1` or `redis://:p@ss@host`) must be masked up to
# the LAST '@' in the authority component (stopping before '/', '?', '#',
# quotes, angle brackets, or whitespace). Kept beside `_RULES` so `_RULES`
# stays in exact lockstep with `dashboard/lib/stepDetail.ts` and linear fuzz
# pins while `mask()` closes the multi-'@' truncation leak in O(N) time.
_URL_MULTI_AT_RX = re.compile(
    r"""((?<![a-z0-9+.-])(?=[a-z0-9+.-]*?\b[a-z])[a-z0-9+.-]*://[^/\s:?#"<>]*:)[^\s/?#"<>]+(@)""",
    re.IGNORECASE,
)
# C17-B5 (P0): Mask Telegram Bot API URLs, Slack incoming webhook URLs, and
# Discord webhook URLs in O(N) time without altering `_RULES` (which stays in
# exact lockstep with `dashboard/lib/stepDetail.ts`).
_TG_BOT_URL_RX = re.compile(
    r"""(/bot)(?![*]{3})[0-9]{1,20}:[A-Za-z0-9_-]{3,}""",
    re.IGNORECASE,
)
_SLACK_HOOK_URL_RX = re.compile(
    r"""(/services/T[A-Z0-9]{1,31}/B[A-Z0-9]{1,31}/)(?![*]{3})[A-Za-z0-9_-]{4,}""",
)
_SLACK_DOMAIN_HOOK_RX = re.compile(
    r"""(hooks\.slack(?:-gov)?\.com/services/[A-Za-z0-9_-]{1,32}/[A-Za-z0-9_-]{1,32}/)(?![*]{3})[A-Za-z0-9_-]{4,}""",
    re.IGNORECASE,
)
_DISCORD_HOOK_URL_RX = re.compile(
    r"""(/api(?:/v\d{1,2})?/webhooks/[0-9]{1,30}/)(?![*]{3})[A-Za-z0-9._-]{4,}""",
    re.IGNORECASE,
)
# C19-B9 (P0): O(N) fast-path-gated helpers kept beside `_RULES` so `_RULES`
# stays in exact 1:1 lockstep with `dashboard/lib/stepDetail.ts`.
_PEM_ENCRYPTED_RX = re.compile(
    r"""(-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----)(?![*]{3})(?:[ \t]*(?:\\r\\n|\\n|\r?\n)[A-Za-z0-9_-]{1,32}:[ \t]*[A-Za-z0-9,._+/= \t-]{1,200})+[A-Za-z0-9+/=\s\\]*(-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----)?""",
    re.IGNORECASE,
)
_GOOGLE_AQ_KEY_RX = re.compile(r"\b(AQ\.)(?![*]{3})[A-Za-z0-9_-]{20,}")
_GOOGLE_YA29_TOK_RX = re.compile(
    r"\b(ya29\.)(?![*]{3})[A-Za-z0-9_-][A-Za-z0-9._-]{18,}[A-Za-z0-9_-]"
)
# C20-B5 (P1): Fast-path-gated O(N) helpers for Slack App-Level (`xapp-`),
# Notion (`ntn_`), and non-HTTP auth-bearing userinfo-only URL schemes while
# keeping `_RULES` in exact 1:1 lockstep with `dashboard/lib/stepDetail.ts` and
# preserving username-only SQL DB URLs (`postgres://alice@localhost/app`).
_SLACK_XAPP_RX = re.compile(r"\b(xapp-)(?![*]{3})[A-Za-z0-9_-]{8,}")
_NOTION_NTN_RX = re.compile(r"\b(ntn_)(?![*]{3})[A-Za-z0-9_-]{10,}")
_URL_USERINFO_ONLY_RX = re.compile(
    r"""((?<![a-z0-9+.-])(?:(?:git\+)?https?|wss?|rediss?|amqps?|mongodb(?:\+srv)?|ftps?|sftp)://)(?![*]{3}:?@)[^/\s:@?#"<>',;()\[\]{}]+(:?@)(?![^/\s?#"<>',;()\[\]{}]*@)""",
    re.IGNORECASE,
)


def _fold_for_gate(value: str) -> str:
    """Case-fold *value* to match Python ``re.IGNORECASE`` across all Unicode
    codepoints (including ``U+0131`` dotless-i, ``U+017F`` long-s, ``U+212A``
    Kelvin sign), while taking the C-fast ``.lower()`` path for ASCII."""
    return value.lower() if value.isascii() else value.casefold().replace("\u0131", "i")


# PERF-3: Sidecar literal fast-path pre-filters paired 1:1 with `_RULES`
# (keeping `_RULES` byte-identical for `dashboard/lib/stepDetail.ts` lockstep).
# Each entry is ``(needs_lower, predicate(value, low_or_empty))`` and MUST be a
# strict mathematical superset of every string that `_RULES[i]` can match.
_KV_GATE_MARKERS = ("key", "secret", "token", "password", "passwd", "pwd")
_TOKEN_SHAPE_GATE_MARKERS = (
    "sk-",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "xox",
)

_RULE_GATES: tuple[tuple[bool, object], ...] = (
    # 0: PEM private key block
    (False, lambda v, _lo: "-----BEGIN " in v and "PRIVATE KEY-----" in v),
    # 1: Authorization header (re.IGNORECASE)
    (True, lambda v, lo: "authorization" in lo and (":" in v or "=" in v)),
    # 2: secret-named key=value / key:value (re.IGNORECASE)
    (True, lambda v, lo: (":" in v or "=" in v) and any(m in lo for m in _KV_GATE_MARKERS)),
    # 3: curl -u / --user user:pass (both contain "-u")
    (False, lambda v, _lo: "-u" in v and ":" in v),
    # 4: scheme://user:pass@host (re.IGNORECASE)
    (False, lambda v, _lo: "://" in v and "@" in v),
    # 5: known token shapes (ghp_/sk-/xox...)
    (False, lambda v, _lo: any(m in v for m in _TOKEN_SHAPE_GATE_MARKERS)),
    # 6: AWS AKIA / ASIA
    (False, lambda v, _lo: "AKIA" in v or "ASIA" in v),
    # 7: bare Bearer <value> (re.IGNORECASE)
    (True, lambda _v, lo: "bearer" in lo),
    # 8: Google AIza
    (False, lambda v, _lo: "AIza" in v),
    # 9: xAI / Groq / Hugging Face
    (False, lambda v, _lo: "xai-" in v or "gsk_" in v or "hf_" in v),
    # 10: Stripe live / test keys
    (False, lambda v, _lo: "_live_" in v or "_test_" in v),
    # 11: GitLab / Google OAuth client secret
    (False, lambda v, _lo: "glpat-" in v or "GOCSPX-" in v),
    # 12: npm access token
    (False, lambda v, _lo: "npm_" in v),
    # 13: JWT (eyJ... . ... . ...)
    (False, lambda v, _lo: "eyJ" in v and "." in v),
    # 14: Entra (Azure AD) client secret (<3><digit>Q~...)
    (False, lambda v, _lo: "Q~" in v),
)


def mask(value):
    """*value* with every secret-looking VALUE replaced by ``***``. Non-strings
    pass through untouched."""
    if not isinstance(value, str) or not value:
        return value
    low: str | None = None
    if "PRIVATE KEY-----" in value:
        value = _PEM_ENCRYPTED_RX.sub(r"\1" + MASK + r"\2", value)
    if "://" in value and "@" in value:
        value = _URL_MULTI_AT_RX.sub(r"\1" + MASK + r"\2", value)
        value = _URL_USERINFO_ONLY_RX.sub(r"\1" + MASK + r"\2", value)
    if "AQ." in value:
        value = _GOOGLE_AQ_KEY_RX.sub(r"\1" + MASK, value)
    if "ya29." in value:
        value = _GOOGLE_YA29_TOK_RX.sub(r"\1" + MASK, value)
    if "xapp-" in value:
        value = _SLACK_XAPP_RX.sub(r"\1" + MASK, value)
    if "ntn_" in value:
        value = _NOTION_NTN_RX.sub(r"\1" + MASK, value)
    if "/" in value:
        low = _fold_for_gate(value)
        if "/bot" in low:
            updated = _TG_BOT_URL_RX.sub(r"\1" + MASK, value)
            if updated != value:
                value = updated
                low = None
        if "/services/" in (low if low is not None else (low := _fold_for_gate(value))):
            updated = _SLACK_HOOK_URL_RX.sub(r"\1" + MASK, value)
            if updated != value:
                value = updated
                low = None
            if "slack" in (low if low is not None else (low := _fold_for_gate(value))):
                updated = _SLACK_DOMAIN_HOOK_RX.sub(r"\1" + MASK, value)
                if updated != value:
                    value = updated
                    low = None
        if "/webhooks/" in (low if low is not None else (low := _fold_for_gate(value))):
            updated = _DISCORD_HOOK_URL_RX.sub(r"\1" + MASK, value)
            if updated != value:
                value = updated
                low = None
    for (pattern, repl), (needs_low, gate) in zip(_RULES, _RULE_GATES):
        if needs_low:
            if low is None:
                low = _fold_for_gate(value)
            if not gate(value, low):
                continue
        elif not gate(value, ""):
            continue
        updated = pattern.sub(repl, value)
        if updated != value:
            value = updated
            low = None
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

#: H-31 (review 6): what joins the two words of a label ("pass code",
#: "api-key"): a space, "_", a hyphen, an en or em dash (every other hyphen
#: and dash is read as one of these, :data:`_PLAIN_FORMS`), or a line break
#: (at most four: :func:`_spaced` writes a run of spaces holding line breaks
#: as its line breaks, at most :data:`_RUN_BREAKS`).
_LJ = r"(?:[ _\-\u2013\u2014]|\n{1,4})"
#: H-31 (review 7): and "." "/" "\\" too, for the labels whose second word
#: is no label on its own ("pass.code", "pass/word", "pin/code",
#: "access.code", "security/code": the value after them was read as nothing
#: at all). Not for "api/keys" and the like: "keys" is a label on its own,
#: and an address such as "/api/keys" is not a password label.
_LJS = r"(?:" + _LJ + r"|[./\\])"
#: The signs between a label's two words read as a hyphen, so a label is
#: looked up in :data:`_STRONG` in one form.
_LABEL_SIGNS = str.maketrans({"–": "-", "—": "-", ".": "-", "/": "-", "\\": "-"})
#: The labels a person writes before a password or a key, singular or
#: plural, as a whole word (so "passport" and "keyboard" are not labels).
#: Longer labels first ("api key" before "key", "pin code" before "pin").
_SAID_LABEL = re.compile(
    r"(?<![^\W_])("
    r"api" + _LJ + r"?keys?|access" + _LJ + r"?(?:keys?|tokens?)|access" + _LJS + r"?codes?"
    r"|secret" + _LJ + r"?keys?"
    r"|private" + _LJ + r"?keys?|security" + _LJS + r"?codes?|pin" + _LJS + r"?(?:codes?|numbers?)"
    # H-31: a label written as two words or with a sign ("pass code",
    # "pass word", "pass-phrase"); "pass" alone is one only before ":" "="
    r"|pass" + _LJS + r"(?:words?|codes?|phrases?)"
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
    # H-31: written as two words or with a sign
    "pass word", "pass-word", "pass_word", "pass code", "pass-code", "pass_code", "pass phrase", "pass-phrase",
    "pass_phrase",
})
#: H-28 review round 3: a space on the same line, of any kind (a no-break
#: space or an ideographic space looks like a space), or a sign that takes
#: no room (a zero-width space or joiner). Every rule below reads this where
#: it read spaces and tabs only.
#: The signs that take no room (inside a character class): never part of a
#: word in these rules, so a run of them splits one way only. H-31 (review
#: 6): a soft hyphen too ("pass\u00adword" reads as "pass word").
_ZW = "\u00ad\u200b-\u200d\u2060\ufeff"
_H = r"(?:[^\S\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]|[" + _ZW + r"])"
#: H-31: a run of spaces of any kind, line breaks and signs that take no
#: room. :func:`said_secrets` reads every such run as ONE space, or as its
#: line breaks (at most :data:`_RUN_BREAKS`), so a rule that reads a few
#: spaces reads any run ("PIN:" and ten spaces, "passcode:" then a new line
#: and spaces: the validator's finding of 2026-12-14).
_SPACE_RUN = re.compile(r"(?:\s|[" + _ZW + r"])+")
_RUN_BREAK = re.compile(r"\r\n|[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
#: One more than :data:`_GAP` reads, so a value four lines or more below its
#: label is still read as further away.
_RUN_BREAKS = 4
#: H-31: full-width forms of the signs, letters and digits (U+FF01 to U+FF5E,
#: "PIN\uff1a44179") read as their plain forms, and look-alikes of ``:`` and ``=``
#: as those signs: one sign for one, so where each sign is never moves.
#: Review 6: the colons made of a letter's sign ("PIN\u02d044179", U+02D0 is
#: a LETTER, so the label did not even end there) and of other alphabets;
#: every hyphen as ``-`` ("pass\u2010code", a minus sign, a small hyphen);
#: every other long dash as an em dash (an en or em dash is kept: straight
#: after a label with no space it says the value follows, "password\u2014X").
_PLAIN_FORMS: dict[int, "int | str"] = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}
#: Review 7: and U+A4FD, a Lisu letter drawn as a colon ("PIN\ua4fd44179": a
#: letter, so the label did not end there either).
_PLAIN_FORMS.update({ord(c): ":" for c in "\u2236\ua789\ufe13\ufe55\u02d0\u02f8\u0589\u05c3\ufe30\ua4fd"})
_PLAIN_FORMS.update({ord(c): "=" for c in "\ufe66\ua78a\u2e40\u1400"})
_PLAIN_FORMS.update({ord(c): "-" for c in "\u2010\u2011\u2043\u2212\ufe63"})
_PLAIN_FORMS.update({ord(c): "\u2013" for c in "\u2012"})
_PLAIN_FORMS.update({ord(c): "\u2014" for c in "\u2015\ufe58\u2e3a\u2e3b\ufe31"})


def _spaced(value: str) -> "tuple[str, list[int], list[tuple[int, int, int, int]]]":
    """H-31: ``(view, starts, runs)``: *value* as the rules read it, every
    run of spaces (:data:`_SPACE_RUN`) written as one space, or as its line
    breaks ("\\n", at most :data:`_RUN_BREAKS`), and the plain forms of
    :data:`_PLAIN_FORMS`; *runs* holds ``(view start, view end, start, end)``
    of each run, *starts* their view starts (for :func:`_in_value`). One
    pass, linear."""
    src = value if value.isascii() else value.translate(_PLAIN_FORMS)
    parts: list[str] = []
    starts: list[int] = []
    runs: list[tuple[int, int, int, int]] = []
    at = size = 0
    for m in _SPACE_RUN.finditer(src):
        parts.append(src[at:m.start()])
        size += m.start() - at
        breaks = 0
        for _ in _RUN_BREAK.finditer(m.group(0)):
            breaks += 1
            if breaks >= _RUN_BREAKS:
                break
        one = "\n" * breaks if breaks else " "
        starts.append(size)
        runs.append((size, size + len(one), m.start(), m.end()))
        parts.append(one)
        size += len(one)
        at = m.end()
    parts.append(src[at:])
    return "".join(parts), starts, runs


def _in_value(starts: list[int], runs: "list[tuple[int, int, int, int]]", q: int) -> "tuple[int, int]":
    """H-31: ``(start, end)`` in the text of the character at *q* in the
    view :func:`_spaced` made (a run's one space stands for all of it)."""
    i = bisect_right(starts, q) - 1
    if i < 0:
        return q, q + 1
    view_start, view_end, start, end = runs[i]
    if q < view_end:
        return start, end
    at = end + (q - view_end)
    return at, at + 1
#: What may stand between a label and its value: ``:`` ``=`` ``->`` ``=>`` a
#: dash between spaces, or "is" / "was" / "are" / "were" ("my password is
#: X"), after an optional "for / of / on / to / at / in / with / from" and
#: up to three words ("the password for the portal is X"). H-28 review round
#: 2: "'s" straight after the label is read as "is" ("my password's X"), and
#: "is" / "was" followed by ``:`` ``=`` or a dash ("the PIN is: X") is read
#: as ``:`` (the value is hidden after every label, whatever it is).
_SAID_SEP = re.compile(
    r"(?:\s{1,8}(?:for|of|on|to|at|in|with|from)(?:\s{1,8}[^\s:=]{1,40}){1,3}?)?"
    # H-31: "#" or "№" ("PIN # 4417 please"), and "no" / "nr" / "num"
    # before a word holding a digit ("PIN no 4417"), say "number": the next
    # word is the value
    r"(?:\s{0,8}(?P<sym>->|=>|[:=]|[#№](?:\s{0,8}[:=])?"
    r"|(?<=\s)(?:no|nr|num)\.?(?:\s{0,8}[:=])?(?=\s{1,8}[^\s\d]{0,40}\d))"
    r"|\s{1,8}(?P<dash>[-–—])(?=\s)"
    r"|(?:\s{1,8}(?P<word>is|was|are|were)\b|(?P<poss>['’]s)\b)(?:" + _H + r"{0,8}(?P<wsym>[:=]|[-–—](?=\s)))?)"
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
    r"(?P<mid>(?:" + _H + r"{1,8}(?:is|was|are|were|has|have|had|been|will|would|should|must|shall|can|could|"
    r"may|might|needs?|needed|got|gets|now|just|then|already|also|still|currently|temporarily|always|soon|going|"
    r"set|reset|changed|updated|rotated|saved)\b){0,4})"
    + _H + r"{1,8}(?P<term>to" + _H + r"{1,8}be|to|be|become|becomes|became|equals|as)\b"
    r"(?:" + _H + r"{0,8}(?P<sym>[:=]))?" + _H + r"{0,8}",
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
    r"(?:" + _H + r"{1,8}[^\s" + _ZW + r"]{1,30}){0,4}" + _H + r"{1,8}\Z",
    re.IGNORECASE,
)
_SET_BEFORE_CHARS = 200
#: H-28 review round 2: a password label followed by one of these on the same
#: line with no value the rules can read ("the password will remain X", "my
#: password should work") cannot be judged.
_MODAL_AFTER = re.compile(_H + r"{1,8}(?:should|will|must|would|shall|to)\b", re.IGNORECASE)
#: The value after a label: one run of non-space characters (an opening
#: quote or bracket left out), at most 200.
_SAID_VALUE = re.compile(r"[\"'“‘(\[<]?(?P<x>[^\s\"'”’)\]>,;]{1,200})")
#: Signs that, inside a word, make it look like a value ("pa$$word").
_VALUE_SIGNS = frozenset("!@#$%^&*+=~_/\\|<>{}[]")
#: Words that are never a value: what a sentence is made of.
_FUNCTION_WORDS = frozenset(
    "a an the my your our their his her its this that these those it i me we you they he she us them him "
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
    "rotated renewed revoked updated unique long longer short shorter secure complex "
    # H-28 review round 3: what a password label's tail ends with in an
    # ordinary sentence ("my login failed", "the password on the pdf")
    "failed fails failing failure failures pdf pdfs document documents spreadsheet spreadsheets workbook "
    "workbooks account accounts".split()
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
_GAP = re.compile(_H + r"{1,8}(?:\r?\n" + _H + r"{0,8}){0,3}|(?:\r?\n" + _H + r"{0,8}){1,3}")
#: H-28 review: a clause between a label and its "is" / ":" that the
#: separator does not know ("the password I use for the portal is X"): up
#: to six words on the same line, none ending in a sentence mark or a comma.
#: H-28 review round 2: or its "should be" / "will be" / "must be", or its
#: "is set to" / "was changed to" / "has been reset to" ("the password we use
#: should be X", "the password I had was changed to X").
_SAID_CLAUSE = re.compile(
    r"(?:" + _H + r"{1,8}[^\s:=" + _ZW + r"]{0,39}[^\s:=.!?;," + _ZW + r"]){1,6}?"
    r"(?:" + _H + r"{0,8}(?P<sym>[:=])"
    r"|" + _H + r"{1,8}(?P<verb>(?:should|will|must|would|shall)" + _H + r"{1,8}be"
    r"|(?:is|was|has" + _H + r"{1,8}been)" + _H + r"{1,8}(?:set|reset|changed|updated)" + _H + r"{1,8}to)\b"
    r"|" + _H + r"{1,8}(?P<word>is|was|are|were)\b)" + _H + r"{0,8}",
    re.IGNORECASE,
)
#: A run that may be a key pasted bare: letters, digits and signs, 12 or
#: more (a run of 11 or fewer is read again from each of its characters at
#: most, so a search is linear).
#: H-31: "/" too (base64's sign: a key holding it was read in pieces, and the
#: lookup's ways are split at each "/", so a piece reached the note as a way
#: of its own); a path's pieces are read one by one (:data:`_KEY_PIECES`).
_KEY_RUN = re.compile(r"[A-Za-z0-9+=~!@#$%^&*./_-]{12,}")
#: Signs a word or a file name does not hold: one of them in a run of 12 or
#: more with letters or digits makes it key-shaped ("pa$$w0rd!!xyz").
_KEY_SIGNS = frozenset("+=~!@#$%^&*")
_KEY_PIECES = re.compile(r"[./_-]+")
#: A piece of plain words: lower case, Capitalised or camelCase words, or
#: CAPITALS ("getElementById", "PDF"). Each capital starts a word, so the
#: split is unique (no backtracking blow-up).
_WORDISH = r"(?:[A-Z]?[a-z]*(?:[A-Z][a-z]+)*|[A-Z]+)"
_WORDISH_RE = re.compile(_WORDISH)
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
    letters or digits; or a piece (split at ``.`` ``_`` ``-``, and H-31
    ``/``: a path's pieces are plain words) of 24 or more
    hex characters; or a piece mixing letters and digits with no dictionary
    shape (:data:`_PLAIN_PIECE`: "ljoQoaF1Llqs" is a key, "invoice2024" and
    "lopez_maria_1040.pdf" are not); or a piece of 16 or more letters that
    are not plain words ("QWxhZGRpbjpvcGVu"). Pure."""
    core = run.strip("./_-")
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
        if letters and not digits and len(piece) >= 16 and not _WORDISH_RE.fullmatch(piece):
            return True
    return False


#: H-31: nothing but spaces from here to the end of the text (in the view
#: :func:`_spaced` made, a run is at most a few signs long).
_AT_END = re.compile(r"(?:\s|[" + _ZW + r"])*\Z")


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
            word: bool) -> "tuple[tuple[int, int] | None, bool, tuple[int, bool] | None]":
    """``(span to hide, unjudged, tail)`` for the value that starts at *at*,
    after a label and its separator (*sym*: ``:`` ``=`` ``->`` ``=>``; *dash*;
    *word*: is / was / are / were). H-28 review round 3: a value already
    masked is a span too (hiding ``***`` again changes nothing, and what runs
    on from it is read: :func:`_run_on`); a function word after "is" is not
    judged here, the label's tail is read on from it (:func:`_tail`: "is not
    working" is judged, "is now X" is not); a thing said of a password
    ("is expired") is read one word on."""
    got = _value_at(text, at)
    if got is None:
        if _AT_END.match(text, at) is None:
            return None, True, None  # H-31: a sign no value starts with ("PIN: )"): fail closed
        return None, strong and not sym, None  # "my password is" and nothing after it
    start, end, value = got
    folded = value.casefold()
    if folded in _FUNCTION_WORDS or _sign_only(value):
        if sym or dash:
            return None, True, None  # "password: the …" cannot be judged
        return None, False, (start, False)
    if word and not _value_shaped(value) and (
            folded in _THING_WORDS or (not strong and folded in _FOLLOWER_WORDS)):
        # "my password is expired", "the token is invalid", "the key's location"
        return None, False, ((end, True) if strong else None)
    return (start, end), False, None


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
                 setting: bool) -> "tuple[tuple[int, int] | None, bool, tuple[int, bool] | None]":
    """``(span to hide, unjudged, tail)`` for the value after
    :func:`_said_verb`'s match: hidden unless it is a function word (after a
    password label that was SET, or "should be", it cannot be judged: "change
    my password to the one we use"; H-28 review round 3: after a bare "to"
    the label's tail is read on from it, so "send the password to my
    accountant" is not judged either) or a thing said of one ("should be
    reset", read one word on)."""
    got = _value_at(text, v.end())
    if got is None:
        if _AT_END.match(text, v.end()) is None:
            return None, True, None  # H-31: a sign no value starts with: fail closed
        return None, strong, None  # "change my password to" and nothing after it
    start, end, value = got
    folded = value.casefold()
    if folded in _FUNCTION_WORDS or _sign_only(value):
        if strong and (setting or v.group("sym") is not None):
            return None, True, None
        return None, False, (start, False)
    if not _value_shaped(value) and (folded in _THING_WORDS or (not strong and folded in _FOLLOWER_WORDS)):
        return None, False, ((end, True) if strong else None)
    return (start, end), False, None


#: H-28 review round 3: how many words and signs of a label's tail are read.
_TAIL_TOKENS = 8
#: Any space, a line break too, or a sign that takes no room: at most 64.
_ANY_SPACE = re.compile(r"(?:\s|[" + _ZW + r"]){0,64}")
_LINE_BREAK = re.compile(r"[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
#: Spaces on the same line only, at most 8.
_H_RUN = re.compile(_H + r"{0,8}")
#: What ends a clause or a sentence in a label's tail.
_TAIL_STOPS = frozenset(",;.!?…¿¡")
#: What, in a label's tail, says the next word is the value: ``:`` ``=``
#: ``->`` ``=>``, two hyphens, or a dash with no space ("password—X").
_TAIL_SYM = re.compile(r"->|=>|--|[:=–—]")
#: An opening quote or bracket (the one :data:`_SAID_VALUE` leaves out) and
#: the sign that closes it.
_CLOSER = {'"': '"', "'": "'", "“": "”", "‘": "’", "(": ")", "[": "]", "<": ">"}
#: A quote or bracket that closes.
_CLOSING = frozenset("\"'”’)]>")
#: A file's extension straight after a label ("passwords.xlsx").
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}(?![^\W_])")
#: Signs that join a word to a label with no space ("password-protected",
#: "password_reset_token", "test_a_password_in_a_note"), and the piece of
#: letters and digits straight after one.
_JOINERS = frozenset("-_./\\")
_PIECE = re.compile(r"[^\W_]{1,200}")
#: H-31 (review 7): the signs other than letters, digits and spaces that
#: :func:`_tail` reads for what they are when they follow a label: the ends
#: of a clause, quotes and brackets, the signs that say the value follows,
#: the joiners above, "#" and "№" (read before the tail), "@" of an
#: address, "`" of code and the other ASCII signs.
_READ_SIGNS = frozenset(
    "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{}~…¿¡“”‘’–—№" + _ZW
)


def _odd_sign(c: str) -> bool:
    """H-31 (review 7): is *c* a sign the rules do not read ("⁚" drawn as a
    colon, "|"), so that glued between a label and a word it may stand where
    ``:`` would?"""
    return c == "|" or not (c.isalnum() or c.isspace() or c in _READ_SIGNS)


def _sign_only(word: str) -> bool:
    """A word of signs only ("/", "#", "-"): never a value, read as a word
    that joins two others. A value already masked (``***``) is a value."""
    return MASK not in word and not any(c.isalnum() for c in word)
#: What may end a non-password label's tail after a value: the end of the
#: text or the line, or a mark that ends a clause.
_TAIL_END = re.compile(_H + r"{0,8}(?:\Z|[\r\n,;.!?…])")
#: The labels after which a plain word straight after a hidden value is an
#: ordinary phrase ("the key is good communication"): "key" says too little.
_NO_RUN_ON = frozenset({"key", "keys"})
#: After a comma, these go on with the clause about the password ("the
#: password, which I set last year, is X"); any other function word starts a
#: new one.
_RELATIVE = frozenset({"which", "that", "who", "whom", "whose"})
#: In a new clause or sentence after a password label, these may say what
#: the password is ("My password? It is X", "It's X").
_COPULA = frozenset({"is", "was", "are", "were"})


#: H-28 review round 4: the labels after which a second value may follow
#: the first ("login: jdoe / X", "credentials: jdoe, X"), as after a
#: password label: any word after a comma, "and", "or" or a word of signs
#: cannot be judged.
_PAIR_LABELS = frozenset({"login", "log-in", "logon", "credential"})
#: The words that join a second value to the first ("X and Y", "X or Y").
_LIST_WORDS = frozenset({"and", "or"})
#: What ends a value and may be followed by a second one ("X, Y", "X; Y").
_LIST_STOPS = frozenset(",;")


def _label_at(text: str, pos: int) -> bool:
    """Does a label (not "pass", which is one only before ``:`` or ``=``)
    start at *pos*, or after a determiner there ("the password")?"""
    m = _SAID_LABEL.match(text, pos)
    if m is None:
        got = _value_at(text, pos)
        if got is None or got[2].casefold() not in _DETERMINERS:
            return False
        m = _SAID_LABEL.match(text, _H_RUN.match(text, got[1]).end())
        if m is None:
            return False
    return m.group(1).casefold() != "pass"


def _more_after(text: str, at: int, pair: bool) -> bool:
    """H-28 review round 4: is the hidden value, followed at *at* by a
    comma, "and", "or" or a word of signs, followed on its line by another
    word that may be a second value? After a password, login or credentials
    label (*pair*) any word ("passwords: X, sunshine", "credentials: jdoe /
    sunshine"); after any other label a word with a value's shape ("PINs:
    4417, 9305"). Only says so (the ask is not vouched for): the word is not
    hidden, so a "/" between two ways of the lookup never joins them.
    Another label next, after a determiner at most, is judged: it reads its
    own value ("my login is bob, password: X", "login: bob, the PIN is X")."""
    pos = _H_RUN.match(text, at).end()
    if pos >= len(text) or _LINE_BREAK.match(text, pos):
        return False
    if _label_at(text, pos):
        return False
    if pair:
        return True
    got = _value_at(text, pos)
    return got is not None and MASK not in got[2] and _value_shaped(got[2])


def _run_on(text: str, start: int, stop: int, *, strong: bool, runs: bool,
            pair: bool = False) -> "tuple[list[tuple[int, int]], bool]":
    """H-28 review round 3: ``(spans to hide, unjudged)`` for the value hidden
    at *start*..*stop* and what runs on from it on its line. A value opened
    with a quote or a bracket runs to its closing sign (all of it hidden:
    'password: "sunshine moonlight"'), and cannot be judged when no closing
    sign follows on the line within 200 characters. Otherwise each word with
    a value's shape straight after is hidden too ("PIN # 4417"), and a plain
    word straight after, that is not a function word, a thing said of a
    password or another label, may be part of the value ("is currently X",
    "my passphrase is: correct horse X"): unjudged after every label but
    key (*runs*). A value already masked (``***``, "glpat-***") is left as
    it is, and what runs on from it is read the same way. A word of signs
    only ("/" between two ways of the lookup) ends the value. H-28 review
    round 4: a comma, "and", "or" or a word of signs after the value, then
    another word on the same line, may be a second value (:func:`_more_after`,
    *pair*: the label is a password, login or credentials label)."""
    masked = MASK in text[start:stop]
    spans = [] if masked else [(start, stop)]
    close = _CLOSER.get(text[start - 1]) if start > 0 else None
    if close is not None:
        limit = min(len(text), stop + 200)
        at = text.find(close, stop, limit)
        if at < 0 or _LINE_BREAK.search(text, stop, at) is not None:
            return spans, True  # where the value ends cannot be told
        if at > stop:
            spans = [(start, at)]  # 'password: "sunshine moonlight"' is one value
        # H-28 review round 4: 'passwords: "X", "Y"'
        after = _H_RUN.match(text, at + 1).end()
        if after < len(text) and text[after] in _LIST_STOPS:
            return spans, _more_after(text, after + 1, pair)
        got = _value_at(text, after) if after < len(text) else None
        if got is not None and (_sign_only(got[2]) or got[2].casefold() in _LIST_WORDS):
            return spans, _more_after(text, got[1], pair)
        return spans, False
    pos = stop
    for _ in range(4):
        pos = _H_RUN.match(text, pos).end()
        if pos >= len(text) or _LINE_BREAK.match(text, pos):
            return spans, False
        if text[pos] in _LIST_STOPS:
            return spans, _more_after(text, pos + 1, pair)  # "passwords: X, Y"
        if text[pos] in _TAIL_STOPS or text[pos] in _CLOSING:
            return spans, False
        got = _value_at(text, pos)
        if got is None:
            return spans, strong  # a sign the rules do not know
        s, e, word = got
        folded = word.casefold().strip("'’")
        if _sign_only(word):
            return spans, _more_after(text, e, pair)  # "credentials: jdoe / X"
        if MASK in word:
            pos = e
            continue
        if _value_shaped(word):
            spans.append((s, e))
            pos = e
            continue
        if folded in _LIST_WORDS:
            return spans, _more_after(text, e, pair)  # "my passwords are X and Y"
        if (folded in _FUNCTION_WORDS or folded in _THING_WORDS or _SAID_LABEL.fullmatch(word)
                or (not strong and folded in _FOLLOWER_WORDS)):
            return spans, False
        return spans, runs
    return spans, False


def _tail(text: str, at: int, strong: bool, thing: bool = False,
          pair: bool = False) -> "tuple[list[tuple[int, int]], bool]":
    """H-28 review round 3: ``(spans to hide, unjudged)`` for a label's tail,
    read from *at* when no rule above hid a value after the label: at most
    :data:`_TAIL_TOKENS` words and signs, across line breaks.

    After a password label (*strong*) fail closed is the DEFAULT: it is
    judged only when the tail reaches the end of the text; a new clause or
    sentence (a comma, a sentence mark, a line break or a closing quote,
    then a function word other than which / that / who, :data:`_RELATIVE`,
    which go on with the same clause) whose first other word does not
    follow is / was / 's ("I forgot my password. Can you …" is judged, "My
    password? It is X" is not); a thing said of a password after function
    words or straight after it ("has expired", *thing*: "password manager",
    then a function word or the end); a file's extension
    ("passwords.xlsx"); or another label. A word with a value's shape is
    hidden (:func:`_run_on`); after ``:`` ``=`` or a dash the next word is
    hidden whatever it is; any other plain word, a sign it does not know,
    or a tail of function words only that runs past the bound cannot be
    judged ("my password, X", "the password? X", "password for portal X",
    "send the password to my accountant").

    After any other label a plain word is an ordinary phrase ("pin this
    chat", "login to the portal"): the tail is judged, and a word with a
    value's shape is hidden only after a comma, a sentence mark or ``:``, or
    where it ends the tail ("the PIN for the gate, 4417", "the PIN for the
    gate 4417"; "pin this chat for 2 days" stays)."""
    spans: list[tuple[int, int]] = []
    boundary = False  # a clause or a sentence ended
    sym = False  # ":" "=" or a dash: the next word is the value
    pos = at
    if (not thing and at + 1 < len(text) and text[at] in _JOINERS and text[at + 1].isalnum()):
        # A word joined to the label by a sign, with no space: one name
        # ("password-protected", "passwords.xlsx", "password_reset_token",
        # "test_a_password_in_a_note"). Its first piece decides.
        if _EXTENSION.match(text, at):
            return spans, False  # a file's name
        piece = _PIECE.match(text, at + 1)
        word = piece.group(0)
        folded = word.casefold()
        if _value_shaped(word):
            return [piece.span()], False  # "PIN-4417"
        if (folded in _FUNCTION_WORDS or folded in _THING_WORDS or _SAID_LABEL.fullmatch(word)
                or (not strong and folded in _FOLLOWER_WORDS)):
            return spans, False
        return spans, strong  # "password-sunshine": it may be the password
    odd = False  # H-31 (review 7): a sign the rules do not read, glued between the label and a word
    if not thing and at < len(text) and _odd_sign(text[at]):
        end = at + 1
        while end < len(text) and end - at < 8 and _odd_sign(text[end]):
            end += 1
        if end < len(text) and text[end].isalnum():
            # "PIN⁚44179 for the gate", "PIN|44179": the sign stands where
            # ":" would. A word with a value's shape after it is the value, a
            # plain word may be one (fail closed), and a word that usually
            # follows the label keeps it an ordinary phrase ("key·points").
            boundary = odd = True
            pos = end
    fresh = False  # a new clause or sentence started with a function word
    copula = False  # in it, is / was / 's ("My password? It is X")
    first = True  # H-31: no word or sign read yet
    for _ in range(_TAIL_TOKENS):
        space = _ANY_SPACE.match(text, pos)
        ended = _LINE_BREAK.search(space.group(0)) is not None
        pos = space.end()
        if pos >= len(text) or ((thing or fresh) and ended):
            return spans, False  # the end of the text; "password manager" then a new line
        boundary = boundary or ended
        c = text[pos]
        if c in _TAIL_STOPS:
            if thing or fresh:
                return spans, False  # "the password you gave me is wrong, fax it"
            boundary, pos = True, pos + 1
            continue
        s = _TAIL_SYM.match(text, pos)
        if s is not None:
            sym, pos = True, s.end()
            continue
        if (c in "'’" and pos > 0 and not text[pos - 1].isspace() and text[pos + 1:pos + 2] in ("s", "S")
                and not text[pos + 2:pos + 3].isalnum()):
            copula, pos = copula or fresh, pos + 2  # "it's": read as "it is"
            continue
        if c in _CLOSING and (c not in _CLOSER or (pos > 0 and not text[pos - 1].isspace())):
            # a closing bracket, or a quote straight after a word, closes it
            if thing or fresh:
                return spans, False
            boundary, pos = True, pos + 1
            continue
        if c in _CLOSER:
            pos += 1  # an opening quote or bracket: read what it opens
            continue
        got = _value_at(text, pos)
        if got is None:
            return spans, True  # a sign the rules do not know (H-31: after any label, fail closed)
        start, stop, word = got
        pos = stop
        folded = word.casefold().strip("'’")
        if _sign_only(word):
            if boundary or thing or fresh:
                return spans, False
            if first and not strong and word not in ("/", "\\"):
                # H-31: a sign straight after a label that is not a password
                # label ("PIN → 4417", "PIN | 4417 | gate"): a word with a
                # value's shape after it is the value ("/" stays the sign
                # between two ways of the lookup).
                boundary = True
            first = False
            continue  # "/" "&" "#" between words: read on
        first = False
        if sym:
            if folded in _FUNCTION_WORDS:
                return spans, True  # "password for the county site: the …"
            hidden, unsure = _run_on(text, start, stop, strong=strong, runs=True, pair=pair)
            return spans + hidden, unsure
        if _value_shaped(word):
            if strong or boundary or fresh or _TAIL_END.match(text, stop):
                hidden, unsure = _run_on(text, start, stop, strong=strong, runs=True, pair=pair)
                return spans + hidden, unsure
            continue  # "pin this chat for 2 days"
        if _SAID_LABEL.fullmatch(word):
            return spans, False  # another label: it reads its own value
        if folded in _FUNCTION_WORDS:
            odd = False  # only the word straight after the glued sign is in doubt
            if thing:
                return spans, False  # "the password manager is open"
            if boundary and not fresh:
                if folded in _RELATIVE:
                    boundary = False  # "the password, which I set last year, is X": the same clause
                    continue
                fresh = True  # a new clause or sentence: "I forgot my password. Can you …"
            copula = copula or (fresh and folded in _COPULA)
            continue
        if folded in _THING_WORDS or (not strong and folded in _FOLLOWER_WORDS):
            if boundary or thing or fresh:
                return spans, False
            thing = True
            continue
        if fresh:
            # The new sentence's first word that is not a function word: an
            # ordinary sentence ("Can you fax it"), unless it follows is /
            # was / 's ("My password? It is X") after a password label.
            return spans, strong and copula
        if strong:
            return spans, True  # a plain word: it may be the password
        if boundary:
            # "pin this chat, then fax it"; review 7: a plain word straight
            # after a glued sign the rules do not read ("PIN⁚sunshine") may
            # be the value: not judged.
            return spans, odd
    return spans, strong and (copula or not fresh)


#: H-28 review round 3: a value written BEFORE its label ("4417 is my PIN",
#: "X was the password", "X's my password"): read on at most this many
#: characters before the label.
_BEFORE_CHARS = 240
_BEFORE_TOKEN = re.compile(r"\S+")
_DETERMINERS = frozenset("my the our your his her their its a an this that".split())
#: The labels whose value may be written before them.
_BEFORE_LABELS = frozenset({"pin", "pins"})


#: H-28 review round 4: everyday words before "as the password" ("such as
#: the password", "it was saved as the PIN") and before "for the password"
#: ("ask for the password", "thanks for the PIN"): judged. Any other plain
#: word there cannot be ("use sunshine as the password").
_AS_EVERYDAY = frozenset(
    "such well known soon long much far good used saved stored listed shown written given entered typed sent "
    "kept set marked labelled labeled named".split()
)
_FOR_EVERYDAY = frozenset(
    "ask asks asked asking look looks looked looking search searches searched searching wait waits waited "
    "waiting thanks thank check checked checking reach reached request requested prompt prompted reason "
    "need needs needed room hint thing".split()
)
#: The signs that open a label in brackets ("X (my password)").
_OPENERS = "(["


def _judge_before(text: str, head: int, at: int, raw: str,
                  everyday: frozenset) -> "tuple[tuple[int, int] | None, bool]":
    """``(span to hide, unjudged)`` for the word *raw* that starts at *at*,
    written before a password or PIN label (:func:`_before_label`): a value's
    shape is hidden; a function word, or a word of *everyday*, is judged;
    any other word cannot be."""
    if at == head and head > 0 and not text[head - 1].isspace():
        return None, True  # the word was cut: it cannot be read whole
    if raw[-1:] in ".,;:!?…":
        return None, False  # "… done. Is my password …"
    value = raw.strip("\"'“”‘’()[]<>")
    if not value:
        return None, False
    if _value_shaped(value):
        start = at + raw.index(value)
        return (start, start + len(value)), False
    folded = value.casefold()
    if folded in _FUNCTION_WORDS or folded in everyday:
        return None, False
    return None, True


def _before_label(text: str, label_at: int) -> "tuple[tuple[int, int] | None, bool]":
    """H-28 review round 3: ``(span to hide, unjudged)`` for a value written
    before a password or PIN label: "X is my password", "X was the PIN", "X
    is my bank PIN" (a determiner and one more word at most between), "X's
    my password". A word with a value's shape is hidden; a function word
    ("what is my password", "this is the PIN", "it's my password") is
    judged; any other word cannot be judged ("sunshine is the password").
    A word that ends a clause ("done. Is my password …") is not read as
    such a value. H-28 review round 4: also "X as the password" / "use X as
    my bank PIN" and "X for the PIN" (an everyday word before "as" or "for"
    is judged: "such as", "ask for", :data:`_AS_EVERYDAY`,
    :data:`_FOR_EVERYDAY`, and a thing, a follower or a word that names a
    value), and the label in brackets after the value: "X (my password)",
    "X (password)". Bounded: at most :data:`_BEFORE_CHARS` characters."""
    if label_at == 0 or not (text[label_at - 1].isspace() or text[label_at - 1] in _OPENERS):
        return None, False
    head = max(0, label_at - _BEFORE_CHARS)
    toks = list(_BEFORE_TOKEN.finditer(text, head, label_at))[-4:]
    words = [t.group(0) for t in toks]
    # H-28 review round 4: "X (my password)", "X (the bank PIN)", "X (password)"
    for skip in (0, 1, 2):
        j = len(words) - 1 - skip
        if j < 0:
            break
        opened = max(words[j].rfind(c) for c in _OPENERS)
        if opened < 0:
            continue
        inner = [w.casefold() for w in ([words[j][opened + 1:]] if words[j][opened + 1:] else []) + words[j + 1:]]
        if (any(not w.isalpha() for w in inner) or len(inner) > 2
                or (len(inner) == 2 and inner[0] not in _DETERMINERS)):
            break
        if opened > 0:
            return _judge_before(text, head, toks[j].start(), words[j][:opened], frozenset())  # "X(my password)"
        if j == 0:
            return None, False
        return _judge_before(text, head, toks[j - 1].start(), words[j - 1], frozenset())
    for skip in (0, 1, 2):
        j = len(words) - 1 - skip
        if j < 0:
            break
        between = [w.casefold() for w in words[j + 1:]]
        if any(not w.isalpha() for w in between) or (skip == 2 and between[0] not in _DETERMINERS):
            continue
        cand = words[j].casefold()
        everyday: frozenset = frozenset()
        if cand in ("is", "was", "as", "for"):
            if j == 0:
                return None, False
            tok, raw = toks[j - 1], words[j - 1]
            if cand == "as":
                everyday = _AS_EVERYDAY | _THING_WORDS | _FOLLOWER_WORDS
            elif cand == "for":
                everyday = _FOR_EVERYDAY | _THING_WORDS | _FOLLOWER_WORDS | _COMPOUND_WORDS
        elif cand.endswith(("'s", "’s")) and len(cand) > 2 and between and between[0] in _DETERMINERS:
            tok, raw = toks[j], words[j][:-2]
        else:
            continue
        return _judge_before(text, head, tok.start(), raw, everyday)
    return None, False


#: Strict literal superset of `_SAID_LABEL` (case-folded via `_fold_for_gate`)
#: so `said_secrets()` skips scanning clean text when no label marker exists.
_SAID_LABEL_GATE_MARKERS = (
    "key",
    "token",
    "code",
    "pin",
    "pass",
    "pw",
    "secret",
    "log",
    "credential",
    "kennwort",
    "contrase",
    "senha",
)


def _is_identity_spaced_ascii(value: str) -> bool:
    """True when ``_spaced(value)`` produces ``text == value`` (no non-ASCII
    plain-form translations, no tabs/CR/vertical/separator whitespace
    ``\\r\\t\\x0b\\x0c\\x1c-\\x1f``, no multi-space runs, no mixed
    space+newline runs, and no 5+-newline runs)."""
    return (
        value.isascii()
        and "\r" not in value
        and "\t" not in value
        and "\x0b" not in value
        and "\x0c" not in value
        and "\x1c" not in value
        and "\x1d" not in value
        and "\x1e" not in value
        and "\x1f" not in value
        and "  " not in value
        and " \n" not in value
        and "\n " not in value
        and "\n\n\n\n\n" not in value
    )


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

    * H-28 review round 3: what runs on from a hidden value (:func:`_run_on`:
      the rest of a quoted value; a word with a value's shape; a plain word,
      "is currently X", "correct horse X", unjudged); a label's tail when no
      rule above hid a value or judged the word after it (:func:`_tail`:
      after a password label fail closed is the DEFAULT, "my password, X",
      "the password? X", "password for portal X"); and a value written before
      a password or PIN label (:func:`_before_label`: "4417 is my PIN").
      Every space on the same line counts (a no-break space too: :data:`_H`).

    * H-31: the rules read the text with every run of spaces, tabs and
      line breaks written as one space or its line breaks (:func:`_spaced`),
      so "PIN:" and ten spaces, or "passcode:" then a new line and spaces,
      reads as "PIN: " and "passcode:\\n"; full-width signs and letters as
      plain ones ("PIN：44179"). What is hidden is hidden in *value* as it
      was written (each run whole). A label and its sign followed by a sign
      no value starts with ("PIN: )") cannot be judged (fail closed).

    Linear in the text (each label reads a bounded stretch around it). Pure."""
    if not isinstance(value, str) or not value:
        return (value if isinstance(value, str) else ""), False
    identity_spaced = _is_identity_spaced_ascii(value)
    if identity_spaced:
        text = value
        starts: list[int] | None = None
        runs: list[tuple[int, int, int, int]] | None = None
    else:
        text, starts, runs = _spaced(value)
    spans: list[tuple[int, int]] = []
    unjudged = False
    low = _fold_for_gate(text)
    if any(marker in low for marker in _SAID_LABEL_GATE_MARKERS):
        for m in _SAID_LABEL.finditer(text):
            # H-31 (review 6): "pass\u2013word" and "pass\nword" are "pass-word"
            # and "pass word" (:data:`_LJ`); review 7: "pass.code" and
            # "pin/code" are "pass-code" and "pin-code" (:data:`_LJS`).
            label = " ".join(m.group(1).casefold().translate(_LABEL_SIGNS).split())
            strong = label.rstrip("s") in _STRONG or label in _STRONG
            got, unsure, phrase = _read_label(text, m.start(), m.end(), label, strong)
            spans.extend(got)
            if not got and not phrase and (strong or label in _BEFORE_LABELS):
                # H-28 review round 3: "4417 is my PIN", "X is the password".
                before, unsure_before = _before_label(text, m.start())
                if before is not None:
                    spans.append(before)
                unsure = unsure or unsure_before
            unjudged = unjudged or unsure
    ks_cache: dict[str, bool] = {}
    for m in _KEY_RUN.finditer(text):
        run = m.group(0)
        is_key = ks_cache.get(run)
        if is_key is None:
            is_key = key_shaped(run)
            ks_cache[run] = is_key
        if is_key:
            core = run.strip("./_-")
            start = m.start() + run.index(core)
            spans.append((start, start + len(core)))
    if not spans:
        return value, unjudged
    # H-31: each span read in the view is hidden where it was written.
    if starts is None or runs is None:
        if "\n\n" in value:
            _, starts, runs = _spaced(value)
            spans = [
                (_in_value(starts, runs, s)[0], _in_value(starts, runs, e - 1)[1])
                for s, e in spans
                if e > s
            ]
        else:
            spans = [(s, e) for s, e in spans if e > s]
    else:
        spans = [
            (_in_value(starts, runs, s)[0], _in_value(starts, runs, e - 1)[1])
            for s, e in spans
            if e > s
        ]
    # Spans that touch or overlap are hidden as ONE ("password: '***'").
    spans.sort()
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out: list[str] = []
    at = 0
    for start, end in merged:
        out.append(value[at:start])
        out.append(MASK)
        at = end
    out.append(value[at:])
    return "".join(out), unjudged


def _read_label(text: str, label_at: int, end: int, label: str,
                strong: bool) -> "tuple[list[tuple[int, int]], bool, bool]":
    """``(spans to hide, unjudged, phrase)`` for the label that ends at
    *end* (:func:`said_secrets`'s rules, in order); *phrase*: the word
    straight after it is a thing it has, an ordinary follower, a word that
    names the value or another label ("password manager", "pin code"), so
    no value is written before it either."""
    plural = label.endswith("s")
    runs = label not in _NO_RUN_ON
    # H-28 review round 4: a second value may follow the first
    pair = strong or label.rstrip("s") in _PAIR_LABELS
    spans: list[tuple[int, int]] = []
    named = False
    # Twice at most: the label, then the label with a word that names the
    # value ("login name", "the secret word").
    for again in (False, True):
        span: "tuple[int, int] | None" = None
        unsure = False
        tail: "tuple[int, bool] | None" = None
        phrase = False
        sep = _SAID_SEP.match(text, end)
        # H-28 review round 2: "to" / "should be" after the label ("set my
        # password to X", "my password was changed to X"); "pass" is a label
        # only before ":" or "=".
        verb = _said_verb(text, label_at, end, strong) if label != "pass" else None
        if sep is not None or verb is not None:
            if sep is not None:
                if label == "pass" and not sep.group("sym"):
                    return spans, False, True  # "pass is …": the verb, not a label
                span, unsure, tail = _judged(text, sep.end(), strong,
                                             sym=sep.group("sym") is not None or sep.group("wsym") is not None,
                                             dash=sep.group("dash") is not None,
                                             word=sep.group("word") is not None or sep.group("poss") is not None)
            if verb is not None:
                # Both are read: "my password was updated to X" hides
                # "updated" (after "was") and X (after "to"); the verb's
                # reading decides whether the label could be judged.
                if span is not None:
                    spans.append(span)
                span, unsure, tail = _verb_judged(text, verb[0], strong, verb[1])
        elif label == "pass":
            return spans, False, True  # "pass" is a label only before ":" or "=" ("pass the salt")
        else:
            gap = _GAP.match(text, end)
            got = _value_at(text, gap.end()) if gap is not None else None
            if got is None:
                # H-28 review round 3: a comma, a "?", a dash or a quote
                # straight after the label: read its tail.
                tail = (end, False)
            else:
                start, stop, word = got
                folded = word.casefold().strip("'’")
                if _sign_only(word):
                    tail = (end, False)  # "PIN # 4417", "password / …": read its tail
                elif _value_shaped(word):
                    span = (start, stop)
                elif folded in _FUNCTION_WORDS:
                    clause = _SAID_CLAUSE.match(text, end)
                    if clause is not None:
                        span, unsure, tail = _judged(text, clause.end(), strong,
                                                     sym=clause.group("sym") is not None, dash=False,
                                                     word=clause.group("word") is not None
                                                     or clause.group("verb") is not None)
                    if span is None and not unsure and strong and _MODAL_AFTER.match(text, end):
                        # H-28 review round 2: "the password will remain X",
                        # "my password should work": not read, so not judged.
                        unsure, tail = True, None
                    elif clause is None and not unsure:
                        tail = (end, False)  # H-28 review round 3: read the label's tail
                elif folded in _COMPOUND_WORDS and not again:
                    end, named = stop, True
                    continue  # "login name …": read on from the word
                elif folded in _THING_WORDS or folded in _FOLLOWER_WORDS or _SAID_LABEL.fullmatch(word):
                    # "password manager", "key points", "pin code"; H-28
                    # review round 3: after a password label, one word on.
                    phrase = True
                    if strong and not _SAID_LABEL.fullmatch(word):
                        tail = (stop, True)
                elif strong and not plural:
                    unsure = True  # "password sunshine": it may be the password
                else:
                    span = (start, stop)  # "PIN sunshine", "login jdoe"
        if span is not None:
            hidden, more = _run_on(text, span[0], span[1], strong=strong, runs=runs, pair=pair)
            spans.extend(hidden)
            unsure = unsure or more
        elif tail is not None and not unsure:
            hidden, unsure = _tail(text, tail[0], strong, thing=tail[1], pair=pair)
            spans.extend(hidden)
        return spans, unsure, phrase or named
    return spans, False, named


#: The evidence fields that can carry a secret.
MASKED_FIELDS = ("command", "url", "text", "path")


def mask_event(event: dict) -> dict:
    """A copy of *event* with its free-text fields masked."""
    out = dict(event)
    for key in MASKED_FIELDS:
        if key in out:
            out[key] = mask(out[key])
    return out
