"""Chat knows the apps by name, and what is connected (v1.354.0, G39).

Before this, chat recognised an app only through a short word list
(``settings.records._APP_WORDS``): "check my Gmail", "open my inbox" and "is
github connected?" armed nothing, "search my Google Drive for the lease"
armed WEB search, and the model was never told what is connected.

ONE matcher, built from the catalog itself (:data:`connectors.catalog.CATALOG`
— its names, plus the words people use for them in :data:`ALIASES`), read by:

* ``settings.records.record_tools_for`` — a named app arms ``app_connect``;
* ``daemon.chat_turn._gather_grounding`` — a short "Apps named in this
  message" section saying, for each, connected (N tools) or not (both lanes);
* the stream lane (``routes/chat.py``) — a named app that IS connected with
  tools loaded has its tools ask-armed (visible, never granted);
* ``tools.autoselect`` — the web rule does not fire when the only web signal
  is a catalog app's name ("search my Google Drive" is not a web search);
* both chat lanes' doors (v1.359.0, G41) — a named app that is NOT connected,
  named for the user's own data in it rather than in research about it
  (:func:`connect_offers`), puts its Connect door under the reply whether or
  not the model called ``app_connect`` (``daemon.doors.with_connect_door``).

Rules that keep it honest:

* An app whose NAME is an everyday word (:data:`GENERIC` — Knowledge graph,
  Fetch web pages, Files & folders, Box, Step-by-step reasoning) counts only
  beside a connect / set-up verb ("connect Box"), never in "put it in a box".
  v1.357.0 (G82): those four took the Tools page's names (one catalog, one
  name); the names they had before stay in :data:`ALIASES`, so "set up
  sequential thinking" and "connect the filesystem" still name them.
* "my email" / "my inbox" are matched under Gmail only when no other mail
  service is named ("check my Outlook inbox" names Microsoft 365). v1.360.0
  (lane 10B): an everyday word names a KIND of app — :func:`resolve_kinds`
  turns it into the mail (or calendar) app the user CONNECTED, or one choice
  naming every app of that kind when none is; "my calendar" is never offered
  as Microsoft 365 on those words alone.
* v1.360.0 (lane 10B): the Connect door is for the user's OWN data only, and
  the default is no door (:func:`_for_own_data`): "stripe the table rows",
  "explain how postgres indexes work" and "a post about our GitHub launch"
  name no data of the user's.
* Claude Code and Codex are not catalog apps; :func:`clis_named` finds them so
  the section can say whether they are signed in, from the CACHED verdict
  (``ProviderManager.cli_login_status`` — never a probe).

Pure text work here; the status reads are split by where they may run:
:func:`live_tools` is in-memory and runs ON the loop (the registry is iterated
— a worker thread could race a pack registering, the v1.311.0 rule), and
:func:`app_states` does the blocking reads (the connections table, the memory
bases) and must be called OFF the loop. Neither ever raises.
"""

from __future__ import annotations

import bisect
import re
from functools import lru_cache
from typing import Any

#: The longest message text the matcher reads (the autoselect bound).
_MAX_TEXT = 4000

#: v1.361.0 (lane 11B, the final hunt's regression 6): "outlook" in lower
#: case names the app only where the everyday word cannot stand — after a
#: place or a possessive ("in outlook", "from my outlook") and not followed
#: by the view's own words ("my outlook on life", "my outlook is bright"),
#: or before the app's own things ("outlook inbox"). "give me your outlook
#: on the market" and "the outlook for 2027" stay the word.
#: v1.361.0 integrate (lane 11B's review note): "In my outlook, the market
#: will recover" / "From my outlook, this looks bad" — a SENTENCE that opens
#: with "in/from my/our outlook," is the idiom for "in my view", never the
#: app (the possessive reading put a Microsoft 365 door under it). Python's
#: lookbehind is fixed-width, so each opening is its own lookbehind; a
#: mid-sentence place ("find the invoice in my outlook, then forward it")
#: keeps its reading, and a capitalised "Outlook" always names the app.
#: v1.361.0 re-review: the opening is the idiom with or without the comma
#: ("in my outlook the market will recover", "From my outlook as an
#: investor this is risky", "in my outlook as a manager, people come
#: first" each offered the Microsoft 365 door, which neither v1.359.0 nor
#: v1.360.1 did). The app's own things after the word ("In my outlook
#: inbox, …", "from my outlook account, …") still name it through the
#: second alternative of :data:`_LOWER_OUTLOOK`, which this guard does not
#: cover.
_OUTLOOK_VIEW_IDIOM = (
    r"(?!(?:"
    + "|".join(
        rf"(?<={lead}{prep}\s{poss}\s)"
        for lead in (r"^", r"\n", r"[.!?]\s", r"[.!?]\s\s")
        for prep in ("in", "from")
        for poss in ("my", "our")
    )
    + r")outlook\b)"
)
_OUTLOOK_CONNECT_LOOKBEHIND = (
    r"(?:(?<=\bconnect\s)|(?<=\breconnect\s)|(?<=\badd\s)|(?<=\bset\sup\s)"
    r"|(?<=\bsetup\s)|(?<=\blink\s)|(?<=\bhook\sup\s)|(?<=\bconfigure\s)"
    r"|(?<=\benable\s)|(?<=\bintegrate\s)|(?<=\bturn\son\s))"
)
_LOWER_OUTLOOK = (
    _OUTLOOK_VIEW_IDIOM
    + r"(?:(?<=\bin\s)|(?<=\bon\s)|(?<=\bto\s)|(?<=\bvia\s)|(?<=\bfrom\s)|(?<=\binto\s)"
    r"|(?<=\bmy\s)|(?<=\bour\s)|(?<=\busing\s)|(?<=\bthrough\s)"
    r"|(?<=\bmy\swork\s)|(?<=\bmy\spersonal\s)|(?<=\bmy\sschool\s)|(?<=\bour\swork\s))"
    r"outlook(?!\s+(?:on|for|of|about|is|was|has|had|remains|looks|seems|changed|will|would)\b)"
    r"|"
    + _OUTLOOK_CONNECT_LOOKBEHIND
    + r"outlook(?!\s+(?:on\s+(?:life|the\s+(?:market|economy|industry|future|world)|q[1-4])\b"
    r"|for\s+(?:the\s+(?:market|economy|year|quarter)|20\d\d|q[1-4])\b"
    r"|of|about|is|was|has|had|remains|looks|seems|changed|will|would)\b)"
    r"|outlook(?=\s+(?:calendars?|inbox(?:es)?|mail|e-?mails?|accounts?|contacts?|folders?)\b)"
)

#: Words people use for a catalog app beyond its catalog name. Regex
#: fragments, matched case-insensitively between word boundaries.
ALIASES: dict[str, tuple[str, ...]] = {
    "github": (r"git\s*hub",),
    "postgres": (r"postgres(?:ql)?",),
    "google_maps": (r"google\s*maps",),
    # v1.354.0 re-review: "my drive" in lower case is this PC's disk ("how
    # much space is left on my drive", "clean up my drive"); only Google's own
    # capitalised name for the Drive root, "My Drive", names the app.
    "google_drive": (r"google\s*drive", r"g-?drive", r"(?-i:My\s+Drive)"),
    "onedrive": (r"one\s*drive",),
    "dropbox": (r"drop\s*box",),
    "brave_search": (r"brave\s*search",),
    # v1.357.0 (G82): the names these cards had before they took the Tools
    # page's ("Filesystem", "Web Fetch", "Knowledge Graph Memory",
    # "Sequential Thinking") — still the words people use for them.
    "filesystem": (r"file\s*system",),
    "fetch": (r"web\s*fetch",),
    "memory": (r"knowledge\s+graph\s+memory",),
    "sequential_thinking": (r"sequential\s*thinking",),
    # v1.356.0 integrate (G60, lane 6D's note): "what's on my calendar
    # tomorrow?" and "check my Outlook inbox" name Microsoft 365 (Outlook, the
    # calendar, OneDrive). "Outlook" only capitalised ("an outlook on the
    # market" is a view), and "my calendar" never as "my calendar year".
    "microsoft_365": (
        r"microsoft\s*365",
        r"office\s*365",
        r"m365",
        r"(?-i:Outlook)",
        r"outlook\.com",
        r"my\s+(?:outlook\s+)?calendar(?!\s+years?\b)",
        # v1.361.0 (lane 11B): a lower-case "outlook" where it can only be
        # the app — a place ("in outlook", "from my outlook") or the app's
        # own things ("outlook inbox") — never the view ("my outlook on
        # life", "the outlook for the market").
        _LOWER_OUTLOOK,
    ),
}

#: The everyday words for mail that mean Gmail (the one mail app in the
#: catalog) — only when no other mail service is named, and never when the
#: word only describes one of the user's own records ("pause my inbox goal",
#: "my email schedule") or an address ("my email address").
_NOT_MAIL_ITSELF = (
    r"(?!\s+(?:address(?:es)?|goals?|schedules?|workflows?|rules?|watchers?|webhooks?"
    r"|sentinels?|reflex(?:es)?|zero|templates?|signatures?)\b)"
)
#: v1.354.0 re-review: "the email" is a MESSAGE the user has in hand ("rewrite
#: the email below", "summarize the email", "make the email shorter") — the
#: everyday request of a new user, which must not be told Gmail is not
#: connected. Only "my email(s)" names the mailbox, and not when it points at
#: text in the message ("my email below:", "my email draft").
_NOT_A_PASTED_ONE = r"(?!\s*(?::|(?:below|above|here|drafts?)\b))"
#: v1.420.0 (C6.1, the re-audit's "summarize my latest emails" → web
#: search): the everyday mail words with a FRESHNESS word between ("my
#: latest emails", "my new mail", "my unread messages", "my recent inbox"),
#: "my mail" itself, and "any new mail" / "any emails from Bob". Each is the
#: user's own mailbox; the freshness word sits INSIDE the app's words, so
#: the web rule's "latest" is blanked with them and never makes the request
#: a web search. Guards beyond :data:`_NOT_MAIL_ITSELF`: never the mail as a
#: trade or a list ("my mail carrier", "any email marketing tips", "my email
#: list"). "messages" counts only with a freshness word ("my new messages"),
#: and not when the message names a chat or texting place (see
#: :data:`_CHAT_PLACE_RX`, applied where the words are read).
_MAIL_FRESH = (
    r"(?:(?:latest|recent|new|newest|unread|last|today['’]?s|todays|incoming|important"
    r"|most\s+recent|old|older|oldest|archived|sent)\s+){1,2}"
)
_NOT_MAIL_TRADE = (
    r"(?!\s+(?:carriers?|man|men|woman|lady|truck|trucks|slots?|order|orders|forwarding"
    r"|marketing|campaigns?|lists?|newsletters?|clients?|apps?|providers?|services?"
    r"|servers?|domains?|accounts?|merge|blast)\b)"
)
#: ...and, for the older "my email(s)" words too (v1.420.0), never the
#: marketing list ("build my email list", "my email campaign"). Narrow on
#: purpose: "check my email account" stays the mailbox.
_NOT_A_LIST = (
    r"(?!\s+(?:marketing|campaigns?|lists?|newsletters?|blasts?|merge)\b)"
)
_MAIL_EVERYDAY_NEW = (
    r"|\bmy\s+" + _MAIL_FRESH + r"(?:e-?mails?|mail|inbox|mailbox|messages)\b"
    + _NOT_MAIL_ITSELF + _NOT_MAIL_TRADE + _NOT_A_PASTED_ONE
    + r"|\bmy\s+mail\b" + _NOT_MAIL_ITSELF + _NOT_MAIL_TRADE + _NOT_A_PASTED_ONE
    + r"|\bany\s+(?:(?:new|unread|more)\s+)?(?:e-?mails?|mail)\b"
    + _NOT_MAIL_ITSELF + _NOT_MAIL_TRADE
    # v1.420.0 review: an act on "THE latest email" ("reply to the latest
    # email", "forward the newest email to Dana") is the mailbox too — a
    # freshness word after "the" names a message in it; never one in hand
    # ("... below:"), and never the bare "the email" (the v1.354.0 rule).
    + r"|\b(?:reply\s+to|respond\s+to|answer|forward|delete|archive|trash|flag|star)\s+the\s+"
    + _MAIL_FRESH + r"(?:e-?mails?|mail|messages)\b"
    + _NOT_MAIL_ITSELF + _NOT_MAIL_TRADE + _NOT_A_PASTED_ONE
)
#: A chat or texting place in the message ("my new messages on slack", "read
#: my unread messages in teams", "my latest text messages"): "messages"
#: there is not the mailbox. Read only for the "messages" reading.
_CHAT_PLACE_RX = re.compile(
    r"\b(?:slack|teams|texts?|texting|sms|whats\s*app|telegram|discord|signal|imessages?"
    r"|phone|linkedin|instagram|facebook|messenger|voicemails?|twitter|dms?|chats?"
    r"|channels?|notion|github|jira|asana|trello|wechat|line|viber|skype|zoom)\b",
    re.IGNORECASE,
)
_GMAIL_WORDS = re.compile(
    r"\bg-?mail\b"
    r"|\bmy\s+e-?mails?\b" + _NOT_MAIL_ITSELF + _NOT_A_LIST + _NOT_A_PASTED_ONE
    + r"|\b(?:my|the)\s+(?:e-?mail\s+)?(?:inbox|mailbox)\b" + _NOT_MAIL_ITSELF
    + _MAIL_EVERYDAY_NEW,
    re.IGNORECASE,
)
_OTHER_MAIL = re.compile(
    r"\b(?:outlook|hotmail|yahoo|icloud|exchange|proton\s*mail|aol)\b", re.IGNORECASE
)

# --------------------------------------------------------------------------- #
# v1.360.0 (lane 10B): an EVERYDAY word names a KIND of app, not Gmail.
# --------------------------------------------------------------------------- #
#: The catalog apps of each kind an everyday word can mean. "check my inbox"
#: named Gmail for everyone, so an Outlook (Microsoft 365) user got "Connect
#: Gmail in Settings" and "Gmail: not connected" while Microsoft 365's tools
#: stayed unarmed (the final re-audit's regression). Google Calendar has no
#: catalog card, so "my calendar" can only ever be Microsoft 365 here — and
#: that is exactly why it is never OFFERED on those words alone.
KIND_APPS: dict[str, tuple[str, ...]] = {
    "mail": ("gmail", "microsoft_365"),
    "calendar": ("microsoft_365",),
}
#: The catalog id the everyday words of each kind are matched under (the
#: matcher's own reading, :data:`_GMAIL_WORDS` and ``ALIASES``).
_KIND_HIT_ID: dict[str, str] = {"mail": "gmail", "calendar": "microsoft_365"}
#: The everyday mail words — :data:`_GMAIL_WORDS` without Gmail's own name.
_GENERIC_MAIL_RX = re.compile(
    r"\bmy\s+e-?mails?\b" + _NOT_MAIL_ITSELF + _NOT_A_LIST + _NOT_A_PASTED_ONE
    + r"|\b(?:my|the)\s+(?:e-?mail\s+)?(?:inbox|mailbox)\b" + _NOT_MAIL_ITSELF
    + _MAIL_EVERYDAY_NEW,
    re.IGNORECASE,
)


def _mail_match_ok(m: "re.Match[str]", t: str) -> bool:
    """Is one match of the everyday mail words really the mailbox (v1.420.0)?
    A "messages" reading ("my new messages") is not when the text names a chat
    or texting place (:data:`_CHAT_PLACE_RX`). Pure."""
    return not (
        re.search(r"\bmessages\Z", m.group(0), re.IGNORECASE) and _CHAT_PLACE_RX.search(t)
    )


def _mail_hits(rx: "re.Pattern[str]", t: str) -> list["re.Match[str]"]:
    """Every match of *rx* (the mail words) in *t* that is the mailbox."""
    return [m for m in rx.finditer(t) if _mail_match_ok(m, t)]
#: "my calendar" (never "my calendar year"), and not "my Outlook calendar".
_GENERIC_CALENDAR_RX = re.compile(r"\bmy\s+calendar(?!\s+years?\b)", re.IGNORECASE)
#: Each kind's apps BY NAME: a message that names one is not generic.
#: v1.361.0 (lane 11B): with the lower-case "outlook" the app's own alias
#: reads ("what's on my calendar in outlook" names Microsoft 365, as the
#: capitalised one always did).
_MAIL_BRAND_RX = re.compile(
    r"\bg-?mail\b|\bmicrosoft\s*365\b|\boffice\s*365\b|\bm365\b|\boutlook\.com\b|(?-i:\bOutlook\b)"
    r"|\b(?:" + _LOWER_OUTLOOK + r")\b",
    re.IGNORECASE,
)
_CALENDAR_BRAND_RX = re.compile(
    r"\bmicrosoft\s*365\b|\boffice\s*365\b|\bm365\b|\boutlook\.com\b|(?-i:\bOutlook\b)"
    r"|\b(?:" + _LOWER_OUTLOOK + r")\b",
    re.IGNORECASE,
)

#: Catalog apps whose name is an everyday word: they count only beside a
#: connect / set-up verb, within a short reach before the name.
GENERIC: frozenset[str] = frozenset(
    {"memory", "fetch", "filesystem", "box", "sequential_thinking"}
)

#: The verbs that make a generic name an app ("connect Box", "set up the
#: filesystem"). "add" is not one ("add a box to the diagram").
CONNECT_VERB = (
    r"(?:connect|reconnect|set\s*up|setup|install|hook\s+up|link|turn\s+on|enable"
    r"|sign\s+in\s+to|log\s+in\s+to)"
)

#: Brand names that are also everyday words: these readings are not the app.
#: v1.359.0 integrate (lane 9C review): a named app that is not connected now
#: puts a Connect door under the reply, so a false reading shows. "I have no
#: notion what to write" / "the faintest notion" and "there is slack in the
#: schedule" / "slack in the plan" are the words, not the apps ("is Slack
#: connected?" and "any Notion pages" still name them).
_NOT_THE_APP: dict[str, str] = {
    "notion": (
        r"(?<![Aa] )(?<![Tt]he )(?<!no )(?<!faintest )(?<!slightest )(?<!vague )"
        r"\bnotion\b(?!\s+(?:that|of)\b)"
    ),
    "slack": (
        r"(?<![Ss]ome )(?<![Uu]p the )(?<!there is )(?<!there's )(?<!little )(?<!more )"
        # v1.434.0 (Wave 2 group E): "add slack time to the plan".
        r"\bslack\b(?!\s+off\b)(?!\s+(?:time|space)\b)(?!\s+in\s+(?:the|my|our|your|this)\s+"
        r"(?:schedule|plan|timeline|budget|rope|line|chain|system|week|day)\b)"
    ),
    "stripe": r"(?<![Aa] )\bstripe\b(?!\s+(?:on|of|across|down|along|pattern|through)\b)",
}

#: v1.442.0 (chat-first plan Wave 7, group A): two readings of an app's name
#: that are NOT the app, measured on the plan's 30 setup requests.
#:
#: * A drive written as the FOLDER something is backed up, copied or saved to
#:   ("…a weekly backup of my settings to my OneDrive folder", "save it to my
#:   Dropbox folder") is the synced folder on this PC — a path the file tools
#:   and the "Backup copy folder" setting take — never the app: it armed
#:   ``app_connect`` and put "Connect OneDrive in Settings" under the reply.
#:   "share the dropbox folder with Ann" (sharing is the app's) is untouched.
#: * Slack as the place Jarvis MESSAGES THE USER ("set up Slack so you can
#:   message me…") is a notification destination (Settings › Connections ›
#:   Notifications), never the Slack app, which reads and posts in the user's
#:   channels — the Directory's Slack card says so itself. "did anyone message
#:   me on slack?" and "remind me on slack" (the user's own Slack) still name
#:   the app, and so does a sentence that also reads or posts there.
#:
#: Both LINEAR: one bounded gap each, every repeat bounded, and READ ONCE per
#: text (review, v1.442.0): the first cut scanned the whole text again for
#: every app-name hit, so 128,000 characters of ordinary prose that mention
#: OneDrive and Slack took ~7.6 s on the interpreter lock (master: 0.07 s).
#: :class:`_NotTheApp` runs each pattern once and answers each hit by bisect.
_DRIVE_IDS = frozenset({"onedrive", "dropbox", "google_drive"})
_SYNCED_FOLDER_DEST = re.compile(
    r"\b(?:back(?:s|ed|ing)?\s+(?:(?:it|them|this|that|everything|(?:my|the|your|all)\s+[\w-]{1,20})\s+)?up"
    r"|backups?|cop(?:y|ies|ied|ying)|mirror(?:s|ed|ing)?|sav(?:e|es|ed|ing)|stor(?:e|es|ed|ing)|put(?:s|ting)?)\b"
    r"[^.!?\n]{0,60}?\b(?:to|into|in|onto)\s+(?:my|the|our|your)\s+"
    r"(?:onedrive|one\s+drive|dropbox|google\s+drive)\s+(?:folder|directory)\b",
    re.IGNORECASE,
)
#: ...but a sentence that SHARES it ("...and share it with Ann") is the app's
#: (review: sharing happens in the drive's own service, never in the folder).
_DRIVE_APP_ACTS = re.compile(
    r"\b(?:shar(?:e|es|ed|ing)|invite|permissions?|send\s+(?:a|the|them\s+a)\s+link)\b", re.IGNORECASE
)
#: Jarvis asked to message the user ("so you can message me") - the
#: destination's words (``daemon.page_doors`` reads this one too).
ASKS_TO_MESSAGE_ME = re.compile(
    r"\b(?:you|jarvis|iron\s+jarvis)\s+(?:can\s+|could\s+|will\s+|would\s+|to\s+|should\s+)?(?:always\s+)?"
    r"(?:message|notify|ping|alert|dm|text|tell|reach|contact|update)\s+me\b"
    r"|(?:^|[.!?\n])\s{0,4}(?:please\s+)?(?:message|notify|ping|alert|dm|text)\s+me\s+(?:on|in|via|through|over)\s+slack\b",
    re.IGNORECASE,
)
#: Slack as the PLACE Jarvis messages the user (review, v1.442.0: the first
#: cut took ANY "you can tell me / update me" in the sentence, so "Can you
#: tell me who posted in Slack today?" stopped naming the user's own Slack).
#: The match must COVER the Slack name:
#: * "message me on Slack..." said as Jarvis's job: at a sentence's start
#:   (after "please" or "Jarvis,"), after "and / then / also / to", or with
#:   "you can..." before it; never "did anyone message me on slack?";
#: * "set up Slack so you can message me...", "set up Slack for my alerts";
#: * "send my alerts to Slack".
_TO_ME = r"(?:message|notify|ping|alert|dm|text)\s+me\s+(?:on|in|via|through|over|using)\s+(?:my\s+)?slack\b"
_SLACK_PLACE = re.compile(
    r"(?:(?:^|(?<=[.!?\n]))\s{0,4}(?:(?:please|jarvis|hey\s+jarvis)[,\s]+)?"
    r"|\b(?:and|then|also|just|to|(?:you|jarvis)\s+(?:can|could|will|would|should)(?:\s+always)?)\s+)"
    + _TO_ME
    + r"|\b(?:set\s*up|setup|connect|add|hook\s+up|link|configure|enable|turn\s+on|use)\s+(?:(?:my|the|a|an|our)\s+)?"
    r"slack\b(?=[^.!?\n]{0,60}?\b(?:(?:you|jarvis|iron\s+jarvis)\s+(?:can\s+|could\s+|will\s+|would\s+|to\s+"
    r"|should\s+)?(?:always\s+)?(?:message|notify|ping|alert|dm|text|tell|reach|contact|update)\s+me\b"
    r"|(?:for|as)\s+(?:my\s+|the\s+)?(?:alerts?|notifications?)\b))"
    r"|\b(?:alerts?|notifications?)\s+(?:to|on|in|via|through|over)\s+(?:my\s+)?slack\b"
    # v1.455.0 (readiness Wave G, item 23): "Send me a Slack message every
    # morning", "DM me on Slack", "ping me a Slack note" — a message TO THE
    # USER is a notification destination, never the Slack app.
    r"|\b(?:send|give|drop|shoot|ping|text|post)\s+me\s+(?:a\s+|an\s+)?(?:quick\s+|short\s+|daily\s+|weekly\s+)?"
    r"slack\s+(?:messages?|dms?|notes?|pings?|notifications?|alerts?|updates?|summary|summaries|digests?)\b",
    re.IGNORECASE | re.MULTILINE,
)
#: ...but a sentence that also READS or POSTS in the user's Slack, or is about
#: what happens there, is the app's.
_SLACK_CONTENT = re.compile(
    r"\b(?:read|search|summari[sz]e|catch\s+up|post\s+(?:in|to|on)|reply|respond|mentions?|mentioned|posted"
    r"|someone|anyone|unread|threads?|what(?:['’]s|\s+is|\s+was)\s+new|happened"
    r"|my\s+(?:channels?|messages|dms|workspace|threads))\b",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?\n]")


class _NotTheApp:
    """The readings above for ONE text, each pattern run once (linear)."""

    def __init__(self, t: str) -> None:
        self.t = t
        self._ends: "list[int] | None" = None
        self._spans: dict[str, tuple[list[int], list[int]]] = {}
        self._said: dict[tuple[str, int], bool] = {}

    def _bounds(self, start: int, end: int) -> tuple[int, int]:
        """The sentence around ``t[start:end]`` (the ends are found once)."""
        if self._ends is None:
            self._ends = [m.start() for m in _SENTENCE_END.finditer(self.t)]
        ends = self._ends
        i = bisect.bisect_left(ends, start)
        lo = ends[i - 1] + 1 if i > 0 else 0
        j = bisect.bisect_left(ends, end)
        return lo, (ends[j] if j < len(ends) else len(self.t))

    def _covered(self, name: str, rx: "re.Pattern[str]", start: int, end: int) -> bool:
        """Does one match of *rx* (non-overlapping, so sorted) cover the hit?"""
        if name not in self._spans:
            ms = [(m.start(), m.end()) for m in rx.finditer(self.t)]
            self._spans[name] = ([s for s, _ in ms], [e for _, e in ms])
        starts, stops = self._spans[name]
        i = bisect.bisect_right(starts, start) - 1
        return i >= 0 and end <= stops[i]

    def _sentence_says(self, name: str, rx: "re.Pattern[str]", start: int, end: int) -> bool:
        lo, hi = self._bounds(start, end)
        key = (name, lo)
        if key not in self._said:
            self._said[key] = rx.search(self.t, lo, hi) is not None
        return self._said[key]

    def here(self, cid: str, start: int, end: int) -> bool:
        """Is this place where the text names app *cid* NOT the app? Never raises."""
        try:
            if cid in _DRIVE_IDS:
                return self._covered("drive", _SYNCED_FOLDER_DEST, start, end) and not self._sentence_says(
                    "drive_acts", _DRIVE_APP_ACTS, start, end
                )
            if cid == "slack":
                return self._covered("slack", _SLACK_PLACE, start, end) and not self._sentence_says(
                    "slack_content", _SLACK_CONTENT, start, end
                )
        except Exception:  # noqa: BLE001 - a fault keeps the old reading
            return False
        return False


def _not_the_app_here(cid: str, start: int, end: int, t: str) -> bool:
    """One hit's reading (a fresh :class:`_NotTheApp`; callers with many hits
    keep one per text). Never raises."""
    return _NotTheApp(t).here(cid, start, end)


def blank_not_the_app(text: str) -> str:
    """*text* with every place that names an app only in a reading that is not
    the app (above) blanked out, offsets kept - for the record arming's own
    literal word list (``settings.records._APP_WORDS``). Never raises."""
    t = str(text or "")
    try:
        ctx = _NotTheApp(t)
        chars: "list[str] | None" = None
        for cid, rx in _compiled():
            if cid not in _DRIVE_IDS and cid != "slack":
                continue
            for m in rx.finditer(t):
                if ctx.here(cid, m.start(), m.end()):
                    chars = chars if chars is not None else list(t)
                    chars[m.start():m.end()] = " " * (m.end() - m.start())
        return "".join(chars) if chars is not None else t
    except Exception:  # noqa: BLE001
        return t


#: The subscription CLIs a message may ask about ("is Claude Code signed in?").
CLI_WORDS: dict[str, str] = {
    "claude-cli": r"\bclaude\s*code\b",
    "codex-cli": r"\bcodex\b",
}

#: Words that ask to connect, re-connect or fix an app's sign-in — a named app
#: that is already connected keeps ``app_connect`` armed only beside one.
CONNECT_INTENT = re.compile(
    r"\b(?:" + CONNECT_VERB + r"|tokens?|re-?auth\w*|renew\w*|expired|keys?)\b",
    re.IGNORECASE,
)


def _name_pattern(name: str) -> str:
    return r"\s+".join(re.escape(w) for w in name.lower().split())


@lru_cache(maxsize=1)
def _compiled() -> tuple[tuple[str, "re.Pattern[str]"], ...]:
    """``(catalog id, pattern)`` for every catalog app, in catalog order."""
    from .catalog import CATALOG

    out: list[tuple[str, re.Pattern[str]]] = []
    for c in CATALOG:
        if c.id == "gmail":
            out.append((c.id, _GMAIL_WORDS))
            continue
        if c.id in _NOT_THE_APP:
            out.append((c.id, re.compile(_NOT_THE_APP[c.id], re.IGNORECASE)))
            continue
        names = [_name_pattern(c.name), *ALIASES.get(c.id, ())]
        body = "|".join(f"(?:{n})" for n in names)
        if c.id in GENERIC:
            rx = rf"\b{CONNECT_VERB}\b[^.?!\n]{{0,40}}?\b(?:{body})\b"
        else:
            rx = rf"\b(?:{body})\b"
        out.append((c.id, re.compile(rx, re.IGNORECASE)))
    return tuple(out)


def apps_named(text: str) -> list[str]:
    """The catalog app ids *text* names, in catalog order (deduped). Never
    raises; "" or no app names ``[]``."""
    t = str(text or "")[:_MAX_TEXT]
    if not t.strip():
        return []
    out: list[str] = []
    ctx = _NotTheApp(t)
    try:
        for cid, rx in _compiled():
            if cid == "gmail" and _OTHER_MAIL.search(t) and not re.search(
                r"\bg-?mail\b", t, re.IGNORECASE
            ):
                continue
            if cid == "gmail":
                if _mail_hits(rx, t):
                    out.append(cid)
            elif any(not ctx.here(cid, m.start(), m.end()) for m in rx.finditer(t)):
                out.append(cid)
    except Exception:  # noqa: BLE001 — a matcher fault names nothing
        return []
    return out


def app_name_hits(text: str) -> list[tuple[str, int, int]]:
    """``(catalog id, start, end)`` for every place *text* names an app, in
    catalog order (v1.358.0: the web rule asks WHICH app a search verb is
    aimed at, because only a CONNECTED app takes a search over). Never
    raises."""
    t = str(text or "")[:_MAX_TEXT]
    hits: list[tuple[str, int, int]] = []
    ctx = _NotTheApp(t)
    try:
        for cid, rx in _compiled():
            if cid == "gmail" and _OTHER_MAIL.search(t) and not re.search(
                r"\bg-?mail\b", t, re.IGNORECASE
            ):
                continue
            found = _mail_hits(rx, t) if cid == "gmail" else rx.finditer(t)
            hits += [
                (cid, m.start(), m.end()) for m in found
                if not ctx.here(cid, m.start(), m.end())
            ]
    except Exception:  # noqa: BLE001
        return []
    return hits


def app_name_spans(text: str) -> list[tuple[int, int]]:
    """Where in *text* each named app's words sit (for the web rule, which
    must not count "Google" in "Google Drive" as a web signal). Never raises."""
    return [(start, end) for _cid, start, end in app_name_hits(text)]


def clis_named(text: str) -> list[str]:
    """The subscription CLI providers *text* names ("claude-cli", "codex-cli")."""
    t = str(text or "")[:_MAX_TEXT]
    return [p for p, rx in CLI_WORDS.items() if re.search(rx, t, re.IGNORECASE)]


def wants_connect(text: str) -> bool:
    """Does *text* ask to connect / fix an app's sign-in (not just use it)?"""
    return bool(CONNECT_INTENT.search(str(text or "")[:_MAX_TEXT]))


def generic_kinds(text: str) -> list[str]:
    """The KINDS of app *text* names only by an everyday word (v1.360.0,
    lane 10B): ``"mail"`` for "check my inbox" / "what's in my email today"
    and ``"calendar"`` for "what's on my calendar", each only when the message
    names no app of that kind by its own name ("check my Gmail", "my Outlook
    inbox", "my Outlook calendar") and, for mail, no other mail service
    ("my Yahoo inbox" names no catalog app at all). Order: mail, calendar.
    Pure; never raises."""
    t = str(text or "")[:_MAX_TEXT]
    out: list[str] = []
    try:
        if (
            _mail_hits(_GENERIC_MAIL_RX, t)
            and not _MAIL_BRAND_RX.search(t)
            and not _OTHER_MAIL.search(t)
        ):
            out.append("mail")
        if _GENERIC_CALENDAR_RX.search(t) and not _CALENDAR_BRAND_RX.search(t):
            out.append("calendar")
    except Exception:  # noqa: BLE001 — a matcher fault names no kind
        return []
    return out


def kind_candidates(text: str, named: list[str]) -> list[str]:
    """*named* plus every catalog app of each kind *text* names only by an
    everyday word (:func:`generic_kinds`) — the apps whose loaded tools the
    grounding hop reads (``live_tools``, on the loop) so the kind can be
    resolved to the one that is connected. Order kept, deduped. Never
    raises."""
    out = [c for c in (named or []) if c]
    try:
        for kind in generic_kinds(text):
            for cid in KIND_APPS.get(kind, ()):
                if cid not in out:
                    out.append(cid)
    except Exception:  # noqa: BLE001
        return [c for c in (named or []) if c]
    return out


def resolve_kinds(
    text: str, named: list[str], live: dict[str, list[str]]
) -> tuple[list[str], dict[str, list[str]]]:
    """The apps the message really means, and the kinds left as a CHOICE
    (v1.360.0, lane 10B — the final re-audit's regression: "check my inbox"
    meant Gmail for everyone).

    *named* is :func:`apps_named`; *live* is :func:`live_tools` over
    :func:`kind_candidates` (an MCP app is in it once it is SAVED: connected,
    off, not working or not signed in yet — each says its own state). For
    each kind *text* names only by an everyday word:

    * an app of that kind is saved → the word means THAT app (Microsoft 365
      for an Outlook user, Gmail for a Gmail user, both when both are saved):
      its state is said, its tools are armed (stream lane), no door;
    * none is saved → mail stays a choice between every mail app of the
      catalog (one door names them all, once — never Gmail alone);
      the calendar is a choice with nothing to offer (the only calendar card
      is Microsoft 365, and "my calendar" does not say Outlook).

    Returns ``(named, choices)`` — *named* with the everyday word's app
    replaced by the saved ones (or every app of the kind, for a choice), and
    ``choices`` = ``{kind: [its apps]}`` for :func:`app_states` to fold into
    one row. Never raises (a fault answers *named* unchanged)."""
    out = [c for c in (named or []) if c]
    choices: dict[str, list[str]] = {}
    try:
        for kind in generic_kinds(text):
            hit_id = _KIND_HIT_ID[kind]
            apps = list(KIND_APPS.get(kind, ()))
            saved = [cid for cid in apps if cid in (live or {})]
            pick = saved or apps
            if not saved:
                choices[kind] = list(apps)
            # The everyday word's app takes the picked apps' place, in order.
            nxt: list[str] = []
            for c in out if hit_id in out else [*out, hit_id]:
                for cid in pick if c == hit_id else [c]:
                    if cid not in nxt:
                        nxt.append(cid)
            out = nxt
        return out, choices
    except Exception:  # noqa: BLE001 — knowing the apps never breaks a turn
        return [c for c in (named or []) if c], {}


# --------------------------------------------------------------------------- #
# v1.359.0 (G41): the Connect door, without the model.
# --------------------------------------------------------------------------- #
#: How far back from an app's name its clause is read (the words that say
#: whether the message is about the user's own data in it or about the app).
_CLAUSE_REACH = 80
#: A connect / set-up verb in the app's clause ("how do I connect Dropbox").
_CONNECT_VERB_RX = re.compile(rf"\b{CONNECT_VERB}\b", re.IGNORECASE)
#: Asking to add, configure or integrate a named app itself ("how to add my
#: outlook", "where do I add Microsoft 365", "how do I configure outlook").
#: "add" stays out of CONNECT_VERB so "add a box" never names Box, and here
#: the app sits directly after the verb (with at most a possessive / account
#: qualifier) and ends the noun phrase (or names its account / mailbox /
#: calendar / workspace), so "add the Stripe button to the checkout page" and
#: "integrate our checkout with Stripe" stay out.
_ADD_APP_DIRECT_RX = re.compile(
    r"\b(?:add|configure|integrate)\s+(?:(?:my|our|your)\s+)?(?:(?:work|personal|school|office|main)\s+)?\Z",
    re.IGNORECASE,
)
_ADD_APP_ARTICLE_RX = re.compile(
    r"\b(?:add|configure|integrate)\s+(?:a|an|the)\s+\Z",
    re.IGNORECASE,
)
_ADD_APP_AFTER_RX = re.compile(
    r"\A(?:['’]s)?\s+(?:accounts?|mail|e-?mails?|inbox(?:es)?|mailbox(?:es)?|calendars?|workspaces?)\b",
    re.IGNORECASE,
)
#: A how-to question about the app ("how to share a folder in my Drive").
_HOW_TO_RX = re.compile(r"\bhow\s+(?:to|do|does|can|should|would)\b", re.IGNORECASE)
#: "What is <app>?" — the app itself, right after the question words (never
#: "what is in my Dropbox", which asks about the user's own files).
_WHAT_IS_RX = re.compile(
    r"\bwhat(?:\s+(?:is|are|does|do)|['’]s)\s+(?:the\s+|an?\s+)?\Z", re.IGNORECASE
)
#: Research words right before the app ("news about GitHub", "reviews of
#: Notion", "alternatives to Slack", "apps like Notion", "cheaper than Box",
#: and — v1.359.0 review — the company itself: "who founded Dropbox").
_RESEARCH_BEFORE_RX = re.compile(
    r"(?:\babout"
    r"|\b(?:reviews?|alternatives?|competitors?|history|pricing|prices?|costs?|docs"
    r"|documentation|features?|tutorials?|guides?|news)\s+(?:of|for|to|on|about)"
    r"|\b(?:vs\.?|versus|than|compared\s+(?:to|with)|instead\s+of|like|similar\s+to)"
    r"|\bwho\s+(?:founded|owns|owned|made|makes|created|runs|bought|acquired)"
    # v1.360.0 (lane 10B): the product's news, never the user's own data.
    r"|\bwhat(?:['’]s|\s+is)\s+new\s+(?:in|on|with))"
    r"\s+(?:the\s+)?\Z",
    re.IGNORECASE,
)
#: A comparison anywhere in the app's sentence ("is Dropbox better than
#: Google Drive?", "compare Notion and Evernote", and — v1.359.0 review —
#: "what's the difference between Dropbox and Google Drive", "which is
#: better, Notion or Obsidian?", "should I use Dropbox or Google Drive?") —
#: research about the apps. A possessive is read first, so "should I use my
#: Dropbox or my Drive for this?" stays the user's own.
_COMPARE_RX = re.compile(
    r"\b(?:better|worse|cheaper|pricier|faster|slower|safer|easier|harder)\s+than\b"
    r"|\bcompar(?:e|ed|es|ing|ison)\b|\bvs\.?(?!\w)|\bversus\b|\bpros\s+and\s+cons\b"
    r"|\bdifferences?\s+between\b"
    r"|\bwhich\s+(?:one\s+)?(?:is|are|was|would\s+be)\s+(?:the\s+)?"
    r"(?:better|best|cheaper|cheapest|faster|fastest|safer|safest|easier|easiest)\b"
    r"|\bshould\s+(?:i|we)\s+(?:use|pick|choose|get|go\s+with|switch\s+to)\b"
    r"[^.!?\n]{0,60}?\bor\b",
    re.IGNORECASE,
)
#: What the app COSTS, asked in its sentence ("how much does Dropbox cost?",
#: "how much would Slack charge us") — research about the app (v1.359.0
#: review: "Dropbox pricing" was already research, its question form was
#: not). Needs a cost word, so "how much space is left in Dropbox" stays own.
_PRICE_RX = re.compile(
    r"\bhow\s+much\s+(?:does|do|is|are|would|will)\b[^.!?\n]{0,60}?"
    r"\b(?:costs?|costing|charges?|charging)\b",
    re.IGNORECASE,
)
_SENTENCE_BREAK_RX = re.compile(r"[.!?\n]")
#: A web search said in so many words, read with the apps' own names blanked
#: (so "Google" in "Google Drive" never counts): "search online for …",
#: "google stripe fees", a message that opens with "research …".
_WEB_SEARCH_RX = re.compile(
    r"\bgoogle\b|\bonline\b|\binternet\b|\bweb\s+search\b"
    r"|\bthe\s+web\b(?!\s*(?:pages?|sites?|apps?|address(?:es)?|links?)\b)"
    # Linear (v1.434.0 review): after the break, only NON-newline space. With
    # ``\s*`` every newline of a pasted run of blank lines began a scan to its
    # end — quadratic (0.4 s at 12,000 characters). Same matches: a break
    # whose following space holds a newline has that newline as its own break.
    r"|(?:\A|[.!?\n][^\S\n]*)research\b",
    re.IGNORECASE,
)


def _clause_before(t: str, start: int) -> str:
    """The words before ``t[start]`` back to the last clause break (the
    autoselect web rule's own break: punctuation, "and", "then", …)."""
    from ..tools.autoselect import _CLAUSE_BREAK_RX

    head = t[max(0, start - _CLAUSE_REACH):start]
    last = None
    for last in _CLAUSE_BREAK_RX.finditer(head):
        pass
    return head[last.end():] if last is not None else head


#: v1.360.0 (lane 10B, the final re-audit's G41 regression): the verbs that
#: ACT on what is in an app — search it, open it, list, read, save to, post
#: to, pull from, refund in. A sentence that opens with one and has the app
#: as its object ("search github for …", "show me the Slack messages") or as
#: its place ("save it to Notion", "pull the invoices from Stripe") is about
#: the user's own data in it. Writing verbs are left out on purpose: "write a
#: post about our GitHub launch" is a topic, not the user's GitHub.
_ACT_VERB = (
    r"(?:search(?:\s+through)?|find|check|look\s+(?:up|in|into|through|at|for)|go\s+through"
    r"|browse|open|list|show|read|get|fetch|pull(?:\s+up)?|grab|upload|save|send|post|share"
    r"|add|put|delete|remove|move|copy|download|sync|archive|update|edit|rename|star|label"
    r"|store|back\s+up|export|import|query|summari[sz]e|scan|sort|organi[sz]e|clean\s+up"
    r"|clear|empty|reply\s+to|forward|charge|refund|message|ping|notify|track|assign|close"
    r"|merge|review|comment\s+on|attach|create|make|file|raise|start|book|invite"
    # v1.361.0 (lane 11B, the final hunt's regression 1): sending mail and
    # booking a message act on the app too ("email my gmail contacts",
    # "schedule a slack message for Monday").
    r"|e-?mail|schedule)"
)
#: The polite or "can you" lead-in before a verb that opens the clause.
_LEAD_IN = (
    r"\A\s*(?:(?:please|now|ok(?:ay)?|hey|jarvis|so)[\s,]+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+(?:want|need)\s+(?:you\s+)?to\s+"
    r"|go\s+ahead\s+and\s+|help\s+me\s+)?"
)
#: The verb OPENS the app's clause (after a polite or "can you" lead-in).
#: v1.361.0 (lane 11B): "I need" / "I want" open it too ("I need the
#: invoices from stripe for March", "I need my stripe numbers").
_ACT_HEAD_RX = re.compile(
    _LEAD_IN + r"(?:" + _ACT_VERB + r"|i\s+(?:need|want)|i['’]d\s+like)\b",
    re.IGNORECASE,
)
#: ...and the clause opened by an acting VERB itself (the v1.360.0 head):
#: an "I need / I want / I'd like" head that is not one is vetoed by
#: :data:`_SWITCH_RX` (v1.361.0 lane 11B review: "I need to switch from
#: slack to teams" and "I'd like to unsubscribe from stripe emails" are about
#: the app, as "we're switching from slack to teams" is).
_VERB_HEAD_RX = re.compile(_LEAD_IN + _ACT_VERB + r"\b", re.IGNORECASE)
#: v1.361.0 (lane 11B, the final hunt's regression 1): the chat verbs that
#: say WHERE something is said or done — "DM Bob on slack", "ask Bob on
#: slack if he's free", "tell the team on slack", "let the team know on
#: slack", "remind me on slack", "run this query against postgres", "catch
#: me up on slack". They count only with the app as the PLACE (a "to / on /
#: via / against <app>" before it), never with the app as their object:
#: "run postgres in docker" is not the user's Postgres.
_PLACE_HEAD_RX = re.compile(
    _LEAD_IN
    + r"(?:dm|ask|tell|let\s+(?:[\w'’-]+\s+){1,3}know|remind|text|run|catch\s+(?:me|us)\s+up)\b",
    re.IGNORECASE,
)
#: Nothing but "me", "all (of) the", a determiner and a freshness word
#: between that verb and the app: the app is the verb's own object.
#: v1.361.0 (lane 11B): or a person's possessive ("reply to Dana's gmail").
_OBJECT_GAP_RX = re.compile(
    r"(?:\s+(?:me|us))?\s+(?:all\s+(?:of\s+)?)?"
    r"(?:(?:the|my|our|this|that|(?!(?:it|that|what|who|there|here|let|he|she)['’]s)[a-z][\w-]*['’]s)\s+)?"
    r"(?:(?:new|latest|recent|last|open|unread|old|today['’]?s)\s+)?",
    re.IGNORECASE,
)
#: The gap ends in the user's own possessive ("show my ", "send me my ").
_OWNED_GAP_RX = re.compile(r"\b(?:my|our)\s+\Z", re.IGNORECASE)
#: A clear place IN the app ("the folder in Dropbox", "the refund in
#: Stripe", "how much space is left in Dropbox") — the user's own, by itself.
_IN_APP_RX = re.compile(r"\b(?:in|inside|within)\s+(?:the\s+|my\s+|our\s+)?\Z", re.IGNORECASE)
#: A place the data goes to or comes from ("to Notion", "from Stripe", "on
#: GitHub") — the user's own only beside an acting verb (:data:`_ACT_HEAD_RX`):
#: "alternatives to Slack" and "an article on Stripe" are not.
_TO_FROM_APP_RX = re.compile(
    r"\b(?:to|into|onto|from|on|through|across|via|against)\s+(?:the\s+|my\s+|our\s+)?\Z",
    re.IGNORECASE,
)
#: v1.361.0 (lane 11B, the final hunt's regression 1): the app as the PLACE
#: of an everyday question or request with no acting verb in front ("did
#: anyone message me on slack?", "how many open issues do we have on
#: github?", "how much did we make on stripe this month?", "what broke last
#: night according to sentry?") — the user's own only when the sentence is
#: theirs or asks (:data:`_FIRST_PERSON_RX`, :data:`_LOOSE_ASK_RX`). "with"
#: and "to" are left out on purpose: "integrate our checkout with Stripe"
#: and "we moved to Notion" are about the app, never data in it.
_LOOSE_PLACE_RX = re.compile(
    r"\b(?:on|via|through|from|across|over|against|according\s+to)\s+(?:the\s+|my\s+|our\s+)?\Z",
    re.IGNORECASE,
)
#: The user speaks of themselves ("I", "me", "my", "we", "us", "our").
_FIRST_PERSON_RX = re.compile(
    r"\b(?:i|me|my|mine|myself|we|us|our|ours|ourselves)\b", re.IGNORECASE
)
#: The sentence asks: a question mark, a question word opening it, or
#: "any…" / "how many" / "how much" anywhere in it.
_LOOSE_ASK_RX = re.compile(
    r"\?|\A\s*(?:who|what|when|where|which|why|whose|how|did|do|does|is|are|was|were|has"
    r"|have|any|can|could)\b|\b(?:any(?:one|body|thing)?|how\s+(?:many|much))\b",
    re.IGNORECASE,
)
#: Moving away from the app is about the app, never its data ("migrate our
#: data from postgres to mysql", "we're switching from slack").
_SWITCH_RX = re.compile(
    r"\b(?:migrat\w*|switch\w*|convert\w*|transition\w*|mov(?:e|ed|es|ing)\s+(?:away|over|off)"
    r"|cancel\w*|unsubscrib\w*)\b",
    re.IGNORECASE,
)
#: v1.361.0 (lane 11B, regression 1): "use <app> to …" — the app as the
#: instrument of a request ("use slack to tell Ben I'm out", "use github to
#: find the bug report").
_USE_APP_RX = re.compile(_LEAD_IN + r"use\s+(?:my\s+|our\s+|the\s+)?\Z", re.IGNORECASE)
_TO_VERB_AFTER_RX = re.compile(r"\A\s+to\s+[a-z]", re.IGNORECASE)
#: v1.361.0 (lane 11B, regression 1): the app named as a LABEL before the
#: request — "gmail: anything from the IRS?", "dropbox - find the 2023
#: receipts", "on github, list my open PRs", "from postgres, how many users
#: signed up yesterday?". A bare label takes ":" or a dash; a place ("on /
#: in / from <app>") also takes a comma ("Notion, Obsidian or Logseq?" is a
#: list, not a label).
_LABEL_BEFORE_RX = re.compile(
    r"\A\s*(?:(?P<place>on|in|from|via|through|over|inside|within)\s+(?:the\s+|my\s+|our\s+)?)?\Z",
    re.IGNORECASE,
)
_LABEL_COLON_RX = re.compile(r"\A(?:['’]s)?\s*(?::|[-–—](?=\s))\s*", re.IGNORECASE)
_LABEL_COMMA_RX = re.compile(r"\A(?:['’]s)?\s*(?::|,|[-–—](?=\s))\s*", re.IGNORECASE)
#: A noun phrase, never a request ("list of the best repos").
_NOUN_OF_RX = re.compile(r"\A\s*[\w'’-]+\s+of\b", re.IGNORECASE)
#: v1.361.0 (lane 11B, regression 4): a catalog app that is a SERVICE the
#: user works WITH (``connect_via == "api_key"``: Pixio) is the user's own
#: when it is the instrument — "generate an image with pixio", "make an
#: image using pixio", "use pixio to make a video", "can pixio make me a
#: logo?", "pixio make me an image of a cat". "what can pixio do?" and "is
#: pixio better than midjourney?" stay questions about it.
_WITH_APP_RX = re.compile(
    r"\b(?:with|using|via|through|on|in)\s+(?:my\s+|our\s+|the\s+)?\Z", re.IGNORECASE
)
_USE_SERVICE_RX = re.compile(_LEAD_IN + r"(?:use|try)\s+(?:my\s+|our\s+|the\s+)?\Z", re.IGNORECASE)
_SERVICE_SUBJECT_RX = re.compile(
    r"\A\s*(?:(?:please|hey|ok(?:ay)?|jarvis|so)[\s,]+)*(?:(?:can|could|will|would)\s+)?\Z",
    re.IGNORECASE,
)
_SERVICE_MAKES_RX = re.compile(
    r"\A\s+(?:make|generate|create|draw|render|animate|produce|design|paint|compose|write"
    r"|sing|turn|upscale|edit|extend|narrate|voice|dub|illustrate|sketch|remix|restyle)\b",
    re.IGNORECASE,
)
#: A message that is nothing but the app, perhaps with a thing kept in it
#: ("gmail", "github issues?", "Notion?") — a terse request for it.
_ONLY_THE_APP_BEFORE_RX = re.compile(
    r"\A\s*(?:(?:please|hey|ok(?:ay)?|jarvis|so)[\s,]+)*(?:(?:my|our|the)\s+)?\Z", re.IGNORECASE
)
#: A piece of writing ABOUT the app, right before it ("a LinkedIn post about
#: our GitHub launch", "a blog post on Notion") — a topic, never the user's
#: data in the app, a possessive included.
_TOPIC_RX = re.compile(
    r"\b(?:posts?|articles?|blogs?|essays?|papers?|pieces?|talks?|lectures?|courses?|books?"
    r"|reports?|presentations?|slides?|decks?|thoughts?|opinions?|takes?|tips|guides?"
    r"|tutorials?|videos?|podcasts?|tweets?|announcements?|newsletters?|press\s+releases?"
    r"|stor(?:y|ies)|poems?|songs?|jokes?|captions?|bios?|summary|overview)\s+"
    r"(?:about|on|regarding|announcing|celebrating|introducing)\s+(?:(?:my|our|the)\s+)?\Z",
    re.IGNORECASE,
)
#: A request to explain the app or how something in it works ("explain how
#: postgres indexes work", "teach me postgres joins", "describe Notion") —
#: research, unless the user's own data is said first ("explain my Stripe
#: payouts").
_EXPLAIN_RX = re.compile(
    r"\A\s*(?:(?:please|can\s+you|could\s+you)\s+)?(?:explain|describe|teach\s+me|define"
    r"|tell\s+me\s+(?:about|how|what|why|more))\b"
    r"|\bhow\s+(?:[\w'’-]+\s+){1,4}works?\b",
    re.IGNORECASE,
)
#: Something the user keeps in an app, right after its name ("Dropbox
#: files", "the Slack messages", "Sentry errors", "Notion templates"). An app
#: name followed by any OTHER word is a modifier of that word ("our GitHub
#: launch", "our Notion launch party"), never the app itself.
_DATA_NOUN_RX = re.compile(
    r"\A(?:['’]s)?\s+(?:accounts?|inbox(?:es)?|mailbox(?:es)?|mail|e-?mails?|messages?|threads?"
    r"|chats?|dms?|channels?|workspaces?|files?|folders?|docs?|documents?|pages?|notes?"
    r"|notebooks?|databases?|dbs?|tables?|rows?|records?|entries|repos?|repositories|projects?"
    r"|issues?|pull\s+requests?|prs?|branches|commits?|invoices?|payments?|payouts?|charges?"
    r"|customers?|subscriptions?|refunds?|transactions?|balance|events?|meetings?|appointments?"
    r"|calendar|contacts?|tasks?|boards?|cards?|errors?|alerts?|logs?|photos?|pictures?"
    r"|images?|scans?|uploads?|attachments?|storage|space|data|drive|templates?|wiki"
    # v1.360.0 re-review: what an app shows the user about their own account
    # ("check my Stripe dashboard", "my GitHub notifications").
    r"|bookmarks?|history|settings|dashboards?|notifications?|mentions?"
    # v1.361.0 (lane 11B, the final hunt's regression 2): a mailbox's and a
    # repo's own sorting ("create a gmail filter for newsletters", "update
    # the github labels").
    r"|labels?|filters?)\b",
    re.IGNORECASE,
)
#: v1.361.0 (lane 11B, the final hunt's regression 2): more of what the user
#: keeps or sees in an app — counted only after "my <app>" / "our <app>",
#: where the possessive already says whose ("list my stripe disputes", "did
#: my github workflow pass?", "is my postgres server up?", "what's on my
#: notion todo list"). Without the possessive several are the app's own
#: product words ("review the GitHub workflows in this PR", "the Slack
#: status page"), so they never widen :data:`_DATA_NOUN_RX`.
_OWNED_NOUN_RX = re.compile(
    r"\A(?:['’]s)?\s+(?:disputes?|revenue|sales|products?|prices?|unreads?|status(?:es)?"
    r"|huddles?|workflows?|builds?|actions?|runs?|checks?|gists?|stars?|profiles?|servers?"
    r"|instances?|quotas?|usage|limits?|links?|todos?|to-?do|kanban|lists?|numbers|stats"
    r"|statistics|metrics|analytics|orders?|plans?|billing|teams?|members?|users?|followers?"
    r"|sites?|spaces?|groups?|drafts?|sent|spam|trash|outbox|archives?|usernames?|handles?"
    r"|keys?|tokens?|secrets?|webhooks?|deployments?|releases?|tags?|forks?|discussions?"
    r"|reactions?|statuses|snippets?|queries|schemas?|backups?|credits?|generations?|songs?"
    r"|videos?|reports?|bills?|receipts?|statements?|deposits?|fees?)\b",
    re.IGNORECASE,
)
#: v1.361.0 (lane 11B): after an acting verb and "my <app>" any thing the
#: user keeps is theirs ("update my github profile", "send me my dropbox
#: link") — except a word that makes the app a MODIFIER of something else
#: (the re-review's "share our GitHub launch post", "update our Slack
#: logo"), which stays door-free.
_MODIFIER_WORDS = (
    r"(?:launch(?:es)?|logos?|icons?|badges?|buttons?|brand(?:ing)?|announcements?"
    r"|integrations?|migrations?|posts?|part(?:y|ies)|bots?|clones?|versions?|themes?|colou?rs?"
    r"|fonts?|styles?|swag|stickers?|shirts?|mugs?|hoodies?|interviews?|jobs?|offers?|stocks?"
    r"|shares?|certifications?|courses?|exams?|competitors?|alternatives?|clients?|librar(?:y|ies)"
    r"|packages?|plugins?|extensions?|widgets?|embeds?|copy|knock-?offs?|links?)\b"
)
_MODIFIER_NOUN_RX = re.compile(r"\A(?:['’]s)?\s+" + _MODIFIER_WORDS, re.IGNORECASE)
#: ... and the same after a joined name that is not a catalog app ("add the
#: Stripe and PayPal buttons to checkout" is about buttons).
_JOINED_MODIFIER_RX = re.compile(
    r"\A\s*(?:,\s*)?(?:and|or|&|/)\s+(?:[\w.'’-]+\s+){1,2}?" + _MODIFIER_WORDS, re.IGNORECASE
)
#: v1.361.0 (lane 11B): the app's PRODUCT side said in the sentence ("is
#: there a free plan on Notion?", "can I host a website on github pages?")
#: — the loose place rule never reads that as the user's own data.
_PRODUCT_SIDE_RX = re.compile(
    r"\bfree\s+(?:plans?|tiers?|trials?|versions?|accounts?)\b|\bpricing\b|\bgithub\s+pages\b"
    r"|\bapis?\b|\bsdks?\b|\bdocs\b|\bdocumentation\b|\bstatus\s+page\b|\bheadquarter\w*\b"
    r"|\bfounded\b|\bceo\b|\bipo\b|\bhiring\b|\bcareers?\b",
    re.IGNORECASE,
)
#: What may follow "my <app>" when the app ITSELF is what the user owns ("my
#: Dropbox?", "my gmail for the invoice", "my Google Drive connected?",
#: "check my gmail online"): punctuation, the end, or one of these words.
_PHRASE_END_RX = re.compile(
    r"\A(?:['’]s)?\s*(?:\Z|[^\w\s]|(?:for|in|to|from|with|on|at|of|about|into|by|under|over"
    r"|since|after|before|and|or|but|so|then|nor|if|when|while|because|than|as|is|are|was"
    r"|were|has|have|had|does|do|did|can|could|will|would|should|might|must|isn['’]t"
    r"|aren['’]t|doesn['’]t|don['’]t|hasn['’]t|haven['’]t|won['’]t|wasn['’]t|can['’]t|keeps?"
    r"|says?|shows?|connected|linked|set|signed|hooked|working|online|now|today|tomorrow"
    r"|yesterday|again|too|please|right|first|later|here|there|still|yet|already|anymore"
    r"|properly|correctly|that|which|where|who|this|it|me|us)\b)",
    re.IGNORECASE,
)
#: The app itself is asked about being connected ("is github connected?",
#: "Slack isn't linked"). v1.360.0 review (lane 10B): a state word said
#: straight after the app counts only as a question or a claim about the
#: connection — "is" / "has been" before the state word, "is" (or "has",
#: "did", …) right before the app, or nothing after it but the end, a
#: question mark or a time word ("github connected?", "slack set up yet") —
#: never a news sentence ("Slack set up a new pricing tier", "GitHub
#: connected millions of developers"), which offered the door.
_STATE_WORDS = r"(?:connected|linked|hooked\s+up|signed\s+in|set\s+up)\b"
_STATE_AFTER_RX = re.compile(
    r"\A\s+(?:is|isn['’]t|was|wasn['’]t|still|not"
    r"|(?:(?:has|hasn['’]t|have|haven['’]t)\s+)?been)\s+(?:still\s+|not\s+)?" + _STATE_WORDS,
    re.IGNORECASE,
)
#: The state word straight after the app ("github connected …"), or after
#: "get"/"got" (v1.360.0 fix round: "did slack get connected?").
_STATE_GOT = r"(?:(?:get|got|gotten|getting)\s+)?"
_STATE_BARE_RX = re.compile(r"\A\s+" + _STATE_GOT + _STATE_WORDS, re.IGNORECASE)
#: ... and nothing after it but the end, punctuation or a time word.
_STATE_BARE_END_RX = re.compile(
    r"\A\s+" + _STATE_GOT + _STATE_WORDS + r"\s*(?:\Z|[?.!,;:]|(?:yet|now|already|properly"
    r"|correctly|right|anymore|again|still)\b)",
    re.IGNORECASE,
)
#: ... or the app is asked about ("is github connected", "has my Slack …").
_STATE_ASKED_RX = re.compile(
    r"\b(?:is|isn['’]t|was|wasn['’]t|are|aren['’]t|has|hasn['’]t|have|haven['’]t|did"
    r"|didn['’]t)\s+(?:my\s+|our\s+|the\s+)?\Z",
    re.IGNORECASE,
)
#: A question about what is in the app ("any new Sentry errors today?",
#: "which Notion pages mention Q3").
_ASKS_IN_RX = re.compile(
    r"\?|\b(?:any|which|what|how\s+many|did\s+i|do\s+i|have\s+i|are\s+there|is\s+there)\b",
    re.IGNORECASE,
)


def _acts_on_app(clause: str, after: str) -> bool:
    """Does *clause* (the words before the app) open with an acting verb
    whose object is the app itself ("search ", "show me the ", "summarize
    my ")? Pure.

    v1.360.0 re-review: the object is the app ITSELF only when nothing but
    the end, punctuation or a joining word follows it ("search github for
    issues", "open Notion") or a thing kept in it does ("show me the Slack
    messages") — the possessive rule's own test. An app name followed by any
    other word is a modifier of that word, so "remove the GitHub link from
    the footer", "update the Slack logo", "review the Postgres migration"
    and "share our GitHub launch post" are about a link, a logo, a migration
    and a post, never the user's data in the app (each offered its Connect
    door).

    v1.361.0 (lane 11B, the final hunt's regression 2): with "my" / "our"
    right before the app, any thing after it is the user's own ("update my
    github profile", "send me my dropbox link", "list my stripe disputes")
    unless it makes the app a modifier (:data:`_MODIFIER_NOUN_RX` — "share
    our GitHub launch post")."""
    m = _ACT_HEAD_RX.match(clause)
    if m is None:
        return False
    gap = clause[m.end():]
    if _OBJECT_GAP_RX.fullmatch(gap) is None:
        return False
    if _JOINED_MODIFIER_RX.match(after) is not None:
        # v1.361.0 (lane 11B): "add the Stripe and PayPal buttons" — the
        # joined names qualify the buttons.
        return False
    if _PHRASE_END_RX.match(after) is not None or _DATA_NOUN_RX.match(after) is not None:
        return True
    return (
        _OWNED_GAP_RX.search(gap) is not None
        and _MODIFIER_NOUN_RX.match(after) is None
        and re.match(r"\A(?:['’]s)?\s+[a-z]", after, re.IGNORECASE) is not None
    )


@lru_cache(maxsize=1)
def _service_ids() -> frozenset[str]:
    """The catalog apps that are services the user works WITH, not stores of
    their data (``connect_via == "api_key"`` — Pixio). Never raises."""
    try:
        from .catalog import CATALOG

        return frozenset(c.id for c in CATALOG if getattr(c, "connect_via", "") == "api_key")
    except Exception:  # noqa: BLE001
        return frozenset()


def _sentence_asks(t: str, start: int, end: int) -> bool:
    """Does the sentence the app sits in ask (:data:`_LOOSE_ASK_RX`, its own
    closing "?" included)? Pure."""
    sentence = _sentence_of(t, start, end)
    stop = _SENTENCE_BREAK_RX.search(t, end)
    closes = t[stop.start()] if stop is not None else ""
    return closes == "?" or _LOOSE_ASK_RX.search(sentence) is not None


def _label_request(t: str, start: int, end: int, clause: str) -> bool:
    """Is the app named as a LABEL before a request — "gmail: anything from
    the IRS?", "dropbox - find the 2023 receipts", "on github, list my open
    PRs" (v1.361.0, lane 11B, the final hunt's regression 1)? The clause
    before it is empty or only a place; the words after the label open with
    an acting verb, ask, or are the user's own. Pure."""
    lead = _LABEL_BEFORE_RX.match(clause)
    if lead is None:
        return False
    after = t[end:end + 240]
    sep = (_LABEL_COMMA_RX if lead.group("place") else _LABEL_COLON_RX).match(after)
    if sep is None or not after[: sep.end()].strip():
        return False
    tail = after[sep.end():]
    stop = _SENTENCE_BREAK_RX.search(tail)
    rest = tail[: stop.end()] if stop is not None else tail
    if not rest.strip():
        return False
    if _NOUN_OF_RX.match(rest) is None and (
        _ACT_HEAD_RX.match(rest) is not None or _PLACE_HEAD_RX.match(rest) is not None
    ):
        return True
    return "?" in rest or _LOOSE_ASK_RX.search(rest) is not None or (
        _FIRST_PERSON_RX.search(rest) is not None
    )


def _own_verdict(
    t: str, start: int, end: int, blanked: str, *, cid: str = "", after: "str | None" = None
) -> "bool | None":
    """The reading behind :func:`_for_own_data`, in three answers: ``True``
    — named for the user's own data in it (or to connect it); ``False`` —
    named in research ABOUT it, a topic, an explanation or a comparison (an
    explicit "not own"); ``None`` — no signal either way (no door by
    itself; v1.361.0, lane 11B: an app coordinated with one that IS the
    user's own — "search dropbox and google drive for the lease" — takes
    its neighbour's answer in :func:`own_data_apps`).

    *after* is the text after the app's words (by default ``t[end:]``;
    :func:`own_data_apps` passes the text after the LAST app of a
    coordination — "the Slack and GitHub links" are links). Pure."""
    from ..tools.autoselect import (
        _OWN_APP_WORDS_RX,
        _OWN_BEFORE_APP_RX,
        _RESEARCH_AFTER_APP_RX,
    )

    hit = t[start:end]
    if after is None:
        after = t[end:end + 120]
    clause = _clause_before(t, start)
    if _CONNECT_VERB_RX.match(hit.lstrip()) or _CONNECT_VERB_RX.search(clause):
        return True
    if (
        _ADD_APP_DIRECT_RX.search(clause)
        and _JOINED_MODIFIER_RX.match(after) is None
        and (_PHRASE_END_RX.match(after) is not None or _ADD_APP_AFTER_RX.match(after) is not None)
    ) or (
        _ADD_APP_ARTICLE_RX.search(clause) and _ADD_APP_AFTER_RX.match(after) is not None
    ):
        return True
    if _STATE_AFTER_RX.match(after) or (
        _STATE_BARE_RX.match(after)
        and (_STATE_BARE_END_RX.match(after) or _STATE_ASKED_RX.search(clause))
    ):
        return True
    # v1.420.0 (C6.1): the everyday mail / calendar words that open with the
    # user's own ("my latest emails", "my calendar") or ask for new mail
    # ("any new emails from Bob?") — "what's my latest email about?" asks
    # about the user's own mail, never "what is <app>"; a how-to or a topic
    # still reads as before.
    if (
        cid in _KIND_HIT_ID.values()
        # (v1.420.0 review: or an act on "the latest email" — see
        # :data:`_MAIL_EVERYDAY_NEW`'s last reading)
        and re.match(
            r"(?:my|our|any|reply|respond|answer|forward|delete|archive|trash|flag|star)\b",
            hit, re.IGNORECASE,
        )
        and not _HOW_TO_RX.search(clause)
        and not _TOPIC_RX.search(clause)
    ):
        return True
    if _HOW_TO_RX.search(clause) or _WHAT_IS_RX.search(clause) or _TOPIC_RX.search(clause):
        return False
    if _OWN_APP_WORDS_RX.match(hit):
        return True
    if _OWN_BEFORE_APP_RX.search(clause) and (
        _PHRASE_END_RX.match(after) or _DATA_NOUN_RX.match(after)
        # v1.361.0 (lane 11B, regression 2): what the user keeps or sees in
        # the app, after "my <app>" ("did my github workflow pass?").
        or _OWNED_NOUN_RX.match(after)
    ):
        return True
    if _RESEARCH_AFTER_APP_RX.match(after) is not None:
        return False
    if _RESEARCH_BEFORE_RX.search(clause):
        return False
    sentence = _sentence_of(t, start, end)
    if _COMPARE_RX.search(sentence) or _PRICE_RX.search(sentence) or _EXPLAIN_RX.search(sentence):
        return False
    if _WEB_SEARCH_RX.search(blanked) is not None:
        return False
    if _IN_APP_RX.search(clause):
        return True
    acting = _ACT_HEAD_RX.match(clause) is not None
    if acting and _VERB_HEAD_RX.match(clause) is None and _SWITCH_RX.search(clause):
        # v1.361.0 lane 11B review: "I need to switch from slack to teams" —
        # an "I need / I want" head never makes moving away from the app
        # its data (the loose place rule below says the same).
        acting = False
    # v1.361.0 (lane 11B, regression 1): the chat verbs that say where
    # ("DM Bob on slack", "run this query against postgres").
    placing = acting or _PLACE_HEAD_RX.match(clause) is not None
    if placing and _TO_FROM_APP_RX.search(clause):
        return True
    if _acts_on_app(clause, after):
        return True
    if _DATA_NOUN_RX.match(after) and (placing or _ASKS_IN_RX.search(sentence)):
        return True
    asks = _sentence_asks(t, start, end)
    # v1.361.0 (lane 11B): every reading below comes after the research,
    # topic, explain, compare and web-search exits above.
    # "use slack to tell Ben I'm out" — the app as the instrument.
    if _USE_APP_RX.match(clause) and _TO_VERB_AFTER_RX.match(after):
        return True
    # A service the user works WITH (Pixio): "generate an image with pixio",
    # "use pixio", "can pixio make me a logo?" (regression 4).
    if cid in _service_ids() and (
        _WITH_APP_RX.search(clause)
        or _USE_SERVICE_RX.match(clause)
        or (_SERVICE_SUBJECT_RX.match(clause) and _SERVICE_MAKES_RX.match(after))
    ):
        return True
    # "did anyone message me on slack?", "how much did we make on stripe
    # this month?" — the app as the place of the user's own question
    # (regression 1); moving away from the app is never its data.
    if (
        _LOOSE_PLACE_RX.search(clause)
        and (_FIRST_PERSON_RX.search(sentence) or asks)
        and not _SWITCH_RX.search(sentence)
        and not _PRODUCT_SIDE_RX.search(sentence)
    ):
        return True
    # "gmail: anything from the IRS?", "on github, list my open PRs".
    if _label_request(t, start, end, clause):
        return True
    # "gmail", "github issues?" — nothing but the app (and a thing in it).
    if _ONLY_THE_APP_BEFORE_RX.match(t[:start]) and re.fullmatch(
        r"(?:(?:['’]s)?\s+[\w-]+)?\s*[?.!]*\s*", t[end:]
    ) and (
        not t[end:].strip(" ?.!")
        or _DATA_NOUN_RX.match(t[end:]) is not None
        or _OWNED_NOUN_RX.match(t[end:]) is not None
    ):
        return True
    return None


def _for_own_data(t: str, start: int, end: int, blanked: str) -> bool:
    """Is the app named at ``t[start:end]`` named for the user's OWN data in
    it (or to connect it), rather than in research ABOUT it — or not about
    the app at all ("stripe the table rows")?

    v1.360.0 (lane 10B, the final re-audit's G41 regression): the default is
    NOT OWN. v1.359.0 read anything that was not research as the user's own
    data, so "stripe the table rows" offered "Connect Stripe", "explain how
    postgres indexes work" offered Postgres, "the sentry stood guard at the
    gate in my story" offered Sentry and "Write a LinkedIn post about our
    GitHub launch" offered GitHub. Now the door needs a signal that the
    message is about the user's own data in that app:

    * a connect / set-up verb before it (or in a generic app's own match),
      or the app asked about as connected ("is github connected?") → own;
    * a how-to question, "what is <app>", or a piece of writing about it
      ("a post about our GitHub launch") → not own;
    * an app word that is the user's own ("my inbox", "my calendar") → own;
      "my <app>" / "our <app>" → own when the app ITSELF is what they own
      ("my Dropbox?", "my gmail for the invoice") or a thing they keep in it
      follows ("our Slack channel", v1.361.0: "my stripe disputes", "my
      github workflow") — never when the app only qualifies another word
      ("our GitHub launch");
    * the app's public things after its name ("the Stripe API docs"),
      research words before it ("reviews of Notion"), a comparison or a
      price question, a request to explain ("explain how postgres indexes
      work"), or a web search said in so many words → not own;
    * a clear place in the app ("the folder in Dropbox", "the refund in
      Stripe") → own;
    * an acting verb ("search", "show me", "save", "pull") with the app as
      its object ("search github for issues") or as the place the data goes
      to or comes from ("save it to Notion", "pull the invoices from
      Stripe") → own; v1.361.0 (lane 11B, the final hunt's regressions):
      also the chat verbs with the app as the place ("DM Bob on slack",
      "remind me on slack", "run this query against postgres"), "use <app>
      to …", a service the user works with as the instrument ("generate an
      image with pixio"), the app as the place of the user's own question
      ("did anyone message me on slack?"), the app as a label before a
      request ("gmail: anything from the IRS?") and a message that is
      nothing but the app ("gmail");
    * a thing kept in the app right after its name, asked about or acted on
      ("any new Sentry errors today?") → own;
    * anything else → not own: no door.

    The web rule's own readings (``tools.autoselect._searches_in_the_app``,
    v1.358.0 — its possessive, own-word and public-things regexes) are
    imported, never copied. Pure."""
    return _own_verdict(t, start, end, blanked) is True


def _sentence_of(t: str, start: int, end: int) -> str:
    """The sentence ``t[start:end]`` sits in (bounded to 200 characters each
    way)."""
    head = t[max(0, start - 200):start]
    last = None
    for last in _SENTENCE_BREAK_RX.finditer(head):
        pass
    tail = t[end:end + 200]
    stop = _SENTENCE_BREAK_RX.search(tail)
    return (head[last.end():] if last is not None else head) + t[start:end] + (
        tail[: stop.start()] if stop is not None else tail
    )


#: v1.361.0 (lane 11B, the final hunt's regression 3): the words that join
#: two apps into one place ("dropbox and google drive", "slack, gmail or
#: notion").
_COORD_RX = re.compile(
    r"\A\s*(?:,\s*(?:(?:and|or|&|plus|nor)\s+)?|(?:and|or|&|\+|/|plus|nor|as\s+well\s+as)\s+)"
    r"(?:(?:also|then)\s+)?(?:(?:the|my|our|in|on|from|into|to)\s+)?\Z",
    re.IGNORECASE,
)


def own_data_apps(text: str) -> list[str]:
    """The catalog ids *text* names for the user's own data in them (or to
    connect them), in catalog order — research about an app is left out
    (:func:`_for_own_data`). The same matcher as :func:`apps_named`. Never
    raises; a fault names nothing.

    v1.361.0 (lane 11B, the final hunt's regression 3): apps joined by
    "and" / "or" / a comma are ONE place. Each is read with the words after
    the last of them ("the Slack and GitHub links" are links), and one that
    has no signal of its own takes its neighbour's own-data answer — "search
    dropbox and google drive for the lease" offers both, "check slack and
    gmail for anything urgent" both; an explicit "not own" (a comparison,
    research) is never overridden, so "compare Slack and Teams" stays
    door-free."""
    t = str(text or "")[:_MAX_TEXT]
    try:
        hits = app_name_hits(t)
        if not hits:
            return []
        chars = list(t)
        for _cid, start, end in hits:
            for i in range(start, min(end, len(chars))):
                chars[i] = " "
        blanked = "".join(chars)
        # Every place the text names an app (two aliases of one app at one
        # place read once), left to right. Overlapping places of different
        # apps ("connect Slack and the file system") are each read; they are
        # never joined below (no words between them).
        spans: list[tuple[str, int, int]] = sorted(set(hits), key=lambda h: (h[1], -h[2], h[0]))
        # Coordinated runs: [i, j] share one place.
        joined = [
            i + 1 < len(spans) and _COORD_RX.match(t[spans[i][2]:spans[i + 1][1]]) is not None
            for i in range(len(spans))
        ]
        verdicts: list["bool | None"] = []
        for i, (cid, start, end) in enumerate(spans):
            last = i
            while last < len(spans) - 1 and joined[last]:
                last += 1
            after_end = spans[last][2]
            verdicts.append(
                _own_verdict(t, start, end, blanked, cid=cid, after=t[after_end:after_end + 120])
            )
        # A run's unread member takes an own neighbour's answer (both ways).
        changed = True
        while changed:
            changed = False
            for i in range(len(spans)):
                if verdicts[i] is not None:
                    continue
                if (i > 0 and joined[i - 1] and verdicts[i - 1] is True) or (
                    joined[i] and verdicts[i + 1] is True
                ):
                    verdicts[i] = True
                    changed = True
        own = {cid for (cid, _s, _e), v in zip(spans, verdicts) if v is True}
        out: list[str] = []
        for cid, _start, _end in hits:
            if cid in own and cid not in out:
                out.append(cid)
        return out
    except Exception:  # noqa: BLE001 — no door beats a broken turn
        return []


def connect_offers(text: str, rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The apps whose Connect door the reply carries, whatever the model does
    (v1.359.0, G41): ``[{id, name}]`` for each row :func:`app_states` read as
    ``not_connected`` that *text* names for the user's own data in it (or to
    connect it) — never one named only in research about it
    (:func:`own_data_apps`). An app that is saved but off, not working or not
    signed in yet is not "not connected": its card says what to do. Rows
    order (catalog order). Never raises."""
    try:
        cands = [
            r for r in rows or []
            if isinstance(r, dict) and r.get("state") == "not_connected"
            and r.get("id") and r.get("id") not in CLI_WORDS
            # v1.360.0 (lane 10B): a kind said but never offered ("my
            # calendar" — its only card is not what the words named).
            and r.get("offer", True) is not False
        ]
        if not cands:
            return []
        own = set(own_data_apps(text))
        out: list[dict[str, Any]] = []
        for r in cands:
            if r["id"] not in own:
                continue
            offer: dict[str, Any] = {"id": str(r["id"]), "name": str(r.get("name") or r["id"])}
            if r.get("ids"):
                # A CHOICE (v1.360.0): every app the door names, so an
                # app_connect card for any one of them is the offer.
                offer["ids"] = [str(i) for i in r["ids"]]
            out.append(offer)
        return out
    except Exception:  # noqa: BLE001
        return []


# --------------------------------------------------------------------------- #
# Status — ON the loop (in-memory) and OFF it (blocking), never raising.
# --------------------------------------------------------------------------- #
def live_tools(platform: Any, app_ids: list[str]) -> dict[str, list[str]]:
    """``{catalog id: its loaded tool names}`` for each named MCP app that is
    configured — in-memory reads only (the config list + the registry), so
    this runs ON the loop. An app with no tools loaded maps to ``[]``; an app
    that is not configured (or not an MCP app) is absent. Never raises."""
    out: dict[str, list[str]] = {}
    try:
        from .catalog import get_connector
        from .service import _configured_name
    except Exception:  # noqa: BLE001
        return out
    for cid in app_ids:
        try:
            conn = get_connector(cid)
            if conn is None or conn.connect_via != "mcp":
                continue
            server = _configured_name(platform, cid)
            if not server:
                continue
            out[cid] = list(platform.registry.mcp_names(server))
        except Exception:  # noqa: BLE001 — one app's fault names nothing
            continue
    return out


#: v1.360.0 (lane 10B): what a CHOICE row is called in the apps section.
_KIND_WORDS: dict[str, str] = {"mail": "Email", "calendar": "Calendar"}


def _fold_choices(rows: list[dict[str, Any]], choices: "dict[str, list[str]] | None") -> list[dict[str, Any]]:
    """Fold the rows of each kind left as a choice (:func:`resolve_kinds`)
    into ONE row (v1.360.0, lane 10B): ``{id, ids, kind, choice: True,
    offer, name, state: "not_connected", …}``. Mail names every mail app of
    the catalog once ("Gmail or Microsoft 365 (…)"), offered as one door;
    the calendar is said and never offered (its only card is Microsoft 365,
    which "my calendar" does not name). Never raises (rows come back as they
    were)."""
    if not choices:
        return rows
    try:
        from .catalog import get_connector

        out = list(rows)
        for kind, apps in choices.items():
            ids = [str(a) for a in apps or [] if a]
            if not ids:
                continue
            at = next((i for i, r in enumerate(out) if r.get("id") in ids), len(out))
            out = [r for r in out if r.get("id") not in ids]
            names = []
            for cid in ids:
                conn = get_connector(cid)
                names.append(str(conn.name) if conn is not None else cid)
            offer = kind != "calendar"
            row = {
                "id": ids[0], "ids": ids, "kind": kind, "choice": True, "offer": offer,
                "name": " or ".join(names) if offer else _KIND_WORDS.get(kind, kind),
                "state": "not_connected", "tools": 0, "needs": "", "note": "",
            }
            out.insert(min(at, len(out)), row)
        return out
    except Exception:  # noqa: BLE001 — rows as they were beat no rows
        return rows


def app_states(
    platform: Any,
    app_ids: list[str],
    live: dict[str, list[str]],
    clis: list[str] | None = None,
    choices: "dict[str, list[str]] | None" = None,
) -> list[dict[str, Any]]:
    """One row per named app (and named CLI): ``{id, name, state, tools,
    needs, note}`` where ``state`` is ``connected`` / ``not_working`` /
    ``off`` (v1.356.0: saved, but the user switched it off) / ``signin``
    (v1.358.0: saved and loaded, its sign-in on this PC unfinished) /
    ``not_connected`` (CLIs: ``signed_in`` / ``signed_out`` /
    ``not_installed`` / ``unknown``). BLOCKING (the connections table, the
    memory bases): call it OFF the loop. Never raises; a row it cannot read
    is left out rather than guessed.

    *choices* (v1.360.0, lane 10B): the kinds :func:`resolve_kinds` left as a
    choice — their apps' rows are folded into ONE row each
    (:func:`_fold_choices`), so "check my inbox" with no mail app says "no
    mail app is connected" once, never "Gmail: not connected"."""
    from .catalog import get_connector

    rows: list[dict[str, Any]] = []
    oauth_rows: "dict[str, dict] | None" = None

    def _oauth(provider: str) -> dict:
        nonlocal oauth_rows
        if oauth_rows is None:
            try:
                oauth_rows = {
                    str(r.get("provider")): r for r in (platform.connections.status() or [])
                }
            except Exception:  # noqa: BLE001 — unknown, not "none"
                oauth_rows = {}
        return oauth_rows.get(provider) or {}

    for cid in app_ids:
        try:
            conn = get_connector(cid)
            if conn is None:
                continue
            row: dict[str, Any] = {
                "id": cid, "name": conn.name, "state": "not_connected", "tools": 0,
                "needs": "", "note": "",
            }
            if conn.connect_via == "mcp":
                if cid in live and _switched_off(platform, cid):
                    # v1.356.0 integrate (G78): saved with its key, its tools
                    # not loaded on purpose — never "set up, but not working".
                    row["state"] = "off"
                elif cid in live:
                    n = len(live[cid])
                    row["tools"] = n
                    row["state"] = "connected" if n else "not_working"
                    if not n:
                        row["note"] = _load_reason(platform, cid)
                    else:
                        # v1.358.0 (integrate, lane 8D review): an app that
                        # signs in on this PC reads as its Directory card
                        # does — "Sign in to Microsoft to finish" — until its
                        # own check says signed in; never "connected" here
                        # while the card says otherwise.
                        unfinished = _signin_unfinished(platform, conn, cid)
                        if unfinished:
                            row["state"] = "signin"
                            row["note"] = unfinished
                else:
                    row["needs"] = conn.needs
            else:
                st = _oauth(conn.provider)
                if st.get("connected"):
                    row["state"] = "connected"
                    if conn.connect_via == "oauth" and _memory_base_missing(platform, conn.provider):
                        row["note"] = (
                            "its files reach chat through a memory base, and none points"
                            " at it yet (the Memory page adds one)"
                        )
                elif conn.connect_via == "oauth" and not st.get("oauth_client_configured"):
                    row["needs"] = conn.needs
            rows.append(row)
        except Exception:  # noqa: BLE001 — one app's fault drops only its row
            continue
    rows = _fold_choices(rows, choices)
    for cli in clis or []:
        try:
            st = platform.providers.cli_login_status(cli) or {}
            if not st.get("installed"):
                state = "not_installed"
            elif st.get("signed_in") is True:
                state = "signed_in"
            elif st.get("signed_in") is False:
                state = "signed_out"
            else:
                state = "unknown"
            from ..providers.failure_words import plain_name

            rows.append({"id": cli, "name": plain_name(cli), "state": state, "tools": 0,
                         "needs": "", "note": ""})
        except Exception:  # noqa: BLE001
            continue
    return rows


def _switched_off(platform: Any, cid: str) -> bool:
    """True when the app's saved pack row is switched OFF (v1.356.0, G78) —
    the loader's own reading (``connectors.service.pack_on``). Any fault reads
    as on (the older answer)."""
    try:
        from .service import _configured_name, _server_cfg, pack_on

        cfg = _server_cfg(platform, _configured_name(platform, cid) or cid)
        return cfg is not None and not pack_on(cfg)
    except Exception:  # noqa: BLE001
        return False


def _signin_unfinished(platform: Any, conn: Any, cid: str) -> str:
    """The card's own line ("Sign in to Microsoft to finish.") while an app
    that signs in on this PC has not; "" once signed in, or for any other
    app (v1.358.0, integrate). The Directory's reading
    (``connectors.service._signin_state``): ``signin_seen.seen`` is cached
    and never blocks; an unsure answer is "not signed in yet"."""
    if not getattr(conn, "signin_args", None):
        return ""
    try:
        from . import signin_seen
        from .service import _configured_name, _server_cfg, signin_identity, signin_needed_line
    except Exception:  # noqa: BLE001
        return ""
    try:
        server = _configured_name(platform, cid) or cid
        # v1.358.0 re-review: the FIRST read after a restart had no verdict
        # and told the model "not signed in yet" for a user who is signed
        # in; this reader is already off the loop, so it waits (bounded) for
        # the check that read starts. A still-unknown answer reads as before.
        verdict = signin_seen.seen_settled(
            platform, server, signin_identity(_server_cfg(platform, server))
        )
    except Exception:  # noqa: BLE001 — unsure is "not signed in yet"
        verdict = None
    if verdict is not None and getattr(verdict, "signed_in", False):
        return ""
    try:
        return signin_needed_line(conn)
    except Exception:  # noqa: BLE001
        return ""


def _load_reason(platform: Any, cid: str) -> str:
    """The pack's own load record, in a few words ("" when none)."""
    try:
        from ..mcp.tools import load_status
        from .service import _configured_name

        rec = dict(load_status(_configured_name(platform, cid) or cid) or {})
        state = str(rec.get("state") or "")
        if state == "starting":
            return "it is still starting"
        reason = " ".join(str(rec.get("reason") or "").split())
        return reason[:160]
    except Exception:  # noqa: BLE001
        return ""


def _memory_base_missing(platform: Any, provider: str) -> bool:
    """True only when the memory bases were READ and none is this drive."""
    try:
        from .service import _CLOUD_DRIVE_KINDS, _memory_kinds

        if provider not in _CLOUD_DRIVE_KINDS:
            return False
        kinds = _memory_kinds(platform)
        return kinds is not None and provider not in kinds
    except Exception:  # noqa: BLE001
        return False


#: Where an app is connected: the Directory (its nav name since v1.313.0),
#: which lives in Settings' Connections group.
APPS_PLACE = "the Directory in Settings › Connections"


def _needs_words(needs: str) -> str:
    """"Needs a one-time Google developer setup" → "It needs a one-time
    Google developer setup first."""
    n = " ".join(str(needs or "").split()).rstrip(". ")
    if not n:
        return ""
    if n.lower().startswith("needs "):
        n = "It needs " + n[6:]
    return f" {n} first."


#: Readiness 12B (G39): where a connected app's tools CAN be used, said to the
#: model and to the user from the phone's conversation.
PHONE_APPS_PLACE = "Chat in Iron Jarvis on the PC"


def phone_unreachable(text: str, rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The connected apps *text* names for the user's OWN data that the
    PHONE's conversation cannot use (readiness 12B, G39): ``[{id, name}]``,
    rows order. Only an app whose tools are its way in (``state ==
    "connected"`` with tools loaded — an extension); a drive that signed in
    through the browser reaches chat through a memory base, which the phone
    reads too. The own-data rule is the Connect door's (:func:`own_data_apps`
    — research about the app needs none of its tools). Never raises."""
    try:
        cands = [
            r for r in rows or []
            if isinstance(r, dict) and r.get("state") == "connected"
            and int(r.get("tools") or 0) > 0 and r.get("id") and r.get("id") not in CLI_WORDS
        ]
        if not cands:
            return []
        own = set(own_data_apps(text))
        return [
            {"id": str(r["id"]), "name": str(r.get("name") or r["id"])}
            for r in cands if r["id"] in own
        ]
    except Exception:  # noqa: BLE001
        return []


def phone_apps_note(names: "list[str] | tuple[str, ...]") -> str:
    """The note under a reply in the PHONE's conversation (readiness 12B,
    G39) for the connected apps it named and did not use — "" when none.
    Fixed words (never the model's), in the chat's note shape; each app
    named once. BOTH real ways (review): an agent the phone hands it to (its
    session starts from the phone and asks the phone before each use), or
    Chat on the PC."""
    seen: list[str] = []
    for n in names or []:
        n = " ".join(str(n or "").split())
        if n and n not in seen:
            seen.append(n)
    if not seen:
        return ""
    apps = seen[0] if len(seen) == 1 else ", ".join(seen[:-1]) + " and " + seen[-1]
    it = "it" if len(seen) == 1 else "them"
    return (
        f"\n\n_Note: I can't use {apps} in a quick reply on your phone. To have {it} used,"
        " ask me to hand this to an agent (it asks you here before each use), or ask in"
        " Chat in Iron Jarvis on your PC._"
    )


def connected_ids(rows: list[dict[str, Any]]) -> list[str]:
    """The catalog ids of the rows :func:`app_states` read as ``connected``
    (v1.358.0): the apps a search may be taken over by (the web rule's
    ``apps_on``). CLI rows are never apps. Never raises."""
    try:
        return [
            str(r.get("id")) for r in rows or []
            if r.get("state") == "connected" and r.get("id") and r.get("id") not in CLI_WORDS
        ]
    except Exception:  # noqa: BLE001
        return []


def apps_section(
    rows: list[dict[str, Any]], *, phone_own: "list[str] | tuple[str, ...] | None" = None,
) -> str:
    """The grounding section for the named apps ("" when none). Plain facts
    the model must not contradict, plus what to do for an app that is not
    connected — say so and offer to connect it, never search the web for
    what is inside it. v1.358.0 (the re-audit's regression): a question ABOUT
    the app itself (its docs, pricing, how to use it) is ordinary web
    research, so the line no longer forbids the web outright. Never raises.

    *phone_own* (readiness 12B, G39) is given ONLY for the PHONE's
    conversation (``failure_words.phone_surface``): a connected app whose
    tools are its way in says those tools cannot be used there — only from
    Chat on the PC — and, for the apps listed (named for the user's own data,
    :func:`phone_unreachable`), that a note under the reply tells the user
    how. ``None`` (every other turn): the bytes are what they were."""
    if not rows:
        return ""
    lines: list[str] = []
    try:
        for r in rows:
            name = str(r.get("name") or r.get("id") or "")
            state = r.get("state")
            if r.get("choice") and r.get("kind") == "mail":
                # v1.360.0 (lane 10B): "check my inbox" with no mail app
                # saved — every mail app of the catalog, once, never Gmail
                # alone (an Outlook user was told "Gmail: not connected").
                line = (
                    f"- Email: no mail app is connected ({name} can be). If answering"
                    " needs what is in the user's own mail, tell the user plainly and"
                    " offer to connect the one they use (the app_connect tool does that"
                    f" when it is offered; otherwise {APPS_PLACE}). Never search the web"
                    " for what is in it. If answering needs neither, say nothing about it."
                )
                lines.append(line)
                continue
            if r.get("choice"):
                # v1.360.0 (lane 10B): "my calendar" with no calendar app
                # saved. Said, never offered: the only calendar card is
                # Microsoft 365, and "my calendar" does not say Outlook.
                line = (
                    f"- {_KIND_WORDS.get(str(r.get('kind') or ''), name)}: no"
                    f" {str(r.get('kind') or 'such')} app is connected. If answering needs"
                    f" the user's own {str(r.get('kind') or 'one')}, say so plainly and point"
                    f" to {APPS_PLACE}, which lists the apps that can be connected; never"
                    " guess which app they use and never search the web for it. If"
                    " answering does not need it, say nothing about it."
                )
                lines.append(line)
                continue
            if state == "connected":
                n = int(r.get("tools") or 0)
                line = f"- {name}: connected" + (
                    f" ({n} {'tool' if n == 1 else 'tools'})." if n else "."
                )
                if r.get("note"):
                    line = line.rstrip(".") + f"; {r['note']}."
                if phone_own is not None and n:
                    # Readiness 12B (G39): this quick reply (the phone's)
                    # arms no app tool — it cannot show a card, so a tool
                    # armed here would run with nobody's OK. (Review) But an
                    # AGENT the phone hands the request to can: its session
                    # starts from the phone (origin comm:), holds every
                    # connected app's tools (mcp:*) and asks the phone before
                    # each use — said, never hidden.
                    line = line.rstrip(".") + (
                        ", but this quick reply on the phone cannot use its tools. An agent"
                        " can: hand the request over with escalate_to_agent — the agent asks"
                        f" the user here, on the phone, before each use of {name} — or the"
                        f" user can ask in {PHONE_APPS_PLACE}."
                    )
                    if r.get("id") in phone_own:
                        line += (
                            " Never guess what is in it or say you looked. If you do not"
                            " hand it over, say in a few words that this reply can't reach"
                            " it — a line under your reply tells the user both ways, so do"
                            " not repeat them."
                        )
                    else:
                        line += (
                            f" If answering needs what is in the user's own {name}, hand"
                            " the request over the same way."
                        )
            elif state == "not_working":
                why = f" ({r['note']})" if r.get("note") else ""
                # v1.354.0 re-review: said only when answering NEEDS the app
                # — a matched word is a hint, not the request ("rewrite my
                # email below" needs no Gmail), so the model must not open
                # every such reply with "it is not connected".
                line = (
                    f"- {name}: set up, but not working right now{why}. If answering"
                    f" needs {name}, say so and point to {APPS_PLACE} to fix it."
                )
            elif state == "signin":
                # v1.358.0 (integrate): saved and loaded, sign-in unfinished —
                # the Directory card's own words and press.
                why = str(r.get("note") or "").strip()
                line = (
                    f"- {name}: saved, but not signed in yet" + (f" ({why.rstrip('.')})" if why else "")
                    + f". If answering needs {name}, say so and point to its Sign in"
                    f" button on its card in {APPS_PLACE}."
                )
            elif state == "off":
                line = (
                    f"- {name}: switched off by the user (kept with its key; its"
                    f" tools are not loaded). If answering needs {name}, say so and"
                    " point to Settings › Tools or its card in"
                    f" {APPS_PLACE} to turn it on. Never ask for its key again."
                )
            elif state == "not_connected":
                # v1.358.0: "Never search the web in its place" read as "never
                # search the web" to a model asked "look up the Stripe API docs"
                # — it offered to connect Stripe instead of reading the docs.
                # What the web cannot do is reach what is INSIDE the user's
                # app; a question about the app itself is web research.
                line = (
                    f"- {name}: not connected.{_needs_words(r.get('needs', ''))} If"
                    f" answering needs what is in the user's own {name}, tell the"
                    " user plainly and offer to connect it (the app_connect tool"
                    f" does that when it is offered; otherwise {APPS_PLACE}). Never"
                    " search the web for what is in it. A question about"
                    f" {name} itself (its docs, pricing or how to use it) may be"
                    " answered from the web. If answering needs neither, say"
                    " nothing about it."
                )
            elif state == "signed_in":
                line = f"- {name}: signed in."
            elif state == "signed_out":
                line = (
                    f"- {name}: installed but not signed in (its Sign in button is in"
                    " Settings › Connections)."
                )
            elif state == "not_installed":
                line = f"- {name}: not installed on this PC."
            else:
                line = f"- {name}: sign-in not checked yet."
            lines.append(line)
    except Exception:  # noqa: BLE001 — no section beats a broken one
        return ""
    return (
        "\n\n# Apps named in this message\n"
        "What is connected right now (checked when this message arrived):\n"
        + "\n".join(lines)
    )
