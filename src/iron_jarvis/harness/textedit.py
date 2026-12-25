"""The exact-edit engine every text editor in the harness shares (v1.364.0).

``edit_file`` used to replace the FIRST occurrence of ``old``: an ambiguous
edit landed silently in the wrong place and reported success. Claude Code's
``Edit`` refuses instead — the text must occur exactly once, or the caller
asks for every occurrence with ``replace_all`` — and so does this engine, for
``edit_file``, ``multi_edit`` and ``apply_patch`` alike.

Three things the old ``read_text`` / ``write_text`` pair got wrong are fixed
here once, for every caller:

* LINE ENDINGS ARE KEPT. ``write_text`` on Windows turns every ``\\n`` into
  ``\\r\\n``, so editing one line of an LF file rewrote every line of it. The
  file is read as bytes, matched with LF newlines (a model sends ``\\n``), and
  written back in the file's own style.
* A BOM IS KEPT, and never sits in front of the first line where a model's
  ``old`` text cannot match it.
* A FILE THAT IS NOT TEXT is refused in one sentence (it used to surface as a
  ``UnicodeDecodeError`` traceback).

Pure functions plus one blocking reader (:func:`load_text`): callers run the
reader and the write in a worker thread.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

#: A file bigger than this is not edited in memory (a log, a dump) — the
#: caller names the size instead of freezing on it.
MAX_EDIT_BYTES = 10_000_000

#: Lines the nearest-line hint compares at most (bounded on a huge file).
_HINT_MAX_LINES = 20_000
#: The hint shows at most this much of the line.
_HINT_SHOW = 120
#: Below this similarity the hint says nothing (a guess is worse than none).
_HINT_MIN_RATIO = 0.6

_BOM_UTF8 = b"\xef\xbb\xbf"


class TextFileError(Exception):
    """A file that cannot be edited as text; the message is the sentence."""


class EditError(Exception):
    """An edit that cannot be applied; the message is the sentence."""


@dataclass
class TextFile:
    """A text file as the editors see it: LF newlines, no BOM in ``text``."""

    raw: bytes
    text: str
    newline: str = "\n"
    encoding: str = "utf-8"
    bom: bool = False

    def encode(self, text: str) -> bytes:
        """``text`` (LF newlines) as bytes in this file's own encoding, line
        ending style and BOM."""
        return encode_text(text, self.newline, self.encoding, self.bom)


def normalize_newlines(text: str) -> str:
    """``\\r\\n`` → ``\\n`` (a lone ``\\r`` is left alone: it is content)."""
    return text.replace("\r\n", "\n")


def _newline_style(text: str) -> str:
    crlf = text.count("\r\n")
    if not crlf:
        return "\n"
    # The majority wins; a tie keeps CRLF (the Windows default).
    return "\r\n" if crlf * 2 >= text.count("\n") else "\n"


def decode_text(raw: bytes, name: str = "the file") -> TextFile:
    """Bytes → :class:`TextFile`, or :class:`TextFileError` in one sentence.

    UTF-16 with a BOM (PowerShell 5.1's ``>``) is text; a NUL byte anywhere
    else means binary; anything that is not UTF-8 is refused rather than
    guessed — an edit written back in a guessed encoding changes bytes the
    model never touched."""
    encoding = "utf-8"
    bom = False
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        encoding = "utf-16"
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise TextFileError(f"{name} is not readable UTF-16 text ({exc.reason})") from None
    else:
        if b"\x00" in raw:
            raise TextFileError(f"{name} is a binary file, not text — it cannot be edited here")
        body = raw
        if raw.startswith(_BOM_UTF8):
            bom = True
            body = raw[len(_BOM_UTF8):]
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            raise TextFileError(
                f"{name} is not UTF-8 text, so it is not edited here "
                "(re-save it as UTF-8, or use write_document for an office file)"
            ) from None
    newline = _newline_style(text)
    return TextFile(raw=raw, text=normalize_newlines(text), newline=newline,
                    encoding=encoding, bom=bom)


def encode_text(text: str, newline: str = "\n", encoding: str = "utf-8", bom: bool = False) -> bytes:
    """LF text → bytes with the given line endings, encoding and BOM."""
    body = text.replace("\n", "\r\n") if newline == "\r\n" else text
    if encoding == "utf-16":
        return body.encode("utf-16")  # Python's utf-16 codec writes the BOM
    data = body.encode("utf-8")
    return _BOM_UTF8 + data if bom else data


def load_text(path: Path, name: str | None = None) -> TextFile:
    """Read ``path`` for editing. BLOCKING — call from a worker thread."""
    label = name or path.name
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise TextFileError(f"could not read {label}: {exc}") from None
    if size > MAX_EDIT_BYTES:
        raise TextFileError(
            f"{label} is {size:,} bytes — over the {MAX_EDIT_BYTES:,}-byte limit "
            "for an in-place edit"
        )
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise TextFileError(f"could not read {label}: {exc}") from None
    return decode_text(raw, label)


#: What a missed edit says when no line of the file is even close to ``old``.
NOTHING_CLOSE = (
    " No line of the file is close to it, so the file does not hold what you"
    " expect. Read the file again, then copy the text to replace from what it"
    " holds now."
)

#: v1.573.0: ...and when that file is SHORT, the refusal shows all of it, so
#: the next call is a copy instead of one more read (the benchmark: every
#: such miss was followed by a read of a file this small, or by a guess).
#: Past either bound the refusal says to read the file, as before.
SHORT_FILE_LINES = 60
SHORT_FILE_CHARS = 4000
NOTHING_CLOSE_SHOWN = (
    " No line of the file is close to it, so the file does not hold what you"
    " expect. It is a short file; all of it, as it is now (copy the text to"
    " replace from this, without the line numbers):"
)


def nearest_line_hint(text: str, old: str) -> str:
    """One short sentence naming the file's line most like ``old``'s first
    non-blank line, or "" when nothing is close. Bounded."""
    probe = next((ln.strip() for ln in normalize_newlines(old).split("\n") if ln.strip()), "")
    if not probe:
        return ""
    best_ratio = 0.0
    best_no = 0
    best_line = ""
    matcher = difflib.SequenceMatcher(autojunk=False)
    matcher.set_seq2(probe[:400])
    for no, line in enumerate(text.split("\n")[:_HINT_MAX_LINES], 1):
        stripped = line.strip()
        if not stripped:
            continue
        matcher.set_seq1(stripped[:400])
        if matcher.real_quick_ratio() <= best_ratio or matcher.quick_ratio() <= best_ratio:
            continue
        ratio = matcher.ratio()
        if ratio > best_ratio:
            best_ratio, best_no, best_line = ratio, no, line
    if best_ratio < _HINT_MIN_RATIO:
        return ""
    shown = best_line.strip()
    if len(shown) > _HINT_SHOW:
        shown = shown[: _HINT_SHOW - 1] + "…"
    return f"The closest line in the file is line {best_no}: {shown!r}."


#: v1.508.0 — what a missed edit SHOWS of the file as it is now. The ledger
#: (v1.500.2) had a worker send eleven refused edits of two test files in a
#: row, between grep calls: each refusal named one line and the model guessed
#: again. A refusal that shows the lines around the closest one (and, for text
#: that differs only in spacing, the exact text there) makes the next call a
#: copy instead of a guess. The engine still REFUSES: nothing is applied on a
#: loose match (``parity.py``: "strict: unique match or refuse").
_WINDOW_BEFORE = 3
_WINDOW_AFTER = 3
_WINDOW_LINE_CHARS = 160
#: The exact text of a spacing-only match is shown up to this size; past it
#: the refusal names the lines to read instead.
_LOOSE_SHOW_LINES = 30
_LOOSE_SHOW_CHARS = 3000


def numbered_window(text: str, first: int, last: "int | None" = None, *,
                    before: int = _WINDOW_BEFORE, after: int = _WINDOW_AFTER) -> str:
    """Lines ``first``..``last`` (1-based) of ``text`` with ``before`` /
    ``after`` lines of context, each as ``"  N| line"`` (long lines cut).
    "" for a line outside the file. Pure, bounded."""
    lines = text.split("\n")
    last = first if last is None else last
    if first < 1 or first > len(lines):
        return ""
    lo = max(1, first - before)
    hi = min(len(lines), last + after)
    width = len(str(hi))
    out = []
    for no in range(lo, hi + 1):
        line = lines[no - 1]
        if len(line) > _WINDOW_LINE_CHARS:
            line = line[: _WINDOW_LINE_CHARS - 1] + "…"
        out.append(f"  {str(no).rjust(width)}| {line}")
    return "\n".join(out)


def _nearest_line_no(hint: str) -> int:
    """The 1-based line a :func:`nearest_line_hint` sentence names, or 0."""
    import re

    m = re.search(r"is line (\d+):", hint or "")
    return int(m.group(1)) if m else 0


def loose_matches(text: str, old: str, limit: int = 3) -> list[tuple[int, int]]:
    """Where ``old`` matches WHOLE LINES of ``text`` when each line's leading
    and trailing spacing is ignored: up to ``limit`` ``(first, last)`` 1-based
    line spans. Blank lines at either end of ``old`` are not compared. Pure,
    bounded (:data:`_HINT_MAX_LINES`)."""
    probe = [ln.strip() for ln in normalize_newlines(old).split("\n")]
    while probe and not probe[0]:
        probe.pop(0)
    while probe and not probe[-1]:
        probe.pop()
    if not probe:
        return []
    lines = [ln.strip() for ln in text.split("\n")[:_HINT_MAX_LINES]]
    n = len(probe)
    found: list[tuple[int, int]] = []
    for i in range(0, len(lines) - n + 1):
        if lines[i] == probe[0] and lines[i:i + n] == probe:
            found.append((i + 1, i + n))
            if len(found) >= limit:
                break
    return found


def occurrence_lines(text: str, old: str, limit: int = 5) -> list[int]:
    """The 1-based line each of the first ``limit`` occurrences of ``old``
    starts on. Pure."""
    out: list[int] = []
    start = 0
    while old and len(out) < limit:
        at = text.find(old, start)
        if at < 0:
            break
        out.append(text.count("\n", 0, at) + 1)
        start = at + len(old)
    return out


def _lines_words(nos: list[int]) -> str:
    words = [str(n) for n in nos]
    if len(words) <= 1:
        return "line " + "".join(words)
    return "lines " + ", ".join(words[:-1]) + " and " + words[-1]


def _not_found_message(text: str, old_n: str, where: str) -> str:
    """The refusal for ``old`` text that is not in the file, with what the
    file holds now (v1.508.0)."""
    msg = f"`old` text was not found in {where}."
    total = len(text.split("\n"))
    if total > _HINT_MAX_LINES:
        return msg + " Copy the text exactly, including indentation."
    loose = loose_matches(text, old_n)
    if len(loose) == 1:
        first, last = loose[0]
        span = f"line {first}" if first == last else f"lines {first}-{last}"
        exact = "\n".join(text.split("\n")[first - 1:last])
        said = (f"{msg} It matches {span} only when the spacing at the start and end of each "
                "line is ignored.")
        if last - first + 1 <= _LOOSE_SHOW_LINES and len(exact) <= _LOOSE_SHOW_CHARS:
            return (f"{said} The file holds exactly this there; copy it as `old`, with its "
                    f"indentation:\n<<<\n{exact}\n>>>")
        return (f"{said} Read {span} (read_file with offset and numbered: true) and copy the "
                "text exactly.")
    if len(loose) > 1:
        return (f"{msg} When spacing is ignored it matches {len(loose)} places "
                f"({_lines_words([a for a, _b in loose])}): copy the exact text of the one you "
                "mean, with a line around it that makes it unique.")
    hint = nearest_line_hint(text, old_n)
    no = _nearest_line_no(hint)
    if no:
        lo, hi = max(1, no - _WINDOW_BEFORE), min(total, no + _WINDOW_AFTER)
        return (f"{msg} {hint} Copy the text exactly, including "
                f"indentation. Lines {lo}-{hi} of the file now:\n{numbered_window(text, no)}")
    # v1.462.0. Read off the live ledger: 83 of 101 failed edits by team
    # workers had NO line of the file close to `old` (the text was written
    # from memory, or the file had changed). "Copy the text exactly" is the
    # wrong advice for that: there is nothing to copy until the file is read
    # again.
    if text.strip() and total <= SHORT_FILE_LINES and len(text) <= SHORT_FILE_CHARS:
        # (a file that ends in a newline has no line after it to show)
        last = total - 1 if text.endswith("\n") and total > 1 else total
        return msg + NOTHING_CLOSE_SHOWN + "\n" + numbered_window(text, 1, last, before=0, after=0)
    return msg + NOTHING_CLOSE


def apply_exact_edit(text: str, old: str, new: str, *, replace_all: bool = False,
                     where: str = "the file") -> tuple[str, int]:
    """``(new_text, replacements)`` or :class:`EditError` in one sentence.

    ``old`` must occur EXACTLY ONCE unless ``replace_all``; zero occurrences
    name the nearest line, more than one say how many. ``old``/``new`` are
    compared with LF newlines, like ``text``."""
    old_n = normalize_newlines(old)
    new_n = normalize_newlines(new)
    if not old_n:
        raise EditError(
            "`old` is empty — give the exact text to replace (to create a file "
            "use write_file)"
        )
    if old_n == new_n:
        raise EditError("`old` and `new` are the same — there is nothing to change")
    count = text.count(old_n)
    if count == 0:
        raise EditError(_not_found_message(text, old_n, where))
    if count > 1 and not replace_all:
        at = occurrence_lines(text, old_n)
        more = "" if len(at) >= count else " and more"
        raise EditError(
            f"`old` text occurs {count} times in {where} ({_lines_words(at)}{more}) — add "
            "surrounding lines so it matches exactly one place, or pass replace_all: true to "
            "change every occurrence"
        )
    if replace_all:
        return text.replace(old_n, new_n), count
    return text.replace(old_n, new_n, 1), 1


# =========================================================================== #
# v1.632.0 — EDITS THAT LAND
# =========================================================================== #
#
# A real-model run (2026-11-30: a local model, 614 edits, 38 refused) showed
# what the exact engine above still refuses that it could do safely:
#
# * 18 refusals: ``old`` was a block of several lines, retyped from memory,
#   that differed from the file somewhere in the middle. The model knew WHICH
#   block it meant and could not reproduce it. A SPAN EDIT names the block by
#   its first and last line (:func:`apply_span_edit`) and retypes nothing
#   between them.
# * 4 refusals: ``old`` matched exactly one place once each line's leading
#   and trailing spacing was ignored. The refusal showed the model the exact
#   text and asked for the same call again. :func:`apply_request` now makes
#   that edit, with ``new`` moved to the file's indentation, and SAYS SO.
#
# Both keep the engine's rule: one place or none. Anything ambiguous is still
# refused, with the lines.

#: A span is at most this many lines (a wrong ``end`` far below is refused).
MAX_SPAN_LINES = 400
#: ``start`` / ``end`` are the block's first / last line; a few lines are
#: taken (v1.636.0), a whole block is `old`'s job.
MAX_ANCHOR_LINES = 6


#: Regex matching a ``line:hash`` reference like ``"42:a3"``.
_LINE_REF_RX = re.compile(r"^\s*(\d+)\s*:\s*([0-9a-fA-F]{2})\s*$")


def line_hash(line: str) -> str:
    """Deterministic 2-hex-char content hash for a single line (stripped)."""
    return hashlib.blake2b(str(line).strip().encode("utf-8"), digest_size=1).hexdigest()


def parse_line_ref(ref: str, name: str = "start_ref") -> tuple[int, str]:
    """Parse ``"42:a3"`` into ``(42, "a3")``, or raise :class:`EditError`."""
    m = _LINE_REF_RX.match(str(ref or ""))
    if not m:
        raise EditError(
            f"`{name}` must look like '42:a3' (1-based line number, colon, 2-hex hash from "
            f"read_file with hashed: true), got {ref!r}"
        )
    lineno = int(m.group(1))
    if lineno < 1:
        raise EditError(f"`{name}` line number must be at least 1, got {lineno}")
    return lineno, m.group(2).lower()


def hashed_window(
    text: str,
    first: int,
    last: "int | None" = None,
    *,
    before: int = _WINDOW_BEFORE,
    after: int = _WINDOW_AFTER,
) -> str:
    """Lines ``first``..``last`` (1-based) with deterministic ``N:hh| line``
    refs so a refused hashline edit shows the exact current anchors to copy."""
    lines = _logical_lines(text)
    if not lines:
        return ""
    last_no = first if last is None else last
    clamped_first = max(1, min(first, len(lines)))
    clamped_last = max(clamped_first, min(last_no, len(lines)))
    lo = max(1, clamped_first - before)
    hi = min(len(lines), clamped_last + after)
    width = len(str(hi))
    out: list[str] = []
    for no in range(lo, hi + 1):
        line = lines[no - 1]
        shown = line if len(line) <= _WINDOW_LINE_CHARS else line[: _WINDOW_LINE_CHARS - 1] + "…"
        out.append(f"  {str(no).rjust(width)}:{line_hash(line)}| {shown}")
    return "\n".join(out)


def _logical_lines(text: str) -> list[str]:
    """Lines matching ``read_file``'s 1-based numbering (dropping the empty
    sentinel after a trailing newline)."""
    if not text:
        return []
    lines = text.split("\n")
    if text.endswith("\n") and lines and lines[-1] == "":
        lines.pop()
    return lines


def apply_hashline_edit(
    text: str,
    start_ref: str,
    end_ref: str,
    new: str,
    *,
    where: str = "the file",
) -> tuple[str, int, int]:
    """Replace lines ``start_ref``..``end_ref`` (both inclusive) after verifying
    BOTH line-content hashes match the current file.

    Returns ``(new_text, first_line, last_line)`` or raises :class:`EditError`
    showing the numbered+hashed window around the mismatched line(s). Zero
    silent wrong-line edits.
    """
    start_no, start_h = parse_line_ref(start_ref, "start_ref")
    if str(end_ref or "").strip():
        end_no, end_h = parse_line_ref(end_ref, "end_ref")
    else:
        end_no, end_h = start_no, start_h
    if end_no < start_no:
        raise EditError(
            f"`end_ref` (line {end_no}) is before `start_ref` (line {start_no}) in {where}"
        )
    if end_no - start_no + 1 > MAX_SPAN_LINES:
        raise EditError(
            f"hashline span lines {start_no}-{end_no} exceeds the {MAX_SPAN_LINES}-line limit"
        )
    had_trailing_nl = text.endswith("\n")
    lines = _logical_lines(text)
    total = len(lines)
    if total == 0:
        raise EditError(f"{where} is empty — cannot apply hashline edit at line {start_no}")
    if start_no > total or end_no > total:
        shown = hashed_window(text, min(start_no, total), min(end_no, total))
        raise EditError(
            f"hashline reference out of range in {where} (file has {total} line{'s' if total != 1 else ''}). "
            f"Current lines with hashes:\n{shown}"
        )

    actual_start = line_hash(lines[start_no - 1])
    actual_end = line_hash(lines[end_no - 1])
    mismatches: list[str] = []
    bad_first, bad_last = start_no, end_no
    if actual_start != start_h:
        mismatches.append(f"`start_ref` line {start_no} expected hash {start_h}, actual {actual_start}")
    if (end_no != start_no or end_h != start_h) and actual_end != end_h:
        mismatches.append(f"`end_ref` line {end_no} expected hash {end_h}, actual {actual_end}")
    if mismatches:
        if actual_start != start_h and actual_end == end_h:
            bad_first = bad_last = start_no
        elif actual_start == start_h and actual_end != end_h:
            bad_first = bad_last = end_no
        shown = hashed_window(text, bad_first, bad_last)
        raise EditError(
            f"hashline mismatch in {where}: {'; '.join(mismatches)}. "
            f"The file changed or the line ref is stale; current lines with hashes:\n{shown}"
        )

    new_n = normalize_newlines(new)
    if new_n == "":
        put: list[str] = []
    else:
        if new_n.endswith("\n"):
            new_n = new_n[:-1]
        put = new_n.split("\n")
    if put == lines[start_no - 1 : end_no]:
        raise EditError("the lines already hold exactly `new` — there is nothing to change")
    updated = lines[: start_no - 1] + put + lines[end_no:]
    out = "\n".join(updated)
    if had_trailing_nl and updated:
        out += "\n"
    return out, start_no, end_no


@dataclass(frozen=True)
class EditRequest:
    """One edit as a tool was asked for it: ``old`` -> ``new`` (exact), the
    span from the line ``start`` through the line ``end`` -> ``new``, or a
    hash-anchored line range ``start_ref``..``end_ref`` -> ``new``."""

    old: str = ""
    new: str = ""
    replace_all: bool = False
    start: str = ""
    end: str = ""
    near_line: int = 0
    start_ref: str = ""
    end_ref: str = ""

    @property
    def is_span(self) -> bool:
        return bool(self.start.strip())

    @property
    def is_hashline(self) -> bool:
        return bool(self.start_ref.strip())


@dataclass(frozen=True)
class Applied:
    """An edit that was made: the new text, how many replacements, what the
    tool says about HOW it matched ("" for a plain exact edit), and a compact
    3–5 line numbered ``snippet`` around the change (appended in coding
    sessions so the model can confirm indentation without re-reading)."""

    text: str
    count: int = 1
    note: str = ""
    snippet: str = ""


def _edit_snippet(new_text: str, first_line: int, last_line: int) -> str:
    """Compact 3–5 line numbered snippet around an applied edit."""
    if not new_text:
        return ""
    lines = new_text.split("\n")
    total = len(lines)
    if total == 0:
        return ""
    f = max(1, min(first_line, total))
    # Cap span to at most 3 core lines + 1 before + 1 after = max 5 lines.
    l = max(f, min(last_line, f + 2, total))
    return numbered_window(new_text, f, l, before=1, after=1)


def _span_words(first: int, last: int) -> str:
    return f"line {first}" if first == last else f"lines {first}-{last}"


def apply_span_edit(text: str, start: str, end: str, new: str, *, near_line: int = 0,
                    where: str = "the file") -> tuple[str, int, int]:
    """Replace every line from the line ``start`` through the line ``end``
    (both included) with ``new``: ``(new_text, first, last)`` (1-based lines
    of the span that was replaced), or :class:`EditError` in one sentence.

    ``start`` is the block's first line and ``end`` its last line; either
    may be a FEW lines (the block's first lines, its last lines: a model that
    was asked for "the last line" gave the last two in 7 of its first 9 span
    edits, v1.636.0). They are compared with the file's lines ignoring
    spacing at either end, blank lines at their own ends dropped. ``end`` is
    the first match at or below ``start`` that does not end before ``start``
    does, at most :data:`MAX_SPAN_LINES` lines down (no ``end``: the span is
    the ``start`` lines alone). The span must be the only one in the file;
    when several match, ``near_line`` picks the one whose first line is
    nearest it. ``new`` is written as given."""

    def _anchor(raw: str) -> list[str]:
        got = [ln.strip() for ln in normalize_newlines(raw).split("\n")]
        while got and not got[0]:
            got.pop(0)
        while got and not got[-1]:
            got.pop()
        return got

    s = _anchor(start)
    e = _anchor(end) or list(s)
    if not s:
        raise EditError("`start` is empty — give the exact text of the block's first line")
    if len(s) > MAX_ANCHOR_LINES or len(e) > MAX_ANCHOR_LINES:
        raise EditError(
            f"`start` and `end` name the block's first and last line (at most {MAX_ANCHOR_LINES} "
            "lines each). Do not put the lines between them in either; to give the whole text, "
            "use `old`."
        )
    lines = text.split("\n")
    if len(lines) > _HINT_MAX_LINES:
        raise EditError(f"{where} is too long for a span edit — use `old` with the exact text")
    stripped = [ln.strip() for ln in lines]
    starts = [i for i in range(len(stripped) - len(s) + 1) if stripped[i:i + len(s)] == s]
    if not starts:
        hint = nearest_line_hint(text, s[0])
        no = _nearest_line_no(hint)
        shown = f" Lines around it now:\n{numbered_window(text, no)}" if no else ""
        raise EditError(f"`start` line was not found in {where}. {hint}{shown}".rstrip())
    spans: list[tuple[int, int]] = []
    for i in starts:
        stop = min(len(lines), i + MAX_SPAN_LINES)
        # (the end may overlap the start, but never ends before it does)
        j = next((k + len(e) - 1 for k in range(i, stop)
                  if stripped[k:k + len(e)] == e and k + len(e) >= i + len(s)), None)
        if j is not None:
            spans.append((i, j))
    # Several start lines that reach the SAME end line name one block: the
    # innermost (the last start above that end).
    by_end: dict[int, int] = {}
    for i, j in spans:
        by_end[j] = max(i, by_end.get(j, -1))
    spans = sorted((i, j) for j, i in by_end.items())
    if not spans:
        at = _lines_words([i + 1 for i in starts[:5]])
        raise EditError(
            f"`end` line was not found in {where} within {MAX_SPAN_LINES} lines below `start` "
            f"({at}). Lines from `start` now:\n{numbered_window(text, starts[0] + 1, before=0, after=8)}"
        )
    if len(spans) > 1:
        near = int(near_line or 0)
        if near > 0:
            ranked = sorted(spans, key=lambda sp: abs(sp[0] + 1 - near))
            if abs(ranked[0][0] + 1 - near) != abs(ranked[1][0] + 1 - near):
                spans = [ranked[0]]
        if len(spans) > 1:
            listed = ", ".join(_span_words(a + 1, b + 1) for a, b in spans[:5])
            more = "" if len(spans) <= 5 else " and more"
            raise EditError(
                f"`start` and `end` match {len(spans)} blocks in {where} ({listed}{more}) — pass "
                "`near_line` with the line number of the one you mean"
            )
    i, j = spans[0]
    new_n = normalize_newlines(new)
    if new_n.endswith("\n"):
        new_n = new_n[:-1]
    put = new_n.split("\n") if new_n != "" else []
    if put == lines[i:j + 1]:
        raise EditError("the block already holds exactly `new` — there is nothing to change")
    return "\n".join(lines[:i] + put + lines[j + 1:]), i + 1, j + 1


def _lead(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _moved_indent(new: str, old_lead: str, file_lead: str) -> "str | None":
    """``new`` with every non-blank line's indentation moved from the level
    ``old`` was written at to the level the file holds, or None when that
    cannot be done exactly (mixed tabs and spaces, a line that is not
    indented as far as the move takes away)."""
    if old_lead == file_lead:
        return new
    out: list[str] = []
    if file_lead.startswith(old_lead):
        add = file_lead[len(old_lead):]
        for ln in new.split("\n"):
            out.append(add + ln if ln.strip() else ln)
        return "\n".join(out)
    if old_lead.startswith(file_lead):
        cut = old_lead[len(file_lead):]
        for ln in new.split("\n"):
            if not ln.strip():
                out.append(ln)
            elif ln.startswith(cut):
                out.append(ln[len(cut):])
            else:
                return None
        return "\n".join(out)
    return None


def _apply_loose(text: str, old_n: str, new_n: str) -> "Applied | None":
    """The edit when ``old`` matches EXACTLY ONE place once each line's
    leading and trailing spacing is ignored: that place is replaced by
    ``new``, moved to the file's indentation. None when it does not apply."""
    loose = loose_matches(text, old_n, limit=2)
    if len(loose) != 1:
        return None
    first, last = loose[0]
    lines = text.split("\n")
    old_lines = old_n.split("\n")
    new_lines = new_n.split("\n")
    # The blank lines at either end of `old` were not compared: the same
    # number, when blank, come off `new` (they frame the block, they are not
    # part of the change).
    head = next((k for k, ln in enumerate(old_lines) if ln.strip()), 0)
    tail = next((k for k, ln in enumerate(reversed(old_lines)) if ln.strip()), 0)
    first_old = old_lines[head]
    while head and new_lines and not new_lines[0].strip():
        new_lines.pop(0)
        head -= 1
    while tail and new_lines and not new_lines[-1].strip():
        new_lines.pop()
        tail -= 1
    moved = _moved_indent("\n".join(new_lines), _lead(first_old), _lead(lines[first - 1]))
    if moved is None:
        return None
    put = moved.split("\n") if moved != "" else []
    if put == lines[first - 1:last]:
        return None
    note = (f"`old` matched {_span_words(first, last)} once the spacing at the start and end of "
            "each line was ignored, so the change was made there at the file's own indentation. "
            "Read the lines again before the next edit of them.")
    new_text = "\n".join(lines[:first - 1] + put + lines[last:])
    snip = _edit_snippet(new_text, first, first + max(1, len(put)) - 1)
    return Applied(new_text, 1, note, snippet=snip)


def apply_request(text: str, req: EditRequest, *, where: str = "the file") -> Applied:
    """Make one edit as asked (:class:`EditRequest`): a hashline edit, a span
    edit, the exact edit, or (v1.632.0) the edit at the ONE place ``old``
    matches when only spacing differs. :class:`EditError` in one sentence
    otherwise."""
    if req.is_hashline:
        if req.old or req.is_span:
            raise EditError("give `old`, `start`/`end`, or `start_ref`/`end_ref` — not more than one")
        new_text, first, last = apply_hashline_edit(
            text, req.start_ref, req.end_ref, req.new, where=where
        )
        new_n = normalize_newlines(req.new)
        if new_n.endswith("\n"):
            new_n = new_n[:-1]
        span_len = max(1, len(new_n.split("\n"))) if new_n != "" else 1
        snip = _edit_snippet(new_text, first, first + span_len - 1)
        return Applied(new_text, 1, f"{_span_words(first, last)} replaced", snippet=snip)
    if req.is_span:
        if req.old:
            raise EditError("give `old`, or `start` and `end` — not both")
        new_text, first, last = apply_span_edit(
            text, req.start, req.end, req.new, near_line=req.near_line, where=where)
        new_n = normalize_newlines(req.new)
        if new_n.endswith("\n"):
            new_n = new_n[:-1]
        span_len = max(1, len(new_n.split("\n"))) if new_n != "" else 1
        snip = _edit_snippet(new_text, first, first + span_len - 1)
        return Applied(new_text, 1, f"{_span_words(first, last)} replaced", snippet=snip)
    try:
        old_n = normalize_newlines(req.old)
        new_n = normalize_newlines(req.new)
        at = text.find(old_n) if old_n else -1
        first_line = text.count("\n", 0, at) + 1 if at >= 0 else 1
        new_text, count = apply_exact_edit(text, req.old, req.new, replace_all=req.replace_all, where=where)
        new_lines_n = max(1, len(new_n.split("\n"))) if new_n else 1
        snip = _edit_snippet(new_text, first_line, first_line + new_lines_n - 1)
        return Applied(new_text, count, snippet=snip)
    except EditError:
        old_n, new_n = normalize_newlines(req.old), normalize_newlines(req.new)
        if not old_n or old_n == new_n or req.replace_all or text.count(old_n):
            raise
        loose = _apply_loose(text, old_n, new_n)
        if loose is None:
            raise
        return loose
