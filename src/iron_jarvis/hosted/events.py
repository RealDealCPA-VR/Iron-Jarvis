"""THE CONTRACT between the daemon and the dashboard's Code view (v1.409.0),
and the bounded ``events.jsonl`` each session keeps.

Every event is ``{type, at, ...}``; a turn's events also carry ``turn`` (the
turn id). The types (``docs/BUILD-APP-VIEW-PLAN.md`` "Normalized events"):

* ``session`` {harness, harness_session_id, model, cwd, mode}
* ``user`` {text, files?}
* ``steer`` {id, state: sent|read|returned, text, files?, how?} (v1.412.0: a
  note the user typed while the turn ran; one event per state, in order)
* ``text`` {item, delta} · ``text_done`` {item, text}
* ``thinking`` {item, delta}
* ``tool`` {item, kind, name, title, input, status, output?, path?, line?, diff?,
  parent?, partial?, more?, input_chars?, output_chars?, subtitle?} (v1.418.0:
  ``parent`` = the helper (Task / Agent) step this step ran inside, also on
  that helper's ``text`` / ``text_done`` / ``thinking``; ``partial`` = a running
  row whose input is still being written (≤ 4 updates a second) or whose
  output is still arriving; ``more`` = the input or output was cut for the
  screen and the LOG keeps up to :data:`OUTPUT_FULL_CHARS` of each
  (:meth:`EventLog.item_text`), ``input_chars`` / ``output_chars`` = how much
  the log keeps; ``subtitle`` = a command whose title is the tool's own
  description of it)
* ``plan`` {steps: [{text, status}]}
* ``approval`` {request_id, kind, title, detail, command?, path?, diff?, can_session,
  once_only?, tool?, can_all_commands?, plan?} (v1.417.0: ``can_all_commands``
  = the card takes the answer ``allow_commands``, "Allow all commands this
  session"; ``plan`` = the plan Claude Code's ExitPlanMode asks to start on,
  Markdown, masked then cut at 20,000)
* ``question`` {request_id, questions: [{question, header?, options, multi}]}
* ``resolved`` {request_id, decision} (decision: allow | allow_session |
  allow_commands | deny | expired | answered)
* v1.417.0: a ``notice`` "Starting Claude Code…" / "Resuming Claude Code
  after 15 minutes idle…" follows a ``user`` whose message starts a process
* ``usage`` {input, output, cache_read, cost_usd?, list_price, cost_reported_by?,
  per_use?} (28-b: ``per_use`` true only when the tool says the cost was
  billed per use: Claude Code on a pay-per-use key)
* ``notice`` {text}
* ``error`` {title, fix, technical, fix_kind?, account?}
* ``done`` {stop: completed|interrupted|failed|max_turns, result?, cut?}
  (owner decision 5: ``cut`` = :data:`CUT_LENGTH` on a reply the tool ended
  at the model's length limit; its stop is "failed", as a Chat › Code
  reply's ``truncated`` is — it did not finish)
* v1.426.0 (E4): ``setup`` {mcp_servers: [{name, state, error?, source?}]} — the
  tool's OWN MCP servers as it reported them (``hosted/tool_setup``), emitted
  only when the list changes; drawn in the Session tab, never in the
  conversation

Every free text field is MASKED (``detections.redact.mask``) BEFORE it is cut
(:func:`clip`): a cut that ran first could leave half a key the mask no longer
recognises.

THE LOG: ``<home>/hosted/<id>/events.jsonl``, append-only, written by ONE
writer thread in batches (:class:`EventLog`). Consecutive ``text`` /
``thinking`` deltas of the same item are merged into one line (the contract's
shape is unchanged — still a delta), so a long answer is a handful of lines,
not thousands. Bounded: past :data:`MAX_LINES` lines or :data:`MAX_BYTES`
bytes the oldest lines are dropped and ``meta.json`` counts them, so a reader
can say that older events were dropped (never a council's line:
:data:`ALWAYS_KEPT`).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from ..core.ids import utcnow
from ..detections.redact import mask

log = logging.getLogger(__name__)

#: The event types (the contract).
TYPES: tuple[str, ...] = (
    "session", "user", "text", "text_done", "thinking", "tool", "plan", "approval",
    "question", "resolved", "usage", "notice", "error", "done", "steer",
    # v1.426.0 (E4): the tool's own setup (its MCP servers), for the Session tab.
    "setup",
    # v1.545.0: what a tool the session switched to was given with the user's
    # next message (``to``, ``from``, ``n``, ``resumes``, ``text``, ``path``).
    "handoff",
)
TOOL_KINDS: tuple[str, ...] = (
    "read", "edit", "write", "command", "search", "web", "mcp", "task", "todo", "other",
)
APPROVAL_KINDS: tuple[str, ...] = ("command", "edit", "tool", "network", "other")
STOPS: tuple[str, ...] = ("completed", "interrupted", "failed", "max_turns")
#: Owner decision 5 (third plan RB10): the ``cut`` of a ``done`` whose reply
#: the tool ended at the model's length limit (its stop is "failed").
CUT_LENGTH = "length"

#: Cuts (characters), each applied AFTER masking.
INPUT_CHARS = 300
OUTPUT_CHARS = 1500
DIFF_CHARS = 20_000
TITLE_CHARS = 120
DETAIL_CHARS = 1500
TEXT_CHARS = 200_000
#: v1.418.0 (C4.4): what the LOG keeps of a finished step's input and output
#: (the event SENT carries the first :data:`INPUT_CHARS` /
#: :data:`OUTPUT_CHARS` and ``more``; a press reads the rest back).
INPUT_FULL_CHARS = 20_000
OUTPUT_FULL_CHARS = 20_000
#: The key a driver puts those texts under (:func:`with_full`).
#: :meth:`EventLog.append` takes it OFF the event IN PLACE — before the
#: service hands the same event to anyone watching — and writes it as
#: :data:`LOG_FULL_KEY`; :meth:`EventLog.read` leaves that key out.
FULL_KEY = "_full"
LOG_FULL_KEY = "full"

#: The log's bounds. Past one, the oldest lines go until the log is back to
#: :data:`TRIM_TO` of it — hysteresis, so a full log is rewritten once per
#: fifth of its size, never on every flush.
MAX_LINES = 20_000
MAX_BYTES = 20 * 1024 * 1024
TRIM_TO = 0.8
#: Next leaps 23-c (review 6): the lines the log's bounds never drop — a
#: council's line (``harness/council_hosts.EVENT``) is the only place its
#: card, with Keep and Discard all, is drawn from. Small, one per council.
ALWAYS_KEPT = ("council",)
_ALWAYS_KEPT_LEADS = tuple(f'{{"type": "{t}"'.encode() for t in ALWAYS_KEPT)


def _always_kept(row: Any) -> bool:
    """A row (a dict, or a line as written) the log's bounds never drop."""
    if isinstance(row, (bytes, bytearray)):
        return bytes(row).lstrip(b"\n").startswith(_ALWAYS_KEPT_LEADS)
    return isinstance(row, dict) and row.get("type") in ALWAYS_KEPT
#: How often the writer thread writes what it holds (seconds).
FLUSH_EVERY_S = 0.25

#: v1.510.0 (H6): said ONCE per run of failed writes, in the session itself
#: (a ``notice`` with no turn: the in-memory tail the page reads has it at
#: once; the file gets it when the disk takes writes again).
SAVE_FAILED = (
    "Iron Jarvis could not save this session's record to the disk. It keeps the newest part "
    "in memory and tries again; if Iron Jarvis closes before then, that part is lost. If the "
    "disk is full, free some space on it."
)
SAVE_BACK = "This session's record is being saved to the disk again."
SAVE_LOST = " {n} lines from while it could not be saved were too many to keep and are missing."


def clip(text: Any, cap: int) -> str:
    """``text`` masked, THEN cut to ``cap`` characters (an ellipsis marks a cut)."""
    value = mask(str(text if text is not None else ""))
    if len(value) <= cap:
        return value
    return value[: max(0, cap - 1)] + "…"


def clip_tail(text: Any, cap: int) -> str:
    """``text`` masked, THEN its LAST ``cap`` characters (an ellipsis marks
    the cut at the front) — a row whose text is still arriving shows its
    newest part."""
    value = mask(str(text if text is not None else ""))
    if len(value) <= cap:
        return value
    return "…" + value[len(value) - max(0, cap - 1):]


def with_full(ev: dict[str, Any], *, input_text: Any = None, output_text: Any = None) -> dict[str, Any]:
    """v1.418.0 (C4.4): put a finished step's ``input`` / ``output`` on ``ev``
    — the first :data:`INPUT_CHARS` / :data:`OUTPUT_CHARS` (masked, then
    cut) — and, when either was cut, ``more: true``, how much the log keeps
    (``input_chars`` / ``output_chars``) and the kept texts under
    :data:`FULL_KEY` (the log's alone: :meth:`EventLog.append` takes them off).
    ``None`` leaves that field as it is."""
    full: dict[str, str] = {}
    for key, raw, cap, keep in (
        ("input", input_text, INPUT_CHARS, INPUT_FULL_CHARS),
        ("output", output_text, OUTPUT_CHARS, OUTPUT_FULL_CHARS),
    ):
        if raw is None:
            continue
        value = mask(str(raw))
        ev[key] = value if len(value) <= cap else value[: max(0, cap - 1)] + "…"
        if len(value) > cap:
            kept = value if len(value) <= keep else value[: max(0, keep - 1)] + "…"
            full[key] = kept
            ev[f"{key}_chars"] = len(kept)
    if full:
        ev["more"] = True
        ev[FULL_KEY] = full
    return ev


def one_line(text: Any, cap: int = TITLE_CHARS) -> str:
    """The first non-empty line, masked and cut."""
    for raw in str(text or "").splitlines():
        if raw.strip():
            return clip(" ".join(raw.split()), cap)
    return ""


def now_iso() -> str:
    return utcnow().isoformat().replace("+00:00", "Z")


def make(event_type: str, /, **fields: Any) -> dict[str, Any]:
    """One event: ``type`` first, ``at`` second, then the fields."""
    out: dict[str, Any] = {"type": event_type, "at": now_iso()}
    out.update(fields)
    return out


def make_done(stop: str, cut: str = "") -> dict[str, Any]:
    """A turn's ``done``. ``cut`` (owner decision 5: :data:`CUT_LENGTH`) is
    kept only on a "failed" end — a Stop pressed meanwhile is a Stop."""
    done = make("done", stop=stop)
    if cut and stop == "failed":
        done["cut"] = cut
    return done


def unified_from_hunks(path: str, hunks: list[dict[str, Any]]) -> str:
    """A unified diff from Claude Code's ``structuredPatch`` hunks."""
    name = str(path or "file").replace("\\", "/")
    lines = [f"--- a/{name}", f"+++ b/{name}"]
    for h in hunks or []:
        if not isinstance(h, dict):
            continue
        lines.append(
            f"@@ -{h.get('oldStart', 0)},{h.get('oldLines', 0)} "
            f"+{h.get('newStart', 0)},{h.get('newLines', 0)} @@"
        )
        for row in h.get("lines") or []:
            lines.append(str(row))
    return "\n".join(lines)


def unified_new_file(path: str, content: str) -> str:
    name = str(path or "file").replace("\\", "/")
    body = str(content or "").splitlines()
    head = ["--- /dev/null", f"+++ b/{name}", f"@@ -0,0 +1,{len(body)} @@"]
    return "\n".join(head + ["+" + r for r in body])


def unified_replace(path: str, old: str, new: str) -> str:
    """A small unified diff of one replacement (an Edit asked before it ran)."""
    import difflib

    name = str(path or "file").replace("\\", "/")
    rows = difflib.unified_diff(
        str(old or "").splitlines(), str(new or "").splitlines(),
        fromfile=f"a/{name}", tofile=f"b/{name}", lineterm="",
    )
    return "\n".join(rows)


# --------------------------------------------------------------------------- #
# The bounded log
# --------------------------------------------------------------------------- #
def sessions_dir(home: Any) -> Path:
    """The folder every session's own folder (:func:`session_dir`) is in."""
    return Path(home) / "hosted"


def session_dir(home: Any, sid: str) -> Path:
    return sessions_dir(home) / str(sid)


def _mergeable(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a.get("type") == b.get("type")
        and a.get("type") in ("text", "thinking")
        and a.get("item") == b.get("item")
        and a.get("turn") == b.get("turn")
    )


#: Overlap window (characters) preserved across boundary-window redaction seams
#: so secrets split across token chunks are still masked with 100% fidelity.
SEAM_WINDOW = 256
#: Compact raw streaming delta chunks into the masked prefix once the raw tail
#: reaches this many characters (keeps per-read redaction bounded to O(1)).
_DELTA_COMPACT_AT = 4096
#: Hard upper bound on the uncompacted raw tail when no safe whitespace
#: boundary exists (e.g. a huge unbroken base64 run without spaces).
_DELTA_RAW_MAX = 8192
#: Trailing tokens before whitespace that can combine with the next word to
#: match a secret rule in ``detections.redact._RULES``.
_SEAM_LABEL_SUFFIXES: tuple[str, ...] = (
    "authorization", "bearer", "basic", "token", "password", "passwd",
    "secret", "pwd", "key", "-u", "--user",
)


def _safe_seam_cut(text: str, target: int) -> int:
    """Return a cut index ``<= target`` in *text* where no rule in
    ``detections.redact._RULES`` can match across ``text[:cut]`` and
    ``text[cut:]``, or ``0`` if no safe boundary exists near *target*."""
    if target <= 0:
        return 0
    begin_idx = text.rfind("-----BEGIN ", 0, target)
    if begin_idx != -1:
        end_idx = text.find("-----END ", begin_idx, target)
        if end_idx == -1:
            target = begin_idx
            if target <= 0:
                return 0
        else:
            end_close = text.find("-----", end_idx + 9, target)
            if end_close == -1:
                target = begin_idx
                if target <= 0:
                    return 0
    i = min(target, len(text))
    floor = max(0, i - 1024)
    while i > floor:
        ch = text[i - 1]
        if ch in (" ", "\t", "\n", "\r"):
            j = i - 1
            while j > 0 and text[j - 1] in (" ", "\t", "\n", "\r"):
                j -= 1
            if j == 0:
                return i
            prev_char = text[j - 1]
            if prev_char not in (":", "=", '"', "'"):
                probe = text[max(0, j - 32):j].lower()
                if not any(probe.endswith(s) for s in _SEAM_LABEL_SUFFIXES):
                    return i
            i = j
        else:
            i -= 1
    return 0


def mask_seam(prev: str, more: str) -> str:
    """Mask ``prev + more`` where *prev* is already masked, scanning only a
    bounded overlap seam so secrets split across chunks are still masked
    without O(N^2) rescans of *prev*."""
    if not prev:
        return mask(more)
    if not more:
        return prev
    if len(prev) <= SEAM_WINDOW:
        return mask(prev + more)
    cut = _safe_seam_cut(prev, len(prev) - SEAM_WINDOW)
    if cut == 0:
        cut = max(0, len(prev) - _DELTA_RAW_MAX)
    return prev[:cut] + mask(prev[cut:] + more)


class _DeltaBuf:
    """O(1)-append chunked text accumulator with boundary-window secret
    redaction. Raw chunks accumulate in ``_raw`` and are compacted into the
    already-masked ``_prefix`` list only at safe whitespace boundaries while
    retaining at least :data:`SEAM_WINDOW` raw characters for split-secret
    fidelity."""

    __slots__ = ("_prefix", "_prefix_len", "_raw", "_raw_len", "_cache", "shrunk")

    def __init__(self, first: str) -> None:
        self._prefix: list[str] = []
        self._prefix_len = 0
        self._raw: list[str] = [first] if first else []
        self._raw_len = len(first)
        self._cache: str | None = None
        self.shrunk = False

    def append(self, chunk: str) -> None:
        if not chunk:
            return
        self._raw.append(chunk)
        self._raw_len += len(chunk)
        self._cache = None
        if self._raw_len >= _DELTA_COMPACT_AT:
            self._compact()

    def _compact(self) -> None:
        raw = "".join(self._raw)
        if len(raw) <= SEAM_WINDOW:
            self._raw = [raw] if raw else []
            self._raw_len = len(raw)
            return
        cut = _safe_seam_cut(raw, len(raw) - SEAM_WINDOW)
        if cut == 0:
            if len(raw) < _DELTA_RAW_MAX:
                self._raw = [raw]
                self._raw_len = len(raw)
                return
            cut = len(raw) - SEAM_WINDOW
        head = raw[:cut]
        tail = raw[cut:]
        masked_head = mask(head)
        if len(masked_head) != len(head):
            self.shrunk = True
        if masked_head:
            self._prefix.append(masked_head)
            self._prefix_len += len(masked_head)
        self._raw = [tail] if tail else []
        self._raw_len = len(tail)

    def materialize(self) -> str:
        if self._cache is not None:
            return self._cache
        if self._raw_len >= _DELTA_COMPACT_AT:
            self._compact()
        raw = "".join(self._raw)
        if raw and len(self._raw) > 1:
            self._raw = [raw]
        masked_tail = mask(raw) if raw else ""
        if len(masked_tail) != len(raw):
            self.shrunk = True
        if self._prefix:
            if len(self._prefix) > 1:
                self._prefix = ["".join(self._prefix)]
            self._cache = self._prefix[0] + masked_tail
        else:
            self._cache = masked_tail
        return self._cache


class EventAccumulator:
    """Coalescing event list with O(1) chunked delta accumulation and lazy
    boundary-window redaction on read (replaces repeated O(N^2) string
    concatenation + full-buffer 15-regex redaction on the event loop)."""

    def __init__(self, initial: list[dict[str, Any]] | None = None) -> None:
        self._items: list[dict[str, Any]] = []
        self._open_buf: _DeltaBuf | None = None
        self._open_meta: dict[str, Any] | None = None
        self._open_materialized: dict[str, Any] | None = None
        self.revs: dict[int, int] = {}
        self.shrunk: set[int] = set()
        if initial:
            for ev in initial:
                self.append(ev)

    def __len__(self) -> int:
        return len(self._items)

    def _seal_open(self) -> None:
        if self._open_buf is None or self._open_meta is None:
            return
        idx = len(self._items) - 1
        delta = self._open_buf.materialize()
        if self._open_buf.shrunk:
            self.shrunk.add(idx)
        self._items[idx] = {**self._open_meta, "delta": delta}
        self._open_buf = None
        self._open_meta = None
        self._open_materialized = None

    def append(self, ev: dict[str, Any]) -> bool:
        """Append *ev*, coalescing mergeable deltas in O(1) and replacing
        trailing partial tool rows. Returns True if a new row was added."""
        if FULL_KEY in ev:
            ev = {k: v for k, v in ev.items() if k != FULL_KEY}
        if self._open_buf is not None and self._open_meta is not None and _mergeable(self._open_meta, ev):
            self._open_buf.append(str(ev.get("delta") or ""))
            if "hseq" in ev:
                self._open_meta["hseq"] = ev["hseq"]
            self._open_materialized = None
            return False
        if self._open_buf is not None:
            self._seal_open()
        if self._items and _replaces_partial(self._items[-1], ev):
            idx = len(self._items) - 1
            self._items[idx] = dict(ev)
            self.revs[idx] = self.revs.get(idx, 0) + 1
            return False
        if ev.get("type") in ("text", "thinking"):
            meta = dict(ev)
            first = str(meta.get("delta") or "")
            self._open_meta = meta
            self._open_buf = _DeltaBuf(first)
            self._open_materialized = None
            self._items.append(meta)
            return True
        self._items.append(dict(ev))
        return True

    def trim(self, keep: int) -> None:
        """Keep only the newest *keep* coalesced rows."""
        extra = len(self._items) - keep
        if extra <= 0:
            return
        del self._items[:extra]
        if self.revs:
            self.revs = {k - extra: v for k, v in self.revs.items() if k >= extra}
        if self.shrunk:
            self.shrunk = {k - extra for k in self.shrunk if k >= extra}
        if not self._items:
            self._open_buf = None
            self._open_meta = None
            self._open_materialized = None

    def materialize(self) -> list[dict[str, Any]]:
        """Return a snapshot list of event dicts with the active delta buffer
        joined and masked (never mutates previously returned dicts)."""
        if not self._items:
            return []
        if self._open_buf is None or self._open_meta is None:
            return list(self._items)
        if self._open_materialized is None:
            idx = len(self._items) - 1
            delta = self._open_buf.materialize()
            if self._open_buf.shrunk:
                self.shrunk.add(idx)
            self._open_materialized = {**self._open_meta, "delta": delta}
            self._items[idx] = self._open_materialized
        return list(self._items)


def coalesce_into(out: list[dict[str, Any]], ev: dict[str, Any]) -> None:
    """Append ``ev`` to ``out``, merging it into the last event when both are
    deltas of the same item (the first one's ``at``). The seam is MASKED
    AGAIN: a key split across two deltas was never whole for the mask of
    either."""
    if FULL_KEY in ev:
        # v1.418.0: the kept texts are the log's alone (never a replay's).
        ev = {k: v for k, v in ev.items() if k != FULL_KEY}
    if out and _mergeable(out[-1], ev):
        prev = str(out[-1].get("delta") or "")
        more = str(ev.get("delta") or "")
        out[-1] = {**out[-1], "delta": mask_seam(prev, more)}
        if "hseq" in ev:
            # v1.422.0: a merged row names the NEWEST line it holds (the code
            # host's "already shown" mark, ``hosted/adopt.py``) — the first
            # one's would show the rest again after a restart.
            out[-1]["hseq"] = ev["hseq"]
    elif out and _replaces_partial(out[-1], ev):
        # v1.418.0 review: a step's update while it is still being written
        # (or its output still arriving) takes the place of the one before —
        # a long Write sent ~4 a second for minutes and every one was kept.
        out[-1] = dict(ev)
    else:
        out.append(dict(ev))


def _replaces_partial(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """``b`` is a newer row of the same step as ``a``, and ``a`` is only an
    update sent while the step was still being written (``partial``)."""
    return (
        a.get("type") == "tool"
        and b.get("type") == "tool"
        and a.get("partial") is True
        and bool(a.get("item"))
        and a.get("item") == b.get("item")
        and a.get("turn") == b.get("turn")
    )


def coalesce(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consecutive deltas of the same item merged and masked again in O(N)."""
    acc = EventAccumulator()
    for ev in events:
        acc.append(ev)
    return acc.materialize()


class EventLog:
    """One session's ``events.jsonl``. :meth:`append` never blocks (it only
    queues); a writer thread writes in batches. :meth:`flush` (BLOCKING)
    writes what is queued now — for a reader that must see everything."""

    def __init__(self, home: Any, sid: str) -> None:
        self.dir = session_dir(home, sid)
        self.path = self.dir / "events.jsonl"
        self.meta_path = self.dir / "meta.json"
        self._pending: list[dict[str, Any]] = []
        self._lock = threading.Lock()  # guards _pending
        self._io = threading.Lock()  # one writer at a time
        self._wake = threading.Event()
        self._stop = False
        self._park = False
        self._lines: int | None = None
        self._thread: threading.Thread | None = None
        #: v1.418.0 review: steps whose first update-while-written is in the
        #: log already (the later ones are not written; the finished row is).
        self._partial_logged: set[str] = set()
        #: v1.510.0 (H6): a run of failed writes is going on (said once), the
        #: rows dropped at the retry bound meanwhile, a partial write still to
        #: be cut off (``(size before it, file id)``), and whether the file's
        #: last line was checked for a tear left by a process that died.
        self._failing = False
        self._lost = 0
        self._cut_from: tuple[int, int] | None = None
        self._end_checked = False

    # -- writing ---------------------------------------------------------------
    def append(self, event: dict[str, Any]) -> None:
        # v1.418.0 (C4.4): a finished step's kept texts (:func:`with_full`)
        # come OFF the event here, in place — the service hands this same
        # dict to the turn's watchers right after — and go into the log only.
        full = event.pop(FULL_KEY, None)
        row = {**event, LOG_FULL_KEY: full} if isinstance(full, dict) and full else event
        if event.get("type") == "tool" and event.get("item"):
            # v1.418.0 review: of a step's updates while it is written (≤ 4 a
            # second, for as long as it takes) the log keeps the FIRST — a
            # crash still shows the step — and then the finished row; the
            # rest filled the session's window and pushed the user's own
            # messages out of it. (A turn's watchers still get every update.)
            item = str(event["item"])
            if event.get("partial") is True:
                if item in self._partial_logged:
                    return
                self._partial_logged.add(item)
            else:
                self._partial_logged.discard(item)
        with self._lock:
            self._pending.append(row)
            self._park = False
            if self._thread is None and not self._stop:
                self._thread = threading.Thread(
                    target=self._run, name=f"hosted-log-{self.dir.name}", daemon=True
                )
                self._thread.start()
        self._wake.set()

    def _run(self) -> None:
        while True:
            woke = self._wake.wait(timeout=5.0)
            self._wake.clear()
            if (self._stop or self._park) and not self._pending:
                with self._lock:
                    if (self._stop or self._park) and not self._pending:
                        if self._thread is threading.current_thread():
                            self._thread = None
                        return
            self.flush()
            if self._stop or self._park:
                self.flush()
                with self._lock:
                    if (self._stop or self._park) and not self._pending:
                        if self._thread is threading.current_thread():
                            self._thread = None
                        return
            if not woke:
                with self._lock:
                    if not self._pending and not self._failing:
                        if self._thread is threading.current_thread():
                            self._thread = None
                        return
            # Batch: let deltas arriving together share a write.
            time.sleep(FLUSH_EVERY_S)

    def flush(self) -> None:
        """BLOCKING: write everything queued so far.

        v1.510.0 (H6): a write that fails puts its rows back at the FRONT of
        the queue, in order, so the next flush tries again (a lost ``done``
        made the next start read a finished reply as cut). Whatever a
        partial write put in the file is cut off first, so a retry never
        writes a row twice and never leaves a torn line. The rows waiting are
        bounded by the log's own bounds (:data:`MAX_LINES`,
        :data:`MAX_BYTES`): past them the oldest go and are counted. The
        session is told once per run of failures (:data:`SAVE_FAILED`), and
        once when writes work again (:data:`SAVE_BACK`)."""
        with self._io:
            with self._lock:
                batch, self._pending = self._pending, []
            if not batch:
                return
            rows = coalesce(batch)
            lines = [(json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8") for r in rows]
            at: tuple[int, int] | None = None
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                self._cut_partial()
                lead = b"" if self._end_checked else self._lead()
                with open(self.path, "ab") as fh:
                    st = os.fstat(fh.fileno())
                    at = (st.st_size, st.st_ino)
                    fh.write(lead + b"".join(lines))
            except OSError:
                self._write_failed(rows, lines, at)
                return
            self._end_checked = True
            if self._lines is None:
                self._lines = self._count_lines()
            else:
                self._lines += len(rows)
            try:
                self._bound()
            except OSError:
                # The rows are written: never queued again over a failed trim.
                log.warning("could not trim a Code-view session's events", exc_info=True)
            if self._failing:
                self._failing = False
                lost, self._lost = self._lost, 0
                self.append(make("notice", text=SAVE_BACK + (SAVE_LOST.format(n=lost) if lost else "")))

    def _lead(self) -> bytes:
        """``b"\\n"`` when the file ends inside a line (a process that died
        mid-write): the next row then starts a line of its own instead of
        joining the torn one (a reader skips a line that is not JSON)."""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    return b""
                fh.seek(-1, os.SEEK_END)
                return b"" if fh.read(1) == b"\n" else b"\n"
        except OSError:
            return b""

    def _cut_partial(self) -> None:
        """Cut off what a failed write left when it could not be cut off at
        once — only in the same file (a rewind or branch that replaced the
        file took the torn rows with the old one). Raises ``OSError`` while
        it still cannot: nothing is written after a torn row."""
        cut = self._cut_from
        if cut is None:
            return
        size, ino = cut
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            self._cut_from = None
            return
        if st.st_ino == ino and st.st_size > size:
            os.truncate(self.path, size)
        self._cut_from = None

    def _write_failed(self, rows: list[dict[str, Any]], lines: list[bytes], at: tuple[int, int] | None) -> None:
        """A failed write: cut off what it put in the file, queue its rows
        again at the front (bounded, the oldest dropped and counted), and say
        so once per run of failures. Called inside the ``except``."""
        if at is not None:
            try:
                os.truncate(self.path, at[0])
            except OSError:
                self._cut_from = at
        sizes = [len(b) for b in lines]
        with self._lock:
            total = sum(sizes)
            i = 0
            while i < len(rows) and (len(rows) - i + len(self._pending) > MAX_LINES or total > MAX_BYTES):
                total -= sizes[i]
                i += 1
            queue = rows[i:] + self._pending
            extra = max(0, len(queue) - MAX_LINES)
            # Review 6 of 23-c: a council's line is never one that goes.
            held = [r for r in rows[:i] + queue[:extra] if _always_kept(r)]
            self._pending = held + queue[extra:]
        self._lost += i + extra - len(held)
        if self._failing:
            return
        self._failing = True
        log.warning("could not write a Code-view session's events; kept to try again", exc_info=True)
        self.append(make("notice", text=SAVE_FAILED))

    def stop_writer(self) -> None:
        """Flush queued rows and stop the background writer thread without
        permanently closing the log (a later :meth:`append` lazily restarts
        it). BLOCKING, bounded."""
        with self._lock:
            t = self._thread
            if t is not None:
                self._park = True
        if t is not None:
            self._wake.set()
            t.join(timeout=5)
            with self._lock:
                if self._thread is t and not t.is_alive():
                    self._thread = None
                if not self._pending:
                    self._park = False
        self.flush()

    def close(self) -> None:
        """Write what is queued and stop the writer (BLOCKING, bounded)."""
        with self._lock:
            self._stop = True
            t = self._thread
        self._wake.set()
        if t is not None:
            t.join(timeout=5)
        with self._lock:
            if self._thread is t and (t is None or not t.is_alive()):
                self._thread = None
        self.flush()

    def _count_lines(self) -> int:
        try:
            with open(self.path, "rb") as fh:
                return sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(1 << 20), b""))
        except OSError:
            return 0

    def _bound(self) -> None:
        try:
            size = self.path.stat().st_size
        except OSError:
            return
        if (self._lines or 0) <= MAX_LINES and size <= MAX_BYTES:
            return
        with open(self.path, "rb") as fh:
            rows = fh.read().splitlines(keepends=True)
        keep = rows[-max(1, int(MAX_LINES * TRIM_TO)):]
        total = sum(len(r) for r in keep)
        while keep and total > int(MAX_BYTES * TRIM_TO):
            total -= len(keep[0])
            keep = keep[1:]
        # Review 6 of 23-c: a council's line stays, in order, before the rest.
        keep = [r for r in rows[: len(rows) - len(keep)] if _always_kept(r)] + keep
        dropped = len(rows) - len(keep)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(b"".join(keep))
        os.replace(tmp, self.path)
        self._lines = len(keep)
        meta = self.meta()
        meta["dropped"] = int(meta.get("dropped") or 0) + dropped
        self.meta_path.write_text(json.dumps(meta), encoding="utf-8")

    # -- reading (BLOCKING) ----------------------------------------------------
    def meta(self) -> dict[str, Any]:
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def read(self, limit: int = 2000, *, turn: str = "") -> tuple[list[dict[str, Any]], int, int]:
        """``(newest events, events in the log, older events dropped)``. With
        ``turn``: only that turn's events (all of them)."""
        self.flush()
        out: list[dict[str, Any]] = []
        try:
            with open(self.path, "rb") as fh:
                raw = fh.read().splitlines()
        except OSError:
            raw = []
        for line in raw:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and (not turn or ev.get("turn") == turn):
                if LOG_FULL_KEY in ev:
                    ev = {k: v for k, v in ev.items() if k != LOG_FULL_KEY}
                out.append(ev)
        total = len(out)
        if not turn and limit and len(out) > limit:
            out = out[-limit:]
        return out, total, int(self.meta().get("dropped") or 0)

    def item_text(self, item: str) -> dict[str, Any] | None:
        """v1.418.0 (C4.4), BLOCKING: one step's whole input and output as the
        log keeps them (up to :data:`INPUT_FULL_CHARS` /
        :data:`OUTPUT_FULL_CHARS`, masked) — ``{"item", "input", "output"}`` —
        or None when the log holds no step ``item``. The newest event of the
        step that carries its kept texts wins; a step that was never cut
        answers what was sent."""
        item = str(item or "")
        if not item:
            return None
        self.flush()
        try:
            with open(self.path, "rb") as fh:
                raw = fh.read().splitlines()
        except OSError:
            return None
        newest: dict[str, Any] | None = None
        kept: dict[str, Any] | None = None
        needle = json.dumps(item, ensure_ascii=False).encode("utf-8")
        for line in raw:
            if needle not in line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict) or ev.get("type") != "tool" or ev.get("item") != item:
                continue
            newest = ev
            if isinstance(ev.get(LOG_FULL_KEY), dict):
                kept = ev
        if newest is None:
            return None
        src = kept or newest
        full = src.get(LOG_FULL_KEY) if isinstance(src.get(LOG_FULL_KEY), dict) else {}
        return {
            "item": item,
            "input": str(full.get("input", src.get("input") or "")),
            "output": str(full.get("output", src.get("output") or "")),
        }
