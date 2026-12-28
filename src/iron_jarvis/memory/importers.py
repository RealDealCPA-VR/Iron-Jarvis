"""Other-model memory import (v1.123.0).

Every major assistant keeps memories about its user, and none of them expose
an API for it — so this module powers the two honest intake lanes:

  paste   the user asks their model "list everything you remember about me"
          and pastes the reply. :data:`EXPORT_PROMPT` (v1.129.0) is the
          predefined ask — a categorized, dated export (Instructions /
          Identity / Career / Projects / Preferences, ``[YYYY-MM-DD] -``
          lines in a code block) that :func:`parse_categorized_dump` reads
          back with category + date intact. Free-form replies still land in
          :func:`parse_memory_dump`, which handles the list shapes
          assistants actually produce. Both are DETERMINISTIC — no model
          call, works offline. Prose that isn't a list returns [] and the
          route falls back to distillation.
  export  the provider's official data export (ChatGPT export zip, Google
          Takeout, Claude export). :func:`extract_export_text` pulls the
          user-side text out of the known shapes; a one-shot model then
          distills durable facts (the route owns that call — identity facts
          must never be fabricated, so offline refuses instead of guessing).
"""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from pathlib import Path

#: Bounds: a pasted dump or distilled list can't flood the store in one click.
MAX_FACTS = 200
MAX_FACT_CHARS = 500
#: Distillation input budget (mirrors the /remember clip).
MAX_EXPORT_INPUT = 24_000
#: C10-A12 (P2): Hard bounds for provider data-export files and ZIP archives.
MAX_NONZIP_BYTES = 50 * 1024 * 1024
MAX_ZIP_TOTAL_ENTRIES = 5_000
MAX_ZIP_MEMBERS = 500
MAX_ZIP_MEMBER_BYTES = 200 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 250 * 1024 * 1024
MAX_ZIP_RATIO = 100.0
MAX_ZIP_RATIO_MIN_BYTES = 10 * 1024 * 1024
_ZIP_STREAM_CHUNK = 65_536

_BULLET_RX = re.compile(
    r"""^\s*(?:
        [-*•▪–—◦‣∙·]\s+        # bullet glyphs (incl. nested-list glyphs)
      | \d{1,3}[.)]\s+          # 1.  2)  numbered
      | \[\s?[xX ]?\]\s+        # [ ] / [x] checklists
    )(?P<body>.+)$""",
    re.VERBOSE,
)
_BOLD_RX = re.compile(r"\*\*(.+?)\*\*")
# A SECTION header is a short label ("Work:", "## Preferences:") — a full
# sentence ending in a colon ("Here's everything I remember about you:") is
# preamble, not a section, so the label is capped at 3 words and screened for
# sentence-words ("What I remember:" is preamble, not a section).
_HEADER_RX = re.compile(r"^\s*(?:#{1,6}\s+)?(?:[^.:\s]+\s?){1,3}:\s*$")
_NOT_A_SECTION = {"i", "you", "we", "me", "my", "your", "about", "remember", "know", "what", "here", "heres"}


def _clean(fact: str) -> str:
    fact = _BOLD_RX.sub(r"\1", fact).strip()
    fact = re.sub(r"\s+", " ", fact)
    return fact[:MAX_FACT_CHARS]


# --------------------------------------------------------------------------- #
# the predefined export prompt + its structured read-back (v1.129.0)
# --------------------------------------------------------------------------- #

#: Canonical category order — the prompt asks for it, the preview groups by it.
CATEGORIES = ("Instructions", "Identity", "Career", "Projects", "Preferences")

#: The prompt the user pastes into ChatGPT/Claude/Gemini/Grok. Served by
#: GET /memory/import/prompt so the dashboard and the parser can never drift.
EXPORT_PROMPT = """\
Export all of my stored memories and any context you've learned about me from \
past conversations. Preserve my words verbatim where possible, especially for \
instructions and preferences.

## Categories (output in this order):

1. **Instructions**: Rules I've explicitly asked you to follow going forward — \
tone, format, style, "always do X", "never do Y", and corrections to your \
behavior. Only include rules from stored memories, not from conversations.

2. **Identity**: Name, age, location, education, family, relationships, \
languages, and personal interests.

3. **Career**: Current and past roles, companies, and general skill areas.

4. **Projects**: Projects I meaningfully built or committed to. Ideally ONE \
entry per project. Include what it does, current status, and any key \
decisions. Use the project name or a short descriptor as the first words of \
the entry.

5. **Preferences**: Opinions, tastes, and working-style preferences that \
apply broadly.

## Format:

Use section headers for each category. Within each category, list one entry \
per line, sorted by oldest date first. Format each line as:

[YYYY-MM-DD] - Entry content here.

If no date is known, use [unknown] instead.

## Output:
- Wrap the entire export in a single code block for easy copying.
- After the code block, state whether this is the complete set or if more \
remain."""

# "[2025-03-14] - entry" / "[unknown]: entry", optionally behind a bullet.
_DATED_RX = re.compile(
    r"""^\s*(?:[-*•]\s+)?\[\s*(?P<date>\d{4}-\d{2}-\d{2}|unknown)\s*\]
        \s*(?:[-–—:]\s*)?(?P<body>.+)$""",
    re.IGNORECASE | re.VERBOSE,
)
# "## Instructions", "**Identity**", "3. Career:" — a known category header.
_CATEGORY_RX = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\d{1,2}[.)]\s*)?\**\s*"
    r"(?P<label>" + "|".join(CATEGORIES) + r")\s*\**\s*:?\s*$",
    re.IGNORECASE,
)
_CANON_CATEGORY = {c.lower(): c for c in CATEGORIES}


def parse_categorized_dump(text: str) -> list[dict[str, str]]:
    """Read back a reply to :data:`EXPORT_PROMPT` with structure intact.

    Returns ``[{"text", "category", "date"}, ...]`` ("" when unknown) — or
    [] when the text doesn't carry the structured shape (fewer than two
    ``[date] -`` lines), so callers fall back to :func:`parse_memory_dump`.
    Deterministic and lenient: code fences and the after-the-block
    completeness sentence are ignored, headers may wear ##/**/numbering,
    and an undated bullet under a known category still counts.
    """
    entries: list[dict[str, str]] = []
    dated = 0
    category = ""
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("```"):
            continue
        m = _CATEGORY_RX.match(raw)
        if m:
            category = _CANON_CATEGORY[m.group("label").lower()]
            continue
        m = _DATED_RX.match(raw)
        if m:
            body = _clean(m.group("body"))
            if len(body) >= 4:
                date = m.group("date").lower()
                entries.append({
                    "text": body,
                    "category": category,
                    "date": "" if date == "unknown" else date,
                })
                dated += 1
            continue
        if category:
            # Inside a category: a plain bullet keeps the entry (models drop
            # dates); an indented line continues the previous entry.
            b = _BULLET_RX.match(raw)
            if b:
                body = _clean(b.group("body"))
                if len(body) >= 4:
                    entries.append({"text": body, "category": category, "date": ""})
                continue
            if entries and raw.startswith((" ", "\t")):
                entries[-1]["text"] = _clean(entries[-1]["text"] + " " + raw.strip())
                continue
        # Preamble / the completeness sentence — ignored, and it ends any
        # open category so trailing prose can't be stamped under one.
        category = ""
    if dated < 2:
        return []
    return entries[:MAX_FACTS]


def parse_memory_dump(text: str) -> list[str]:
    """Parse a pasted "what you remember about me" reply into fact strings.

    Handles bullets, numbered lists, checklists, and indented continuation
    lines; section headers ("Work:") become a prefix for the facts under
    them. Returns [] when the text doesn't LOOK like a list — the caller
    then routes long prose to model distillation instead of guessing here.
    """
    lines = (text or "").splitlines()
    facts: list[str] = []
    section = ""
    for raw in lines:
        if not raw.strip():
            continue
        m = _BULLET_RX.match(raw)
        if m:
            body = _clean(m.group("body"))
            if len(body) >= 8:
                facts.append(f"{section}{body}" if section else body)
            continue
        if _HEADER_RX.match(raw):
            label = _clean(raw).rstrip(":").lstrip("# ").strip()
            words = {w.strip(".,'’").lower() for w in label.split()}
            if words & _NOT_A_SECTION:
                # "What I remember:" — preamble wearing a colon, not a section.
                section = ""
                continue
            # "Work:" / "## Preferences:" — carries onto following bullets.
            section = f"{label}: " if label else ""
            continue
        if facts and (raw.startswith((" ", "\t"))):
            # Indented continuation of the previous bullet.
            facts[-1] = _clean(facts[-1] + " " + raw.strip())
            continue
        # A non-bullet, non-header, non-continuation line: preamble/prose
        # ("Here's everything I remember:") — ignore it AND reset the section,
        # or a "Work:" header would keep stamping facts under later blocks.
        section = ""
    return facts[:MAX_FACTS]


# --------------------------------------------------------------------------- #
# export extraction — provider shapes, best-effort and honest
# --------------------------------------------------------------------------- #


def _chatgpt_conversations(data: list) -> str:
    """ChatGPT export ``conversations.json``: [{title, mapping: {id: {message:
    {author: {role}, content: {parts: [...]}}}}}]. Facts about the USER live
    overwhelmingly in user turns, so those get the budget."""
    chunks: list[str] = []
    total = 0
    for conv in data:
        if total >= MAX_EXPORT_INPUT:
            break
        if not isinstance(conv, dict):
            continue
        title = str(conv.get("title") or "").strip()
        user_texts: list[str] = []
        mapping = conv.get("mapping")
        if not isinstance(mapping, dict):
            continue
        for node in mapping.values():
            if not isinstance(node, dict):
                continue
            msg = node.get("message")
            if not isinstance(msg, dict):
                continue
            author = msg.get("author")
            role = (str(author.get("role") or "") if isinstance(author, dict) else "").lower()
            if role != "user":
                continue
            content = msg.get("content")
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(parts, list):
                continue
            for p in parts:
                if isinstance(p, str) and p.strip():
                    user_texts.append(p.strip()[:800])
        if not user_texts:
            continue
        block = f"## {title}\n" + "\n".join(user_texts[:6])
        chunks.append(block)
        total += len(block)
    return "\n\n".join(chunks)[:MAX_EXPORT_INPUT]


def _claude_conversations(data: list) -> str:
    """Claude export ``conversations.json``: [{name, chat_messages:
    [{sender, text}]}]."""
    chunks: list[str] = []
    total = 0
    for conv in data:
        if total >= MAX_EXPORT_INPUT:
            break
        if not isinstance(conv, dict):
            continue
        name = str(conv.get("name") or "").strip()
        raw_msgs = conv.get("chat_messages")
        if not isinstance(raw_msgs, list):
            continue
        texts = [
            str(m.get("text") or "").strip()[:800]
            for m in raw_msgs
            if isinstance(m, dict)
            and str(m.get("sender") or "").lower() in ("human", "user")
            and str(m.get("text") or "").strip()
        ]
        if not texts:
            continue
        block = f"## {name}\n" + "\n".join(texts[:6])
        chunks.append(block)
        total += len(block)
    return "\n\n".join(chunks)[:MAX_EXPORT_INPUT]


def _takeout_activity(data: list) -> str:
    """Google Takeout (Gemini) ``MyActivity.json``: [{title: "Prompted …",
    …}] — the prompts are the user-side text."""
    prompts: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        if title.lower().startswith("prompted"):
            prompts.append(title[len("Prompted") :].strip(" :")[:800])
    return "\n".join(prompts)[:MAX_EXPORT_INPUT]


def _classify_and_extract(name: str, payload: bytes) -> str | None:
    """Extract user-side text from one file inside an export, or None."""
    low = name.lower()
    if low.endswith(".json"):
        try:
            data = json.loads(payload.decode("utf-8", errors="replace"))
        except (ValueError, UnicodeDecodeError):
            return None
        if isinstance(data, list) and data:
            first = data[0] if isinstance(data[0], dict) else {}
            if "mapping" in first:
                return _chatgpt_conversations(data)
            if "chat_messages" in first:
                return _claude_conversations(data)
            if "title" in first and "conversations" not in low:
                if any(
                    str(d.get("title", "")).lower().startswith("prompted")
                    for d in data[:20]
                    if isinstance(d, dict)
                ):
                    return _takeout_activity(data)
        return None
    if low.endswith((".txt", ".md")):
        return payload.decode("utf-8", errors="replace")[:MAX_EXPORT_INPUT]
    return None


class _MemberTooBig(Exception):
    """Single ZIP member exceeded ``MAX_ZIP_MEMBER_BYTES`` while streaming."""


def _read_zip_member_bounded(
    z: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    member_cap: int,
    total_box: list[int],
    archive_size: int,
    total_cap: int | None = None,
) -> bytes:
    """Stream-read a ZIP member with per-member, cumulative, and ratio caps
    (never trusting untrusted ZIP header ``file_size`` / ``compress_size``).

    ``total_box[0]`` is incremented on every streamed chunk BEFORE raising
    ``_MemberTooBig`` or hitting CRC/stream errors so aborted/corrupt members
    cannot evade the archive-wide decompression budget (C10-A12).
    """
    cap_total = MAX_ZIP_TOTAL_BYTES if total_cap is None else int(total_cap)
    chunks: list[bytes] = []
    read_so_far = 0
    comp = info.compress_size if info.compress_size > 0 else archive_size
    effective_comp = max(1, min(comp, archive_size) if archive_size > 0 else comp)
    with z.open(info, "r") as fh:
        while True:
            chunk = fh.read(_ZIP_STREAM_CHUNK)
            if not chunk:
                break
            n = len(chunk)
            read_so_far += n
            total_box[0] += n
            if total_box[0] > cap_total:
                raise ValueError(
                    f"zip export exceeds maximum total uncompressed size ({cap_total // (1024 * 1024)} MB)"
                )
            if (
                total_box[0] > MAX_ZIP_RATIO_MIN_BYTES
                and (total_box[0] / max(archive_size, 1)) > MAX_ZIP_RATIO
            ):
                raise ValueError("zip export exceeds safe decompression ratio")
            if read_so_far > member_cap:
                raise _MemberTooBig()
            if read_so_far > MAX_ZIP_RATIO_MIN_BYTES and (read_so_far / effective_comp) > MAX_ZIP_RATIO:
                raise ValueError("zip export exceeds safe decompression ratio")
            chunks.append(chunk)
    return b"".join(chunks)


def extract_export_text(path: str | Path) -> tuple[str, str]:
    """Pull user-side text out of a provider export file.

    Returns ``(text, detected)`` where detected names what was recognized
    ("chatgpt", "claude", "gemini", "text") — or raises ValueError with an
    honest message when nothing in the file is recognizable.
    """
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"no such file: {p}")
    archive_size = p.stat().st_size
    skipped_big = False
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            all_infos = z.infolist()
            if len(all_infos) > MAX_ZIP_TOTAL_ENTRIES:
                raise ValueError(
                    f"zip export contains too many entries ({len(all_infos)}; max {MAX_ZIP_TOTAL_ENTRIES})"
                )
            infos = [
                i for i in all_infos
                if i.filename.lower().endswith((".json", ".txt", ".md"))
            ]
            if len(infos) > MAX_ZIP_MEMBERS:
                raise ValueError(
                    f"zip export contains too many text/JSON files ({len(infos)}; max {MAX_ZIP_MEMBERS})"
                )
            # Prefer the known transcript files over stray text — and read
            # members LAZILY, one at a time, with strict streaming & cumulative
            # decompression bounds (C10-A12).
            infos.sort(
                key=lambda i: (
                    0 if "conversations.json" in i.filename.lower() else
                    1 if "myactivity" in i.filename.lower() else 2
                )
            )
            total_box = [0]
            for info in infos:
                if info.file_size > MAX_ZIP_MEMBER_BYTES:
                    skipped_big = True
                    continue
                if total_box[0] >= MAX_ZIP_TOTAL_BYTES:
                    raise ValueError(
                        f"zip export exceeds maximum total uncompressed size ({MAX_ZIP_TOTAL_BYTES // (1024 * 1024)} MB)"
                    )
                try:
                    payload = _read_zip_member_bounded(
                        z,
                        info,
                        member_cap=MAX_ZIP_MEMBER_BYTES,
                        total_box=total_box,
                        archive_size=archive_size,
                        total_cap=MAX_ZIP_TOTAL_BYTES,
                    )
                except _MemberTooBig:
                    skipped_big = True
                    continue
                except ValueError:
                    raise
                except (zipfile.BadZipFile, OSError, EOFError, zlib.error, RuntimeError):
                    continue
                got = _try_member(info.filename, payload)
                if got is not None:
                    return got
    else:
        if archive_size > MAX_NONZIP_BYTES:
            raise ValueError(
                f"export file is too large ({archive_size // (1024 * 1024)} MB; "
                f"max {MAX_NONZIP_BYTES // (1024 * 1024)} MB)"
            )
        with p.open("rb") as fh:
            raw = fh.read(MAX_NONZIP_BYTES + 1)
        if len(raw) > MAX_NONZIP_BYTES:
            raise ValueError(
                f"export file is too large (max {MAX_NONZIP_BYTES // (1024 * 1024)} MB)"
            )
        got = _try_member(p.name, raw)
        if got is not None:
            return got
    raise ValueError(
        "couldn't find conversations in this file — expected a ChatGPT/Claude "
        "data-export zip (conversations.json), a Google Takeout, or a plain "
        "text/markdown file"
        + (
            "; files inside over 200 MB were skipped"
            if skipped_big
            else ". If this is a data export, the download may be incomplete "
            "or corrupted"
        )
    )


def _try_member(name: str, payload: bytes) -> tuple[str, str] | None:
    text = _classify_and_extract(name, payload)
    if not (text and text.strip()):
        return None
    low = name.lower()
    detected = (
        "gemini" if "myactivity" in low
        else "chatgpt" if _looks_chatgpt(payload)
        else "claude" if _looks_claude(payload)
        else "text"
    )
    return text, detected


def _looks_chatgpt(payload: bytes) -> bool:
    head = payload[:4000].decode("utf-8", errors="replace")
    return '"mapping"' in head


def _looks_claude(payload: bytes) -> bool:
    head = payload[:4000].decode("utf-8", errors="replace")
    return '"chat_messages"' in head


#: The one-shot system prompt the route uses over extracted export text.
DISTILL_SYSTEM = (
    "You extract what an AI assistant would durably REMEMBER about its user "
    "from their conversation history. Output ONLY a plain list, one memory "
    "per line, each starting with '- ': identity (role, location, family), "
    "stable preferences, ongoing projects, constraints, tools they use, and "
    "important people — written as durable facts ('User is …', 'User "
    "prefers …'). NEVER invent or embellish: every fact must be directly "
    "supported by the text. Skip one-off requests and transient details. "
    "At most 60 lines."
)
