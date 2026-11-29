"""v1.532.0 (fourth review, decision D2): the shared secret mask
(``detections.redact.mask``) knows the key shapes people paste.

Before: ``mask`` caught OpenAI/Anthropic/GitHub/Slack/AWS shapes and secret-
named ``key=value`` pairs, and only ``providers.failure_words.mask_failure_text``
knew a bare ``Bearer <value>``, Google ``AIza…``, Hugging Face ``hf_…``, Groq
``gsk_…`` and xAI ``xai-…``. Missed by both: Stripe ``sk_live_``/``rk_live_``
(and ``_test_``), GitLab ``glpat-``, npm ``npm_``, Google OAuth ``GOCSPX-``, a
JWT, a PEM private key block and an Entra (Azure AD) client secret. Every
surface that masks (findings, approvals, step detail, recaps, memory, the work
record) goes through ``mask``, so the shapes live there now.

Pinned here, per shape: a positive (a value ASSEMBLED AT RUN TIME from pieces,
never one literal shaped like a real key), a negative (ordinary words close to
it stay), idempotence (masking twice changes nothing), and linear cost (four
times the text costs about four times the time; ratios, never wall-clock
bars). Plus: ``mask_failure_text`` says what it said before for text with no
secret in it, and its own extra shapes are the shared mask's, verbatim.
The lock-step with ``dashboard/lib/stepDetail.ts`` is
``tests/test_redact_linear_v1349.py::test_the_dashboard_masks_with_the_daemon_s_rules``.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from iron_jarvis.detections.redact import _RULES, mask
from iron_jarvis.providers import failure_words as FW

# --------------------------------------------------------------- the values
# Every value is built from pieces at run time (the repository is public; no
# literal here is shaped like a real credential).

FILL = "Fake" + "Example" + "0123456789" + "NotReal" + "Value12"  # 35 letters and digits


def _stripe(kind: str, mode: str) -> str:
    return kind + "_" + mode + "_" + FILL[:24]


def _gitlab() -> str:
    return "gl" + "pat-" + FILL[:20]


def _npm() -> str:
    return "np" + "m_" + (FILL + "XYZ12")[:36]


def _google_oauth() -> str:
    return "GOC" + "SPX-" + FILL[:28]


def _jwt() -> str:
    return ("ey" + "J" + "hbGciFake0Example") + "." + ("ey" + "J" + "zdWIExample1Fake") + "." + ("c2ln" + "NotReal2Sig_value")


def _pem(kind: str = "RSA ") -> str:
    body = "\n".join(["MII" + "Fake" + "Body" + str(i) * 40 for i in range(4)])
    return "-----BEGIN " + kind + "PRIVATE KEY-----\n" + body + "\n-----END " + kind + "PRIVATE KEY-----"


def _entra() -> str:
    # three characters, a digit, "Q~", then 34 characters: 40 in all.
    return "Abc" + "8" + "Q" + "~" + (FILL + "a.b")[:34]


# Folded in from failure_words (already masked by mask_failure_text).
def _bearer() -> str:
    return "Bear" + "er " + "abc" + "123" + "Example.value"


def _aiza() -> str:
    return "AI" + "za" + FILL[:33]


def _hf() -> str:
    return "h" + "f_" + FILL[:30]


def _gsk() -> str:
    return "gs" + "k_" + FILL[:30]


def _xai() -> str:
    return "xa" + "i-" + FILL[:30]


#: (name, value, the masked text's kept prefix: what kind of thing it was)
SHAPES = [
    ("stripe secret live", lambda: _stripe("sk", "live"), "sk_live_***"),
    ("stripe restricted live", lambda: _stripe("rk", "live"), "rk_live_***"),
    ("stripe secret test", lambda: _stripe("sk", "test"), "sk_test_***"),
    ("stripe restricted test", lambda: _stripe("rk", "test"), "rk_test_***"),
    ("gitlab", _gitlab, "glpat-***"),
    ("npm", _npm, "npm_***"),
    ("google oauth", _google_oauth, "GOCSPX-***"),
    ("jwt", _jwt, "eyJ***"),
    ("pem rsa", _pem, "-----BEGIN RSA PRIVATE KEY-----***-----END RSA PRIVATE KEY-----"),
    ("pem plain", lambda: _pem(""), "-----BEGIN PRIVATE KEY-----***-----END PRIVATE KEY-----"),
    ("pem openssh", lambda: _pem("OPENSSH "), "-----BEGIN OPENSSH PRIVATE KEY-----***-----END OPENSSH PRIVATE KEY-----"),
    ("entra", _entra, "***"),
    ("bare bearer", _bearer, "Bearer ***"),
    ("google api key", _aiza, "AIza***"),
    ("hugging face", _hf, "hf_***"),
    ("groq", _gsk, "gsk_***"),
    ("xai", _xai, "xai-***"),
]


@pytest.mark.parametrize("name,make,masked", SHAPES, ids=[s[0] for s in SHAPES])
def test_the_shared_mask_takes_out_the_key_people_paste(name, make, masked):
    value = make()
    text = f"here it is: {value} and that was all"
    out = mask(text)
    assert out == f"here it is: {masked} and that was all", (name, out)
    # Nothing of the secret body survives (its first distinctive piece).
    for piece in ("FakeExample", "MIIFakeBody", "hbGciFake0", "abc123Example"):
        assert piece not in out, (name, out)
    # Idempotent: the D1 pass and the dashboard's second mask re-mask stored text.
    assert mask(out) == out, (name, out)
    # The failure words say the same (they go through the shared mask first).
    assert FW.mask_failure_text(text) == out, name
    assert FW.mask_failure_text(text, strict=True) == out, name


def test_a_pem_block_cut_before_its_end_line_is_still_masked():
    cut = _pem()[:90]
    assert "-----END" not in cut
    out = mask(cut + " ")
    assert out.startswith("-----BEGIN RSA PRIVATE KEY-----***"), out
    assert "MIIFakeBody" not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "run npm_install first, then npm_ci",
        "set the mode to sk_live or sk_test in the settings",
        "the sk_live_ prefix is for live mode",
        "a JWT is three parts split by dots, the first starts with eyJ",
        "decode the JWT header eyJhbGci to read it",
        "GOCSPX is the prefix Google uses",
        "glpat- tokens expire",
        "the files are a.b.c and x.y.z",
        "-----BEGIN CERTIFICATE-----\nMIIBpublicpart\n-----END CERTIFICATE-----",
        "-----BEGIN PUBLIC KEY-----\nMIIBpublicpart\n-----END PUBLIC KEY-----",
        "a path like ~/notes/8Q~draft stays",
        "Bearer authentication failed",
        "the version is 1.2.3-rc.4 and the build is 20261118",
        "hf_hub and gsk_ and xai- are prefixes",
    ],
)
def test_ordinary_words_close_to_a_key_are_left_alone(text):
    assert mask(text) == text
    assert FW.mask_failure_text(text) == text


def test_an_entra_shape_too_long_or_too_short_is_left_alone():
    entra = _entra()
    assert mask(entra) == "***"
    too_long = entra + "Q"
    assert mask(too_long) == too_long
    too_short = entra[:-4]
    assert mask(too_short) == too_short
    no_tilde = entra.replace("~", "x")
    assert mask(no_tilde) == no_tilde


# ---------------------------------------------- the failure words, unchanged

# The v1.389 failure masks as they were, verbatim: the reference.
OLD_FAILURE_MASKS = (
    (
        re.compile(r"(\bbearer:?\s+)(?![*]{3})(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        r"\1***",
    ),
    (re.compile(r"\b(AIza)[0-9A-Za-z_-]{30,}"), r"\1***"),
    (re.compile(r"\b(xai-|gsk_|hf_)[A-Za-z0-9]{20,}"), r"\1***"),
)


def test_the_failure_words_extra_shapes_are_the_shared_mask_s_own():
    shared = {(p.pattern, p.flags) for p, _ in _RULES}
    for rx, _ in FW._FAILURE_MASKS:
        assert (rx.pattern, rx.flags) in shared, rx.pattern
    for rx, _ in OLD_FAILURE_MASKS:
        assert (rx.pattern, rx.flags) in shared, rx.pattern


FUZZ = [
    "Bearer ", "bearer: ", "AIza", "hf_", "gsk_", "xai-", "token=", "password: ",
    "Authorization: ", "sk-", "ghp_", "AKIA", "a", "Z", "1", "9", "x", "_", "-", ".",
    "/", "=", "+", " ", "\n", "***", "abcdefgh", "12345678", "ABCDEFGHIJKLMNOP",
    "https://u:p@h", "-u me:pw", '"', "'", ",", ";",
]


def test_the_failure_words_say_what_they_said_before_about_text_without_a_new_shape():
    # Old answer = the first six shared rules (unchanged, still in _RULES) then
    # the old failure masks. Strings here hold none of the new shapes'
    # prefixes, so the answer must be identical.
    old_rules = [
        (p, r) for p, r in _RULES
        if not any(m in p.pattern for m in ("PRIVATE KEY", "sk|rk", "glpat", "npm_", "eyJ", "Q~"))
        and (p.pattern, p.flags) not in {(o.pattern, o.flags) for o, _ in OLD_FAILURE_MASKS}
    ]
    assert len(old_rules) == 6, [p.pattern for p, _ in old_rules]

    def old(text: str) -> str:
        for p, r in old_rules:
            text = p.sub(r, text)
        for p, r in OLD_FAILURE_MASKS:
            text = p.sub(r, text)
        return text

    rng = random.Random(1532)
    changed = 0
    for _ in range(20_000):
        s = "".join(rng.choice(FUZZ) for _ in range(rng.randint(0, 16)))
        want = old(s)
        assert FW.mask_failure_text(s) == want, repr(s)
        changed += want != s
    assert changed > 1_000, f"anti-vacuity: only {changed} fuzzed strings were masked"


# ---------------------------------------------------------------------- cost


#: Between linear (~4) and quadratic (~16) for 2,000 against 8,000 characters.
LINEAR_UNDER = 9
#: One sample is at least this much work (a single call is a few millionths
#: of a second: too short to time on its own).
SAMPLE_S = 0.001
#: Samples of each size in one measurement, taken turn about.
ROUNDS = 7
#: A measurement that reads "not linear" is taken again, this many in all.
MEASUREMENTS = 3


def _best(fn, text: str, repeat: int, clock=time.perf_counter) -> float:
    best = float("inf")
    for _ in range(repeat):
        t0 = clock()
        fn(text)
        best = min(best, clock() - t0)
    return best


def _in_one_go(fn, unit: str, clock=time.perf_counter) -> tuple[float, float, float]:
    """The measurement this file used until v1.609.1: nine single calls on the
    small text, THEN five on the big one, about a tenth of a millisecond in
    all. Kept to show what one slow stretch does to it (below)."""
    small = unit * max(1, 2_000 // len(unit))
    big = unit * max(4, 8_000 // len(unit))
    fn(small)  # warm
    t_small = _best(fn, small, 9, clock)
    t_big = _best(fn, big, 5, clock)
    return t_big / max(t_small, 1e-7), t_small, t_big


def _ratio(fn, unit: str, clock=time.perf_counter) -> tuple[float, float, float]:
    """(ratio, small, big) for 2,000 vs 8,000 characters of *unit*: linear is
    ~4, quadratic ~16.

    A rule's growth is a fact about the rule; a reading of it is taken on a
    machine that is doing other things. On a busy runner one reading of a
    linear rule was 9.4 (Tests 45826001342: 3.6 and 33.9 millionths of a
    second, the big text slow in all five of its calls), and the test passed
    only on its retry. So: each sample is many calls (:data:`SAMPLE_S`), the
    two sizes are sampled turn about (a slow stretch falls on both), the best
    of each is kept, and a reading that still says "not linear" is taken
    again. A rule that IS quadratic reads ~16 every time
    (``test_a_rule_that_looks_again_from_every_start_still_reads_as_one``)."""
    small = unit * max(1, 2_000 // len(unit))
    big = unit * max(4, 8_000 // len(unit))
    fn(small)  # warm
    fn(big)
    loops = max(1, min(2_000, int(SAMPLE_S / max(_best(fn, small, 3, clock), 1e-7))))

    def sample(text: str) -> float:
        t0 = clock()
        for _ in range(loops):
            fn(text)
        return (clock() - t0) / loops

    best: "tuple[float, float, float] | None" = None
    for _ in range(MEASUREMENTS):
        t_small = t_big = float("inf")
        for _ in range(ROUNDS):
            t_small = min(t_small, sample(small))
            t_big = min(t_big, sample(big))
        got = (t_big / max(t_small, 1e-9), t_small, t_big)
        if best is None or got[0] < best[0]:
            best = got
        if best[0] < LINEAR_UNDER:
            break
    assert best is not None
    return best


def _rule(marker: str) -> tuple[re.Pattern[str], str]:
    hits = [(p, r) for p, r in _RULES if marker in p.pattern]
    assert len(hits) == 1, (marker, [p.pattern for p, _ in hits])
    return hits[0]


#: (a piece of the rule's pattern that names it, the hostile runs to time)
HOSTILE = [
    ("PRIVATE KEY", ["-----BEGIN PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----a", "-----BEGIN AAAA"]),
    ("eyJ", ["eyJa-", "eyJabcdefgh.", "eyJabcdefgh-eyJ.", "eyJ_"]),
    ("Q~", ["a8Q~", "aaa8Q~", "aaa8Q~aaaaaaaaaa", "a.~", "aaa8Q~-"]),
    ("sk|rk", ["sk_live_a", "sk_live_", "rk_test_aaaaaaaaaaaaaaaa_"]),
    ("glpat", ["glpat-a", "GOCSPX-", "glpat-glpat-"]),
    ("npm_", ["npm_a", "npm_", "npm_aaaaaaaa_"]),
    ("bbearer:", ["bearer a", "Bearer 1.", "bearer aaaaaaaaaa"]),
]


@pytest.mark.parametrize("marker,units", HOSTILE, ids=[h[0] for h in HOSTILE])
def test_each_new_rule_costs_what_its_text_does(marker, units):
    rx, repl = _rule(marker)
    for unit in units:
        ratio, small, big = _ratio(lambda s: rx.sub(repl, s), unit)
        assert ratio < LINEAR_UNDER, (marker, unit, ratio, small, big)


def test_mask_as_a_whole_costs_what_its_text_does_on_the_new_shapes():
    for unit in ("eyJa-", "-----BEGIN PRIVATE KEY-----", "aaa8Q~", "npm_a", "a.", "a-"):
        ratio, small, big = _ratio(mask, unit)
        assert ratio < LINEAR_UNDER, (unit, ratio, small, big)


def test_a_rule_that_looks_again_from_every_start_still_reads_as_one():
    """The measurement can still tell: a pattern that scans to the end of the
    text from every place it starts costs the square of its text, and reads
    well over the line (about 16)."""
    again = re.compile(r"[-A-Z ]*X")
    ratio, small, big = _ratio(lambda s: again.sub("", s), "-----BEGIN AAAA")
    assert ratio > LINEAR_UNDER, (ratio, small, big)


class _Machine:
    """A clock for a made-up machine: a call costs ``per_char`` a character
    (times the text's length again when ``squared``), and everything costs
    ``slow`` times as much between ``slow_from`` and ``slow_to``."""

    def __init__(self, *, squared: bool = False, slow: float = 1.0, slow_from: float = 0.0,
                 slow_to: float = 0.0) -> None:
        self.now = 0.0
        self.squared, self.slow, self.slow_from, self.slow_to = squared, slow, slow_from, slow_to

    def clock(self) -> float:
        return self.now

    def work(self, text: str) -> None:
        cost = len(text) * 1e-9 * (len(text) / 2_000 if self.squared else 1.0)
        self.now += cost * (self.slow if self.slow_from <= self.now < self.slow_to else 1.0)


def test_one_slow_stretch_is_not_read_as_a_slow_rule():
    """The runner's reading, on a made-up machine with an injected clock: a
    linear rule, and a stretch 2.5 times slower that begins just as the old
    measurement turned to the big text. The old measurement read 10; the one
    used now reads 4, wherever the stretch falls. A quadratic rule reads 16 on
    both, slow stretch or none."""
    unit = "x" * 10
    for start in (0.0, 5e-6, 19e-6, 100e-6, 1e-3, 5e-3):
        m = _Machine(slow=2.5, slow_from=start, slow_to=start + 80e-6)
        ratio, _small, _big = _ratio(m.work, unit, m.clock)
        assert ratio == pytest.approx(4.0, rel=0.01), (start, ratio)
        m = _Machine(slow=2.5, slow_from=start, slow_to=start + 30e-3)   # a stretch longer than one measurement
        assert _ratio(m.work, unit, m.clock)[0] == pytest.approx(4.0, rel=0.01), start
    # What the runner saw: the stretch covers the big text's five calls and none of the small text's.
    m = _Machine(slow=2.5, slow_from=19e-6, slow_to=200e-6)
    assert _in_one_go(m.work, unit, m.clock)[0] == pytest.approx(10.0, rel=0.01)
    for slow in (1.0, 2.5):
        m = _Machine(squared=True, slow=slow, slow_from=20e-6, slow_to=100e-6)
        assert _ratio(m.work, unit, m.clock)[0] > LINEAR_UNDER
