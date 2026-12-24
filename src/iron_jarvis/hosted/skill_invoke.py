"""Mid-sentence & cross-tool ``/skill`` execution for Build › Code (v1.801.0).

Only Codex expands ``$skill`` mid-sentence natively, and no external coding
tool knows about Iron Jarvis's own user/builtin skills or another coding tool's
skill folders. When a user writes a mid-sentence ``/skill`` (or ``$skill`` on a
non-Codex tool, or a cross-tool / Iron Jarvis skill at any position), this
module resolves each matching skill and appends its full
:func:`iron_jarvis.skills.native.invocation_text` (including
``Base directory for this skill:`` and promptguard scanning for non-user /
non-builtin skills) to the text handed to the coding tool — while the recorded
``user`` transcript event keeps the user's exact typed text clean.

Design invariants:

* **Code-span safe.** Fenced code blocks (```` ``` ```` / ``~~~``) and inline
  code spans (`` `...` ``) are masked in-place before scanning, so examples or
  snippets never fire a skill.
* **No URL or path false positives.** Tokens must sit at start-of-string or
  after whitespace and cannot be followed immediately by ``/`` or ``\\``.
* **No double injection.** Tokens the target coding tool already expands
  natively at that exact position (a leading native ``/skill`` for Claude Code,
  Pi ``/skill:<name>``, or Antigravity, or a Codex-native ``$skill`` anywhere
  when running Codex) are left untouched for the coding tool itself.
* **Honors every skill gate.** Respects ``user_invocable``,
  ``skills.client_only.may_offer``, and ``skills.framework.guarded_instructions``
  (promptguard).
* **Bounded & off-loop.** Caps invocations at :data:`MAX_INVOKED_SKILLS` per
  message; callers run :func:`with_skills` via ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from ..skills import client_only as _client_only
from ..skills import native as _native
from ..skills.loader import Skill

log = logging.getLogger(__name__)

#: Maximum number of distinct skills expanded into a single Build › Code turn.
MAX_INVOKED_SKILLS = 3
#: Per-skill character cap passed to ``skills.native.invocation_text``.
PER_SKILL_CHARS = 30_000

#: Matches ``/name`` or ``$name`` at start-of-string or after whitespace, never
#: backtracking into a path segment or followed by ``/`` or ``\`` (blocks file
#: paths like ``/usr/bin/env`` and URLs like ``https://host/path``).
_TOKEN_RX = re.compile(r"(?:^|(?<=\s))([/$])([A-Za-z0-9_.:-]+)(?=$|[^A-Za-z0-9_.:/\\-])")
#: Matches a fenced code block opener at line start (up to 3 leading spaces).
_FENCE_OPEN_RX = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")


@dataclass(frozen=True)
class SkillToken:
    """One candidate ``/name`` or ``$name`` token located in user text."""

    prefix: str
    raw_name: str
    start: int
    end: int
    at_start: bool


def mask_code_spans(text: str) -> str:
    """Return a same-length copy of *text* with fenced code blocks and inline
    code spans replaced by ``'X'`` (newlines inside fenced blocks preserved),
    preserving every character offset and whitespace boundary outside code."""
    if not text or ("`" not in text and "~" not in text):
        return text
    chars = list(text)
    n = len(chars)
    i = 0
    at_line_start = True
    while i < n:
        ch = chars[i]
        if at_line_start:
            line_end = text.find("\n", i)
            if line_end == -1:
                line_end = n
            line = text[i:line_end]
            m = _FENCE_OPEN_RX.match(line)
            if m:
                fence = m.group(1)
                fence_char = fence[0]
                fence_len = len(fence)
                # Mask opening fence line and all lines through closing fence (or EOF).
                j = i
                cur = line_end + 1 if line_end < n else n
                # Mask opening line
                for k in range(j, line_end):
                    chars[k] = "X"
                while cur < n:
                    nxt_end = text.find("\n", cur)
                    if nxt_end == -1:
                        nxt_end = n
                    body_line = text[cur:nxt_end]
                    for k in range(cur, nxt_end):
                        chars[k] = "X"
                    stripped = body_line.strip()
                    is_close = (
                        len(stripped) >= fence_len
                        and all(c == fence_char for c in stripped)
                        and len(body_line) - len(body_line.lstrip(" ")) <= 3
                    )
                    cur = nxt_end + 1 if nxt_end < n else n
                    if is_close:
                        break
                i = cur
                at_line_start = True
                continue
        if ch == "`":
            run = 1
            while i + run < n and chars[i + run] == "`":
                run += 1
            delim = "`" * run
            close = text.find(delim, i + run)
            if close != -1:
                # Ensure closing run is exact length (CommonMark rule).
                end_pos = close + run
                while close != -1 and (
                    (close > 0 and text[close - 1] == "`")
                    or (end_pos < n and text[end_pos] == "`")
                ):
                    close = text.find(delim, end_pos)
                    end_pos = close + run if close != -1 else -1
                if close != -1:
                    for k in range(i, end_pos):
                        if chars[k] != "\n":
                            chars[k] = "X"
                    i = end_pos
                    at_line_start = False
                    continue
            i += run
            at_line_start = False
            continue
        at_line_start = ch == "\n"
        i += 1
    return "".join(chars)


def extract_invocations(text: str) -> list[SkillToken]:
    """Locate candidate ``/name`` and ``$name`` tokens outside code spans."""
    raw = str(text or "")
    if not raw or ("/" not in raw and "$" not in raw):
        return []
    masked = mask_code_spans(raw)
    out: list[SkillToken] = []
    for m in _TOKEN_RX.finditer(masked):
        start = m.start()
        prefix = m.group(1)
        name = m.group(2)
        at_start = start == 0 or raw[:start].strip() == ""
        out.append(
            SkillToken(
                prefix=prefix,
                raw_name=name,
                start=start,
                end=m.end(),
                at_start=at_start,
            )
        )
    return out


def _dir_has_parts(path: Any, pair: tuple[str, str]) -> bool:
    """True when *path* contains the consecutive path components ``pair``."""
    if path is None or not str(path).strip():
        return False
    try:
        parts = [p.lower() for p in Path(path).parts]
    except (TypeError, ValueError):
        return False
    a, b = pair[0].lower(), pair[1].lower()
    for idx in range(len(parts) - 1):
        if parts[idx] == a and parts[idx + 1] == b:
            return True
    return False


def is_codex_native_skill(skill: Skill) -> bool:
    """True when Codex discovers *skill* natively (and expands ``$<name>``)."""
    source = str(getattr(skill, "source", "") or "").strip().lower()
    if source in ("codex", "agents"):
        return True
    if source == _native.SOURCE_PROJECT:
        skill_dir = getattr(skill, "dir", None)
        return _dir_has_parts(skill_dir, (".agents", "skills")) or _dir_has_parts(
            skill_dir, (".codex", "skills")
        )
    return False


def _native_command_set(native_commands: Iterable[Any]) -> set[str]:
    names: set[str] = set()
    for item in native_commands or ():
        if isinstance(item, dict):
            val = str(item.get("name") or "").strip().lstrip("/$").lower()
        else:
            val = str(item or "").strip().lstrip("/$").lower()
        if val:
            names.add(val)
    return names


def is_natively_expanded(
    harness: str,
    skill: Skill,
    token: SkillToken,
    native_command_names: set[str],
) -> bool:
    """True when *harness* already expands *token* natively at its exact
    position, so Iron Jarvis should NOT inject the skill body again."""
    # Trailing sentence punctuation (e.g. "/claude-own. fix bug") prevents the
    # coding tool from matching the command name natively, so expand it here.
    if token.raw_name != token.raw_name.rstrip(".:"):
        return False
    tool = str(harness or "").strip().lower()
    source = str(getattr(skill, "source", "") or "").strip().lower()
    skill_dir = getattr(skill, "dir", None)
    raw_lower = token.raw_name.lower()
    name_lower = str(getattr(skill, "name", "") or "").strip().lower()

    if tool == "codex":
        # Codex natively expands $skill at any position when it knows the skill.
        if token.prefix != "$":
            return False
        return (
            is_codex_native_skill(skill)
            or name_lower in native_command_names
            or raw_lower in native_command_names
        )

    # All other coding tools expand only leading /commands at start of message.
    if not token.at_start or token.prefix != "/":
        return False

    if tool == "claude-code":
        return (
            source == "claude"
            or (source == _native.SOURCE_PROJECT and _dir_has_parts(skill_dir, (".claude", "skills")))
            or raw_lower in native_command_names
            or name_lower in native_command_names
        )

    if tool == "pi":
        # Pi expands leading /skill:<name> natively for its own roots.
        if not raw_lower.startswith("skill:"):
            return False
        return (
            source in ("pi", "agents")
            or (
                source == _native.SOURCE_PROJECT
                and (
                    _dir_has_parts(skill_dir, (".pi", "skills"))
                    or _dir_has_parts(skill_dir, (".agents", "skills"))
                )
            )
            or raw_lower in native_command_names
        )

    if tool == "antigravity":
        return (
            source == "antigravity"
            or (source == _native.SOURCE_PROJECT and _dir_has_parts(skill_dir, (".agents", "skills")))
            or raw_lower in native_command_names
            or name_lower in native_command_names
        )

    # OpenCode and Grok: skip only if their live ACP command list explicitly advertises it.
    return raw_lower in native_command_names


def _resolve_skill(registry: Any, raw_name: str, folder: str) -> Skill | None:
    """Find a skill for *raw_name* (with trailing sentence punctuation fallback)."""
    found = _native.find(registry, raw_name, folder)
    if found is not None:
        return found
    trimmed = raw_name.rstrip(".:")
    if trimmed and trimmed != raw_name:
        return _native.find(registry, trimmed, folder)
    return None


def find_invoked_skills(
    text: str,
    *,
    harness: str,
    folder: str = "",
    registry: Any = None,
    native_commands: Iterable[Any] = (),
    max_skills: int = MAX_INVOKED_SKILLS,
) -> list[tuple[Skill, SkillToken]]:
    """Return ``[(skill, token)]`` for every skill referenced in *text* that
    needs Iron Jarvis expansion for *harness*, deduplicated and capped."""
    stripped = str(text or "").strip()
    if not stripped or stripped.lower() == "/compact":
        return []
    tokens = extract_invocations(text)
    if not tokens:
        return []
    native_names = _native_command_set(native_commands)
    out: list[tuple[Skill, SkillToken]] = []
    seen: set[str] = set()
    limit = max(0, int(max_skills))
    for tok in tokens:
        if len(out) >= limit:
            break
        skill = _resolve_skill(registry, tok.raw_name, folder)
        if skill is None:
            continue
        if not getattr(skill, "user_invocable", True):
            continue
        if not _client_only.may_offer(skill):
            continue
        key = str(skill.name or "").strip().lower()
        if not key or key in seen:
            continue
        if is_natively_expanded(harness, skill, tok, native_names):
            seen.add(key)
            continue
        seen.add(key)
        out.append((skill, tok))
    return out


def with_skills(
    sent_text: str,
    *,
    raw_text: str | None = None,
    harness: str,
    folder: str = "",
    registry: Any = None,
    native_commands: Iterable[Any] = (),
    event_bus: Any = None,
    session_id: str | None = None,
    max_skills: int = MAX_INVOKED_SKILLS,
) -> str:
    """BLOCKING (skill file lookup + promptguard scan): expand mid-sentence and
    cross-tool ``/skill`` tokens found in *raw_text* (defaults to *sent_text*)
    and append their instruction blocks to *sent_text*.

    Never raises: a lookup error logs a warning and returns *sent_text*
    unchanged so the user's message still goes through.
    """
    source_text = sent_text if raw_text is None else raw_text
    try:
        hits = find_invoked_skills(
            source_text,
            harness=harness,
            folder=folder,
            registry=registry,
            native_commands=native_commands,
            max_skills=max_skills,
        )
        if not hits:
            return sent_text
        blocks: list[str] = []
        for skill, tok in hits:
            args = source_text[tok.end :].strip() if tok.at_start else ""
            body = _native.invocation_text(
                skill,
                args=args,
                event_bus=event_bus,
                session_id=session_id,
                cap=PER_SKILL_CHARS,
            )
            blocks.append(
                f"[Skill instructions for /{skill.name}]\n{body}\n[/Skill instructions for /{skill.name}]"
            )
        if not blocks:
            return sent_text
        return f"{sent_text}\n\n" + "\n\n".join(blocks)
    except Exception:  # noqa: BLE001 — never block sending a user message
        log.warning("could not expand invoked skills for Build › Code message", exc_info=True)
        return sent_text


__all__ = [
    "MAX_INVOKED_SKILLS",
    "PER_SKILL_CHARS",
    "SkillToken",
    "extract_invocations",
    "find_invoked_skills",
    "is_codex_native_skill",
    "is_natively_expanded",
    "mask_code_spans",
    "with_skills",
]
