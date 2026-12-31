"""The Guide's corpus — what the built-in Iron Jarvis expert is allowed to know.

Two kinds of source, and the distinction is the honesty argument:

* **Bundled docs** — the user-facing guides (never the maintainers' manual
  or a plan), shipped INSIDE the packaged app (``packaging/ironjarvis.spec`` copies
  each one into ``_MEIPASS/ijdocs``, the same place ``routes/helpdocs.py``
  reads from). A build that dropped one degrades to "the Guide does not know
  that doc" and SAYS so (``GuideIndex.status()``/``doctor``), never to a
  model improvising the missing chapter.
* **Live catalogs** — generated from the running daemon: version, install
  paths, connected models, every API route with its docstring, every tool the
  agents can use, every skill, persona and agent type. These cannot go stale
  the way prose does, because they ARE the running program.

Retrieval is lexical (BM25 over markdown sections, headings weighted) and
deterministic: no embedder, so the Guide answers identically offline, on a
fresh install, and in the test suite — and a wrong answer is reproducible.
The block handed to the model names each section's origin in brackets so the
answer can cite it, and the persona is instructed to answer ONLY from that
block. "I don't know, look here" beats an invented setting.
"""

from __future__ import annotations

import logging
import math
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("iron_jarvis.guide")

#: The persona slug that switches the Guide's grounding on (``personas/
#: builtins.py`` carries the matching prompt).
GUIDE_PERSONA = "guide"

#: (slug, path relative to the repo root, title). In a frozen build every
#: file lives flat in ``_MEIPASS/ijdocs/<basename>``. This list is ALSO the
#: allowlist the .spec bundles from — keep the two in step. USER-FACING DOCS
#: ONLY (v1.450.0): the Guide used to read ``CLAUDE.md`` (the maintainers'
#: operating manual) and ``SPEC.MD`` (the product spec) too, and answered a
#: user with engine-room words, retired features and plans. The TOFIX, audit,
#: plan and handoff files in docs/ stay out for the same reason;
#: ``tests/test_help_today_v1450.py`` pins the list and refuses a developer
#: document in it.
BUNDLED_DOCS: tuple[tuple[str, str, str], ...] = (
    ("handbook", "docs/HANDBOOK.md", "The Handbook"),
    ("changelog", "docs/CHANGELOG.md", "What changed in each version"),
    ("recommended-settings", "docs/RECOMMENDED-SETTINGS.md", "Recommended Settings"),
    ("local-models", "docs/LOCAL-MODELS.md", "Local Models by RAM Tier"),
    ("own-apps", "docs/OWN-APPS.md", "Your own sign-in apps"),
    ("reflex", "docs/REFLEX.md", "Reflex rules"),
    ("computer-use", "docs/COMPUTER-USE.md", "Computer use"),
    ("browser", "docs/BROWSER.md", "Your browser"),
    ("readme", "README.md", "README"),
    ("vocabulary", "VOCABULARY.md", "Vocabulary (one name per concept)"),
)

#: One retrieved section is capped here when a markdown section runs long —
#: a whole chapter in one block would spend the budget on one topic.
SECTION_MAX_CHARS = 1600
#: Default size of the block injected into a Guide turn.
DEFAULT_GROUND_CHARS = 7000
#: How long a live catalog is trusted before it is rebuilt.
LIVE_TTL_SECONDS = 60.0

_WORD = re.compile(r"[a-z0-9]+")
_HEADING = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")

#: Question words carry no topic. BM25's idf already dampens them, but with a
#: few hundred sections "how"/"does" still outrank a rare term now and then.
_STOP = frozenset(
    "a an the and or of to in on at for by with is are was were be been do does "
    "did how what which who whom whose why when where can could should would "
    "will i me my we our you your it its this that these those there here "
    "from into about as if than then so not no yes any some all".split()
)

#: A per-document prior. The Guide serves the USER: the Handbook and the
#: vocabulary lead, the topic guides follow, the README and the version
#: notes stay neutral (a note says WHEN something changed; the Handbook says
#: how it works). Live catalogs stay neutral.
_DOC_PRIOR: dict[str, float] = {
    "handbook": 1.3,
    "vocabulary": 1.3,
    "readme": 1.0,
    "changelog": 1.0,
    "recommended-settings": 1.15,
    "local-models": 1.15,
    "own-apps": 1.15,
    "reflex": 1.15,
    "computer-use": 1.15,
    "browser": 1.15,
}
#: A DEFINITION question ("what is a memory base", "what does Local only
#: mean", "define a workflow") is what the vocabulary document answers: it is
#: the one place each concept is named and defined. Without this the Handbook,
#: which mentions every concept many times over as it grows, crowds the
#: definition out of the top results (v1.450.0's release notes did exactly
#: that). Applied on top of the per-document prior, only for such questions.
_DEFINITION_RX = re.compile(
    r"^\s*(?:what\s+(?:is|are)\b|what's\b|whats\b|define\b|meaning\s+of\b"
    r"|what\s+does\s+.+\s+mean\b)",
    re.I,
)
_DEFINITION_BONUS = 1.5

#: v1.455.0 (readiness Wave H item 32): the Handbook is the manual AND, after
#: its overview, the full release history — one section per version since
#: v1.2xx, which still names pages and switches as they were then (the
#: re-audit found the Guide quoting "Build is the terminals only" and the old
#: page names from those sections). ``docs/CHANGELOG.md`` is the reading of
#: that history for "what changed"; the Guide's MAIN reading is the overview
#: and the newest releases. A Handbook section after
#: :data:`HISTORY_STARTS_AFTER` (the last overview chapter) is history; the
#: newest :data:`CURRENT_RELEASES` versions in it keep their weight, every
#: older one is weighted :data:`OLD_RELEASE_PRIOR` — still found when nothing
#: newer answers, never above a current section that does.
HISTORY_STARTS_AFTER = "Troubleshooting in one minute"
CURRENT_RELEASES = 12
OLD_RELEASE_PRIOR = 0.35
_VERSION_IN_HEADING = re.compile(r"\bv(\d+)\.(\d+)\.(\d+)\b")
_TRAILING_VERSION = re.compile(r"\s*\(v\d+\.\d+\.\d+\)\s*$")

#: Handbook chapters in the release-history tail that remain the active
#: step-by-step setup reference for a current surface (kept at full weight).
ACTIVE_SETUP_CHAPTERS: frozenset[str] = frozenset(
    {
        "Microsoft 365, locked down for client data",
    }
)


_PART_SUFFIX = re.compile(r" \(\d+/\d+\)$")


def _chapter_base(chapter: str) -> str:
    """A chapter title without its trailing ``(vX.Y.Z)`` version tag."""
    return _TRAILING_VERSION.sub("", chapter or "").strip()


def _section_chapter(sec: "Section") -> str:
    """The section's chapter: the H2 title split_markdown recorded, else (a
    section built some other way) the heading's second part."""
    chapter = getattr(sec, "chapter", None)
    return chapter if chapter is not None else _chapter(sec.heading)


def _chapter(heading: str) -> str:
    """A section's chapter: its heading's second part (the first is the
    Handbook's own title), without a long chapter's "(2/8)" part number.
    Wrong for a chapter title holding " › " — use :func:`_section_chapter`."""
    parts = heading.split(" › ")
    return _PART_SUFFIX.sub("", parts[1]) if len(parts) > 1 else ""


def mark_release_history(sections: list["Section"]) -> int:
    """Set ``prior`` on the Handbook's old release sections, in place; returns
    how many were marked. A section's chapter is its heading's second part
    (the first is the Handbook's own title). Never raises."""
    try:
        chapters: list[str] = []
        seen: set[str] = set()
        for sec in sections:
            chapter = _section_chapter(sec)
            if chapter and chapter not in seen:
                seen.add(chapter)
                chapters.append(chapter)
        base = next((c for c in chapters if c.split(" (")[0] == HISTORY_STARTS_AFTER), "")
        if not base:
            return 0
        history = chapters[chapters.index(base) + 1:]

        def version(chapter: str) -> tuple[int, ...]:
            m = _VERSION_IN_HEADING.search(chapter)
            return tuple(int(g) for g in m.groups()) if m else ()

        versions = sorted({version(c) for c in history if version(c)}, reverse=True)
        current = set(versions[:CURRENT_RELEASES])
        old = {
            c
            for c in history
            if version(c) not in current and _chapter_base(c) not in ACTIVE_SETUP_CHAPTERS
        }
        marked = 0
        for sec in sections:
            chapter = _section_chapter(sec)
            if chapter in old:
                sec.prior = OLD_RELEASE_PRIOR
                marked += 1
        return marked
    except Exception:  # noqa: BLE001 — a weighting fault leaves every section equal
        return 0


#: Strip ``@guide`` / ``@<seat>`` address tokens (never mid-word ``@`` in an
#: email address like ``alice@outlook.com``) and transcript speaker prefixes
#: (``user:``, ``assistant:``) before lexical retrieval so panel transcripts
#: and ``@guide`` prompts never pollute BM25 with ``"user"`` and ``"guide"``.
_MENTION_RX = re.compile(
    r'(?<![A-Za-z0-9._-])@(?:"[^"\n]{1,80}"|[A-Za-z0-9][A-Za-z0-9._-]{0,80})'
)
_SPEAKER_PREFIX_RX = re.compile(
    r"(?:^|(?<=\s))(?:user|assistant)\s*:",
    re.IGNORECASE | re.MULTILINE,
)
_LEADING_PUNCT_RX = re.compile(r"^[\s,:;\-–—]+")


def clean_query(query: str) -> str:
    """Return *query* without transcript speaker prefixes (``user:``,
    ``assistant:``) or ``@mention`` tokens, preserving email addresses and
    ordinary mentions of the Guide (``"what does the Guide know"``)."""
    text = str(query or "")[:4000]
    if not text:
        return ""
    text = _SPEAKER_PREFIX_RX.sub(" ", text)
    text = _MENTION_RX.sub(" ", text)
    text = " ".join(text.split())
    return _LEADING_PUNCT_RX.sub("", text).strip()


def is_definition_question(query: str) -> bool:
    """True for "what is X" / "what does X mean" / "define X" questions."""
    return bool(_DEFINITION_RX.search(clean_query(query)[:200]))


#: Bonus for an adjacent query pair appearing verbatim ("memory base",
#: "restart to update") — the strongest signal a section is ABOUT the thing.
_PHRASE_BONUS = 2.0


def repo_root() -> Path:
    """Dev: the repo root (guide → iron_jarvis → src → repo)."""
    return Path(__file__).resolve().parents[3]


def docs_root() -> Path | None:
    """Where bundled docs live, or None in dev (paths are repo-relative then).
    Frozen: ``_MEIPASS/ijdocs`` — the flat directory the .spec fills."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", "")) / "ijdocs"
    return None


def doc_path(relative: str) -> Path:
    """The on-disk path of one bundled doc for THIS install."""
    root = docs_root()
    if root is not None:
        return root / Path(relative).name
    return repo_root() / relative


def tokens(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


@dataclass
class Section:
    """One retrievable unit: a markdown section (or a live-catalog page)."""

    doc: str  # slug
    doc_title: str
    heading: str  # "H1 › H2 › H3" path
    text: str
    live: bool = False
    #: Term frequencies over body + heading (heading terms count double —
    #: a section titled "Updates" answers "how do updates work" even when
    #: the body says "the installer").
    tf: dict[str, int] = field(default_factory=dict)
    length: int = 0
    #: v1.455.0: this section's own weight (an old Handbook release section
    #: is below 1; see :func:`mark_release_history`).
    prior: float = 1.0
    #: v1.455.0 review: the section's H2 title as written (``None`` = not
    #: known, e.g. a live-catalog page). Read from the heading PATH, never by
    #: splitting the joined heading — a chapter's own title may hold " › "
    #: ("Archiving a Build › Code session … (v1.453.0)").
    chapter: str | None = None
    #: Precomputed flattened token string for fast verbatim phrase matching.
    flat: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        heading_toks = tokens(self.heading)
        text_toks = tokens(self.text)
        words = text_toks + heading_toks * 2
        tf: dict[str, int] = {}
        for w in words:
            tf[w] = tf.get(w, 0) + 1
        self.tf = tf
        self.length = len(words)
        self.flat = " ".join(heading_toks + text_toks)

    @property
    def label(self) -> str:
        return f"{self.doc_title} › {self.heading}" if self.heading else self.doc_title


def split_markdown(
    slug: str, title: str, text: str, *, max_chars: int = SECTION_MAX_CHARS
) -> list[Section]:
    """Split a markdown document into heading-delimited sections, each no
    longer than ``max_chars`` (long ones are cut at paragraph boundaries and
    numbered). Fenced code blocks never split a section and a ``#`` inside a
    fence is not a heading."""
    out: list[Section] = []
    path: list[str] = []
    buf: list[str] = []
    in_fence = False

    def flush() -> None:
        body = "\n".join(buf).strip()
        buf.clear()
        if not body:
            return
        heading = " › ".join(path)
        parts = _chunk(body, max_chars)
        for i, part in enumerate(parts):
            h = heading if len(parts) == 1 else f"{heading} ({i + 1}/{len(parts)})"
            out.append(Section(slug, title, h, part, chapter=path[1] if len(path) > 1 else ""))

    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            buf.append(line)
            continue
        m = None if in_fence else _HEADING.match(line)
        if m is None:
            buf.append(line)
            continue
        flush()
        level = len(m.group(1))
        name = m.group(2).strip("# ").strip()
        path = path[: level - 1] + [name]
        # Pad shallow paths so "H1 › H3" never reads as "H1 › H2".
        while len(path) < level:
            path.insert(len(path) - 1, "")
        path = [p for p in path if p]
    flush()
    return out


def _chunk(body: str, max_chars: int) -> list[str]:
    if len(body) <= max_chars:
        return [body]
    parts: list[str] = []
    cur: list[str] = []
    size = 0
    for para in re.split(r"\n{2,}", body):
        p = para.strip()
        if not p:
            continue
        if size and size + len(p) + 2 > max_chars:
            parts.append("\n\n".join(cur))
            cur, size = [], 0
        if len(p) > max_chars:  # one enormous paragraph (a list, a table)
            pieces = _line_pieces(p, max_chars)
            parts.extend(pieces[:-1])
            p = pieces[-1]
        cur.append(p)
        size += len(p) + 2
    if cur:
        parts.append("\n\n".join(cur))
    return parts


#: A line that starts a list item — the preferred place to cut a long list.
_ITEM_START = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def _line_pieces(p: str, max_chars: int) -> list[str]:
    """Cut ONE oversize paragraph into pieces of at most ``max_chars`` at LINE
    boundaries, ending a piece before the last list item that began in it so
    an item moves whole into the next piece (v1.248.0).

    THE SILENT FAILURE THIS PREVENTS: a Handbook bullet list has no blank
    lines, so it is one paragraph, and it used to be cut at fixed 1600-char
    offsets from its start. Any edit ABOVE a bullet moved every later cut —
    the v1.248.0 Build bullet moved one into the middle of the updates
    bullet, and the Guide's answer to "how do updates install" stopped just
    before "Restart to update". Only a line longer than the budget is still
    cut mid-line, as before; an item bigger than half the budget may be split
    at a line end rather than leave a tiny piece behind."""
    pieces: list[str] = []
    cur: list[str] = []

    def size(lines: list[str]) -> int:
        return sum(len(x) for x in lines) + max(0, len(lines) - 1)

    for line in p.split("\n"):
        while len(line) > max_chars:  # a single line longer than the budget
            if cur:
                pieces.append("\n".join(cur))
                cur = []
            pieces.append(line[:max_chars])
            line = line[max_chars:]
        if cur and size(cur) + 1 + len(line) > max_chars:
            cut = next(
                (i for i in range(len(cur) - 1, 0, -1) if _ITEM_START.match(cur[i])),
                0,
            )
            if (
                cut
                and size(cur[:cut]) >= max_chars // 2
                and size(cur[cut:]) + 1 + len(line) <= max_chars
            ):
                pieces.append("\n".join(cur[:cut]))
                cur = cur[cut:]
            else:
                pieces.append("\n".join(cur))
                cur = []
        cur.append(line)
    if cur:
        pieces.append("\n".join(cur))
    return pieces


# --------------------------------------------------------------- live catalog


def _first_line(doc: str | None) -> str:
    for line in (doc or "").strip().splitlines():
        s = line.strip()
        if s:
            return s
    return ""


#: The heading every "where is this setting" catalog page starts with.
SETTINGS_PLACE_HEAD = "Where a setting is"
#: v1.490.5: "where do I find the button to change the font", "which page has
#: the backup switch", "how do I get to the update setting". For such a
#: question a setting's own page counts for more than a release note that
#: happens to share its words. Checked on the first 200 characters only.
_WHERE_RX = re.compile(
    r"\bwhere\b|\bwhich\s+(?:page|screen|menu|tab|section)\b"
    r"|\b(?:find|locate|get\s+to|show\s+me)\b[^.?!\n]{0,60}\b(?:button|setting|settings|switch|option"
    r"|toggle|checkbox|menu|page|screen)\b",
    re.I,
)
_WHERE_BONUS = 2.5


def is_where_question(query: str) -> bool:
    """True for a question about WHERE something is in the app."""
    return bool(_WHERE_RX.search(clean_query(query)[:200]))


#: The heading every connectable-app catalog page starts with.
APP_PLACE_HEAD = "Where to connect an app"
DIRECTORY_PLACE = "the Directory in Settings › Connections"
M365_HANDBOOK_PLACE = "Help › The Handbook › Microsoft 365, locked down for client data"

#: Plain human names and everyday search words per connectable app (never raw
#: regexes or engine words).
APP_HUMAN_ALIASES: dict[str, tuple[str, ...]] = {
    "microsoft_365": (
        "Outlook",
        "Outlook email",
        "Outlook.com",
        "Hotmail",
        "Live",
        "Office 365",
        "M365",
        "Calendar",
        "OneDrive",
    ),
    "gmail": ("Google Mail", "Gmail inbox", "Google email"),
    "slack": ("Slack workspace", "Slack channels", "Slack messages"),
    "github": ("GitHub repositories", "GitHub issues", "pull requests"),
    "notion": ("Notion workspace", "Notion pages", "Notion databases"),
    "google_drive": ("Drive", "GDrive", "My Drive", "Google Docs files"),
    "onedrive": ("Microsoft OneDrive", "OneDrive cloud files"),
    "dropbox": ("Dropbox files", "Dropbox cloud storage"),
    "box": ("Box files", "Box cloud storage"),
    "postgres": ("PostgreSQL", "SQL database"),
    "filesystem": ("Filesystem", "scoped local folder"),
    "sentry": ("Sentry errors", "Sentry issues"),
    "google_maps": ("Maps", "directions", "places", "geocoding"),
    "fetch": ("Web Fetch", "read web pages"),
    "brave_search": ("Brave web search",),
    "memory": ("Knowledge Graph Memory",),
    "sequential_thinking": ("Sequential Thinking",),
    "stripe": ("Stripe payments", "Stripe customers", "Stripe invoices"),
    "quickbooks_online": ("QuickBooks", "QBO", "Intuit QuickBooks"),
    "xero": ("Xero accounting",),
    "taxdome": ("TaxDome practice", "TaxDome client portal"),
    "karbon": ("Karbon practice",),
    "sharefile": ("Progress ShareFile", "Citrix ShareFile"),
    "docusign": ("DocuSign e-signature", "DocuSign envelopes"),
    "pixio": ("Pixio media", "image generation", "video generation", "music generation"),
}

_APP_CONNECT_RX = re.compile(
    r"\b(?:connect|reconnect|disconnect|set\s*up|setup|hook\s+up|link|unlink"
    r"|integrate|configure|enable|turn\s+on|switch\s+on|sign\s+in(?:\s+to)?|log\s+in(?:\s+to)?)\b"
    r"|\b(?:how|where)\b[^.!?\n]{0,40}?\b(?:add|use|get)\b",
    re.IGNORECASE,
)
_APP_CONNECT_BONUS = 3.0
_APP_NAMED_BONUS = 1.8

#: Unambiguous brand aliases people type when asking about an app, plus
#: connect-context aliases (such as lowercase ``outlook`` in ``"how do I
#: connect outlook"``) checked only when :func:`is_app_connect_question` holds.
_BRAND_ALIAS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("microsoft_365", re.compile(r"\bhotmail(?:\.com)?\b|\blive\.com\b", re.IGNORECASE)),
    ("quickbooks_online", re.compile(r"\bquick\s*books\b|\bqbo\b", re.IGNORECASE)),
    ("google_drive", re.compile(r"\bgdrive\b", re.IGNORECASE)),
    ("sharefile", re.compile(r"\bshare\s*file\b", re.IGNORECASE)),
    ("docusign", re.compile(r"\bdocu\s*sign\b", re.IGNORECASE)),
    ("taxdome", re.compile(r"\btax\s*dome\b", re.IGNORECASE)),
)
_CONNECT_ONLY_ALIAS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "microsoft_365",
        re.compile(
            r"(?<!\bin my )(?<!\bfrom my )(?<!\bin our )(?<!\bfrom our )"
            r"\boutlook\b(?!\s+(?:on|for|of|about|is|was|has|had|remains|looks|seems|changed|will|would)\b)"
            r"|\blive\s+(?:mail|e-?mail|account)\b",
            re.IGNORECASE,
        ),
    ),
)


def is_app_connect_question(query: str) -> bool:
    """True when *query* asks how or where to add, connect, set up, link,
    enable, or sign in to an app."""
    return bool(_APP_CONNECT_RX.search(clean_query(query)[:400]))


def matched_apps(query: str) -> list[str]:
    """Catalog app IDs named in *query*, combining ``connectors.app_names``
    with plain brand and connect-question aliases. Never raises."""
    cleaned = clean_query(query)
    if not cleaned:
        return []
    out: list[str] = []
    try:
        from ..connectors.app_names import apps_named

        for cid in apps_named(cleaned):
            if cid and cid not in out:
                out.append(cid)
    except Exception:  # noqa: BLE001
        pass
    sample = cleaned[:1000]
    for cid, rx in _BRAND_ALIAS_PATTERNS:
        if cid not in out and rx.search(sample):
            out.append(cid)
    if is_app_connect_question(cleaned):
        for cid, rx in _CONNECT_ONLY_ALIAS_PATTERNS:
            if cid not in out and rx.search(sample):
                out.append(cid)
    return out


def _app_status_line(platform: Any, connector: Any) -> str:
    """Safe in-memory live status line for *connector* on *platform*. Never
    raises, never touches the network, vault, or database."""
    try:
        cfg = getattr(platform, "config", None)
        servers = list(getattr(cfg, "mcp_servers", None) or [])
        names = [connector.id]
        tools_id = str(getattr(connector, "tools_id", "") or "")
        if tools_id and tools_id not in names:
            names.append(tools_id)
        row = next(
            (s for s in servers if isinstance(s, dict) and s.get("name") in names),
            None,
        )
        if row is not None:
            raw_enabled = row.get("enabled", True)
            off = raw_enabled is False or (
                isinstance(raw_enabled, str)
                and raw_enabled.strip().lower() in ("false", "0", "off", "no")
            )
            if off:
                return (
                    f"Status on this install: Switched off in {DIRECTORY_PLACE} "
                    "(saved, tools currently paused)."
                )
            server_name = str(row.get("name") or connector.id)
            prefix = f"mcp__{server_name}__"
            loaded_count: int | None = None
            reg = getattr(platform, "registry", None)
            mcp_names = getattr(reg, "mcp_names", None)
            all_names = getattr(reg, "names", None)
            if callable(mcp_names) or callable(all_names):
                try:
                    found: set[str] = set()
                    if callable(mcp_names):
                        found.update(
                            str(n) for n in (mcp_names(server_name) or ()) if str(n).startswith(prefix)
                        )
                    if callable(all_names):
                        found.update(
                            str(n) for n in (all_names() or ()) if str(n).startswith(prefix)
                        )
                    loaded_count = len(found)
                except Exception:  # noqa: BLE001
                    loaded_count = None
            if loaded_count and loaded_count > 0:
                unit = "tool" if loaded_count == 1 else "tools"
                return f"Status on this install: Connected ({loaded_count} {unit} ready)."
            if loaded_count == 0 and getattr(connector, "signin_args", None):
                who = getattr(connector, "signin_name", "") or connector.name
                return (
                    f"Status on this install: Connected (saved in Settings › Connections; "
                    f"press Sign in to {who} on its card if you have not finished signing in yet)."
                )
            return "Status on this install: Connected (saved in Settings › Connections)."
        if getattr(connector, "connect_via", "") == "mcp":
            return "Status on this install: Not connected yet."
        return f"Status on this install: Check its card in {DIRECTORY_PLACE} for live sign-in or key status."
    except Exception:  # noqa: BLE001
        return ""


def _describe_fields(connector: Any) -> str:
    parts: list[str] = []
    for f in getattr(connector, "fields", None) or ():
        label = str(getattr(f, "label", "") or "").strip()
        if not label:
            continue
        opts = [str(getattr(o, "label", "") or "").strip() for o in (getattr(f, "options", None) or ())]
        opts = [o for o in opts if o]
        suffix = f" ({' or '.join(opts)})" if opts else ""
        opt_tag = " (optional)" if getattr(f, "optional", False) else ""
        parts.append(f"{label}{suffix}{opt_tag}")
    return ", ".join(parts)


def app_places(platform: Any = None) -> list[tuple[str, list[str]]]:
    """``(heading, lines)`` per connectable app in ``connectors.catalog.CATALOG``:
    where to connect it in Settings, its plain human aliases, fields and
    account choices, permissions, Local only rules, and live state when
    *platform* is provided. No secret value is ever read."""
    from ..connectors.catalog import CATALOG, HOSTED

    hosted_ids = {c.id for c in HOSTED}
    out: list[tuple[str, list[str]]] = []
    for c in CATALOG:
        lines: list[str] = [
            f"{c.name} ({c.category}) is connected in {DIRECTORY_PLACE}, on the {c.name} card."
        ]
        aliases = APP_HUMAN_ALIASES.get(c.id, ())
        if aliases:
            lines.append(f"Also called: {', '.join(aliases)}.")
        what = " ".join(p.strip() for p in (c.blurb, c.unlocks, c.built_in_note) if p and p.strip())
        if what:
            lines.append(f"What it does: {what}")
        if c.id == "microsoft_365":
            lines.append(
                "Account choices on the card: "
                "Personal account (Outlook.com, Hotmail or Live — needs only Your Microsoft email; "
                "leave Your firm's app ID empty, no app ID needed) or "
                "Work or school account (needs Your Microsoft email plus Your firm's app ID, the "
                "Application (client) ID from your Microsoft 365 admin; step-by-step admin setup is "
                f"in {M365_HANDBOOK_PLACE})."
            )
            lines.append(
                "How to connect: Open the Microsoft 365 (Outlook, Calendar, OneDrive) card in "
                f"{DIRECTORY_PLACE}, choose Personal account or Work or school account, fill in your "
                "Microsoft email (and your firm's Application (client) ID for a work or school account), "
                "press Connect, then press Sign in to Microsoft (shown as Sign in to finish until signed in) "
                "on the card. A Build terminal opens with a web address and a code so you can sign in with "
                "that one Microsoft account (Node.js is used on first connect to install Iron Jarvis's locked "
                "copy). Because this card is locked down for client data, it connects only on its card in "
                "Settings › Connections, never directly from chat via app_connect."
            )
            lines.append(
                "Permissions: Read email and save drafts (never sends mail on its own — you send drafts "
                "from Outlook yourself), Read calendar events (never changes your calendar), Read contacts, "
                "Read OneDrive files."
            )
            lines.append(
                "Local only rule: Runs only in a chat on this PC on your own models with Local only on, "
                "and holds any chat that uses it in Local only so mailbox data never leaves to a cloud model."
            )
        else:
            if c.needs:
                if c.id in ("gmail", "google_drive", "onedrive", "dropbox"):
                    lines.append(
                        f"Before connecting: {c.needs} (step-by-step setup is in Help › Your own sign-in apps)."
                    )
                else:
                    lines.append(f"Before connecting: {c.needs}.")
            fields_desc = _describe_fields(c)
            if fields_desc:
                lines.append(
                    f"How to connect: Fill in {fields_desc} and press Connect on the {c.name} card in {DIRECTORY_PLACE}."
                )
            elif c.connect_via == "oauth":
                lines.append(
                    f"How to connect: Open the {c.name} card in {DIRECTORY_PLACE} and press Connect to sign in through your browser."
                )
            elif c.connect_via == "api_key":
                lines.append(
                    f"How to connect: Paste your API key on the {c.name} card in {DIRECTORY_PLACE} (or on the secure key card in chat)."
                )
            else:
                lines.append(
                    f"How to connect: Press Connect on the {c.name} card in {DIRECTORY_PLACE} (no key or token needed)."
                )
            if c.id in hosted_ids:
                lines.append(
                    f"Alternative: You can also add {c.name}'s hosted extension in Settings › Tools and sign in on {c.name}'s own page without pasting a token."
                )
            if c.scopes:
                lines.append(f"Permissions: {', '.join(c.scopes)}.")
            if c.local_only:
                lines.append(
                    "Local only rule: Runs only on your own models with Local only on, and holds any chat that uses it in Local only."
                )
        if platform is not None:
            status = _app_status_line(platform, c)
            if status:
                lines.append(status)
        out.append((f"{APP_PLACE_HEAD}: {c.name}", lines))
    return out


_STATIC_APP_LOCK = threading.Lock()
_STATIC_APP_SECTIONS: tuple["Section", ...] | None = None


def _static_app_sections() -> tuple["Section", ...]:
    """Cached connectable-app sections for ``GuideIndex(platform=None)``.
    Holds immutable :class:`Section` rows only — never a platform reference."""
    global _STATIC_APP_SECTIONS
    with _STATIC_APP_LOCK:
        if _STATIC_APP_SECTIONS is not None:
            return _STATIC_APP_SECTIONS
    built: list[Section] = []
    try:
        for heading, lines in app_places(None):
            body = "\n".join(x for x in lines if x)
            if body.strip():
                built.append(Section("live", "Live: this install", heading, body, live=True))
    except Exception:  # noqa: BLE001
        log.exception("guide static app catalog unavailable")
        return ()
    res = tuple(built)
    with _STATIC_APP_LOCK:
        _STATIC_APP_SECTIONS = res
    return res


def settings_places() -> list[tuple[str, list[str]]]:
    """(heading, lines) per setting (v1.490.5): where it is on the Settings
    page, in the page's own words (``capability_search.index.setting_place``),
    its other names and its one-line help. One page per setting, so a search
    hit's short preview holds the place. Read from the schema that draws the
    page; no value is read."""
    from ..capability_search.index import setting_place
    from ..settings import schema

    out: list[tuple[str, list[str]]] = []
    for row in schema.SETTINGS:
        if getattr(row, "pattern", False):
            continue
        place = setting_place(row)
        if not place:
            continue
        lines = [f"{row.label} is in {place}."]
        others = ", ".join(str(a) for a in (getattr(row, "aliases", None) or ()) if a)
        if others:
            lines.append(f"Also called: {others}.")
        help_ = " ".join(str(getattr(row, "help", "") or "").split())[:300]
        if help_:
            lines.append(help_)
        out.append((f"{SETTINGS_PLACE_HEAD}: {row.label}", lines))
    return out


def live_sections(platform, app=None) -> list[Section]:
    """The catalogs generated from the running daemon. Each reader is
    best-effort: a store that cannot answer contributes nothing and logs,
    rather than taking the whole Guide down with it."""
    out: list[Section] = []
    L = "live"

    def add(heading: str, lines: list[str]) -> None:
        body = "\n".join(x for x in lines if x)
        if body.strip():
            out.append(Section(L, "Live: this install", heading, body, live=True))

    # Version, install, defaults.
    try:
        from .. import __version__

        cfg = platform.config
        lines = [
            f"- Iron Jarvis version: {__version__}",
            f"- Packaged (frozen) build: {'yes' if getattr(sys, 'frozen', False) else 'no (running from source)'}",
            f"- State home (config.toml, ironjarvis.db, secrets/, skills/): {getattr(cfg, 'home', '')}",
            f"- Default provider / model: {getattr(cfg, 'default_provider', '')} / {getattr(cfg, 'default_model', '') or '(provider default)'}",
            f"- Default persona: {getattr(cfg, 'default_persona', '') or 'assistant'}",
            f"- Active project id: {getattr(cfg, 'active_project_id', None) or 'none'}",
            "- Daemon: http://127.0.0.1:8787 (every request needs the bearer token from "
            "%APPDATA%/Iron Jarvis/token.txt in the packaged app); dashboard: http://127.0.0.1:8788",
        ]
        add("Version and install", lines)
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: version/install unavailable")

    # Settings keys (names only — values may be sensitive).
    try:
        keys = sorted(getattr(type(platform.config), "model_fields", {}).keys())
        if keys:
            add(
                "Settings keys (config.toml / Settings page)",
                ["Every configurable key, by name: " + ", ".join(keys)],
            )
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: settings keys unavailable")

    # v1.490.5: WHERE each setting is on the Settings page, in the page's own
    # words (the schema draws the page). One catalog page per setting, so
    # "where do I change the font" finds "Text size is in Settings ›
    # Appearance". Labels, other names and the one-line help only: never a value.
    try:
        for heading, lines in settings_places():
            add(heading, lines)
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: settings places unavailable")

    # Connectable apps from the Directory in Settings › Connections (with live
    # install status when platform is present).
    try:
        for heading, lines in app_places(platform):
            add(heading, lines)
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: app places unavailable")

    # Connected models.
    try:
        rows = platform.providers.health()
        lines = [
            f"- {r.get('provider')}: class={r.get('class')}, "
            f"{'available now' if r.get('available') else 'not available'}"
            for r in rows
        ]
        add("Model providers on this install (from /health)", lines)
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: providers unavailable")

    # Tools.
    try:
        specs = platform.registry.specs()
        lines = [f"- {s.get('name')}: {_first_line(s.get('description'))[:160]}" for s in specs]
        for i in range(0, len(lines), 30):
            add(f"Tools agents can call ({i // 30 + 1})", lines[i : i + 30])
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: tools unavailable")

    # Skills.
    try:
        from ..skills.client_only import client_of

        # Next leaps 19-c: the Guide never lists a skill made for ONE client
        # (its name may name the client; it is offered only in their folders).
        skills = [s for s in platform.skills.list() if not client_of(s)]
        lines = [
            f"- {getattr(s, 'name', '')}: {_first_line(getattr(s, 'description', ''))[:160]}"
            for s in skills
        ]
        for i in range(0, len(lines), 30):
            add(f"Skills installed ({i // 30 + 1})", lines[i : i + 30])
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: skills unavailable")

    # Personas + agent types.
    try:
        from ..personas.builtins import BUILTIN_PERSONAS

        lines = [f"- {n}: {p.get('description', '')}" for n, p in BUILTIN_PERSONAS.items()]
        add("Built-in chat personas", lines)
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: personas unavailable")
    try:
        from ..agents.types import _DEFINITIONS

        lines = []
        for t, d in _DEFINITIONS.items():
            prompt = _first_line(getattr(d, "system_prompt", ""))
            lines.append(f"- {t.value}: {prompt[:160]}")
        add("Built-in agent types", lines)
    except Exception:  # noqa: BLE001
        log.exception("guide live catalog: agent types unavailable")

    # API routes, grouped by first path segment.
    if app is not None:
        try:
            groups: dict[str, list[str]] = {}
            for r in getattr(app, "routes", []):
                path = getattr(r, "path", "")
                methods = getattr(r, "methods", None)
                if not path or not methods:
                    continue
                seg = path.strip("/").split("/")[0] or "root"
                doc = _first_line(getattr(getattr(r, "endpoint", None), "__doc__", ""))
                for m in sorted(methods):
                    if m in ("HEAD", "OPTIONS"):
                        continue
                    groups.setdefault(seg, []).append(
                        f"- {m} {path}" + (f" — {doc[:140]}" if doc else "")
                    )
            for seg in sorted(groups):
                add(f"API routes: /{seg}", groups[seg])
        except Exception:  # noqa: BLE001
            log.exception("guide live catalog: routes unavailable")
    return out


# ------------------------------------------------------------------- the index

#: Stateless mtime/size-keyed cache of parsed bundled Markdown docs so
#: repeated ``create_app()`` / ``GuideIndex`` constructions do not re-split
#: ~1,800 sections on every call. Holds only immutable ``Section`` objects and
#: plain stats dicts — never a platform or app.
_DOC_CACHE_LOCK = threading.Lock()
_DOC_PARSE_CACHE: dict[tuple[str, int, int, str, str], tuple[tuple[Section, ...], dict[str, Any]]] = {}
_DOC_CACHE_MAX = 64


def _load_parsed_doc(slug: str, rel: str, title: str) -> tuple[tuple[Section, ...], dict[str, Any]]:
    path = doc_path(rel)
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size, slug, title)
    with _DOC_CACHE_LOCK:
        hit = _DOC_PARSE_CACHE.get(key)
    if hit is not None:
        return hit
    text = path.read_text(encoding="utf-8", errors="replace")
    secs = split_markdown(slug, title, text)
    if slug == "handbook":
        mark_release_history(secs)
    meta = {
        "slug": slug,
        "file": Path(rel).name,
        "title": title,
        "sections": len(secs),
        "chars": len(text),
    }
    entry = (tuple(secs), meta)
    with _DOC_CACHE_LOCK:
        if len(_DOC_PARSE_CACHE) >= _DOC_CACHE_MAX:
            _DOC_PARSE_CACHE.clear()
        _DOC_PARSE_CACHE[key] = entry
    return entry


class GuideIndex:
    """Bundled docs + live catalogs, searchable. One per platform (see
    :func:`index_for`); the live half is rebuilt after :data:`LIVE_TTL_SECONDS`.
    """

    def __init__(self, platform=None, app=None) -> None:
        self.platform = platform
        self.app = app
        self._docs: list[Section] = []
        self._loaded: list[dict[str, Any]] = []
        self._missing: list[dict[str, Any]] = []
        self._docs_loaded = False
        self._live: list[Section] = []
        self._live_at = 0.0
        self._stats_cache: tuple[tuple[int, int, int, int, float], int, float, dict[str, int]] | None = None

    def _ensure_docs(self) -> None:
        if not self._docs_loaded:
            self.reload_docs()

    @property
    def docs(self) -> list[Section]:
        self._ensure_docs()
        return self._docs

    @docs.setter
    def docs(self, value: list[Section]) -> None:
        self._docs = value
        self._docs_loaded = True
        self._stats_cache = None

    @property
    def loaded(self) -> list[dict[str, Any]]:
        self._ensure_docs()
        return self._loaded

    @loaded.setter
    def loaded(self, value: list[dict[str, Any]]) -> None:
        self._loaded = value
        self._docs_loaded = True

    @property
    def missing(self) -> list[dict[str, Any]]:
        self._ensure_docs()
        return self._missing

    @missing.setter
    def missing(self, value: list[dict[str, Any]]) -> None:
        self._missing = value
        self._docs_loaded = True

    # -- loading -------------------------------------------------------------

    def reload_docs(self) -> None:
        docs: list[Section] = []
        loaded: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        for slug, rel, title in BUNDLED_DOCS:
            try:
                secs, meta = _load_parsed_doc(slug, rel, title)
            except OSError as exc:
                missing.append({"slug": slug, "file": Path(rel).name, "error": str(exc)})
                continue
            docs.extend(secs)
            loaded.append(dict(meta))
        self._docs = docs
        self._loaded = loaded
        self._missing = missing
        self._docs_loaded = True
        self._stats_cache = None

    def live(self, *, force: bool = False) -> list[Section]:
        if self.platform is None:
            if force or not self._live:
                self._live = list(_static_app_sections())
                self._stats_cache = None
            return self._live
        now = time.monotonic()
        if force or not self._live or now - self._live_at > LIVE_TTL_SECONDS:
            try:
                self._live = live_sections(self.platform, self.app)
            except Exception:  # noqa: BLE001
                log.exception("guide live catalog failed; keeping the previous one")
            self._live_at = now
            self._stats_cache = None
        return self._live

    def sections(self) -> list[Section]:
        return self.docs + self.live()

    def _corpus_stats(self, secs: list[Section]) -> tuple[int, float, dict[str, int]]:
        key = (id(self._docs), len(self._docs), id(self._live), len(self._live), self._live_at)
        cached = self._stats_cache
        if cached is not None and cached[0] == key and cached[1] == len(secs):
            return cached[1], cached[2], cached[3]
        n = len(secs)
        avg = (sum(s.length for s in secs) / n) or 1.0 if n else 1.0
        df_all: dict[str, int] = {}
        for s in secs:
            for term in s.tf:
                df_all[term] = df_all.get(term, 0) + 1
        self._stats_cache = (key, n, avg, df_all)
        return n, avg, df_all

    # -- retrieval -----------------------------------------------------------

    def search(self, query: str, k: int = 8) -> list[tuple[float, Section]]:
        """BM25 over every section (stopwords dropped), plus a verbatim-phrase
        bonus and the per-document prior; ``[]`` for an empty query."""
        cleaned = clean_query(query)
        raw = tokens(cleaned)
        q = [t for t in raw if t not in _STOP] or raw
        if not q:
            return []
        app_ids = matched_apps(cleaned)
        matched_app_headings: set[str] = set()
        if app_ids:
            try:
                from ..connectors.catalog import get_connector

                for cid in app_ids:
                    conn = get_connector(cid)
                    if conn is None:
                        continue
                    matched_app_headings.add(f"{APP_PLACE_HEAD}: {conn.name}")
                    primary_name = conn.name.split(" (", 1)[0]
                    for extra in tokens(f"{conn.id} {primary_name}"):
                        if extra not in _STOP and extra not in q:
                            q.append(extra)
            except Exception:  # noqa: BLE001
                pass
        secs = self.sections()
        n = len(secs)
        if n == 0:
            return []
        n, avg, df_all = self._corpus_stats(secs)
        phrases = [f"{a} {b}" for a, b in zip(q, q[1:]) if a != b]
        k1, b = 1.2, 0.75
        defining = is_definition_question(cleaned)
        asks_where = is_where_question(cleaned)
        asks_app_connect = is_app_connect_question(cleaned)
        scored: list[tuple[float, Section]] = []
        for s in secs:
            score = 0.0
            for term in q:
                f = s.tf.get(term)
                if not f:
                    continue
                dft = df_all.get(term, 0)
                idf = math.log(1.0 + (n - dft + 0.5) / (dft + 0.5))
                score += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * s.length / avg))
            if score <= 0.0:
                continue
            if phrases:
                flat = s.flat or " ".join(tokens(s.heading) + tokens(s.text))
                score += _PHRASE_BONUS * sum(1 for p in phrases if p in flat)
            score *= _DOC_PRIOR.get(s.doc, 1.0) * s.prior
            if defining and s.doc == "vocabulary":
                score *= _DEFINITION_BONUS
            if asks_where and s.live and s.heading.startswith(SETTINGS_PLACE_HEAD):
                score *= _WHERE_BONUS
            if matched_app_headings and s.live and s.heading in matched_app_headings:
                score *= _APP_CONNECT_BONUS if asks_app_connect else _APP_NAMED_BONUS
            scored.append((score, s))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:k]

    def overview(self) -> list[Section]:
        """What to show with no question: the Handbook's opening + the live
        version section."""
        out = [s for s in self.docs if s.doc == "handbook"][:2]
        out += [s for s in self.live() if s.heading.startswith("Version")]
        return out

    def ground(self, query: str, *, char_budget: int = DEFAULT_GROUND_CHARS, k: int = 8) -> str:
        """The block a Guide turn injects: retrieved sections, each labelled
        with its origin, under a header that states what it is and how to
        treat gaps. Never raises; ``""`` only when there is nothing at all."""
        try:
            hits = [s for _, s in self.search(query, k=k)] or self.overview()
        except Exception:  # noqa: BLE001
            log.exception("guide retrieval failed")
            hits = []
        header = [
            "# Iron Jarvis reference",
            "(Retrieved for this question from the app's own docs and live "
            "catalogs. Answer from it. When it does not cover the question, say "
            "so and point to where the answer lives — do not invent a page, "
            "setting, route, hotkey, or behaviour.)",
        ]
        if self.missing:
            names = ", ".join(m["file"] for m in self.missing)
            header.append(
                f"(Note: {len(self.missing)} reference file(s) are missing from this "
                f"install — {names} — so their topics may be absent below.)"
            )
        body = "\n".join(header)
        used = len(body)
        for s in hits:
            block = f"\n\n## [{s.label}]\n{s.text}"
            if used + len(block) > char_budget:
                remaining = char_budget - used
                if remaining > 400:
                    body += block[:remaining].rstrip() + "\n…(truncated)"
                break
            body += block
            used += len(block)
        return body if hits else (body + "\n\n(No reference material is available on this install.)")

    def base_knowledge(self, *, char_budget: int = 6000) -> str:
        """What the Guide AGENT starts every session knowing (v1.224.0): the
        Handbook's opening (what the app is, the three processes, hotkeys,
        where state lives) and its surfaces tour, the live version/install
        facts, and the list of live catalogs its tools can search. Everything
        else it looks up with guide_search / app_search — this block is the
        map, not the territory."""
        parts: list[Section] = [s for s in self.docs if s.doc == "handbook"][:4]
        live = self.live()
        parts += [s for s in live if s.heading.startswith("Version")]
        lines = [
            "# Iron Jarvis reference (base knowledge)",
            "(From the app's own Handbook and this install's live facts. For "
            "anything beyond it, call guide_search / guide_read; for the user's "
            "own things call app_search / app_status. Do not invent what is not "
            "here or in a tool result.)",
        ]
        if self.missing:
            names = ", ".join(m["file"] for m in self.missing)
            lines.append(f"(Note: reference file(s) missing from this install: {names}.)")
        body = "\n".join(lines)
        used = len(body)
        for s in parts:
            block = f"\n\n## [{s.label}]\n{s.text}"
            if used + len(block) > char_budget:
                break
            body += block
            used += len(block)
        # v1.490.5: one line for the per-setting pages, never ~170 headings.
        heads = [
            s.heading
            for s in live
            if not s.heading.startswith((SETTINGS_PLACE_HEAD, APP_PLACE_HEAD))
        ]
        if any(s.heading.startswith(SETTINGS_PLACE_HEAD) for s in live):
            heads.append(f"{SETTINGS_PLACE_HEAD} (one page per setting: its place on the Settings page)")
        if any(s.heading.startswith(APP_PLACE_HEAD) for s in live):
            heads.append(
                f"{APP_PLACE_HEAD} (one page per connectable app: where to set it up in Settings › Connections)"
            )
        if heads:
            body += "\n\nLive catalogs guide_search can reach: " + "; ".join(heads)
        return body

    # -- status --------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        live = self.live()
        return {
            "persona": GUIDE_PERSONA,
            "docs": self.loaded,
            "missing": self.missing,
            "doc_sections": len(self.docs),
            "live_sections": len(live),
            "live_headings": [s.heading for s in live],
            "frozen": bool(getattr(sys, "frozen", False)),
            "docs_root": str(docs_root() or repo_root()),
        }


def index_for(platform, app=None) -> GuideIndex:
    """The one index per platform, built on first use and cached on it. ``app``
    (the FastAPI app) is remembered the first time it is offered so the route
    catalog can be generated later — by then every route is registered."""
    idx = getattr(platform, "_guide_index", None)
    if idx is None:
        idx = GuideIndex(platform, app)
        try:
            setattr(platform, "_guide_index", idx)
        except Exception:  # noqa: BLE001 — a frozen/slotted platform just rebuilds
            pass
    elif app is not None and idx.app is None:
        idx.app = app
    return idx


def ground(platform, query: str, *, app=None, char_budget: int = DEFAULT_GROUND_CHARS) -> str:
    return index_for(platform, app).ground(query, char_budget=char_budget)


def base_knowledge(platform, *, app=None, char_budget: int = 6000) -> str:
    return index_for(platform, app).base_knowledge(char_budget=char_budget)
