"""Is this message a CORRECTION of how the assistant answers? (v1.305.0)

Pure, deterministic, offline — no model call, no I/O. Idea from
agent-personalizer (MIT, Auny LLC): when the user corrects the SAME thing a
second time, offer to keep it as a standing preference instead of waiting for
them to say "from now on". The detector is CONSERVATIVE on purpose: a false
positive costs the user's attention (a question under a reply they did not
ask for), a false negative costs one more "shorter please".

Three functions:

* :func:`is_correction` — a SHORT user message (<= 280 chars) that both
  FRAMES a correction ("don't", "stop", "too long", "I said", "you keep",
  "instead", "shorter", "plain words" …) AND names a STYLE target (length,
  tables, bullets, emoji, headings, jargon, apologies, filler, asking first,
  tone, language …). A task request ("write a shorter email"), a question
  ("which route is shorter?"), a stop/cancel ("stop the job"), a correction
  of WHAT ("no, the other file") and anything code-shaped are not.
* :func:`is_substance_correction` (v1.507.0, north-star plan 7.1) — the ONE
  shape of a correction of SUBSTANCE this module reads, said straight after
  a reply: "no," (or "wrong,") and then only "A, not B" / "A instead of B" /
  "not B, A" in plain lower-case words ("no, metric units, not imperial"). Even
  more conservative than the style detector: a name, a number or a date, a
  file or other thing being made, "this one" / "the other", "I meant", a
  task verb, a question or a second sentence all read as a one-off fix of
  this reply, never as a lesson. :func:`substance_text` is the owner's own
  words without the "no,".
* :func:`signature` — a normalised key: lower-case, synonyms folded to one
  canonical token ("too long" / "shorten" / "be brief" -> ``short``),
  negation kept as ``not`` unless the canonical token already carries its
  direction, politeness and stop words dropped, light stemming, sorted.
* :func:`similar` — token Jaccard >= :data:`SIMILAR_AT` on two signatures,
  same polarity, at least one shared content token.

:func:`proposal_text` turns the user's own quotes into the sentence the card
offers (the user can edit it before keeping it).
"""

from __future__ import annotations

import re

#: Longest message the detector looks at.
MAX_CHARS = 280
#: Signatures this similar (token Jaccard) are the same correction.
SIMILAR_AT = 0.5

_NEG_WORDS = (
    r"(?:don'?t|do not|dont|stop|never|no more|quit|avoid|without|enough with|"
    r"cut out|cut the|lose the|drop the|ditch the|skip the|get rid of|less|fewer)"
)

# --------------------------------------------------------------------------- #
# what a correction is ABOUT — the style vocabulary
# --------------------------------------------------------------------------- #

#: Style targets: HOW an answer is written or how the assistant works.
_TARGET = re.compile(
    r"\b(?:"
    r"shorter|shorten\w*|brief(?:er|ly)?|concise\w*|terse\w*|succinct\w*|"
    r"short (?:answers|replies|responses|and sweet)|(?:keep (?:it|them|things)|be) short|"
    r"longer|too long|so long|long-winded|verbose|wordy|rambl\w*|waffl\w*|fluff\w*|filler|"
    r"more detail(?:s|ed)?|less detail|elaborate|to the point|to the chase|"
    r"tables?|bullets?|bullet(?:ed)? points?|bulleted|lists|numbered lists?|"
    r"emojis?|emojies|emoticons?|markdown|formatting|headers?|headings?|"
    r"bold(?:ing)?|italics?|code blocks?|all caps|capital letters|exclamation (?:marks?|points?)|"
    r"em ?dash(?:es)?|dashes|prose|paragraphs?|"
    r"jargon|technical terms|acronyms|big words|fancy words|"
    r"(?:plain|simple|normal|everyday) (?:english|words|language|terms)|"
    r"apolog\w*|saying sorry|caveats?|disclaimers?|preambles?|"
    r"small talk|pleasantries|sign-?offs?|recaps?|summar(?:y|ies) at the end|"
    r"repeat(?:ing)? (?:my|the) question|great question|flatter\w*|compliments?|praise|"
    r"sycophan\w*|formal|casual|chatty|enthusiastic|cheerful|robotic|tone|"
    r"follow-?up questions?|clarifying questions?|"
    r"ask(?:ing)? (?:me )?(?:first|before|questions|for (?:confirmation|permission)|permission|if)|"
    r"check(?:ing)? with me|confirm(?:ation)? (?:first|before)|"
    r"explain(?:ing)? (?:everything|yourself|each step|every step|the steps|what you did)|"
    r"explanations?|"
    r"in (?:english|spanish|french|german|portuguese|italian)"
    r")\b",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- #
# how a correction is FRAMED
# --------------------------------------------------------------------------- #

_FRAMES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # a negation at the start: "don't use tables", "stop apologizing",
        # "no more emoji", "never use bullet points", "less jargon"
        # ("stop, the tables are wrong" is an interjection, not a correction)
        r"^" + _NEG_WORDS + r"\b(?!\s*[,.!:;-])",
        # "no tables", "no emoji please", "no bullet points"
        r"^no (?:more )?(?:\w+ )?(?=\S)",
        # "too long", "way too formal", "this answer is too long"
        r"^(?:(?:it'?s|it is|that'?s|that is|this is|they'?re|they are|still|"
        r"way|far|much|a bit|a little|kind of|(?:your|the|this|that) "
        r"(?:answer|reply|response|answers|replies|responses) (?:is|are|was|were))\s+)*"
        r"(?:way |far |much |a bit |a little )?too (?:long|verbose|wordy|formal|casual|"
        r"technical|complicated|complex|chatty|robotic|much|many)\b",
        # "you keep using tables", "I said no emoji", "like I said …"
        r"\b(?:you keep|you always|you still|i said|i told you|i asked (?:you )?(?:for|to|not)|"
        r"like i said|as i said|i already said|how many times|once again)\b",
        r"^again\b",
        r"\binstead\b",
        # length / plainness comparatives in their correction shapes
        r"^(?:a (?:bit|little|lot) |much |way |even )?(?:shorter|briefer|simpler|"
        r"more concise|more brief|less verbose|less wordy|longer|more detail(?:ed|s)?)\b",
        r"\b(?:make|keep) (?:it|that|this|them|things|everything|your "
        r"(?:answers|replies|responses|messages)) (?:a (?:bit|little|lot) |much |way |even )?"
        r"(?:shorter|short|brief|briefer|concise|tighter|simpler|plain|longer|casual|formal)\b",
        r"\b(?:shorter|briefer|simpler|more concise|longer|more detailed) "
        r"(?:answers|replies|responses|messages|please|pls)\b",
        r"\b(?:be|keep it|keep them|keep things) (?:more |a bit more )?(?:brief|concise|short|"
        r"succinct|terse|direct|to the point|plain|simple)\b",
        r"\bshorten (?:it|that|this|them|your (?:answers|replies|responses))\b",
        r"\b(?:get|cut|skip) (?:straight )?to the (?:point|chase)\b",
        r"\b(?:in|use|using|with|speak|talk|write|answer) (?:plain|simple|normal|everyday) "
        r"(?:english|words|language|terms)\b",
        r"^(?:plain|simple) (?:english|words|language)\b",
        r"\bskip the (?:preamble|intro|introduction|small talk|pleasantries|fluff|filler|"
        r"recap|summary|caveats|disclaimers|explanation)\b",
        r"\b(?:answer|reply|respond|write|talk|speak) in (?:english|spanish|french|german|"
        r"portuguese|italian)\b",
    )
)

#: A task request / question / stop shape that is not a correction of style.
_TASK_START = re.compile(
    r"^(?:write|draft|create|generate|build|make (?:a|an|me|the|some)|translate|summari[sz]e|"
    r"find|search|look up|open|run|send|email|schedule|book|show|list|give me (?:a|an|the|some)|"
    r"tell me (?:about|a|an|how|what|why|when|where|who)|add|remove|delete|rename|move|copy|"
    r"fix|debug|explain (?:how|what|why|the|this|that)|compare|calculate|convert|check (?:the|my|if|whether)|"
    r"read|review|edit|update|format (?:the|this|my)|turn (?:this|that|it) into|put (?:this|that|it) in)\b",
    re.IGNORECASE,
)

#: Nouns that make the message about a THING being produced, not about how
#: the assistant talks ("make the email shorter" edits an email).
_ARTIFACT = re.compile(
    r"\b(?:file|files|folder|document|documents|doc|docs|docx|pdf|report|reports|email|emails|"
    r"e-mail|letter|memo|spreadsheet|sheet|workbook|slide|slides|deck|presentation|page|website|"
    r"essay|article|post|tweet|caption|bio|story|poem|song|script|speech|proposal|contract|"
    r"invoice|resume|cv|chapter|section|title|headline|function|method|class|variable|query|"
    r"prompt|ticket|issue|commit|branch|job|task|agent|server|meeting|call|flight|route|trip|"
    r"recipe|video|image|picture|photo|logo|chart|graph|diagram|column|row|cell|formula|"
    r"database|code)\b",
    re.IGNORECASE,
)

#: A correction the user SCOPED to this one case is not a standing preference
#: ("answer in spanish for this client", "too long for the client", "keep it
#: brief, I'm on my phone", "no markdown, this goes into outlook", "less
#: detail on depreciation, more on the credit"). Reviewer, v1.305.0.
_ONE_OFF = re.compile(
    r"\b(?:for (?:this|that|these|those)\b|this (?:time|once)\b|for now\b|just once\b|"
    r"for the client\b|on my phone\b|(?:this|it) goes (?:in|into|to)\b|"
    r"(?:more|less) (?:detail )?on (?:the |my |this )?\w+|"
    # v1.414.0 (coding sessions): a correction scoped to ONE place in the
    # code — "too verbose in this repo", "no caveats in this workspace",
    # "stop explaining yourself in this package" — belongs in that repo's
    # own rules file, never a standing preference for every answer.
    r"(?:in|inside|within|on|across|throughout) (?:(?:this|that|the current) "
    r"(?:repo|repository|project|codebase|code ?base|module|package|crate|workspace|"
    r"monorepo|app|service|session|conversation|chat|case|one|thread|pr|pull request)|"
    # v1.414.0 review: "our" scopes a piece of CODE ("in our repo"), never
    # the user's chats with Jarvis — "no emoji in our chat" is every chat.
    r"our (?:repo|repository|project|codebase|code ?base|module|package|crate|workspace|"
    r"monorepo|app|service|pr|pull request))\b)",
    re.IGNORECASE,
)

#: v1.414.0 (coding sessions): a correction scoped to ONE moment — "be brief
#: right now", "too long today", "too long here" — is not a standing
#: preference either, UNLESS the user says in the same breath that it lasts
#: (:data:`_LASTING`: "you keep using tables, even here", "no emoji anywhere,
#: including here", "today and every day"). Review, v1.414.0.
_MOMENT = re.compile(
    r"\b(?:right now|at the moment|for the moment|today|in here)\b|\bhere[\s.!]*$",
    re.IGNORECASE,
)
_LASTING = re.compile(
    r"\b(?:you keep|you always|you still|every (?:day|time|reply|answer|response|message)|"
    r"forever|anywhere|everywhere|from now on|going forward|from here on|ever again)\b",
    re.IGNORECASE,
)

#: Code / path / link shapes.
_CODE = re.compile(r"```|`|\bdef \w+\(|\bfunction\s*\(|=>|[{};]\s*$|https?://|\w:\\|/\w+/\w+|\.\w{2,4}\b(?=\s|$)")

#: Leading politeness / address the detector looks past.
_LEAD = re.compile(
    r"^(?:(?:(?:hey|hi|ok|okay|ugh|come on|seriously|dude|jarvis|please|pls|plz|kindly|"
    r"also|and|but|so|honestly)\b[\s,.!:;-]*)|(?:(?:no|nope|nah)\s*[,.!:;-]+\s*))+",
    re.IGNORECASE,
)
_ASK_LEAD = re.compile(r"^(?:can|could|would|will) you (?:please |pls )?", re.IGNORECASE)
_TRAIL = re.compile(r"(?:[\s,.!]*(?:please|pls|plz|thanks|thank you|thx|ok|okay|again))+[\s.!?]*$", re.IGNORECASE)


def _strip_lead(text: str) -> str:
    """Drop leading politeness / interjections ("no, …", "please …", "again, …")."""
    out = text.strip()
    for _ in range(4):
        new = _LEAD.sub("", out, count=1).strip()
        if new == out:
            break
        out = new
    return out


def _core(text: str) -> tuple[str, bool]:
    """The message with politeness stripped, and whether it was a polite ask
    ("can you … ?")."""
    raw = " ".join((text or "").split())
    body = _strip_lead(raw)
    asked = False
    m = _ASK_LEAD.match(body)
    if m:
        asked = True
        body = body[m.end():]
    body = _TRAIL.sub("", body).strip()
    body = body.rstrip(" .!?").strip()
    return body, asked


#: A client-scoped reference that ``_ONE_OFF`` rejects for global standing
#: preferences, but that resolves to a confirmed client when the turn is in
#: that client's folder.
_CLIENT_ONE_OFF = re.compile(r"\bfor (?:this|that|the) client\b", re.IGNORECASE)

#: Framing verbs/adverbs that make a client-scoped message a standing rule
#: ("for Hartleys, always use cash basis", "with Hartleys, never use tables").
_CLIENT_RULE_FRAME = re.compile(
    r"\b(?:always|never|don'?t|do not|dont|stop|avoid|prefer|from now on|going forward|"
    r"use|keep|answer|reply|respond|write|format|bill|report|include|exclude|skip|instead|"
    r"rather than|no more|without)\b",
    re.IGNORECASE,
)

#: Quick pure pre-check: could this message be a client-scoped correction?
_MAYBE_CLIENT_SCOPE = re.compile(r"\b(?:for|with)\s+[A-Za-z]", re.IGNORECASE)


def has_client_one_off(text: str) -> bool:
    """True when ``text`` scopes itself to ``for this/that/the client``."""
    return bool(_CLIENT_ONE_OFF.search(str(text or "")))


def maybe_client_scoped(text: str) -> bool:
    """Cheap pure pre-filter before hitting the client map."""
    raw = str(text or "").strip()
    if not raw or len(raw) > MAX_CHARS or raw.count("\n") > 2:
        return False
    return bool(_CLIENT_ONE_OFF.search(raw) or _MAYBE_CLIENT_SCOPE.search(raw))


def _name_pattern(client_name: str) -> "re.Pattern[str] | None":
    tokens = [re.escape(tok) for tok in re.findall(r"[A-Za-z0-9]+", str(client_name or ""))]
    if not tokens:
        return None
    # Match optional apostrophe before trailing s ("Hartley's" <-> "Hartleys").
    joined = r"[\s'-]+".join(
        (t[:-1] + r"'?s" if len(t) > 2 and t.lower().endswith("s") else t) for t in tokens
    )
    return re.compile(rf"\b(?:for|with)\s+(?:the\s+)?{joined}(?:\s+(?:account|client))?\b", re.IGNORECASE)


def strip_client_scope(text: str, client_name: str = "") -> str:
    """Remove leading/trailing client scope clauses (``for Hartleys,`` /
    ``for this client``) from ``text``."""
    out = " ".join(str(text or "").split())
    if client_name:
        rx = _name_pattern(client_name)
        if rx is not None:
            out = rx.sub(" ", out)
    out = _CLIENT_ONE_OFF.sub(" ", out)
    out = re.sub(r"^[\s,:;—–-]+|[\s,:;—–-]+$", "", out)
    out = re.sub(r"\s+([,.!?])", r"\1", " ".join(out.split()))
    return out.strip(" ,;:-").strip()


def is_client_scoped_correction(
    text: str, *, client_name: str = "", in_client_folder: bool = False,
) -> bool:
    """True when ``text`` is a standing correction or rule scoped to a
    CONFIRMED client — either by naming ``client_name`` explicitly
    (``"for Hartleys, always use cash basis"``) or by saying
    ``"for this/the client"`` inside a confirmed client's folder
    (``in_client_folder=True``). Pure; conservative; never raises."""
    try:
        raw = str(text or "")
        if not raw.strip() or len(raw) > MAX_CHARS:
            return False
        if raw.count("\n") > 2 or _CODE.search(raw):
            return False
        flat = " ".join(raw.split())
        body, asked = _core(flat)
        if not body or len(body) < 4:
            return False
        if flat.rstrip().endswith("?") and not asked:
            return False
        has_named = False
        if client_name:
            rx = _name_pattern(client_name)
            has_named = bool(rx is not None and rx.search(flat))
        has_folder_ref = bool(in_client_folder and has_client_one_off(flat))
        if not (has_named or has_folder_ref):
            return False
        remainder = strip_client_scope(flat, client_name)
        rem_body, _rem_asked = _core(remainder)
        if not rem_body or len(rem_body) < 4:
            return False
        if _TASK_START.match(rem_body):
            return False
        if _MOMENT.search(rem_body) and not _LASTING.search(rem_body):
            return False
        # Style correction once client scope is removed (e.g. "answer in spanish for this client")
        if is_correction(remainder):
            return True
        # Standing client rule (e.g. "for Hartleys, always use cash basis")
        if _ONE_OFF.search(rem_body):
            return False
        return bool(_CLIENT_RULE_FRAME.search(rem_body))
    except Exception:  # noqa: BLE001
        return False


def client_correction_text(text: str, client_name: str = "") -> str:
    """Clean preference sentence for a client-scoped correction, with the
    client scope phrase removed (the preference is already stored under that
    client). ``""`` when nothing usable remains."""
    remainder = strip_client_scope(text, client_name)
    cleaned = _clean_quote(remainder)
    if not cleaned:
        return ""
    cleaned = cleaned[0].upper() + cleaned[1:]
    cleaned = cleaned[: MAX_PROPOSAL - 1].rstrip()
    return cleaned + "."


def is_correction(text: str) -> bool:
    """True when ``text`` is a short message correcting HOW the assistant
    answers or works. Conservative; never raises."""
    try:
        raw = str(text or "")
        if not raw.strip() or len(raw) > MAX_CHARS:
            return False
        if raw.count("\n") > 2 or _CODE.search(raw):
            return False
        flat = " ".join(raw.split())
        body, asked = _core(flat)
        if not body or len(body) < 4:
            return False
        if flat.rstrip().endswith("?") and not asked:
            return False  # a question, not a correction ("which one is shorter?")
        if _TASK_START.match(body):
            return False
        if _ARTIFACT.search(body):
            return False
        if _ONE_OFF.search(body):
            return False
        if _MOMENT.search(body) and not _LASTING.search(body):
            return False
        if not _TARGET.search(body):
            return False
        return any(frame.search(body) for frame in _FRAMES)
    except Exception:  # noqa: BLE001 — a detector never breaks a turn
        return False


# --------------------------------------------------------------------------- #
# a correction of SUBSTANCE (v1.507.0, north-star plan 7.1)
# --------------------------------------------------------------------------- #

#: The longest message read as a correction of substance.
SUBSTANCE_MAX_CHARS = 160

#: The message must OPEN by saying the reply was wrong, with punctuation after
#: it: "no, …", "nope - …", "wrong: …", "that's not right, …". "No tables"
#: (no punctuation) is a style request, never this.
_SUBSTANCE_LEAD = re.compile(
    r"^(?:no|nope|wrong|incorrect|not quite|that'?s (?:wrong|not right|incorrect|not it))"
    r"\s*[,:;!-]+\s*",
    re.IGNORECASE,
)
#: One side of the contrast: one to five plain lower-case words.
_SIDE = r"[a-z][a-z'-]*(?:\s+[a-z][a-z'-]*){0,4}"
#: The WHOLE rest is one contrast: "A, not B", "A instead of B", "A rather
#: than B", "not B, A" / "not B but A". Anything more is not this shape.
_CONTRASTS = (
    re.compile(rf"^(?P<a>{_SIDE})\s*,?\s+(?:not|instead of|rather than)\s+(?P<b>{_SIDE})$"),
    re.compile(rf"^not\s+(?P<b>{_SIDE})\s*(?:,\s*|\s+but\s+|,\s*but\s+)(?P<a>{_SIDE})$"),
)
#: Words that point at THIS reply's things ("the other one", "this", "that
#: file") — a fix of this reply, never a lasting lesson.
_POINTING = re.compile(
    r"\b(?:this|that|these|those|it|its|one|ones|other|another|here|there|above|below|"
    r"previous|last|next|first|second|third|former|latter|same|meant|mean|typo)\b",
    re.IGNORECASE,
)


def _substance_rest(text: str) -> str:
    """The message after its "no," lead, or "" when it has none."""
    flat = " ".join(str(text or "").split())
    m = _SUBSTANCE_LEAD.match(flat)
    if not m:
        return ""
    return flat[m.end():].strip().rstrip(".!").strip()


def is_substance_correction(text: str) -> bool:
    """True for "no, A, not B" said in plain lower-case words — the one shape
    of a correction of substance read as a lasting lesson (see the module
    docstring). Pure; conservative; never raises."""
    try:
        raw = str(text or "")
        if not raw.strip() or len(raw) > SUBSTANCE_MAX_CHARS or "\n" in raw.strip():
            return False
        if _CODE.search(raw) or "?" in raw or re.search(r"\d", raw):
            return False
        if is_correction(raw):
            return False  # a correction of style has its own path
        rest = _substance_rest(raw)
        if not rest or re.search(r"[.!?;:]", rest):
            return False  # one sentence only
        # A capital letter is a name, a product or a title: one person's or
        # one thing's, never a lesson in itself ("Tom, not Jane").
        if re.search(r"[A-Z]", rest):
            return False
        if _TASK_START.match(rest) or _ARTIFACT.search(rest) or _ONE_OFF.search(rest):
            return False
        if (_MOMENT.search(rest) and not _LASTING.search(rest)) or _POINTING.search(rest):
            return False
        return any(rx.match(rest) for rx in _CONTRASTS)
    except Exception:  # noqa: BLE001 — a detector never breaks a turn
        return False


def substance_text(text: str) -> str:
    """The suggestion's sentence: the owner's OWN words without the "no,"
    ("no, metric units, not imperial" -> "Metric units, not imperial."). "" when
    the message is not a correction of substance."""
    if not is_substance_correction(text):
        return ""
    rest = _substance_rest(text)
    return (rest[:1].upper() + rest[1:] + ".") if rest else ""



# --------------------------------------------------------------------------- #
# signatures
# --------------------------------------------------------------------------- #

#: Multi-word / synonym folds, applied in order on the lower-cased text.
#: Direction-bearing tokens (``short``, ``long``, ``plain``) absorb negation:
#: "stop rambling" and "be brief" both want ``short``.
_CANON: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p, re.IGNORECASE), tok)
    for p, tok in (
        (r"\b(?:way |far |much |a bit |a little )?too (?:long|verbose|wordy|much text)\b", " short "),
        (r"\b(?:long-winded|verbose|wordy|rambl\w*|waffl\w*)\b", " short "),
        (r"\b(?:less (?:verbose|wordy|text)|fewer words|to the point|to the chase|tl;?dr)\b", " short "),
        (r"\b(?:short(?:er)?|shorten\w*|brief\w*|concise\w*|terse\w*|succinct\w*|tighter)\b", " short "),
        (r"\b(?:longer|more detail(?:s|ed)?|elaborate|in depth|more thorough)\b", " long "),
        (r"\b(?:plain|simple|normal|everyday) (?:english|words|language|terms)\b", " plain "),
        (r"\b(?:jargon|technical terms|acronyms|big words|fancy words|too technical)\b", " plain "),
        (r"\bbullet(?:ed)? points?\b|\bbullets?\b|\bbulleted\b", " bullet "),
        (r"\bnumbered lists?\b|\blists?\b", " list "),
        (r"\bemojis?\b|\bemojies\b|\bemoticons?\b", " emoji "),
        (r"\btables?\b", " table "),
        (r"\bhead(?:er|ing)s?\b", " heading "),
        (r"\bapolog\w*|\bsorry\b", " apology "),
        (r"\bpreambles?\b|\bintros?\b|\bintroductions?\b|\bsmall talk\b|\bpleasantries\b", " preamble "),
        (r"\bfluff\w*|\bfiller\b", " filler "),
        (r"\bcaveats?\b|\bdisclaimers?\b", " caveat "),
        (r"\bfollow-?up questions?\b|\bclarifying questions?\b|\bask(?:ing)? (?:me )?questions\b", " askq "),
        (r"\bwithout asking\b", " not askfirst "),
        (r"^(?:again|enough) with\b", " not "),
        (r"\bask(?:ing)? (?:me )?(?:first|before)|\bcheck(?:ing)? with me\b|\bconfirm(?:ation)? (?:first|before)\b", " askfirst "),
        # "you keep using tables" complains ABOUT tables: same as "no tables".
        (r"\byou (?:keep|always|still)(?: on)?(?: (?:using|adding|putting|doing|writing|saying|giving|making|being))?\b", " not "),
        (r"\bem ?dash(?:es)?\b|\bdashes\b", " dash "),
        (r"\bexclamation (?:marks?|points?)\b", " exclaim "),
        (r"\bgreat question\b|\bflatter\w*|\bcompliments?\b|\bpraise\b|\bsycophan\w*", " flattery "),
        (r"\bsummar(?:y|ies) at the end\b|\brecaps?\b", " recap "),
        (r"\b(?:don'?t|do not|dont|stop|never|no more|quit|avoid|without|enough with|"
         r"cut out|cut the|lose the|drop the|ditch the|skip the|get rid of|less|fewer)\b", " not "),
        (r"\bno\b", " not "),
    )
)

#: Tokens that carry their own direction (negation is folded into them).
_SELF_POLAR = frozenset({"short", "long", "plain"})

#: Words with no signal for "which correction is this".
_STOP = frozenset(
    """
    a an the and or but so to of in on at for with by from as is are was were be been being
    it its it's this that these those them they their there here i i'm im me my mine you your
    you're yours we us our he she his her please pls plz thanks thank thx again said told
    keep keeps kept make made making use used using just only really very much way bit little
    lot even more most also too still always ever all any some every each one ones thing things
    answer answers reply replies response responses message messages output text write writing
    written do does did doing done can could would will should shall may might must want need
    like as how what when where why who which if then than ok okay hey hi yeah yes no nope nah
    come seriously dude jarvis honestly now going get got stuff put putting add adding
    ugh hmm argh kindly
    give giving tell telling say saying talk talking speak speaking be being been instead
    """.split()
)


def _stem(word: str) -> str:
    """A light stem: trailing ``ies``/``es``/``s``/``ing``/``ed`` off longer words."""
    w = word
    for suf, rep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)] + rep
    return w


def signature(text: str) -> str:
    """The normalised key of a correction (sorted space-joined tokens).

    ``"shorter please"``, ``"make it shorter"`` and ``"too long, shorten it"``
    all sign as ``"short"``; ``"no tables"`` and ``"stop using tables"`` as
    ``"not table"``. Never raises (``""`` on failure)."""
    try:
        low = " ".join(str(text or "").lower().split())
        low = re.sub(r"^(?:no|nope|nah)\s*[,.!:;-]+\s*", "", low)  # "no, …" is an interjection
        low = low.replace("\u2019", "'")
        for pat, tok in _CANON:
            low = pat.sub(tok, low)
        words = re.findall(r"[a-z][a-z']*", low)
        toks: set[str] = set()
        for w in words:
            w = w.strip("'")
            if not w or w in _STOP:
                continue
            if w in ("not",) or w in _SELF_POLAR or w in _CANON_TOKENS:
                toks.add(w)
                continue
            if len(w) < 3:
                continue
            toks.add(_stem(w))
        if toks & _SELF_POLAR:
            toks.discard("not")
        return " ".join(sorted(toks))
    except Exception:  # noqa: BLE001
        return ""


_CANON_TOKENS = frozenset(tok.strip() for _, tok in _CANON)


def similar(a: str, b: str) -> bool:
    """Do two signatures name the same correction? Jaccard >= SIMILAR_AT on
    their tokens, the same polarity, and at least one shared content token."""
    try:
        sa = set((a or "").split())
        sb = set((b or "").split())
        if not sa or not sb:
            return False
        if ("not" in sa) != ("not" in sb):
            return False
        shared = (sa & sb) - {"not"}
        if not shared:
            return False
        return len(sa & sb) / len(sa | sb) >= SIMILAR_AT
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# the sentence the card offers
# --------------------------------------------------------------------------- #

_CLEAN_LEAD = re.compile(
    r"^(?:(?:(?:ugh|ok|okay|hey|jarvis|come on|seriously|again|once again|"
    r"i said|i told you|like i said|as i said|i already said|please|pls|plz|kindly|and|but|so)"
    r"\b[\s,.!:;-]*)|(?:(?:no|nope|nah)\s*[,.!:;-]+\s*)|(?:(?:no|nope|nah)\s*$))+",
    re.IGNORECASE,
)
_CLEAN_INNER = re.compile(r"\s*,?\s*\b(?:please|pls|plz)\b\s*,?", re.IGNORECASE)
_CLEAN_TRAIL = re.compile(r"(?:[\s,.!]*(?:again|thanks|thank you|thx|ok|okay))+[\s.!?]*$", re.IGNORECASE)

#: Longest proposal sentence.
MAX_PROPOSAL = 280

#: Quotes shaped like an instruction.
_IMPERATIVE = re.compile(
    r"^(?:don'?t|do not|dont|never|no|stop|use|keep|make|be|avoid|skip|answer|reply|write|"
    r"talk|speak|plain|simple|shorter|briefer|less|fewer|more|quit|get|cut|always)\b",
    re.IGNORECASE,
)


def _clean_quote(text: str) -> str:
    out = " ".join(str(text or "").split())
    out = _ASK_LEAD.sub("", _CLEAN_LEAD.sub("", out)).strip()
    out = _CLEAN_TRAIL.sub("", out).strip()
    out = _CLEAN_INNER.sub(" ", out)
    out = re.sub(r"\s+([,.!?])", r"\1", " ".join(out.split()))
    out = out.strip(" ,;:-").rstrip(".!?").strip()
    return out


def proposal_text(quotes: list[str]) -> str:
    """A clean standing-preference sentence from the user's OWN words.

    Strips "no,", "please", "again", "I said" and the like, capitalises, ends
    with a period. Picks the most informative quote (most words after
    cleaning; the first given wins a tie — pass the newest first). ``""`` when
    nothing usable is left."""
    best = ""
    best_key: tuple[int, int] = (-1, -1)
    for q in quotes or []:
        c = _clean_quote(q)
        if not c:
            continue
        # An instruction ("no tables", "keep it short") reads as a standing
        # preference; a complaint ("too long", "you keep …") reads less well.
        key = (1 if _IMPERATIVE.match(c) else 0, len(c.split()))
        if key > best_key:
            best, best_key = c, key
    if not best:
        return ""
    best = best[0].upper() + best[1:]
    best = best[: MAX_PROPOSAL - 1].rstrip()
    return best + "."


__all__ = [
    "MAX_CHARS",
    "MAX_PROPOSAL",
    "SIMILAR_AT",
    "SUBSTANCE_MAX_CHARS",
    "client_correction_text",
    "has_client_one_off",
    "is_client_scoped_correction",
    "is_correction",
    "is_substance_correction",
    "maybe_client_scoped",
    "proposal_text",
    "signature",
    "similar",
    "strip_client_scope",
    "substance_text",
]
